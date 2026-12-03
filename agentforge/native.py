"""Native MCP bridge. The web service owns workers, not the client subprocess."""
from dataclasses import replace
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
from threading import Lock, Thread
import time

from .config import Settings, is_within, validate_workspace
from .credentials import redact
from .providers import discover_models
from .routing import rank_models, recommend_route
from .runtime import project_settings, service
from .workspace import default_path


RATE_LIMIT_COOLDOWN = 3600
IDLE_EXIT = 1800
NATIVE_RUN_PROMPT = 'Native MCP session'
REVIEWABLE_STATES = ('completed', 'validation_failed')


def token_file():
    return default_path()/'.agentforge'/'native.token'


def start_service(port):
    """Launch the web service in the background on first use; it exits after IDLE_EXIT seconds idle."""
    flags = 0x00000008|0x08000000 if sys.platform=='win32' else 0  # DETACHED_PROCESS|CREATE_NO_WINDOW
    token_file().unlink(missing_ok=True)  # left behind by a killed service; wait for the new one
    subprocess.Popen([sys.executable,'-X','utf8','-m','agentforge.cli','web','--no-open','--port',str(port),
                      '--idle-exit',str(IDLE_EXIT)],cwd=str(Path(__file__).resolve().parent.parent),
                     stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                     creationflags=flags,close_fds=True)
    deadline = time.monotonic()+30
    while time.monotonic()<deadline:
        try:
            if token_file().read_text(encoding='ascii').strip():
                time.sleep(0.5)
                return
        except OSError:
            pass
        time.sleep(0.3)
    raise ValueError('AgentForge service did not start; run Start-AgentForge.cmd --no-open --debug to see why.')


