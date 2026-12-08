"""Native MCP bridge. The web service owns workers, not the client subprocess."""
from dataclasses import replace
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from threading import Lock, Thread
import time

from .config import Settings, is_within, validate_workspace
from .credentials import redact
from .db import TERMINAL
from .policy import delegation_denied, load_global
from .providers import discover_models
from .routing import rank_models, recommend_route
from .runtime import project_settings, service
from .workspace import default_path


MAX_WAIT = 25
RESULT_LIMIT = 16000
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


def status_view(agent, run_id=None):
    tasks = agent.store.tasks(50,run_id=run_id)
    for task in tasks:
        task['recovery'] = agent.recovery_view(task['id'])
    return {'tasks':tasks,
            'recovery_active':sum(t['recovery']['status'] not in TERMINAL and
                                  (t['recovery']['status']=='retry_wait' or t['recovery']['attempt']>1) for t in tasks),
            'coordinator_may_take':[t['id'] for t in tasks if t['recovery']['fallback_allowed']]}


def wait_tasks(agent, task_ids, timeout, run_id=None):
    """Bounded long poll: returns when any watched task is terminal or after min(timeout, MAX_WAIT) seconds."""
    if isinstance(timeout,bool) or not isinstance(timeout,(int,float)):
        raise ValueError('timeout_seconds must be a number')
    if task_ids is not None and (not isinstance(task_ids,list) or len(task_ids)>50 or not all(isinstance(i,str) for i in task_ids)):
        raise ValueError('task_ids must be a list of up to 50 task ids')
    store = agent.store
    ids = task_ids or [t['id'] for t in store.tasks(50,run_id=run_id) if t['status'] not in TERMINAL]
    deadline = time.monotonic()+min(MAX_WAIT,max(0,timeout))
    while True:
        rows = [store.task(i) for i in ids]
        done = any(row['status'] in TERMINAL for row in rows)
        if done or not ids or time.monotonic()>=deadline:
            break
        time.sleep(min(0.5,max(0,deadline-time.monotonic())))
    return {'tasks':[{**{k:row[k] for k in ('id','title','status','model','error')},'recovery':agent.recovery_view(row['id'])}
                     for row in rows],'timed_out':bool(ids) and not done}


