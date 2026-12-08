from __future__ import annotations

import json
import sys
import time
from .diagnostics import trace
import threading
from pathlib import Path

from .config import is_worker_process
from .native import integrate, status_view, wait_tasks
from .policy import delegation_denied
from .credentials import redact
from .providers import discover_models
from .runtime import get_project, project_settings, service, set_project
from .routing import recommend_route, rank_models, route_args


TOOLS = [
    {"name":"agentforge_set_project","description":"Select a local Git repository for AgentForge workers.","inputSchema":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"]}},
    {"name":"agentforge_models","description":"List models discovered from the installed OpenCode CLI; no credentials are returned.","inputSchema":{"type":"object","properties":{}}},
    {"name":"agentforge_recommend","description":"Recommend script, Codex, trial worker, or automatic worker based on task risk and measured worker quality.","inputSchema":{"type":"object","properties":{"prompt":{"type":"string"},"independent":{"type":"boolean"},"complexity":{"type":"string","enum":["low","medium","high"]},"risk":{"type":"string","enum":["low","medium","high"]},"task_kind":{"type":"string","enum":["code_change","research","review","test","command"]},"deterministic":{"type":"boolean","description":"True: a local command covers it (script). False: disables the keyword script fallback."},"files":{"type":"array","items":{"type":"string"},"description":"Files the task touches; more than 8 stays with the coordinator."},"needs_tools":{"type":"boolean"},"stack":{"type":"string","enum":["py","js","ts","cs","gd","md"],"description":"Language stack; ranks models by their history on that stack."},"min_context":{"type":"integer","description":"Minimum model context window; known smaller models are excluded."},"context_tokens":{"type":"integer","description":"Estimated context size; above 60000 stays with the coordinator."}},"required":["prompt"]}},
    {"name":"agentforge_status","description":"Read task, worker, queue, token, and provider-reported cost state, including each task's recovery view (retry_wait, attempts, fallback_allowed), recovery_active and coordinator_may_take.","inputSchema":{"type":"object","properties":{}}},
    {"name":"agentforge_enqueue","description":"Queue an independent coding task for an isolated OpenCode worker. Pass only a short task, required file paths, concise context, and explicit unittest modules to validate on the host.","inputSchema":{"type":"object","properties":{"title":{"type":"string"},"prompt":{"type":"string"},"context":{"type":"string"},"files":{"type":"array","items":{"type":"string"}},"tests":{"type":"array","items":{"type":"string"}},"depends_on":{"type":"array","items":{"type":"string"}},"idempotency_key":{"type":"string","maxLength":128,"description":"Repeat the same key to get the same task id after a timed-out request."},"task_kind":{"type":"string","enum":["code_change","research","review","test","command"],"default":"code_change","description":"Non-code_change kinds may finish without file changes."}},"required":["title","prompt"]}},
    {"name":"agentforge_wait","description":"Bounded long poll (max 25s): returns when any watched task is completed, validation_failed, recovery_exhausted, failed, cancelled or blocked, or on timeout. Omit task_ids to watch all non-terminal tasks.","inputSchema":{"type":"object","properties":{"task_ids":{"type":"array","items":{"type":"string"}},"timeout_seconds":{"type":"number","default":20,"maximum":25}}}},
    {"name":"agentforge_cancel_task","description":"Cancel a queued, retrying or running worker task.","inputSchema":{"type":"object","properties":{"task_id":{"type":"string"}},"required":["task_id"]}},
    {"name":"agentforge_start","description":"Start the bounded local worker queue.","inputSchema":{"type":"object","properties":{}}},
    {"name":"agentforge_pause","description":"Pause scheduling new worker tasks.","inputSchema":{"type":"object","properties":{}}},
    {"name":"agentforge_stop","description":"Stop the AgentForge queue scheduler.","inputSchema":{"type":"object","properties":{}}},
    {"name":"agentforge_logs","description":"Read recent worker log lines.","inputSchema":{"type":"object","properties":{"task_id":{"type":"string"}}}},
    {"name":"agentforge_review","description":"Record Codex's actual review outcome for a completed worker; builds measured model acceptance/rework statistics.","inputSchema":{"type":"object","properties":{"task_id":{"type":"string"},"accepted":{"type":"boolean"},"rework":{"type":"boolean"}},"required":["task_id","accepted","rework"]}},
    {"name":"agentforge_integrated","description":"Record that Codex has applied a reviewed and accepted worker result to the target workspace. Verified: every file the worker changed must match the working tree, otherwise it fails with the paths not integrated yet.","inputSchema":{"type":"object","properties":{"task_id":{"type":"string"}},"required":["task_id"]}},
]


class Server:
    def __init__(self):
        self.agent = None

    def call(self, name: str, args: dict):
        if name == "agentforge_set_project":
            root = set_project(args["path"])
            if self.agent:self.agent.stop()
            self.agent = None
            return {"project":str(root)}
        if name == "agentforge_models":
            models, error = discover_models()
            project=get_project();stats=service(project).store.model_stats() if project else {}
            return {"models":rank_models(models,stats),"error":error}
        if name == "agentforge_recommend":
            project=get_project()
            denied=delegation_denied(project or Path.cwd())
            if denied:
                route=recommend_route(args["prompt"],**route_args(args))
                return {"route":"script" if route["route"]=="script" else "codex","reason":denied}
            stats=service(project).store.model_stats() if project else {}
            models,_=discover_models()
            kind,stack=args.get("task_kind"),args.get("stack")
            ranked=rank_models(models,stats,kind=kind,stack=stack,complexity=args.get("complexity"),needs_tools=args.get("needs_tools"),
                               min_context=args.get("min_context"),
                               segment_stats=service(project).store.model_stats(kind,stack) if project and (kind or stack) else None)
            best=ranked[0] if ranked else {"reviewed":0,"accepted_rate":0.0,"id":None}
            return {**recommend_route(args["prompt"],accepted_rate=best["accepted_rate"],samples=best["reviewed"],**route_args(args)),"model":best.get("id"),"model_performance":stats}
        if name == "agentforge_status":
            project = get_project()
            if not project:
                return {"project":None,"status":None}
            svc=service(project)
            return {"project":str(project),"status":svc.store.snapshot(),**status_view(svc)}
        if name == "agentforge_wait":
            return wait_tasks(self._service(),args.get("task_ids"),args.get("timeout_seconds",20))
        if name == "agentforge_cancel_task":
            svc=self._service()
            return {"task_id":args["task_id"],"status":svc.cancel_task(args["task_id"]),"recovery":svc.recovery_view(args["task_id"])}
        if name == "agentforge_enqueue":
            svc=self._service()
            self._allow(svc)
            return {"task_id":svc.enqueue(args["title"],args["prompt"],args.get("depends_on"),args.get("context",""),args.get("files",[]),args.get("tests",[]),idempotency_key=args.get("idempotency_key"),task_kind=args.get("task_kind","code_change"))}
        if name == "agentforge_start":
            self._allow(self._service())
            self._service().start()
            return {"queue":"running","max_workers":self._service().settings.max_workers}
        if name == "agentforge_pause":
            self._service().pause(); return {"queue":"paused"}
        if name == "agentforge_stop":
            self._service().stop(); self.agent=None; return {"queue":"stopped"}
        if name == "agentforge_logs":
            return {"logs":service().store.logs(args.get("task_id"))}
        if name == "agentforge_review":
            svc=service();svc.store.record_review(args["task_id"],accepted=args["accepted"],rework=args["rework"])
            return {"model_performance":svc.store.model_stats()}
        if name == 'agentforge_integrated':
            integrate(service(),args['task_id'])
            return {'integrated':True}
        raise ValueError("Unknown AgentForge tool")

    def _service(self):
        if self.agent is None:
            self.agent = service()
        return self.agent

    @staticmethod
    def _allow(svc):
        denied = delegation_denied(svc.workspace)
        if denied:
            raise ValueError(denied)


def main(server=None, tool_definitions=None):
    if is_worker_process():
        sys.stderr.write("AgentForge MCP is disabled inside OpenCode worker processes.\n")
        raise SystemExit(78)
    server = server or Server()
    tool_definitions = TOOLS if tool_definitions is None else tool_definitions
    known_tools = {tool['name'] for tool in tool_definitions}
    for raw in sys.stdin:
        request=None
        started = time.monotonic()
        operation = 'unknown'
        try:
            request = json.loads(raw)
            method = request.get("method")
            if method in ('initialize','ping','tools/list','tools/call'):
                operation = method
            ident = request.get("id")
            if method == "notifications/initialized" or ident is None:
                continue
            if method == "initialize":
                result = {"protocolVersion":request.get("params",{}).get("protocolVersion","2024-11-05"),"capabilities":{"tools":{}},"serverInfo":{"name":"agentforge","version":"0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": tool_definitions}
            elif method == "tools/call":
                params = request.get("params",{})
                name = params["name"]
                if isinstance(name,str) and name in known_tools:
                    operation = name
                value = server.call(name,params.get("arguments",{}))
                result = {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}],"isError":bool(name == "agentforge_models" and value.get("error"))}
            else:
                raise ValueError("Unsupported MCP method: " + str(method))
            response = {"jsonrpc":"2.0","id":ident,"result":result}
        except Exception as exc:
            response = {"jsonrpc":"2.0","id":request.get("id") if request else None,"error":{"code":-32000,"message":str(exc)}}
        trace('mcp.response',operation=operation,ok='error' not in response and not response.get('result',{}).get('isError'),
              ms=round((time.monotonic()-started)*1000))
        sys.stdout.write(redact(json.dumps(response))+"\n")
        sys.stdout.flush()
    if getattr(server,'agent',None):
        server.agent.stop()


if __name__ == "__main__":
    main()
