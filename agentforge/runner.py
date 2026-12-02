"""Single foreground development session controlled by the local web UI."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

from .config import validate_workspace
from .credentials import read_key, redact

GUIDE = """You are the lead developer controlling AgentForge. The user explicitly
approved using OpenRouter free models for relevant project files. Use the registered
agentforge MCP tools; call agentforge_set_project for your current Git root and
agentforge_models. For independent low-risk work, enqueue bounded tasks with only
needed file paths, acceptance criteria and targeted tests. Start the queue via
agentforge_start, check status with sensible waits (not a busy loop), and inspect
the actual worktree diffs. You may use one bounded pilot task for this user-approved
project even if quality history is sparse. Delegate independent work where helpful,
but do not delegate deterministic commands or high-risk changes. Use at most three
parallel workers by default. Do not share secrets, commit or push without user
authorization, or overwrite unrelated uncommitted changes. Review, record actual
acceptance with agentforge_review, integrate accepted changes and run relevant
checks. If no eligible free model works, report the blocker and do not switch to
paid workers. Do not claim completion until results have been verified.
User request:
"""


class Run:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = "idle"
        self.lines = deque(maxlen=80)
        self.process = None
        self.cancel = threading.Event()
        self.started_at = None
        self.ended_at = None
        self.usage = None

    def snapshot(self):
        with self.lock:
            return {"state": self.state, "log": list(self.lines), "started_at": self.started_at,
                    "ended_at": self.ended_at, "usage": self.usage}

    def note(self, line):
        with self.lock:
            self.lines.append(redact(line)[:1500])

    def start(self, path, task):
        root = validate_workspace(Path(path))
        if not task.strip() or len(task) > 24000:
            raise ValueError("Enter a task of up to 24000 characters.")
        if redact(task) != task:
            raise ValueError("Do not include API keys in tasks.")
        if not read_key():
            raise ValueError("Save your OpenRouter API key first.")
        codex = shutil.which("codex.exe") or shutil.which("codex")
        if not codex or not shutil.which("opencode"):
            raise ValueError("Install Codex CLI and OpenCode CLI first.")
        with self.lock:
            if self.state in ("starting", "running", "stopping"):
                raise ValueError("A Codex session is already active.")
            self.state = "starting"
            self.started_at = time.time()
            self.ended_at = None
            self.usage = None
            self.lines.clear()
            self.lines.append("Перевірка авторизації Codex…")
            self.cancel.clear()
        threading.Thread(target=self._run, args=(codex, root, task), daemon=True).start()
        return root

    def _run(self, codex, root, task):
        outcome = "failed"
        try:
            env = {k: v for k, v in os.environ.items()
                   if k.upper() not in {"OPENAI_API_KEY", "CODEX_API_KEY", "OPENROUTER_API_KEY"}}
            env["AGENTFORGE_PROJECT"] = str(root)
            env["AGENTFORGE_OPENROUTER_ONLY"] = "1"
            env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            auth = subprocess.run([codex, "login", "status"], env=env, cwd=root,
                                  capture_output=True, text=True, timeout=20)
            if auth.returncode or "chatgpt" not in (auth.stdout + auth.stderr).lower():
                self.note("Sign into your own ChatGPT account using codex login, then retry.")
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
            command = [codex, *options, "-a", "never", "exec", "--ignore-user-config",
                       "--json", "--sandbox", "workspace-write"]
            with self.lock:
                if self.cancel.is_set():
                    outcome = "cancelled"
                    return
                self.process = subprocess.Popen(
                    [*command, "-"],
                    cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
                proc = self.process
                self.state = "running"
                self.lines.append("Codex запущено. Очікування плану та воркерів…")
            proc.stdin.write(GUIDE + task)
            proc.stdin.close()
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    self.note(line.strip())
                    continue
                kind = event.get("type", "")
                item = event.get("item") or {}
                if kind == "item.completed" and item.get("type") == "agent_message":
                    self.note(item.get("text", ""))
                elif kind == "item.completed" and item.get("type") == "mcp_tool_call":
                    status = item.get("status", "")
                    self.note(f"MCP: {item.get('tool', '')} {status}")
                    if status == "failed":
                        error = item.get("error")
                        detail = error.get("message") if isinstance(error, dict) else error
                        if detail:
                            self.note(f"MCP error: {detail}")
                elif kind == "turn.completed" and isinstance(event.get("usage"), dict):
                    with self.lock:
                        self.usage = {key: event["usage"].get(key) for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
                elif kind in ("turn.failed", "error"):
                    self.note(event.get("message") or event.get("error") or kind)
            code = proc.wait()
            outcome = "cancelled" if self.cancel.is_set() else ("completed" if code == 0 else "failed")
            self.note("Codex exit: " + str(code))
        except Exception as exc:
            self.note("Codex: " + redact(exc))
        finally:
            with self.lock:
                self.process = None
                self.ended_at = time.time()
                self.state = "cancelled" if self.cancel.is_set() else outcome

    def stop(self):
        with self.lock:
            if self.state not in ("starting", "running", "stopping"):
                return
            self.cancel.set()
            self.state = "stopping"
            proc = self.process
        if proc and proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, timeout=10)
            else:
                proc.terminate()
