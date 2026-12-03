"""Single foreground development session controlled by the local web UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque

from .config import validate_workspace
from .credentials import read_key, redact
from .process_tree import ProcessTree
from . import claude_code

GUIDE = """You are the lead developer controlling AgentForge. The user explicitly
approved using OpenRouter free models for relevant project files. Use the registered
agentforge MCP tools in the fixed workspace. Call agentforge_recommend before
choosing a route. Use scripts for deterministic work and do coupled or high-risk
work yourself. Enqueue only bounded, independent tasks when the route is
"worker", with only needed file paths, acceptance criteria and targeted tests.
Use trial routes only for disposable non-private benchmarks. Start the queue via
agentforge_start, check status with sensible waits (not a busy loop), and inspect
the actual worktree diffs. Do not share secrets, commit or push without user
authorization, or overwrite unrelated uncommitted changes. Review, record actual
acceptance with agentforge_review, integrate accepted changes, record the applied
result using agentforge_integrated, and run relevant
checks. If no eligible free worker is available, continue yourself where possible.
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
        self.store = store
        self.id = None
        self.result = None
        self.prompt = None
        self.thread = None
        self.coordinator = 'codex'

    def snapshot(self):
        with self.lock:
            return {"id": self.id, "prompt": self.prompt, "state": self.state, "log": list(self.lines), "started_at": self.started_at,
                    'coordinator':self.coordinator,
                    "ended_at": self.ended_at, "usage": self.usage}

    def note(self, line, source=None, level='info', kind=None):
        source = source or self.coordinator
        kind = kind or source + '.log'
        safe = redact(line)[:1500]
        with self.lock:
            self.lines.append(safe)
            if self.store and self.id:
                self.store.emit(source,kind,safe,run_id=self.id,level=level)

    def start(self, path, task, coordinator='codex'):
        root = validate_workspace(Path(path))
        if not task.strip() or len(task) > 24000:
            raise ValueError("Enter a task of up to 24000 characters.")
        if redact(task) != task:
            raise ValueError("Do not include API keys in tasks.")
        if not read_key():
            raise ValueError("Save your OpenRouter API key first.")
        if coordinator not in ('codex','claude'):
            raise ValueError('Unknown coordinator')
        executable = shutil.which(coordinator+'.exe') or shutil.which(coordinator)
        name = 'Claude Code' if coordinator == 'claude' else 'Codex'
        if not executable or not shutil.which('opencode'):
            raise ValueError(f'Встанови {name} CLI та OpenCode CLI.')
        with self.lock:
            if self.state in ("starting", "running", "stopping"):
                raise ValueError('Сесія координатора вже активна.')
            self.id = self.store.begin_run(task,coordinator) if self.store else None
            self.coordinator = coordinator
            self.prompt = task
            self.state = "starting"
            self.started_at = time.time()
            self.ended_at = None
            self.usage = None
            self.result = None
            self.lines.clear()
            self.lines.append(f'Перевірка авторизації {name}…')
            self.cancel.clear()
            self.thread = threading.Thread(target=self._run,args=(executable,root,task),daemon=True)
            self.thread.start()
        return root

    def _run(self, codex, root, task):
        outcome = "failed"
        config_dir = None
        claude = self.coordinator == 'claude'
        name = 'Claude Code' if claude else 'Codex'
        try:
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENROUTER_API_KEY"}}
            env["AGENTFORGE_PROJECT"] = str(root)
            env["AGENTFORGE_OPENROUTER_ONLY"] = "1"
            env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            if self.id:
                env['AGENTFORGE_RUN_ID'] = self.id
            if os.name == "nt" and not claude:
                # The standalone CLI has its own Windows sandbox. The desktop
                # package identity and packaged shell belong to the parent.
                env.pop("CODEX_WINDOWS_REGISTERED_CORE", None)
                env.pop("CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY", None)
                powershell = Path(env.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
                if powershell.is_file():
                    env["CODEX_SHELL"] = str(powershell)
            if claude:
                authenticated,error = claude_code.auth_status(codex,cwd=root,env=env,timeout=20)
                if not authenticated:
                    self.note(error,level='error')
                    return
            else:
                auth = subprocess.run([codex, 'login', 'status'],env=env,cwd=root,
                                      capture_output=True,text=True,timeout=20)
                if auth.returncode or 'chatgpt' not in (auth.stdout + auth.stderr).lower():
                    self.note('Sign into your own ChatGPT account using codex login, then retry.',level='error')
                    return
            if self.cancel.is_set():
                outcome = "cancelled"
                return
            # Override only this invocation; leave the user's global MCP configuration intact.
            q = lambda value: json.dumps(str(value), ensure_ascii=False)
            options = ["-c", 'model_provider="openai"',
                       "-c", "mcp_servers.agentforge.command=" + q(sys.executable),
                       "-c", 'mcp_servers.agentforge.args=["-X","utf8","-m","agentforge.cli","mcp"]',
                       "-c", "mcp_servers.agentforge.cwd=" + q(root),
                       "-c", "mcp_servers.agentforge.env.PYTHONPATH=" + q(env["PYTHONPATH"]),
                       "-c", "mcp_servers.agentforge.env.AGENTFORGE_PROJECT=" + q(root),
                       "-c", 'mcp_servers.agentforge.env.AGENTFORGE_OPENROUTER_ONLY="1"',
                       "-c", "mcp_servers.agentforge.enabled=true",
                       "-c", "mcp_servers.agentforge.required=true",
                       "-c", 'mcp_servers.agentforge.default_tools_approval_mode="approve"']
            if os.name == "nt":
                options += ["-c", 'windows.sandbox="unelevated"']
            if self.id:
                options += ['-c', 'mcp_servers.agentforge.env.AGENTFORGE_RUN_ID=' + q(self.id)]
            command = [codex,*options,'-a','never','exec','--ignore-user-config',
                       '--json','--sandbox','workspace-write','-']
            if claude:
                config_dir = tempfile.TemporaryDirectory(prefix='agentforge-claude-')
                command = claude_code.command(codex,Path(config_dir.name)/'mcp.json',env)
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
                self.state = "running"
                self.lines.append(f'{name} запущено. Очікування плану та воркерів…')
                if self.store and self.id:
                    self.store.update_run(self.id,self.state)
            proc.stdin.write(GUIDE + task)
            proc.stdin.close()
            claude_result = None
            tool_calls = {}
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    self.note(line.strip())
                    continue
                if not isinstance(event,dict):
                    continue
                if claude:
                    result = claude_code.consume(self,event,tool_calls)
                    if result is not None:
                        claude_result = result
                    continue
                kind = event.get("type", "")
                item = event.get("item") or {}
                if kind == "item.completed" and item.get("type") == "agent_message":
                    self.result = redact(item.get('text', ''))[:8000]
                    self.note(self.result)
                elif kind == "item.completed" and item.get("type") == "mcp_tool_call":
                    status = item.get("status", "")
                    self.note(f"MCP: {item.get('tool', '')} {status}",'mcp',
                              'error' if status == 'failed' else 'info','mcp.tool')
                    if status == "failed":
                        error = item.get("error")
                        detail = error.get("message") if isinstance(error, dict) else error
                        if detail:
                            self.note(f"MCP error: {detail}",'mcp','error','mcp.error')
                elif kind == "turn.completed" and isinstance(event.get("usage"), dict):
                    with self.lock:
                        self.usage = {key: event["usage"].get(key) for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
                elif kind in ("turn.failed", "error"):
                    self.note(event.get("message") or event.get("error") or kind,level='error')
            code = proc.wait()
            proc.stdout.close()
            outcome = 'completed' if code == 0 and (not claude or claude_result is True) else 'failed'
            self.note(f'{name} exit: {code}')
        except Exception as exc:
            self.note(name + ': ' + redact(exc),level='error')
        finally:
            with self.lock:
                if self.tree:
                    self.tree.close()
                    self.tree = None
                self.process = None
                self.ended_at = time.time()
                self.state = "cancelled" if self.cancel.is_set() else outcome
                if self.store and self.id:
                    self.store.update_run(self.id,self.state,ended_at=self.ended_at,usage=self.usage,result=self.result)
            if config_dir:
                config_dir.cleanup()

    def stop(self):
        with self.lock:
            if self.state not in ("starting", "running", "stopping"):
                return
            self.cancel.set()
            self.state = "stopping"
            if self.store and self.id:
                self.store.update_run(self.id,self.state,usage=self.usage,result=self.result)
            if self.tree:
                self.tree.close()
