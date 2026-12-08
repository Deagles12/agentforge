from __future__ import annotations

import json
import os
import queue
import random
import re
import subprocess
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Callable

from .validation import run_specs, run_validation, validate_test_modules, validation_environment  # noqa: F401 (re-exported)
from .config import SECRET_PATTERN, Settings, is_within, validate_workspace, worker_environment, worker_limits
from .db import Store, TERMINAL
from .recovery import Attempt, Category, CooldownRegistry, Failure, RecoveryPolicy, classify_failure, plan_next
from .credentials import read_key, redact
from .providers import choose_model, discover_models, resolve_opencode
from .isolation import blocker, git_run, is_link, isolation_report, unsafe_git_config, workspace_problem, worktree_problem
from .adapters import LaunchSpec, OpenCodeAdapter, get_adapter
from .cleanup import find_orphans, remove_orphans
from .context import ContextBuilder
try:
    from .providers import cached_isolation_flags, invalidate_catalog
except ImportError:
    cached_isolation_flags = invalidate_catalog = None
from .routing import rank_models
from .diagnostics import trace
from .resources import limits_from
from .process_tree import ProcessTree, WorkspaceLock

RATE_LIMIT=re.compile(r"429|rate[-_ ]limit|free-models-per-day")
SETUP_RETRY_DELAY=(0.5,1.0)


def worker_slots(value: int) -> int:
    return max(1, min(5, int(value)))


def compute_acceptance(worktree: Path, base: str | None, files: list[str]) -> dict:
    """Paths the worker changed (committed, modified or untracked) and those outside the declared scope."""
    status = git_run(worktree,'status','--porcelain=v1','-z','--untracked-files=all',capture_output=True,text=True,
                            encoding='utf-8',errors='replace',timeout=30).stdout.split('\0')
    changed, untracked, index = set(), set(), 0
    while index < len(status):
        entry = status[index]
        index += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        changed.add(path)
        if code == '??':
            untracked.add(path)
        if code[0] in 'RC' and index < len(status):
            changed.add(status[index])
            index += 1
    if base:
        diff = git_run(worktree,'diff','--name-only','-z',base,'HEAD',capture_output=True,text=True,
                              encoding='utf-8',errors='replace',timeout=30)
        changed.update(path for path in diff.stdout.split('\0') if path)
    scope = [entry.replace('\\','/') for entry in files]
    outside = sorted(path for path in changed if scope and not any(
        path.startswith(entry) if entry.endswith('/') else path == entry for entry in scope))
    return {'changed':sorted(changed),'scope_violations':outside,'untracked':sorted(untracked)}


