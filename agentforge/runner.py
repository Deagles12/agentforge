"""Single foreground development session controlled by the local web UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from collections import deque

from .config import validate_workspace
from .credentials import read_key, redact
from .process_tree import ProcessTree
from .diagnostics import trace
from .coordinators import COORDINATORS, CoordinatorOptions

GUIDE = """You are the lead developer controlling AgentForge. The user explicitly
approved using OpenRouter free models for relevant project files. Use the registered
agentforge MCP tools in the fixed workspace. Call agentforge_recommend before
choosing a route. Use scripts for deterministic work and do coupled or high-risk
work yourself. Enqueue only bounded, independent tasks when the route is
"worker", with only needed file paths, acceptance criteria and targeted tests.
Use trial routes only for disposable non-private benchmarks. Start the queue via
agentforge_start and follow it with agentforge_wait (bounded, not a busy loop), and
inspect the actual worktree diffs. Workers retry and switch models automatically:
never run a local copy of a task that is queued, starting, running, testing or
retry_wait, and never re-enqueue it. Take a task over yourself only when it is
recovery_exhausted with fallback_allowed true (see fallback_reason), when delegation
is denied (Direct mode or no project consent), or tell the user on auth/config_fatal
errors instead of looping. Cancel with agentforge_cancel_task. Do not share secrets, commit or push without user
authorization, or overwrite unrelated uncommitted changes. Review, record actual
acceptance with agentforge_review, integrate accepted changes, record the applied
result using agentforge_integrated, and run relevant
checks. Never send files or context from additional local directories to workers.
If no eligible free worker is available, continue yourself where possible.
Respond in the user's language. Report what was verified and what remains.
User request:
"""


class Run:
    def __init__(self, store=None):
        self.lock = threading.Lock()
        self.state = "idle"
        self.lines = deque(maxlen=80)
        self.process = None
        self.tree = None
        self.cancel = threading.Event()
        self.started_at = None
        self.ended_at = None
        self.usage = None
        self.usage_parts = {}
        self.stream_messages = {}
        self.subscription_limits = None
        self.store = store
        self.id = None
        self.result = None
        self.reply = None
        self.error = None
        self.prompt = None
        self.thread = None
        self.coordinator = 'codex'
        self.options = CoordinatorOptions()
        self.model = None
        self.auth_method = None
        self.mcp_state = None

    def snapshot(self):
        with self.lock:
            return {"id": self.id, "prompt": self.prompt, "state": self.state, "log": list(self.lines), "started_at": self.started_at,
                    'coordinator':self.coordinator,'model':self.model,'requested_model':self.options.model or None,
                    'auth_method':self.auth_method,'mcp_state':self.mcp_state,
                    "ended_at": self.ended_at, "usage": self.usage,'subscription_limits':self.subscription_limits,
                    'reply':self.reply,'error':self.error}

    def note(self, line, source=None, level='info', kind=None):
        source = source or self.coordinator
        kind = kind or source + '.log'
        safe = redact(line)[:1500]
        with self.lock:
            self.lines.append(safe)
            if level=='error':
                self.error = safe
            if self.store and self.id:
                self.store.emit(source,kind,safe,run_id=self.id,level=level)

    def response(self,text):
        safe = redact(text)[:8000]
        with self.lock:
            self.reply = safe
        if safe:
            self.note(safe)

    def record_tool_outcome(self, call_id, ok):
        if self.store and self.id:
            import sqlite3
            from .outcome_metrics import record
            try:
                record(self.store,self.id,self.coordinator,call_id,ok)
            except sqlite3.Error:
                # Telemetry must not change the outcome of a running task.
                return

    def record_usage(self, totals, *, final=False):
        if not totals:
            return
        with self.lock:
            if totals==self.usage and not final:
                return
            self.usage = totals
            if self.store and self.id:
                self.store.record_usage(totals,run_id=self.id,provider=self.coordinator,model=self.model,final=final)

    def start(self, path, task, coordinator='codex', options=None):
        root = validate_workspace(Path(path))
        if not task.strip() or len(task) > 24000:
            raise ValueError("Enter a task of up to 24000 characters.")
        if redact(task) != task:
            raise ValueError("Do not include API keys in tasks.")
        if not read_key():
            raise ValueError("Save your OpenRouter API key first.")
        if coordinator not in COORDINATORS:
            raise ValueError('Unknown coordinator')
        adapter = COORDINATORS[coordinator]
        options = options or CoordinatorOptions()
        if options.auth=='api' and not os.environ.get('ANTHROPIC_API_KEY','').strip():
            raise ValueError('Встанови ANTHROPIC_API_KEY у середовищі AgentForge.')
        executable = adapter.detect()
        name = adapter.name
        if not executable or not shutil.which('opencode'):
            raise ValueError(f'Встанови {name} CLI та OpenCode CLI.')
        with self.lock:
            if self.state in ("starting", "running", "stopping"):
                raise ValueError('Сесія координатора вже активна.')
            self.id = self.store.begin_run(task,coordinator,requested_model=options.model or None,effort=options.effort or None) if self.store else None
            self.coordinator = coordinator
            self.options = options
            self.model = self.auth_method = self.mcp_state = None
            self.prompt = task
            self.state = "starting"
            self.started_at = time.time()
            self.ended_at = None
            self.usage = None
            self.usage_parts.clear()
            self.stream_messages.clear()
            self.subscription_limits = None
            self.result = None
            self.reply = self.error = None
            self.lines.clear()
            self.lines.append(f'Перевірка авторизації {name}…')
            self.cancel.clear()
            self.thread = threading.Thread(target=self._run,args=(executable,root,task),daemon=True)
            self.thread.start()
        return root

    def _run(self, executable, root, task):
        outcome = "failed"
        config_dir = None
        proc = None
        adapter = COORDINATORS[self.coordinator]
        name = adapter.name
        try:
            trace('coordinator.auth.start',run_id=self.id,coordinator=adapter.id)
            self.note(f'Перевірка авторизації {name}…','system',kind='run.authorization')
            env = adapter.environment(os.environ,self.options)
            env["AGENTFORGE_PROJECT"] = str(root)
            env["AGENTFORGE_OPENROUTER_ONLY"] = "1"
            env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            if self.id:
                env['AGENTFORGE_RUN_ID'] = self.id
            ok, auth = adapter.check_auth(executable,root,env,self.options)
            trace('coordinator.auth.result',run_id=self.id,ok=ok)
            if not ok:
                self.note(auth,level='error')
                return
            self.auth_method = auth or None
            if self.cancel.is_set():
                return
            config_dir = tempfile.TemporaryDirectory(prefix='agentforge-mcp-')
            command = adapter.launch_command(executable,root,Path(config_dir.name)/'mcp.json',env,self.options)
            with self.lock:
                if self.cancel.is_set():
                    outcome = "cancelled"
                    return
                self.tree = ProcessTree()
                self.process = self.tree.launch(
                    command,
                    cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
                proc = self.process
                trace('coordinator.started',run_id=self.id)
                self.state = "running"
                self.lines.append(f'{name} запущено. Очікування плану та воркерів…')
                if self.store and self.id:
                    self.store.update_run(self.id,self.state,auth_method=self.auth_method)
            proc.stdin.write(GUIDE + task)
            proc.stdin.close()
            result_status = None
            tool_calls = {}
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    self.note(line.strip())
                    continue
                if not isinstance(event,dict):
                    continue
                result = adapter.parse_event(self,event,tool_calls)
                if result is not None:
                    result_status = result
            code = proc.wait()
            proc.stdout.close()
            outcome = 'completed' if code == 0 and (adapter.id=='codex' or result_status is True) else 'failed'
            self.note(f'{name} exit: {code}',level='error' if outcome=='failed' and not self.cancel.is_set() and not self.error else 'info')
        except Exception as exc:
            trace('coordinator.exception',run_id=self.id,error=type(exc).__name__)
            self.note(name + ': ' + redact(exc),level='error')
        finally:
            with self.lock:
                if self.tree:
                    self.tree.close()
                    self.tree = None
                if proc is not None:
                    proc.stdin.close()
                    proc.stdout.close()
                self.process = None
                self.ended_at = time.time()
                self.state = "cancelled" if self.cancel.is_set() else outcome
                trace('coordinator.finished',run_id=self.id,state=self.state,
                      ms=round((self.ended_at-self.started_at)*1000) if self.started_at else None)
                if self.store and self.id:
                    self.store.update_run(self.id,self.state,ended_at=self.ended_at,usage=self.usage,result=self.result,model=self.model,auth_method=self.auth_method)
            if config_dir:
                config_dir.cleanup()

    def stop(self):
        with self.lock:
            if self.state not in ("starting", "running", "stopping"):
                return
            self.cancel.set()
            self.state = "stopping"
            if self.store and self.id:
                self.store.update_run(self.id,self.state,usage=self.usage,result=self.result,model=self.model,auth_method=self.auth_method)
            if self.tree:
                self.tree.close()
