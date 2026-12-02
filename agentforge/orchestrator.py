from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .config import Settings, is_within, validate_workspace, worker_environment
from .db import Store
from .credentials import read_key, redact
from .providers import choose_model, discover_models, resolve_opencode
from .routing import rank_models

SECRET_PATTERN=re.compile(r"(?is)(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*[^\s,;]{8,}|\bBearer\s+[A-Za-z0-9._~+/-]{16,}|\b(?:sk-[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,})\b)")
TEST_MODULE=re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*$")


def worker_slots(value: int) -> int:
    return max(1, min(5, int(value)))


def validate_test_modules(modules: list[str]) -> list[str]:
    values=[]
    for module in modules[:10]:
        if not isinstance(module,str) or not TEST_MODULE.fullmatch(module):
            raise ValueError("Validation targets must be Python unittest module names")
        values.append(module)
    return values


def run_validation(worktree: Path, modules: list[str], timeout: int = 180) -> subprocess.CompletedProcess:
    safe_modules=validate_test_modules(modules)
    if not safe_modules:
        return subprocess.CompletedProcess([],0,"","No validation requested")
    return subprocess.run([sys.executable,"-m","unittest",*safe_modules,"-v"],cwd=worktree,
                          env=validation_environment(),capture_output=True,text=True,
                          timeout=max(1,min(180,int(timeout))))


def validation_environment(source: dict[str,str] | None = None) -> dict[str,str]:
    source=source if source is not None else os.environ
    return {key:value for key,value in source.items()
            if key.casefold() in {"path","systemroot","windir","comspec","temp","tmp"}}