def launch_worker(command: list[str], cwd: Path, env: dict[str,str], limits: dict | None = None) -> subprocess.Popen:
    tree = ProcessTree()
    process = tree.launch(command,**(limits or {}),cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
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
        self._workspace_key = os.path.normcase(os.path.normpath(self.workspace))
        self.store = store or Store(self.root / "state.sqlite3")
        self.settings = settings or Settings.load()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._running: set[str] = set()
        self._processes: dict[str, subprocess.Popen] = {}
        self._process_lock=threading.Lock()
        self._scheduler_lock = threading.Lock()
        self.run_id = os.environ.get('AGENTFORGE_RUN_ID')
        self.openrouter_only = os.environ.get('AGENTFORGE_OPENROUTER_ONLY') == '1'
        self.stop_when_drained = False
        self.policy = RecoveryPolicy.from_dict(self.settings.recovery)
        self.cooldowns = CooldownRegistry.persistent(default_seconds=self.policy.cooldown_seconds)
        self.delegation_check: Callable[[], str | None] | None = None

    def cleanup_worktrees(self, dry_run: bool = True) -> dict:
        """Report (and with dry_run=False remove) worktrees/branches of finished, clean, reviewed tasks."""
        found = find_orphans(self.workspace, self.store.tasks(limit=-1), retention_days=self.settings.worktree_retention_days)
        return {**found, 'dry_run': dry_run, 'results': remove_orphans(self.workspace, found['remove'], dry_run=dry_run)}

    def _create_worktree(self, name: str, worktree: Path, base: str) -> None:
        # Lexical containment on the already-resolved workspace: resolving a path that is
        # being created concurrently is racy on Windows. One retry covers transient failures.
        for attempt in (1,2):
            try:
                key = os.path.normcase(os.path.normpath(worktree))
                if os.path.commonpath([key,self._workspace_key]) != self._workspace_key:
                    raise RuntimeError("Worktree path escaped selected workspace")
                self.worktrees.mkdir(parents=True, exist_ok=True)
                problem = workspace_problem(self.workspace) or ('worktrees directory is a symlink or junction' if is_link(self.worktrees) else None)
                if problem:
                    raise RuntimeError(f"Workspace refused: {problem}")
                if keys := unsafe_git_config(self.workspace):
                    raise RuntimeError("Workspace refused: git config that can execute code: " + ', '.join(keys[:5]))
                if worktree.exists():
                    raise RuntimeError(f"Worktree already exists; inspect it before retrying: {worktree}")
                added = git_run(self.workspace,"worktree","add","-b","agentforge/"+name,str(worktree),base,
                                capture_output=True,text=True,timeout=30)
                if added.returncode:
                    raise RuntimeError(added.stderr.strip() or "Git worktree creation failed")
                return
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(0.5)

    def enqueue(self, title: str, prompt: str, depends_on: list[str] | None = None,
                context: str = "", files: list[str] | None = None, tests: list[str] | None = None,
                idempotency_key: str | None = None, task_kind: str = 'code_change', run_id: str | None = None) -> str:
        if idempotency_key is not None and (not isinstance(idempotency_key,str) or not 0<len(idempotency_key)<=128):
            raise ValueError('idempotency_key must be a string of 1-128 characters')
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
        task_id = self.store.add_task(title.strip()[:160], prompt.strip()[:4000], depends_on, context.strip()[:4000], safe_files,test_modules,
                                      run_id=run_id or self.run_id, idempotency_key=idempotency_key, task_kind=task_kind)
        self._wake.set()
        return task_id

    def start(self) -> None:
        with self._scheduler_lock:
            if self._thread and self._thread.is_alive():
                if self._stop.is_set():
                    raise ValueError('Scheduler is stopping')
                self.store.set_control('queue','running')
                self._wake.set()
                return
            lease = WorkspaceLock(self.root / 'scheduler.lock')
            lease.__enter__()
            try:
                self._running.clear()  # ids of a previous run (e.g. retry_wait before stop) must not block resuming
                self._recover_orphans()
                self._stop.clear()
                self.store.set_control('queue','running')
                self.store.set_control('max_workers',str(worker_slots(self.settings.max_workers)))
                self.store.set_control('dependency_ready',self.settings.dependency_ready)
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
        self._wake.set()
        with self._process_lock: processes=list(self._processes.values())
        for process in processes:
            if process.poll() is None:
                process.agentforge_tree.close()

    def _recover_orphans(self) -> None:
        """With the scheduler lease held nothing owns starting/running/testing tasks: resume them within their budget."""
        for task in self.store.orphaned_attempts():
            if task['id'] not in self._running and (self.run_id is None or task['run_id'] == self.run_id):
                if self.store.recover_orphan(task['id'],self.policy.max_attempts):
                    self.store.log(task['id'],'WARNING','Worker process lost; recovering the task')

    def _run_loop(self) -> None:
        try:
            self._schedule()
        finally:
            self._running.clear()

    def _schedule(self) -> None:
        limit = worker_slots(self.settings.max_workers)
        with ThreadPoolExecutor(max_workers=limit) as pool:
            futures = {}
            while not self._stop.is_set():
                seen = self.store.wake_stamp()
                if self.store.get_control("queue", "running") == "running":
                    slots = limit - len(futures)
                    if slots > 0:
                        occupied = {slot for _, slot in futures.values()}
                        available = iter(slot for slot in range(limit) if slot not in occupied)
                        paused = self.store.paused_runs()
                        resumed = [t for t in self.store.tasks(limit=limit,run_id=self.run_id,state='retry_wait',oldest=True)
                                   if t['id'] not in self._running and t['run_id'] not in paused][:slots]
                        claimed = self.store.claim_ready_tasks(limit,self.run_id,available=slots-len(resumed)) if slots>len(resumed) else []
                        for task, resume in [(t,True) for t in resumed]+[(t,False) for t in claimed]:
                            if task["id"] in self._running:  # a retried task whose previous worker thread is still winding down
                                if not resume:
                                    self.store.update_task(task["id"],status='queued',force=True)
                                continue
                            self._running.add(task["id"])
                            slot = next(available)
                            for key, values in (
                                ('harness',self.settings.worker_harnesses),
                                ('configured_model',self.settings.worker_models),
                                ('fallback_model',self.settings.worker_fallbacks),
                                ('worker_name',self.settings.worker_names),
                                ('worker_role',self.settings.worker_roles),
                            ):
                                task[key] = values[slot] if slot < len(values) else ''
                            future = pool.submit(self._run_task, task, resume)
                            future.add_done_callback(lambda _f: self._wake.set())
                            futures[future] = (task["id"], slot)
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
                deadline = time.monotonic()+1.0
                while time.monotonic() < deadline and not self._wake.wait(0.1) and self.store.wake_stamp() == seen:
                    pass
                self._wake.clear()
            for future in futures:
                future.cancel()

    def _probe(self) -> tuple[str, list[str], list]:
        env = worker_environment()
        executable = resolve_opencode(self.settings.opencode_command, env.get("PATH"))
        if cached_isolation_flags:
            isolation_flags = cached_isolation_flags(executable, env)
        else:
            help_result = subprocess.run([executable, "run", "--help"], env=env, capture_output=True,
                                         encoding="utf-8", errors="replace", timeout=10, check=True)
            isolation_flags = [flag for flag in ("--standalone", "--pure") if flag in help_result.stdout]
        models, discovery_error = discover_models(executable)
        if self.openrouter_only:
            models = [model for model in models if model.provider == 'openrouter' and model.free]
        if not models:
            raise RuntimeError(discovery_error or "OpenCode returned no models")
        return executable, isolation_flags, models

    def _worker_command(self, executable: str, flags: list[str], model_id: str, prompt: str) -> list[str]:
        return OpenCodeAdapter().command(model_id, prompt, executable=executable, flags=flags)

    def _candidates(self, task: dict, models: list) -> list[str]:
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
            raise RuntimeError("OpenCode returned no models")
        settings = self.settings
        # A configured hard budget requires a provider that is known to be free.
        if settings.budget_usd is not None and settings.allow_paid:
            settings = replace(settings, allow_paid=False)
        ranked = rank_models(models,self.store.model_stats(),free_only=not settings.allow_paid)
        if self.store.model_stats() and ranked and ranked[0]["reviewed"]:
            first = ranked[0]["id"]
        else:
            first = choose_model(models,settings).id
        candidates = [first]+[m.id for m in models if m.id!=first and (m.free or settings.allow_paid)]
        if fixed_model:
            if fixed_model not in pinned:
                self.store.log(task['id'], 'WARNING', f'Model {fixed_model} unavailable; using {pinned[0]}')
            return pinned
        if fallback_model in candidates and len(candidates)>1:
            primary = next(model for model in candidates if model != fallback_model)
            candidates = [primary, fallback_model] + [model for model in candidates if model not in (primary, fallback_model)]
        return candidates

    def _cancel_requested(self, task_id: str) -> bool:
        with self.store.connect() as db:
            row = db.execute("SELECT status,cancel_requested FROM tasks WHERE id=?",(task_id,)).fetchone()
        return row is None or row['status'] == 'cancelled' or bool(row['cancel_requested'])

    def _wait(self, task_id: str, until: float | None) -> str | None:
        while True:
            if self._stop.is_set():
                return 'stop'
            if self._cancel_requested(task_id):
                return 'cancel'
            if until is None or time.time() >= until:
                return None
            self._stop.wait(min(0.25, max(0.01, until - time.time())))

    @staticmethod
    def _has_changes(worktree: str | Path, base: str | None = None) -> bool:
        """Uncommitted files or, when `base` is known, a commit made in the worktree."""
        out = git_run(worktree,'status','--porcelain','--untracked-files=all',capture_output=True,text=True,timeout=30).stdout
        if out.strip() or not base:
            return bool(out.strip())
        head = git_run(worktree,'rev-parse','HEAD',capture_output=True,text=True,timeout=10)
        return head.returncode == 0 and head.stdout.strip() != base

    def _handoff(self, task_id: str, generation: int, reason: str, category: str) -> None:
        reason = redact(' '.join(reason.split()))[:500]
        attempts = [a for a in self.store.attempts(task_id) if a.get('worktree')]
        chosen = next((a for a in reversed(attempts) if self._has_changes(a['worktree'],a.get('base_commit'))), attempts[-1] if attempts else None)
        fields = {'error': reason}
        if chosen:
            fields['worktree'] = chosen['worktree']
        self.store.update_task(task_id, generation=generation, **fields)
        self.store.mark_recovery_exhausted(task_id, generation, reason, category,
                                           log=f"{reason}; local worktrees retained for inspection")

    def cancel_task(self, task_id: str) -> str:
        status = self.store.request_cancel(task_id)
        with self._process_lock:
            process = self._processes.get(task_id)
        if process is not None and process.poll() is None:
            process.agentforge_tree.close()
        self._wake.set()
        return status

    def cancel_run(self, run_id: str) -> list[str]:
        ids = self.store.cancel_run_tasks(run_id)
        with self._process_lock:
            processes = [self._processes[i] for i in ids if i in self._processes]
        for process in processes:
            if process.poll() is None:
                process.agentforge_tree.close()
        self._wake.set()
        return ids

    def acceptance(self, task_id: str) -> dict:
        return self.store.acceptance(task_id)

    def recovery_view(self, task_id: str) -> dict:
        task = self.store.task(task_id)
        attempts = [a for a in task['attempts'] if a['number'] > task['attempt_floor']]
        terminal = task['status'] in TERMINAL
        return {'status': task['status'], 'owner': task['owner'], 'attempt': len(attempts),
                'attempts_remaining': 0 if terminal else max(0, self.policy.max_attempts - len(attempts)),
                'next_retry_at': task['next_retry_at'],
                'fallback_allowed': task['status'] == 'recovery_exhausted' and task['owner'] == 'coordinator',
                'fallback_reason': task['fallback_reason'], 'error_category': task['error_category'],
                'attempts': task['attempts']}

    def _supervise(self, task_id, attempt_id, generation, process, model, usage, total, adapter=None):
        """Watch one worker process; returns (verdict, exit code, output tail, rate-limit line, classifier signal)."""
        policy = self.policy
        adapter = adapter or OpenCodeAdapter()
        lines: queue.Queue = queue.Queue()

        def pump():
            try:
                for raw in process.stdout:
                    lines.put(raw)
            except (ValueError, OSError):
                pass
            lines.put(None)

        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        tail: deque = deque(maxlen=20)
        signal: deque = deque(maxlen=20)  # only provider error/retry events and stderr-like lines classify a failure
        seen_usage: set = set()
        verdict = rate_line = None
        eof = progressed = False
        began = last = beat = time.monotonic()
        checked = 0.0
        try:
            while not eof and verdict is None:
                try:
                    raw = lines.get(timeout=0.25)
                except queue.Empty:
                    raw = ''
                now = time.monotonic()
                if raw is None:
                    eof = True
                elif raw.strip():
                    safe_line = redact(raw.rstrip())
                    tail.append(safe_line)
                    event = adapter.events(safe_line)
                    category = event.type if event else None
                    if event is None:
                        signal.append(('raw',safe_line))
                    elif category in ('error','retry'):
                        signal.append((category,_without_part(safe_line)))
                    if category=='retry' and (event.status==429 or RATE_LIMIT.search(safe_line.lower())):
                        verdict, rate_line = 'rate', safe_line
                    if category=='error':
                        trace('worker.provider_error',task_id=task_id,status=event.status)
                    if event and event.usage is not None:
                        step = _step_id(safe_line)
                        if not step or step not in seen_usage:
                            if step:
                                seen_usage.add(step)
                            delta = {key:value for key,value in event.usage.items() if value is not None}
                            for metric,value in delta.items():
                                usage[metric] = (usage.get(metric) or 0)+value
                                total[metric] = (total.get(metric) or 0)+value
                            if delta:
                                self.store.record_usage(total,task_id=task_id,provider=model.split('/')[0],model=model)
                    level = {'error':'ERROR','warning':'WARNING'}.get(category,'INFO')
                    self.store.log(task_id,level,safe_line)
                    if category and category not in ('retry','error','heartbeat'):  # empty heartbeats are not progress
                        progressed, last = True, now
                        if now-beat > 5:
                            beat = now
                            if not self.store.heartbeat(attempt_id,generation):
                                verdict = 'stale'
                if verdict is None and now-checked >= 0.5:
                    checked = now
                    if self._stop.is_set() or self._cancel_requested(task_id):
                        verdict = 'cancel'
                if verdict is None:
                    if now-began > policy.exec_timeout:
                        verdict = 'exec'
                    elif not progressed and now-began > policy.startup_timeout:
                        verdict = 'startup'
                    elif progressed and now-last > policy.idle_timeout:
                        verdict = 'idle'
            if verdict is not None:
                process.agentforge_tree.close()
            try:
                code = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.agentforge_tree.close()
                code = process.wait()
        finally:
            process.agentforge_tree.close()
            reader.join(timeout=2)
            process.stdout.close()
            with self._process_lock:
                self._processes.pop(task_id,None)
        return verdict, code, list(tail), rate_line, list(signal)

    def _failure(self, task, verdict, code, tail, rate_line, worktree, base=None, signal=(), adapter=None) -> Failure | None:
        adapter = adapter or OpenCodeAdapter()
        if self._stop.is_set() or self._cancel_requested(task['id']):
            return Failure(Category.CANCELLED,None,'')
        if problem := worktree_problem(worktree):  # first: git itself may follow a junction out of the tree
            return Failure(Category.INVALID_RESULT,None,'Scope violation: '+problem)

        def classify(exit_code, lines, **kw):
            failure = classify_failure(exit_code,adapter.normalize_error('\n'.join(lines)),**kw)
            return failure if failure.detail else replace(failure,detail='\n'.join(tail)[-300:])

        if verdict == 'rate':
            return classify_failure(1,adapter.normalize_error(rate_line))
        lines = [text for _, text in signal]
        if verdict in ('startup','idle','exec'):
            return classify(1,lines,timeout_kind=verdict)
        if code:
            return classify(code,lines)
        errors = [text for kind, text in signal if kind == 'error']
        if errors and (failure := classify(1,errors)).category is not Category.TRANSIENT:
            return failure
        if task.get('task_kind','code_change') == 'code_change' and not self._has_changes(worktree,base):
            return Failure(Category.INVALID_RESULT,None,'Worker exited 0 without changing any files')
        return None

    def _prepare(self, task, state):
        """Probe the slot's harness and pick candidates; transient errors are retried, a missing executable or a bad harness is fatal at once."""
        harness = task.get('harness') or 'opencode'
        adapter = get_adapter(harness,self.settings)
        info = adapter.probe(worker_environment())
        if not info.available:
            raise RuntimeError(f'Worker harness {harness} is unavailable: {info.detail}')
        if harness == 'openai-compatible':
            pinned = [model for model in dict.fromkeys((task.get('configured_model'),task.get('fallback_model'))) if model]
            if not pinned:
                raise RuntimeError('The openai-compatible harness needs a configured worker model for this slot')
            return adapter, '', [], pinned, state['base_commit'] or self._base_commit(task['id'])
        for left in (2,1,0):
            try:
                executable, isolation_flags, models = self._probe()
                candidates = self._candidates(task,models)
                return adapter, executable, isolation_flags, candidates, state['base_commit'] or self._base_commit(task['id'])
            except FileNotFoundError:
                raise
            except Exception:
                if not left or self._stop.wait(random.uniform(*SETUP_RETRY_DELAY)):
                    raise

    def _base_commit(self, task_id: str) -> str:
        """Newest integrated commit of a dependency when it is still reachable, else the workspace HEAD."""
        git = ['git','-C',str(self.workspace)]
        with self.store.connect() as db:
            deps = db.execute("""SELECT p.id,p.integrated_commit FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                WHERE d.task_id=? AND p.integrated_commit IS NOT NULL ORDER BY p.integrated_at DESC""",(task_id,)).fetchall()
        for dep, commit in deps:
            if subprocess.run([*git,'cat-file','-e',commit+'^{commit}'],capture_output=True,timeout=10).returncode == 0:
                self.store.log(task_id,'INFO',f'Worktree base: integrated commit {commit[:12]} of dependency {dep}')
                return commit
            self.store.log(task_id,'WARNING',f'Integrated commit {commit[:12]} of dependency {dep} is not reachable')
        head = subprocess.run([*git,'rev-parse','HEAD'],capture_output=True,text=True,timeout=10,check=True).stdout.strip()
        self.store.log(task_id,'INFO',f'Worktree base: workspace HEAD {head[:12]}')
        return head

    def _run_task(self, task: dict, resume: bool = False) -> None:
        task_id, policy, store = task['id'], self.policy, self.store
        state = store.task(task_id)
        generation = state['generation']
        try:
            adapter, executable, isolation_flags, candidates, base = self._prepare(task,state)
        except Exception as exc:
            if self._stop.is_set():
                if not resume:
                    store.update_task(task_id,status='cancelled',force=True)
                return
            self._handoff(task_id,generation,f'fatal: {Category.CONFIG_FATAL.value}: {exc}',Category.CONFIG_FATAL.value)
            return
        refusal = blocker(self.settings,'worker',confined=getattr(adapter,'file_tools_confined',False))
        if refusal:
            self._handoff(task_id,generation,f'fatal: {refusal}',Category.CONFIG_FATAL.value)
            return
        pinned_fallback = task.get('fallback_model') if task.get('fallback_model') in candidates else None
        if task.get('worker_name') or task.get('worker_role'):
            label = task.get('worker_name') or 'Worker'
            role = task.get('worker_role')
            store.log(task_id, 'INFO', f'Assigned to {label}' + (f' ({role})' if role else ''))
        files = json.loads(task.get('files_json') or '[]')
        limits = worker_limits(self.settings.worker_limits)
        builder = ContextBuilder(self.workspace,store)
        rows = store.attempts(task_id)
        floor = state['attempt_floor']
        history = [Attempt(r['number'],r['model'],_category(r['category']),r['started_at'],r['ended_at'] or r['started_at'])
                   for r in rows if r['number'] > floor]
        total: dict = {}
        for row in rows:
            for key, value in (row['usage'] or {}).items():
                total[key] = (total.get(key) or 0)+value
        recovery_started = state['recovery_started_at']
        model = state['model'] if resume and state['model'] in candidates else next(
            (c for c in candidates if not self.cooldowns.is_open(f'model:{c}')),candidates[0])
        wait_until = state['next_retry_at'] if resume else None
        waited = resume
        while True:
            gate = self._wait(task_id,wait_until)
            if gate == 'stop':
                if not waited:
                    store.update_task(task_id,status='cancelled',force=True)
                return
            if gate == 'cancel':
                store.update_task(task_id,status='cancelled',force=True)
                return
            blocked = self.delegation_check() if self.delegation_check else None
            if blocked:
                self._handoff(task_id,generation,f'fatal: permission: {blocked}',Category.AUTH.value)
                return
            number = floor+len(history)+1
            suffix = '' if number == 1 else f'-a{number}'
            worktree = self.worktrees / (task_id+suffix)
            try:
                self._create_worktree(task_id+suffix,worktree,base)
                if problem := worktree_problem(worktree):
                    raise RuntimeError('Worktree refused: '+problem)
            except Exception as exc:
                self._handoff(task_id,generation,f'fatal: {Category.CONFIG_FATAL.value}: {exc}',Category.CONFIG_FATAL.value)
                return
            try:
                attempt = store.begin_attempt(task_id,model,harness=adapter.name,worktree=str(worktree),base_commit=base)
            except ValueError:
                return
            attempt_id, generation = attempt['attempt_id'], attempt['generation']
            store.update_task(task_id,generation=generation,status='running',error=None)
            store.log(task_id,"INFO",f"Attempt {number}/{policy.max_attempts} with {model}")
            report = isolation_report(self.settings.worker_isolation,confined_tools=getattr(adapter,'file_tools_confined',False),
                                      home_scrubbed=getattr(adapter,'scratch_home',False),validation=bool(task.get('tests_json') and task['tests_json'] != '[]'))
            store.log(task_id,'INFO','Isolation (verified checks, not a sandbox): '+json.dumps(report))
            caps = adapter.capabilities()
            store.log(task_id,'INFO',f"Harness {adapter.name}: enforced {', '.join(k for k,v in caps.items() if v) or 'none'}; "
                      f"not enforced {', '.join(k for k,v in caps.items() if not v) or 'none'}")
            prompt = builder.build(task,base=base,capabilities=caps,limits=limits,
                                   attempts=[r for r in store.attempts(task_id) if r['number'] > floor and r['category']])
            env = worker_environment(self.root/'worker-home'/task_id if getattr(adapter,'scratch_home',False) else None)
            if model.startswith("openrouter/"):
                key = read_key()
                if key:
                    env["OPENROUTER_API_KEY"] = key
            env = adapter.prepare_env(env,model)
            usage: dict = {}
            command = (self._worker_command(executable,isolation_flags,model,prompt) if adapter.name == 'opencode'
                       else adapter.command(model,prompt,scope=files,limits=limits))
            process = spawn_error = None
            with self._process_lock:
                if not self._stop.is_set():
                    try:
                        process = adapter.start(LaunchSpec(command,worktree,env,limits_from(self.settings.worker_limits)))
                        self._processes[task_id] = process
                    except OSError as exc:
                        spawn_error = str(exc)
            if process is None:
                verdict, code, tail, rate_line, signal = ('spawn' if spawn_error else 'cancel'), None, [spawn_error or ''], None, []
            else:
                store.update_task(task_id,generation=generation,worker_pid=process.pid)
                tree = getattr(process,'agentforge_tree',None)
                if tree is not None and (tree.applied or tree.limit_errors):
                    store.log(task_id,'INFO','Resource limits applied: '+(json.dumps(tree.applied) if tree.applied else 'none')
                              +('; not in force: '+json.dumps(tree.limit_errors) if tree.limit_errors else ''))
                verdict, code, tail, rate_line, signal = self._supervise(task_id,attempt_id,generation,process,model,usage,total,adapter)
            if verdict == 'stale':
                return
            failure = (Failure(Category.CONFIG_FATAL,None,tail[0]) if verdict == 'spawn'
                       else self._failure(task,verdict,code,tail,rate_line,worktree,base,signal,adapter))
            store.record_usage(total,task_id=task_id,provider=model.split('/')[0],model=model,final=True)
            detail = redact(failure.detail) if failure else None
            if failure is None:
                self.cooldowns.record_success(f'model:{model}')
                store.finish_attempt(attempt_id,generation,exit_code=code,usage=usage or None)
                break
            history.append(Attempt(number,model,failure.category,time.time(),time.time()))
            if failure.category is Category.MODEL_UNAVAILABLE and invalidate_catalog:
                invalidate_catalog()
            if failure.category is Category.CANCELLED:
                store.finish_attempt(attempt_id,generation,exit_code=code,category=failure.category.value,error=detail,usage=usage or None)
                store.update_task(task_id,status='cancelled',force=True)
                return
            now = time.time()
            recovery_started = recovery_started or now
            decision = plan_next(history,failure,candidates,policy,self.cooldowns,first_failure_at=recovery_started,
                                 now=now,pinned_fallback=pinned_fallback)
            retry_at = now+decision.delay if decision.action in ('retry','switch') else None
            store.finish_attempt(attempt_id,generation,exit_code=code,category=failure.category.value,error=detail,
                                 usage=usage or None,next_retry_at=retry_at,fallback_reason=decision.reason)
            if retry_at is None:
                why = (f'fatal: {failure.category.value}: {detail}' if decision.action == 'fatal'
                       else f'exhausted: {decision.reason}')
                self._handoff(task_id,generation,why,failure.category.value)
                return
            if not store.mark_retry_wait(task_id,generation,next_retry_at=retry_at,category=failure.category.value,
                                         error=detail,recovery_started_at=recovery_started):
                return
            store.update_task(task_id,generation=generation,model=decision.model)
            store.log(task_id,"WARNING",f"{decision.reason}; next attempt on {decision.model} in {decision.delay:.1f}s")
            model, wait_until, waited = decision.model, retry_at, True
        if task.get('task_kind','code_change') == 'code_change':
            acceptance = compute_acceptance(worktree,base,json.loads(task.get('files_json') or '[]'))
            store.record_acceptance(task_id,acceptance)
            if acceptance['scope_violations']:
                store.log(task_id,'WARNING','Changes outside the declared scope: '+', '.join(acceptance['scope_violations'][:20]))
        modules=json.loads(task.get("tests_json") or "[]")
        if modules and (refusal := blocker(self.settings,'validation')):
            store.record_validation(task_id,'skipped')
            store.log(task_id,'WARNING',f'Validation not run: {refusal}')
            store.update_task(task_id,generation=generation,status='blocked',error=refusal)
            return
        if modules:
            store.update_task(task_id,generation=generation,status='testing')
            try:
                state,output=run_specs(worktree,modules,on_start=lambda process:self._register_validation(task_id,process))
                if self._stop.is_set() or self._cancel_requested(task_id):
                    store.update_task(task_id,status='cancelled',force=True)
                    return
                store.log(task_id,"INFO",redact(output))
                store.record_validation(task_id,state)
                if state in ('failed','timed_out'):
                    store.update_task(task_id,status="validation_failed",
                                      error="Validation timed out" if state == 'timed_out' else "Validation failed")
                    store.log(task_id,"ERROR",f"Validation {state.replace('_',' ')}; Codex review is required before retry")
                    return
                if state == 'skipped':
                    store.log(task_id,"WARNING","Validation skipped (runner unavailable); the task is not verified")
            finally:
                with self._process_lock:
                    self._processes.pop(task_id,None)
        store.update_task(task_id,generation=generation,status="completed",error=None)
        store.log(task_id,"INFO","Worker and requested validation completed; changes remain in its local worktree for Codex review")


def _without_part(line: str) -> str:
    try:
        data = json.loads(line)
    except ValueError:
        return line
    return json.dumps({k:v for k,v in data.items() if k!='part'},ensure_ascii=False) if isinstance(data,dict) else line


def _step_id(line: str):
    try:
        return (json.loads(line).get('part') or {}).get('id')
    except (ValueError, AttributeError):
        return None


def _category(value: str | None) -> Category | None:
    try:
        return Category(value) if value else None
    except ValueError:
        return None
