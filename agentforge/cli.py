from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .providers import discover_models
from .runtime import get_project, service, set_project


def main():
    parser=argparse.ArgumentParser(prog="agentforge",description="Local OpenCode worker control plane")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("gui",help="Open the local control panel")
    sub.add_parser("mcp",help="Run the Codex stdio MCP server")
    web=sub.add_parser("web",help="Open the local browser dashboard")
    web.add_argument("--project",type=Path); web.add_argument("--port",type=int,default=8765)
    web.add_argument("--no-open",action="store_true")
    web.add_argument('--debug',action='store_true',help='Write local diagnostic logs')
    models=sub.add_parser("models",help="Discover OpenCode models");models.add_argument("--json",action="store_true")
    status=sub.add_parser("status",help="Show the selected project queue and usage state");status.add_argument("--project",type=Path)
    project=sub.add_parser("project",help="Select a local Git project");project.add_argument("path",type=Path)
    enqueue=sub.add_parser("enqueue",help="Add a worker task");enqueue.add_argument("title");enqueue.add_argument("prompt");enqueue.add_argument("--project",type=Path)
    args=parser.parse_args()
    if args.command=="gui":
        from .gui import main as gui_main
        gui_main();return
    if args.command=="web":
        from .web import serve
        if args.debug:
            from .diagnostics import DEBUG_DIR, trace
            from .workspace import default_path
            folder = default_path()/'.agentforge'/'debug'
            os.environ[DEBUG_DIR] = str(folder)
            trace('dashboard.start',port=args.port)
            print(f'AgentForge debug logs: {folder}',flush=True)
        serve(args.project,port=args.port,open_browser=not args.no_open)
        return
    if args.command=="mcp":
        from .mcp_server import main as mcp_main
        mcp_main();return
    if args.command=="models":
        models,error=discover_models()
        rows=[{"id":m.id,"provider":m.provider,"free":m.free} for m in models]
        print(json.dumps({"models":rows,"error":error},indent=2) if args.json else "\n".join(f"{'FREE' if m.free else 'PAID?'}\t{m.id}" for m in models))
        return
    if args.command=="project":print(set_project(args.path));return
    if args.command=="status":
        root=args.project or get_project()
        if not root:raise SystemExit("No project selected. Run: agentforge project <git-repository>")
        print(json.dumps(service(root).store.snapshot(),indent=2));return
    if args.command=="enqueue":
        root=args.project or get_project()
        if not root:raise SystemExit("No project selected. Run: agentforge project <git-repository>")
        print(service(root).enqueue(args.title,args.prompt));return


if __name__=="__main__":main()
