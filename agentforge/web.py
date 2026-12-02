"""Loopback-only operations panel for the existing AgentForge queue."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .runtime import get_project, service

ASSETS = Path(__file__).with_name("web_assets")


class Dashboard:
    def __init__(self, project: Path | None = None):
        self.control_lock = Lock()
        self.project = project
        self.agent = service(project) if project is not None else None

    def status(self) -> dict:
        if self.agent is None:
            return {"project": None, "queue": "unselected", "tasks": [],
                    "usage": {"input_tokens": None, "output_tokens": None, "cost_usd": None},
                    "active": 0, "max_workers": None}
        store = self.agent.store
        snap = store.snapshot()
        fields = ("id", "title", "model", "status", "validation_status", "input_tokens",
                  "output_tokens", "cost_usd", "reviewed", "accepted", "rework")
        return {"project": str(self.agent.workspace), "queue": store.get_control("queue", "stopped"),
                "tasks": [{key: task[key] for key in fields} for task in snap["tasks"][:200]],
                "usage": snap["usage"], "max_workers": self.agent.settings.max_workers,
                "active": sum(t["status"] in {"starting", "running"} for t in snap["tasks"])}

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
            self.respond(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                         "application/json; charset=utf-8")

        def do_GET(self):
            if not self.origin_allowed():
                self.json(403, {"error": "Local requests only."})
                return
            url = urlsplit(self.path)
            try:
                if url.path == "/api/status":
                    self.json(200, dashboard.status())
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
    dashboard = Dashboard(project if project is not None else get_project())
    with ThreadingHTTPServer(("127.0.0.1", port), handler(dashboard)) as http:
        url = f"http://127.0.0.1:{http.server_port}/"
        print(f"AgentForge dashboard: {url}", flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if dashboard.agent and dashboard.agent._thread and dashboard.agent._thread.is_alive():
                dashboard.agent.stop()
