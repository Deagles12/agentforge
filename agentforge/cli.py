from __future__ import annotations

import argparse
import json
import os
from subprocess import SubprocessError
from pathlib import Path

from .config import DEFAULT_PORT
from .providers import discover_models
from .runtime import get_project, service, set_project


def main():
    parser=argparse.ArgumentParser(prog="agentforge",description="Local OpenCode worker control plane")
    sub=parser.add_subparsers(dest="command",required=True)
    sub.add_parser("gui",help="Open the local control panel")
    sub.add_parser("mcp",help="Run the Codex stdio MCP server")
    native = sub.add_parser('native-mcp',help='Connect a native client to the running AgentForge service')
    native.add_argument('coordinator',choices=('codex','claude','openrouter'))
    native.add_argument('--port',type=int,default=DEFAULT_PORT)
    native.add_argument('--model')
    chat = sub.add_parser('openrouter-chat',help='Launch an interactive free OpenRouter coordinator')
    chat.add_argument('model',nargs='?')
    chat.add_argument('--project',type=Path)
    chat.add_argument('--port',type=int,default=DEFAULT_PORT)
    consent = sub.add_parser('project-consent',help='Set free OpenRouter worker consent for one Git project')
    consent.add_argument('project',type=Path)
    consent.add_argument('choice',choices=('allow','revoke'))
    clean = sub.add_parser('cleanup-worktrees',help='List (or with --apply remove) finished, clean AgentForge worktrees and branches')
    clean.add_argument('repo',type=Path)
    clean.add_argument('--apply',action='store_true',help='Actually remove; the default is a dry run')
    web=sub.add_parser("web",help="Open the local browser dashboard")
    web.add_argument("--project",type=Path); web.add_argument("--port",type=int,default=DEFAULT_PORT)
    web.add_argument("--no-open",action="store_true")
    web.add_argument('--debug',action='store_true',help='Write local diagnostic logs')
    web.add_argument('--idle-exit',type=int,default=0,help='Stop after this many idle seconds (0 = never)')
    models=sub.add_parser("models",help="Discover OpenCode models");models.add_argument("--json",action="store_true")
    metrics = sub.add_parser('metrics',help='Show local task outcome metrics as JSON')
    metrics.add_argument('--project',type=Path)
    metrics.add_argument('--hours',type=int,default=24)
    metrics.add_argument('--run')
    status=sub.add_parser("status",help="Show the selected project queue and usage state");status.add_argument("--project",type=Path)
    project=sub.add_parser("project",help="Select a local Git project");project.add_argument("path",type=Path)
    enqueue=sub.add_parser("enqueue",help="Add a worker task");enqueue.add_argument("title");enqueue.add_argument("prompt");enqueue.add_argument("--project",type=Path)
    args=parser.parse_args()
    if args.command=='openrouter-chat':
        from .openrouter_chat import launch
        try:
            raise SystemExit(launch(args.project or get_project() or Path.cwd(),args.model,args.port))
        except (OSError,ValueError,RuntimeError,SubprocessError) as exc:
            from .credentials import redact
            raise SystemExit(redact(exc)) from exc
    if args.command=='project-consent':
        from .config import validate_workspace
        from .runtime import exclude_state, project_settings
        root = validate_workspace(args.project)
        exclude_state(root)
        settings = project_settings(root)
        settings.openrouter_consent = args.choice=='allow'
        settings.save(root/'.agentforge'/'settings.json')
        print(f'Free OpenRouter worker consent {args.choice}: {root}')
        return
    if args.command=='cleanup-worktrees':
        # Local-only: touches nothing but this repo's own agentforge/* worktrees, so no OpenRouter consent is involved.
        try:
            report = service(args.repo).cleanup_worktrees(dry_run=not args.apply)
        except (OSError,ValueError,SubprocessError) as exc:
            raise SystemExit(str(exc)) from exc
        results = report['results']
        print(f'Would remove ({len(results)}), dry run, add --apply to remove:' if report['dry_run'] else f'Removal results ({len(results)}):')
        for row in results:
            error = '; '.join(row.get('errors') or ())
            print(f"  {'!' if error else '-'} {row['name']}: {error or row['reason']}")
        print(f'Kept: {len(report["keep"])}')
        for row in report['keep']:
            print(f"  = {row['name']}: {row['reason']}")
        return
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
        serve(args.project,port=args.port,open_browser=not args.no_open,idle_exit=args.idle_exit)
        return
    if args.command=="mcp":
        from .mcp_server import main as mcp_main
        mcp_main();return
    if args.command=='native-mcp':
        from .mcp_server import TOOLS,main as mcp_main
        from .native import Bridge
        bridge = Bridge(args.coordinator,args.port,model=args.model)
        tools = TOOLS + [
            {'name':'agentforge_result',
             'description':'Read a worker diff, changed paths and validation in this session or a closed native session of this project.',
             'inputSchema':{'type':'object','properties':{'task_id':{'type':'string'},
                 'offset':{'type':'integer','minimum':0,'default':0},
                 'limit':{'type':'integer','minimum':1,'maximum':64000,'default':16000}},'required':['task_id']}},
            {'name':'agentforge_review_queue',
             'description':'List up to 50 results awaiting review from closed native sessions of the bound project.',
             'inputSchema':{'type':'object','properties':{}}},
        ]
        try:
            mcp_main(bridge,tools)
        finally:
            try:
                bridge.call('close',{})
            except (OSError,ValueError):
                pass
        return
    if args.command=="models":
        models,error=discover_models()
        rows=[{"id":m.id,"provider":m.provider,"free":m.free} for m in models]
        print(json.dumps({"models":rows,"error":error},indent=2) if args.json else "\n".join(f"{'FREE' if m.free else 'PAID?'}\t{m.id}" for m in models))
        return
    if args.command=="project":print(set_project(args.path));return
    if args.command=='metrics':
        from .outcome_metrics import MAX_HOURS, report
        if not 1 <= args.hours <= MAX_HOURS:
            metrics.error(f'--hours must be from 1 to {MAX_HOURS}')
        root = args.project or get_project()
        if not root:
            raise SystemExit('No project selected. Run: agentforge project <git-repository>')
        print(json.dumps(report(service(root).store,args.hours,run_id=args.run),indent=2))
        return
    if args.command=="status":
        root=args.project or get_project()
        if not root:raise SystemExit("No project selected. Run: agentforge project <git-repository>")
        print(json.dumps(service(root).store.snapshot(),indent=2));return
    if args.command=="enqueue":
        root=args.project or get_project()
        if not root:raise SystemExit("No project selected. Run: agentforge project <git-repository>")
        from .policy import delegation_denied
        denied=delegation_denied(root)
        if denied:raise SystemExit(denied)
        print(service(root).enqueue(args.title,args.prompt));return


if __name__=="__main__":main()
