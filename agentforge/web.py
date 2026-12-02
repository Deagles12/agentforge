"""Loopback-only operations panel for the existing AgentForge queue."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .runtime import get_project, service, set_project
from .credentials import read_key, save_key, redact
from .runner import Run
from .workspace import default_path, prepare_workspace
import shutil
import subprocess

ASSETS = Path(__file__).with_name("web_assets")


class Dashboard:
    def __init__(self, project: Path | None = None):
        self.control_lock = Lock()
        self.run = Run()
        self.project = project
        self.agent = service(project) if project is not None else None
        self.workspace_error = ""
        self.fixed_workspace = False

    def setup(self):
        try:
            key_saved, key_error = bool(read_key()), ""
        except (OSError, RuntimeError) as exc:
            key_saved, key_error = False, redact(exc)
        return {"key_saved": key_saved, "key_error": key_error,
                "codex_installed": bool(shutil.which("codex")), "opencode_installed": bool(shutil.which("opencode")),
                "project": str(self.project or default_path()),
                "workspace_ready": self.agent is not None and not self.workspace_error,
                "workspace_error": self.workspace_error}

    def start_run(self, task):
        with self.control_lock:
            if self.run.snapshot()["state"] in ("starting", "running", "stopping"):
                raise ValueError("A session is already active.")
            if not self.agent:
                raise ValueError(self.workspace_error or "Робоча папка недоступна.")
            rows = self.agent.store.snapshot()["tasks"]
            if any(row["status"] in {"starting", "running"} for row in rows):
                raise ValueError("У робочій папці ще є активні задачі. Перевір журнал.")
            # The browser never supplies a filesystem path.
            root = set_project(self.project)
            self.agent.pause()
            self.run.start(str(root), task)

    def status(self) -> dict:
        if self.agent is None:
            return {"run": self.run.snapshot(), "project": None, "queue": "unselected", "tasks": [],
                    "usage": {"input_tokens": None, "output_tokens": None, "cost_usd": None},
                    "active": 0, "max_workers": None}
        store = self.agent.store
        snap = store.snapshot()
        fields = ("id", "title", "model", "status", "validation_status", "input_tokens",
                  "output_tokens", "cost_usd", "reviewed", "accepted", "rework",
                  "attempts", "error", "created", "updated")
        return {"run": self.run.snapshot(), "project": str(self.agent.workspace), "queue": store.get_control("queue", "stopped"),
                "tasks": [{key: task[key] for key in fields} for task in snap["tasks"][:200]],
                "usage": snap["usage"], "max_workers": self.agent.settings.max_workers,
                "active": sum(t["status"] in {"starting", "running"} for t in snap["tasks"]),
                "counts": {state: sum(t["status"] == state for t in snap["tasks"])
                           for state in ("queued", "starting", "running", "completed", "failed", "validation_failed", "cancelled", "blocked")}}

    def logs(self, task_id: str | None) -> list[dict]:
        if not self.agent:
            return []
        return [{key: row[key] for key in ("level", "message", "at")}
                for row in reversed(self.agent.store.logs(task_id, limit=80))]

    def control(self, action: str) -> None:
        with self.control_lock:
            self._control(action)

    def _control(self, action: str) -> None:
        if self.agent is None:
            raise ValueError("Select a Git project before controlling the queue.")
        if action == "start":
            self.agent.start()
        elif action == "pause":
            self.agent.pause()
        elif action == "stop":
            self.agent.stop()
        else:
            raise ValueError("Unknown queue action.")


def handler(dashboard: Dashboard):
    class Handler(BaseHTTPRequestHandler):
        timeout = 8  # Idle browser preconnections must not hold a handler forever.

        def log_message(self, *_args):
            pass

        def origin_allowed(self) -> bool:
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            return self.headers.get("Host") in hosts and (
                self.headers.get("Origin") is None or self.headers["Origin"] ==
                "http://" + self.headers["Host"]
            )

        def respond(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def json(self, status, data):
            self.respond(status, redact(json.dumps(data, ensure_ascii=False)).encode("utf-8"),
                         "application/json; charset=utf-8")

        def do_GET(self):
            if not self.origin_allowed():
                self.json(403, {"error": "Local requests only."})
                return
            url = urlsplit(self.path)
            try:
                if url.path == "/api/status":
                    self.json(200, dashboard.status())
                elif url.path == "/api/setup":
                    self.json(200, dashboard.setup())
                elif url.path == "/api/logs":
                    self.json(200, dashboard.logs(parse_qs(url.query).get("task", [None])[0]))
                elif url.path in {"/", "/app.js", "/app.css"}:
                    file, kind = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
                                  "/app.css": ("app.css", "text/css")}[url.path]
                    self.respond(200, (ASSETS / file).read_bytes(), kind + "; charset=utf-8")
                else:
                    self.json(404, {"error": "Not found."})
            except (OSError, ValueError, RuntimeError):
                self.json(500, {"error": "Could not read AgentForge state."})

        def do_POST(self):
            if not self.origin_allowed() or self.headers.get("X-AgentForge") != "dashboard":
                self.json(403, {"error": "Local dashboard requests only."})
                return
            if self.path in {"/api/key", "/api/run", "/api/run/stop", "/api/workspace/open"}:
                if self.headers.get("Origin") != "http://" + self.headers["Host"]:
                    self.json(403, {"error": "Local dashboard origin required."})
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    if self.headers.get_content_type() != "application/json" or not 0 < size <= 131072:
                        raise ValueError("Invalid request.")
                    data = json.loads(self.rfile.read(size))
                    if not isinstance(data, dict):
                        raise ValueError("Invalid request.")
                    if self.path == "/api/workspace/open":
                        if not dashboard.agent or not dashboard.project:
                            raise ValueError("Робоча папка недоступна.")
                        import os
                        if os.name != "nt":
                            raise ValueError("Автоматичне відкриття папки підтримується на Windows.")
                        os.startfile(str(dashboard.project))
                        self.json(200, {"ok": True})
                        return
                    if self.path == "/api/key":
                        if not isinstance(data.get("key"), str):
                            raise ValueError("Invalid key.")
                        save_key(data["key"].strip())
                    elif self.path == "/api/run":
                        if not isinstance(data.get("task"), str) or not data["task"].strip():
                            raise ValueError("Введи завдання.")
                        if data.get("approved") is not True:
                            raise ValueError("Підтвердь використання OpenRouter.")
                        dashboard.start_run(data["task"])
                    else:
                        dashboard.run.stop()
                        if dashboard.agent:
                            dashboard.agent.pause()
                    self.json(200, {"ok": True})
                except (ValueError, OSError, RuntimeError) as exc:
                    self.json(400, {"error": redact(exc)})
                return
            if dashboard.run.snapshot()["state"] in ("starting", "running", "stopping"):
                self.json(409, {"error": "Codex controls this active session. Use its stop button."})
                return
            actions = {"/api/start": "start", "/api/pause": "pause", "/api/stop": "stop"}
            if self.path not in actions:
                self.json(404, {"error": "Not found."})
                return
            try:
                dashboard.control(actions[self.path])
            except ValueError as exc:
                self.json(409, {"error": str(exc)})
                return
            self.json(200, {"ok": True})

    return Handler


def serve(project: Path | None = None, *, port: int = 8765, open_browser: bool = True) -> None:
    # The standard web interface always uses the persistent local workspace.
    # Keep the legacy CLI parameter compatible, but do not let it change the target.
    if project is not None:
        print("Web mode uses the fixed workspace next to AgentForge.", flush=True)
    try:
        root = prepare_workspace()
        dashboard = Dashboard(root)
        if not dashboard.agent.store.snapshot()["tasks"]:
            dashboard.agent.pause()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        dashboard = Dashboard()
        dashboard.workspace_error = redact(exc)
        print("Workspace: " + dashboard.workspace_error, flush=True)
    dashboard.fixed_workspace = True
    with ThreadingHTTPServer(("127.0.0.1", port), handler(dashboard)) as http:
        url = f"http://127.0.0.1:{http.server_port}/"
        print(f"AgentForge dashboard: {url}", flush=True)
        if open_browser:
            try:
                if not webbrowser.open(url):
                    print("Open the URL above in your browser.", flush=True)
            except (OSError, webbrowser.Error):
                print("Open the URL above in your browser.", flush=True)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            dashboard.run.stop()
            if dashboard.agent and dashboard.agent._thread and dashboard.agent._thread.is_alive():
                dashboard.agent.stop()
