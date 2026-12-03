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
from .diagnostics import trace
from .process_tree import ProcessTree, WorkspaceLock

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


def run_validation(worktree: Path, modules: list[str], timeout: int = 180, on_start=None) -> subprocess.CompletedProcess:
    safe_modules=validate_test_modules(modules)
    if not safe_modules:
        return subprocess.CompletedProcess([],0,"","No validation requested")
    command = [sys.executable,'-m','unittest',*safe_modules,'-v']
    tree = ProcessTree()
    process = tree.launch(command,cwd=worktree,env=validation_environment(),stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,errors='replace')
    process.agentforge_tree = tree
    try:
        if on_start:
            on_start(process)
        stdout,stderr = process.communicate(timeout=max(1,min(180,int(timeout))))
        return subprocess.CompletedProcess(command,process.returncode,stdout,stderr)
    finally:
        tree.close()
        if process.poll() is None:
            process.wait(timeout=5)


def validation_environment(source: dict[str,str] | None = None) -> dict[str,str]:
    source=source if source is not None else os.environ
    return {key:value for key,value in source.items()
            if key.casefold() in {"path","systemroot","windir","comspec","temp","tmp"}}


def launch_worker(command: list[str], cwd: Path, env: dict[str,str]) -> subprocess.Popen:
    tree = ProcessTree()
    process = tree.launch(command,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace")
    process.agentforge_tree = tree
    return process


def parse_usage_events(lines: list[str], *, include_cache=False) -> dict:
    inputs = outputs = 0
    cache_read = cache_write = None
    cost = 0.0
    found_input = found_output = found_cost = False
    for line in lines:
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        part = event.get('part',{}) if isinstance(event,dict) and event.get('type')=='step_finish' else {}
        tokens = part.get("tokens") if isinstance(part, dict) else None
        if isinstance(tokens, dict):
            if isinstance(tokens.get("input"), (int, float)):
                inputs += int(tokens['input']); found_input = True
            cache = tokens.get('cache')
            if isinstance(cache,dict):
                if isinstance(cache.get('read'),(int,float)):
                    cache_read = (cache_read or 0)+int(cache['read'])
                    inputs += int(cache['read'])
                    found_input = True
                if isinstance(cache.get('write'),(int,float)):
                    cache_write = (cache_write or 0)+int(cache['write'])
                    inputs += int(cache['write'])
                    found_input = True
            if isinstance(tokens.get("output"), (int, float)):
                outputs += int(tokens['output']); found_output = True
        if isinstance(part.get("cost"), (int, float)):
            cost += float(part["cost"]); found_cost = True
    usage = {'input_tokens':inputs if found_input else None,'output_tokens':outputs if found_output else None,
             'cost_usd':cost if found_cost else None}
    if include_cache:
        usage.update(cached_input_tokens=cache_read,cache_creation_tokens=cache_write)
    return usage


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
        self._scheduler_lock = threading.Lock()
        self.run_id = os.environ.get('AGENTFORGE_RUN_ID')
        self.openrouter_only = os.environ.get('AGENTFORGE_OPENROUTER_ONLY') == '1'
        self.stop_when_drained = False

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
        return self.store.add_task(title.strip()[:160], prompt.strip()[:4000], depends_on, context.strip()[:4000], safe_files,test_modules,
                                   run_id=self.run_id)

    def start(self) -> None:
        with self._scheduler_lock:
            if self._thread and self._thread.is_alive():
                if self._stop.is_set():
                    raise ValueError('Scheduler is stopping')
                self.store.set_control('queue','running')
                return
            lease = WorkspaceLock(self.root / 'scheduler.lock')
            lease.__enter__()
            try:
                self._stop.clear()
                self.store.set_control('queue','running')
                self.store.set_control('max_workers',str(worker_slots(self.settings.max_workers)))
                self._thread = threading.Thread(target=self._owned_loop,args=(lease,),name='agentforge-scheduler',daemon=True)
                self._thread.start()
            except BaseException:
                lease.__exit__()
                raise

    def _owned_loop(self, lease):
        try:
            self._run_loop()
        finally:
            lease.__exit__()

    def _register_validation(self, task_id, process):
        with self._process_lock:
            self._processes[task_id] = process
            if self._stop.is_set():
                process.agentforge_tree.close()

    def pause(self) -> None:
        self.store.set_control("queue", "paused")

    def stop(self) -> None:
        self.store.set_control("queue", "stopped")
        self._stop.set()
        with self._process_lock: processes=list(self._processes.values())
        for process in processes:
            if process.poll() is None:
                process.agentforge_tree.close()

    def _run_loop(self) -> None:
        with ThreadPoolExecutor(max_workers=worker_slots(self.settings.max_workers)) as pool:
            futures = {}
            while not self._stop.is_set():
                if self.store.get_control("queue", "running") == "running":
                    slots = worker_slots(self.settings.max_workers) - len(futures)
                    if slots > 0:
                        occupied = {slot for _, slot in futures.values()}
                        available = iter(slot for slot in range(worker_slots(self.settings.max_workers))
                                         if slot not in occupied)
                        for task in self.store.claim_ready_tasks(worker_slots(self.settings.max_workers),self.run_id,available=slots):
                            if task["id"] in self._running:
                                continue
                            self._running.add(task["id"])
                            slot = next(available)
                            for key, values in (
                                ('configured_model',self.settings.worker_models),
                                ('fallback_model',self.settings.worker_fallbacks),
                                ('worker_name',self.settings.worker_names),
                                ('worker_role',self.settings.worker_roles),
                            ):
                                task[key] = values[slot] if slot < len(values) else ''
                            futures[pool.submit(self._run_task, task)] = (task["id"], slot)
                    if self.stop_when_drained and not futures:
                        self.pause()
                        break
                done = [f for f in futures if f.done()]
                for future in done:
                    task_id, _ = futures.pop(future)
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
        if self.openrouter_only:
            models = [model for model in models if model.provider == 'openrouter' and model.free]
        fixed_model = task.get('configured_model')
        fallback_model = task.get('fallback_model')
        if fixed_model:
            free_ids = {model.id for model in models if model.free and model.provider == 'openrouter'}
            pinned = [model for model in dict.fromkeys((fixed_model, fallback_model)) if model in free_ids]
            if not pinned:
                raise RuntimeError(f'Configured free model is unavailable: {fixed_model}')
        elif self.settings.allowed_models:
            models = [model for model in models if model.id in self.settings.allowed_models]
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
        if fixed_model:
            candidates = pinned
            if fixed_model not in candidates:
                self.store.log(task['id'], 'WARNING', f'Model {fixed_model} unavailable; using {candidates[0]}')
        elif fallback_model in candidates and len(candidates)>1:
            primary = next(model for model in candidates if model != fallback_model)
            candidates = [primary, fallback_model] + [model for model in candidates if model not in (primary, fallback_model)]
        worktree = self.worktrees / task["id"]
        if not is_within(worktree, self.workspace):
            raise RuntimeError("Worktree path escaped selected workspace")
        self.worktrees.mkdir(parents=True, exist_ok=True)
        branch = "agentforge/" + task["id"]
        if worktree.exists():
            raise RuntimeError(f"Worktree already exists; inspect it before retrying: {worktree}")
        base = subprocess.run(['git','-C',str(self.workspace),'rev-parse','HEAD'],capture_output=True,
                              text=True,timeout=10,check=True).stdout.strip()
        added = subprocess.run(["git", "-C", str(self.workspace), "worktree", "add", "-b", branch, str(worktree), base], capture_output=True, text=True, timeout=30)
        if added.returncode:
            raise RuntimeError(added.stderr.strip() or "Git worktree creation failed")
        self.store.update_task(task["id"], status="running", worktree=str(worktree), attempts=0,base_commit=base)
        if task.get('worker_name') or task.get('worker_role'):
            label = task.get('worker_name') or 'Worker'
            role = task.get('worker_role')
            self.store.log(task['id'], 'INFO', f'Assigned to {label}' + (f' ({role})' if role else ''))
        prompt = (
            "You are an independent coding worker. Work only in this repository. "
            "Do not push, publish, or access files outside this workspace. Do not invoke AgentForge or recursively spawn workers. "
            "Read only the scoped files below. Do not search unrelated directories or load broad project context. "
            "Do not solve unrelated issues. Make the smallest complete change and report changed paths and checks.\n\n" +
            ("Specialization: " + task["worker_role"] + "\n\n" if task.get("worker_role") else "") +
            "Task: " + task["prompt"] +
            ("\n\nRelevant context (concise):\n"+task["context"] if task.get("context") else "")+
            ("\n\nFiles in scope:\n"+"\n".join("- "+p for p in json.loads(task.get("files_json") or "[]")) if task.get("files_json") else "")
        )
        usage = {}
        last_error = None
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
            with self._process_lock:
                if self._stop.is_set():
                    self.store.update_task(task['id'],status='cancelled')
                    return
                process=launch_worker(command,worktree,attempt_env)
                self._processes[task['id']]=process
                self.store.update_task(task['id'],worker_pid=process.pid)
            try:
                seen_usage = set()
                for line in process.stdout:
                    safe_line = redact(line.rstrip())
                    try:
                        event = json.loads(safe_line)
                    except ValueError:
                        event = None
                    category = event.get('type') if isinstance(event,dict) else None
                    if category=='error':
                        error = event.get('error') or {}
                        data = error.get('data') if isinstance(error,dict) else None
                        status = data.get('statusCode') if isinstance(data,dict) else None
                        trace('worker.provider_error',task_id=task['id'],attempt=attempt+1,
                              status=status if type(status) is int else None)
                    if category=='step_finish':
                        step = (event.get('part') or {}).get('id')
                        if not step or step not in seen_usage:
                            if step:
                                seen_usage.add(step)
                            delta = {key:value for key,value in parse_usage_events([safe_line],include_cache=True).items() if value is not None}
                            for metric,value in delta.items():
                                usage[metric] = (usage.get(metric) or 0)+value
                            if delta:
                                self.store.record_usage(usage,task_id=task['id'],provider=model_id.split('/')[0],model=model_id)
                    level = {'error':'ERROR','warning':'WARNING'}.get(category,'INFO')
                    self.store.log(task['id'],level,safe_line)
                code=process.wait()
            finally:
                process.stdout.close()
                with self._process_lock:
                    self._processes.pop(task['id'],None)
                    process.agentforge_tree.close()
            if code==0:break
            last_error=f"OpenCode exited with code {code}"
            if self._stop.is_set():break
        self.store.record_usage(usage,task_id=task['id'],provider=model_id.split('/')[0],model=model_id,final=True)
        if self._stop.is_set():
            self.store.update_task(task['id'],status='cancelled')
            return
        if code:
            self.store.update_task(task["id"],status="failed",error=last_error or "Worker stopped")
            self.store.log(task["id"],"ERROR",f"{last_error or 'Worker stopped'}; local worktree retained for inspection")
        else:
            modules=json.loads(task.get("tests_json") or "[]")
            if modules:
                self.store.update_task(task['id'],status='testing')
                try:
                    result=run_validation(worktree,modules,on_start=lambda process:self._register_validation(task['id'],process))
                    if self._stop.is_set():
                        self.store.update_task(task['id'],status='cancelled')
                        return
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
                finally:
                    with self._process_lock:
                        self._processes.pop(task['id'],None)
            self.store.update_task(task["id"],status="completed",error=None)
            self.store.log(task["id"],"INFO","Worker and requested validation completed; changes remain in its local worktree for Codex review")