def worktree_diff(root, target):
    """Diff of a worktree incl. new files, computed on a throwaway copy of its index so the live index stays untouched."""
    git = ['git','-C',str(root)]
    path = subprocess.run([*git,'rev-parse','--git-path','index'],capture_output=True,encoding='utf-8',timeout=10,check=True).stdout.strip()
    source = Path(path) if Path(path).is_absolute() else Path(root)/path
    with tempfile.TemporaryDirectory() as folder:
        temp = Path(folder)/'index'
        if source.exists():
            shutil.copyfile(source,temp)
        env = {**os.environ,'GIT_INDEX_FILE':str(temp)}
        subprocess.run([*git,'add','-N','.'],capture_output=True,timeout=30,check=True,env=env)  # show new files in the diff
        diff = subprocess.run([*git,'diff','--no-ext-diff','--no-textconv',target,'--'],
            capture_output=True,encoding='utf-8',errors='replace',timeout=10,check=True,env=env)
    try:
        listing = subprocess.run([*git,'--no-optional-locks','status','--short','--untracked-files=all'],
            capture_output=True,encoding='utf-8',errors='replace',timeout=10,check=True).stdout
    except subprocess.TimeoutExpired:
        listing = ''
    return redact(diff.stdout), redact(listing[:8000])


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
                agent.delegation_check = lambda: delegation_denied(root,global_settings=self._global())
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

    def _global(self):
        return getattr(self.dashboard.agent,'settings',None) or load_global()

    def _call(self, agent, name, args):
        glob = self._global()
        mode = glob.native_mode
        denied = delegation_denied(agent.workspace,global_settings=glob)
        if name == 'agentforge_recommend':
            route = recommend_route(args['prompt'],independent=args.get('independent',False),
                                    complexity=args.get('complexity'),risk=args.get('risk'))
            if denied:
                return {'route':'script' if route['route']=='script' else 'codex','reason':denied}
            cooldowns = agent.cooldowns.snapshot()
            busy = [t['id'] for t in agent.store.tasks(100) if t['status'] in ('retry_wait','starting','running')]
            extra = {'cooldowns':cooldowns,'recovery_active':status_view(agent,agent.run_id)['recovery_active']}
            if busy:
                extra['note'] = f'Tasks {busy} are still being handled by workers (retries are automatic); do not duplicate them locally.'
            opened = {key for key,value in cooldowns.items() if value['state']=='open'}
            if route['route']!='script' and (opened or route['route']=='trial'):
                models,_ = discover_models()
                keys = [f'model:{m.id}' for m in models if m.provider=='openrouter' and m.free]
                if 'account:openrouter' in opened or (keys and all(key in opened for key in keys)):
                    return {'route':'codex','limited':True,**extra,
                            'reason':'All free OpenRouter models are cooling down after rate limits; use local subagents.'}
            if route['route']!='trial':
                return {**route,**extra}
            ranked = rank_models([model for model in models if model.provider=='openrouter'],agent.store.model_stats())
            if not ranked:
                return {'route':'codex','reason':'No free OpenRouter models discovered.',**extra}
            best = ranked[0]
            candidate = recommend_route(args['prompt'],independent=args.get('independent',False),
                complexity=args.get('complexity'),risk=args.get('risk'),
                accepted_rate=best['accepted_rate'],samples=best['reviewed'])
            return {**candidate,'mode':mode,**extra}
        if name == 'agentforge_models':
            models,error = discover_models()
            return {'models':rank_models([model for model in models if model.provider=='openrouter'],agent.store.model_stats()),'error':error}
        if name in ('agentforge_enqueue','agentforge_start') and denied:
            raise ValueError(denied)
        if name == 'agentforge_enqueue':
            key = args.get('idempotency_key')
            if key is not None and (not isinstance(key,str) or not 0<len(key)<=128):
                raise ValueError('idempotency_key must be a string of 1-128 characters')
            return {'task_id':agent.enqueue(args['title'],args['prompt'],args.get('depends_on'),
                                           args.get('context',''),args.get('files',[]),args.get('tests',[]),idempotency_key=key,
                                           task_kind=args.get('task_kind','code_change'))}
        if name == 'agentforge_status':
            return {'project':str(agent.workspace),'run_id':agent.run_id,**status_view(agent,agent.run_id)}
        if name == 'agentforge_wait':
            ids = args.get('task_ids')
            for task_id in ids if isinstance(ids,list) else ():
                if not isinstance(task_id,str) or agent.store.task(task_id)['run_id'] != agent.run_id:
                    raise ValueError('Task must belong to this session.')
            return wait_tasks(agent,ids,args.get('timeout_seconds',20),agent.run_id)
        if name == 'agentforge_cancel_task':
            if agent.store.task(args['task_id'])['run_id'] != agent.run_id:
                raise ValueError('Task must belong to this session.')
            return {'task_id':args['task_id'],'status':agent.cancel_task(args['task_id']),
                    'recovery':agent.recovery_view(args['task_id'])}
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
            recovery = agent.recovery_view(task['id'])
            if root and root.is_dir() and is_within(root,agent.worktrees):
                offset, limit = args.get('offset',0), args.get('limit',RESULT_LIMIT)
                if any(isinstance(v,bool) or not isinstance(v,int) for v in (offset,limit)) or offset<0 or not 0<limit<=64000:
                    raise ValueError('offset must be >= 0 and limit within 1-64000')
                base = task['base_commit']
                target = base if base and re.fullmatch('[a-f0-9]{40,64}',base) else 'HEAD'
                try:
                    text, files = worktree_diff(root,target)
                except (subprocess.SubprocessError,OSError) as exc:
                    return {'task':task,'recovery':recovery,'error':'Could not read the worktree diff: '+redact(exc)[:300]}
                end = offset+limit
                return {'task':task,'diff':text[offset:end],'files':files,'truncated':end<len(text),
                        'next_offset':end if end<len(text) else None,'recovery':recovery}
            return {'task':task,'recovery':recovery}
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