def launch_worker(command: list[str], cwd: Path, env: dict[str,str]) -> subprocess.Popen:
    return subprocess.Popen(command,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace")


def parse_usage_events(lines: list[str]) -> dict:
    inputs = outputs = 0
    cost = 0.0
    found_tokens = found_cost = False
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        part = event.get("part", {}) if isinstance(event, dict) else {}
        tokens = part.get("tokens") if isinstance(part, dict) else None
        if isinstance(tokens, dict):
            if isinstance(tokens.get("input"), (int, float)):
                inputs += int(tokens["input"]); found_tokens = True
                cache=tokens.get("cache",{})
                if isinstance(cache,dict):
                    inputs+=sum(int(cache.get(key,0)) for key in ("read","write") if isinstance(cache.get(key,0),(int,float)))
            if isinstance(tokens.get("output"), (int, float)):
                outputs += int(tokens["output"]); found_tokens = True
        if isinstance(part.get("cost"), (int, float)):
            cost += float(part["cost"]); found_cost = True
    return {"input_tokens": inputs if found_tokens else None,
            "output_tokens": outputs if found_tokens else None,
            "cost_usd": cost if found_cost else None}


class AgentForge:
    def __init__(self, workspace: Path, store: Store | None = None, settings: Settings | None = None):
        self.workspace = validate_workspace(workspace)
        self.root = self.workspace / ".agentforge"
        self.worktrees = self.root / "worktrees"
        self.store = store or Store(self.root / "state.sqlite3")
        self.settings = settings or Settings.load()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._running: set[str] = set()
        self._processes: dict[str, subprocess.Popen] = {}
        self._process_lock=threading.Lock()

    def enqueue(self, title: str, prompt: str, depends_on: list[str] | None = None,
                context: str = "", files: list[str] | None = None, tests: list[str] | None = None) -> str:
        if not title.strip() or not prompt.strip():
            raise ValueError("Task title and prompt are required")
        if SECRET_PATTERN.search(prompt) or SECRET_PATTERN.search(context) or any(redact(v) != v for v in (title, prompt, context)):
            raise ValueError("Worker task contains secret-looking material; remove it before enqueueing")
        safe_files=[]
        for raw in (files or [])[:20]:
            candidate=Path(raw)
            if candidate.is_absolute() or ":" in raw or any(part==".." for part in candidate.parts):
                raise ValueError("Scoped file paths must stay relative to the project")
            if any(part.casefold() in {".git",".agentforge"} for part in candidate.parts):
                raise ValueError("Internal Git and AgentForge state cannot be sent to a worker")
            lowered=candidate.name.casefold()
            if lowered in {".env","secrets.json","credentials.json"} or lowered.endswith(".pem") or "secret" in lowered or "credential" in lowered:
                raise ValueError("Secret-looking files cannot be included in worker scope")
            safe_files.append(raw.replace("\\","/"))
        test_modules=validate_test_modules(tests or [])
        return self.store.add_task(title.strip()[:160], prompt.strip()[:4000], depends_on, context.strip()[:4000], safe_files,test_modules)

    def start(self) -> None:
        self._stop.clear()
        self.store.set_control("queue", "running")
        self.store.set_control("max_workers", str(worker_slots(self.settings.max_workers)))
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, name="agentforge-scheduler", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        self.store.set_control("queue", "paused")

    def stop(self) -> None:
        self.store.set_control("queue", "stopped")
        self._stop.set()
        with self._process_lock: processes=list(self._processes.values())
        for process in processes:
            if process.poll() is None:
                process.terminate()

    def _run_loop(self) -> None:
        with ThreadPoolExecutor(max_workers=worker_slots(self.settings.max_workers)) as pool:
            futures = {}
            while not self._stop.is_set():
                if self.store.get_control("queue", "running") == "running":
                    slots = worker_slots(self.settings.max_workers) - len(futures)
                    if slots > 0:
                        for task in self.store.claim_ready_tasks(worker_slots(self.settings.max_workers)):
                            if task["id"] in self._running:
                                continue
                            self._running.add(task["id"])
                            futures[pool.submit(self._run_task, task)] = task["id"]
                done = [f for f in futures if f.done()]
                for future in done:
                    task_id = futures.pop(future)
                    self._running.discard(task_id)
                    try:
                        future.result()
                    except Exception as exc:
                        self.store.update_task(task_id, status="failed", error=redact(exc))
                        self.store.log(task_id, "ERROR", redact(exc))
                time.sleep(0.2)
            for future in futures:
                future.cancel()

    def _run_task(self, task: dict) -> None:
        env = worker_environment()
        executable = resolve_opencode(self.settings.opencode_command, env.get("PATH"))
        help_result = subprocess.run([executable, "run", "--help"], env=env, capture_output=True,
                                     encoding="utf-8", errors="replace", timeout=10, check=True)
        isolation_flags = [flag for flag in ("--standalone", "--pure") if flag in help_result.stdout]
        models, discovery_error = discover_models(executable)
        if not models:
            raise RuntimeError(discovery_error or "OpenCode returned no models")
        settings=self.settings
        # A configured hard budget requires a provider that is known to be free.
        if settings.budget_usd is not None and settings.allow_paid:
            settings=Settings(max_workers=settings.max_workers,budget_usd=settings.budget_usd,allow_paid=False,
                              preferred_providers=settings.preferred_providers,retries=settings.retries,
                              opencode_command=settings.opencode_command)
        ranked=rank_models(models,self.store.model_stats(),free_only=not settings.allow_paid)
        candidates=[row["id"] for row in ranked]
        if not candidates:candidates=[choose_model(models,settings).id]
        if self.store.model_stats() and ranked and ranked[0]["reviewed"]:
            preferred=ranked[0]["id"]
            candidates=[preferred]+[m.id for m in models if m.id!=preferred and (m.free or settings.allow_paid)]
        else:
            first=choose_model(models,settings).id
            candidates=[first]+[m.id for m in models if m.id!=first and (m.free or settings.allow_paid)]
        worktree = self.worktrees / task["id"]
        if not is_within(worktree, self.workspace):
            raise RuntimeError("Worktree path escaped selected workspace")
        self.worktrees.mkdir(parents=True, exist_ok=True)
        branch = "agentforge/" + task["id"]
        if worktree.exists():
            raise RuntimeError(f"Worktree already exists; inspect it before retrying: {worktree}")
        added = subprocess.run(["git", "-C", str(self.workspace), "worktree", "add", "-b", branch, str(worktree), "HEAD"], capture_output=True, text=True, timeout=30)
        if added.returncode:
            raise RuntimeError(added.stderr.strip() or "Git worktree creation failed")
        self.store.update_task(task["id"], status="running", worktree=str(worktree), attempts=0)
        prompt = (
            "You are an independent coding worker. Work only in this repository. "
            "Do not push, publish, or access files outside this workspace. Do not invoke AgentForge or recursively spawn workers. "
            "Read only the scoped files below. Do not search unrelated directories or load broad project context. "
            "Do not solve unrelated issues. Make the smallest complete change and report changed paths and checks.\n\n"
            "Task: " + task["prompt"] +
            ("\n\nRelevant context (concise):\n"+task["context"] if task.get("context") else "")+
            ("\n\nFiles in scope:\n"+"\n".join("- "+p for p in json.loads(task.get("files_json") or "[]")) if task.get("files_json") else "")
        )
        total_in=total_out=0; known_in=known_out=False; total_cost=0.0; known_cost=False; last_error=None
        max_attempts=1+settings.retries
        for attempt in range(max_attempts):
            model_id=candidates[attempt % len(candidates)]
            self.store.update_task(task["id"],model=model_id,attempts=attempt+1)
            self.store.log(task["id"],"INFO",f"Attempt {attempt+1}/{max_attempts} with {model_id}")
            command = [executable, "run", *isolation_flags, "--format", "json", "--model", model_id, "--", prompt]
            attempt_env = env.copy()
            if model_id.startswith("openrouter/"):
                key = read_key()
                if key:
                    attempt_env["OPENROUTER_API_KEY"] = key
            process=launch_worker(command,worktree,attempt_env)
            with self._process_lock:self._processes[task["id"]]=process
            lines=[]
            for line in process.stdout:
                safe_line = redact(line.rstrip())
                lines.append(safe_line);self.store.log(task["id"],"INFO",safe_line)
            code=process.wait()
            with self._process_lock:self._processes.pop(task["id"],None)
            usage=parse_usage_events(lines)
            if usage["input_tokens"] is not None:total_in+=usage["input_tokens"];known_in=True
            if usage["output_tokens"] is not None:total_out+=usage["output_tokens"];known_out=True
            if usage["cost_usd"] is not None:total_cost+=usage["cost_usd"];known_cost=True
            if code==0:break
            last_error=f"OpenCode exited with code {code}"
            if self._stop.is_set():break
        self.store.update_task(task["id"],input_tokens=total_in if known_in else None,
                               output_tokens=total_out if known_out else None,
                               cost_usd=total_cost if known_cost else None)
        if code:
            self.store.update_task(task["id"],status="failed",error=last_error or "Worker stopped")
            self.store.log(task["id"],"ERROR",f"{last_error or 'Worker stopped'}; local worktree retained for inspection")
        else:
            modules=json.loads(task.get("tests_json") or "[]")
            if modules:
                try:
                    result=run_validation(worktree,modules)
                    output=redact((result.stdout+"\n"+result.stderr).strip())
                    self.store.log(task["id"],"INFO",output or "Host-side unittest validation produced no output")
                    if result.returncode:
                        self.store.record_validation(task["id"],"failed")
                        self.store.update_task(task["id"],status="validation_failed",error=f"Validation failed with exit code {result.returncode}")
                        self.store.log(task["id"],"ERROR","Validation failed; Codex review is required before retry")
                        return
                    self.store.record_validation(task["id"],"passed")
                except subprocess.TimeoutExpired:
                    self.store.record_validation(task["id"],"failed")
                    self.store.update_task(task["id"],status="validation_failed",error="Validation timed out after 180 seconds")
                    self.store.log(task["id"],"ERROR","Validation timed out; no automatic model retry was made")
                    return
            self.store.update_task(task["id"],status="completed",error=None)
            self.store.log(task["id"],"INFO","Worker and requested validation completed; changes remain in its local worktree for Codex review")