class NativeGateway:
    def __init__(self, dashboard):
        self.dashboard = dashboard
        self.sessions = {}
        self.closing = set()
        self.lock = Lock()

    def call(self, session, client, name, args):
        if not re.fullmatch('[0-9a-f]{32}',session) or client not in ('codex','claude','openrouter'):
            raise ValueError('Invalid native session')
        with self.lock:
            if session in self.closing:
                raise ValueError('Native session is closing.')
            bound = self.sessions.get(session)
            if name == 'agentforge_set_project':
                root = validate_workspace(Path(args['path']))
                if bound:
                    if bound.workspace != root:
                        raise ValueError('Open a new chat to bind to a different project.')
                    return {'project':str(root),'run_id':bound.run_id}
                if len(self.sessions)>=64:
                    raise ValueError('Too many native sessions.')
                agent = service(root)
                selected = getattr(self.dashboard.agent, 'settings', None)
                if isinstance(selected, Settings):
                    agent.settings = replace(agent.settings, max_workers=selected.max_workers,
                        worker_models=selected.worker_models, worker_fallbacks=selected.worker_fallbacks,
                        worker_names=selected.worker_names, worker_roles=selected.worker_roles)
                agent.openrouter_only = True
                model = args.get('model') if client == 'openrouter' else None
                if not isinstance(model,str) or not re.fullmatch(r'openrouter/[a-zA-Z0-9_.:/-]{1,149}:free',model):
                    model = None
                agent.run_id = agent.store.begin_run(NATIVE_RUN_PROMPT,client,requested_model=model)
                agent.store.update_run(agent.run_id,'running')
                self.sessions[session] = agent
                return {'project':str(root),'run_id':agent.run_id}
            if not bound:
                raise ValueError('Call agentforge_set_project with the current Git root first.')
        return self._call(bound,name,args)

    def _call(self, agent, name, args):
        settings = project_settings(agent.workspace)
        mode = self.dashboard.agent.settings.native_mode
        approved = self.dashboard.agent.settings.openrouter_consent is True and settings.openrouter_consent is True
        if name == 'agentforge_recommend':
            route = recommend_route(args['prompt'],independent=args.get('independent',False),
                                    complexity=args.get('complexity'),risk=args.get('risk'))
            if mode=='direct' or not approved:
                return {'route':'script' if route['route']=='script' else 'codex',
                        'reason':'Direct mode or free OpenRouter worker access is disabled.'}
            if route['route'] not in ('script',) and agent.store.rate_limited_since(time.time()-RATE_LIMIT_COOLDOWN):
                return {'route':'codex','limited':True,
                        'reason':'Free OpenRouter workers hit a rate limit recently; use local subagents.'}
            if route['route']!='trial':
                return route
            models,_ = discover_models()
            ranked = rank_models([model for model in models if model.provider=='openrouter'],agent.store.model_stats())
            if not ranked:
                return {'route':'codex','reason':'No free OpenRouter models discovered.'}
            best = ranked[0]
            candidate = recommend_route(args['prompt'],independent=args.get('independent',False),
                complexity=args.get('complexity'),risk=args.get('risk'),
                accepted_rate=best['accepted_rate'],samples=best['reviewed'])
            return {**candidate,'mode':mode}
        if name == 'agentforge_models':
            models,error = discover_models()
            return {'models':rank_models([model for model in models if model.provider=='openrouter'],agent.store.model_stats()),'error':error}
        if name in ('agentforge_enqueue','agentforge_start') and (not approved or mode=='direct'):
            raise ValueError('Free worker access is disabled for this project.')
        if name == 'agentforge_enqueue':
            return {'task_id':agent.enqueue(args['title'],args['prompt'],args.get('depends_on'),
                                           args.get('context',''),args.get('files',[]),args.get('tests',[]))}
        if name == 'agentforge_status':
            return {'project':str(agent.workspace),'run_id':agent.run_id,
                    'tasks':agent.store.tasks(50,run_id=agent.run_id)}
        if name == 'agentforge_review_queue':
            return {'tasks':agent.store.pending_native_reviews(NATIVE_RUN_PROMPT, REVIEWABLE_STATES)}
        if name == 'agentforge_start':
            agent.start()
            return {'queue':'running'}
        if name == 'agentforge_pause':
            agent.pause()
            return {'queue':'paused'}
        if name == 'agentforge_stop':
            agent.stop()
            return {'queue':'stopped'}
        task = agent.store.task(args['task_id'])
        if task['run_id'] != agent.run_id:
            run = agent.store.run_detail(task['run_id'])
            if (not run or run['prompt'] != NATIVE_RUN_PROMPT or run['ended_at'] is None
                    or task['status'] not in REVIEWABLE_STATES):
                raise ValueError('Task must belong to this session or be ready for review in a closed native session of this project.')
        if name == 'agentforge_logs':
            return {'logs':agent.store.logs(task['id'],limit=80)}
        if name == 'agentforge_review':
            if task['status'] not in REVIEWABLE_STATES:
                raise ValueError('Wait for the worker and validation to finish before recording review.')
            agent.store.record_review(task['id'],accepted=args['accepted'],rework=args['rework'])
            return {'reviewed':True}
        if name == 'agentforge_integrated':
            agent.store.record_integration(task['id'])
            return {'integrated':True}
        if name == 'agentforge_result':
            root = Path(task['worktree']).resolve() if task['worktree'] else None
            if root and root.is_dir() and is_within(root,agent.worktrees):
                base = task['base_commit']
                target = base if base and re.fullmatch('[a-f0-9]{40,64}',base) else 'HEAD'
                diff = subprocess.run(['git','-C',str(root),'diff','--no-ext-diff','--no-textconv',target,'--'],
                    capture_output=True,encoding='utf-8',errors='replace',timeout=10,check=True)
                files = subprocess.run(['git','-C',str(root),'status','--short','--untracked-files=all'],
                    capture_output=True,encoding='utf-8',errors='replace',timeout=10,check=True)
                return {'task':task,'diff':redact(diff.stdout[:16000]),'files':redact(files.stdout[:8000])}
            return {'task':task}
        raise ValueError('Unknown native tool.')

    def summaries(self):
        with self.lock:
            agents = list(self.sessions.values())
        result = []
        for agent in agents:
            row = agent.store.run_detail(agent.run_id)
            if row:
                tasks = agent.store.tasks(100,run_id=agent.run_id)
                result.append({'id':row['id'],'coordinator':row['coordinator'],'state':row['state'],
                               'project':str(agent.workspace),'started_at':row['started_at'],
                               'model':row['requested_model'],
                               'tasks':agent.store.run_stages(row['id']),
                               'active':sum(task['status'] in ('starting','running','testing') for task in tasks)})
        return result

    def close(self, session):
        with self.lock:
            agent = self.sessions.get(session)
            if not agent or session in self.closing:
                return
            self.closing.add(session)
        scheduler = agent._thread
        if scheduler and scheduler.is_alive() and agent.store.get_control('queue','stopped') == 'running':
            agent.stop_when_drained = True
            Thread(target=self._finish, args=(session, agent, scheduler),
                   name='agentforge-native-drain', daemon=True).start()
        else:
            if scheduler and scheduler.is_alive():
                agent.stop()
                scheduler.join(timeout=5)
            self._finish(session, agent)

    def _finish(self, session, agent, scheduler=None):
        try:
            if scheduler:
                scheduler.join()
            agent.store.update_run(agent.run_id,'completed',ended_at=time.time())
        finally:
            with self.lock:
                self.sessions.pop(session,None)
                self.closing.discard(session)


class Bridge:
    def __init__(self, coordinator, port, *, model=None):
        self.model = model
        self.coordinator, self.port = coordinator, port
        self.session = secrets.token_hex(16)

    def call(self, name, args):
        if name == 'agentforge_set_project' and self.model:
            args = {**args,'model':self.model}
        try:
            return self._post(name,args)
        except (OSError,ConnectionError):
            if name=='close':
                raise
            start_service(self.port)
            return self._post(name,args)

    def _post(self, name, args):
        token = token_file().read_text(encoding='ascii').strip()
        conn = HTTPConnection('127.0.0.1',self.port,timeout=40)
        try:
            body = json.dumps(dict(session=self.session,coordinator=self.coordinator,name=name,args=args))
            conn.request('POST','/api/native',body,{'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            reply = conn.getresponse()
            result = json.load(reply)
            if reply.status!=200:
                raise ValueError(result.get('error','Native gateway request failed.'))
            return result
        finally:
            conn.close()
