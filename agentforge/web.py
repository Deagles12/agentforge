"""Loopback-only operations panel for the existing AgentForge queue."""
from __future__ import annotations

import hmac
import json
import os
import re
import sqlite3
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit
import webbrowser

from .runtime import service
from .credentials import CredentialError, probe_openrouter, read_key, save_key, redact
from .runner import Run
from .workspace import default_path, prepare_workspace
import shutil
import subprocess
import sys
import time
import tempfile
from datetime import datetime
from .config import DEFAULT_PORT, access_directories, is_within
from dataclasses import replace
import secrets
from .native import NativeGateway, integrate, token_file, worktree_diff
from .projects import known, recover_all, scheduler_lease
from .recovery import RecoveryPolicy
from .policy import delegation_denied
from .adapters import _REGISTRY as HARNESSES
from .config import Settings, worker_limits
from .isolation import ISOLATION_MODES
from .db import Store
from collections import OrderedDict
from dataclasses import dataclass
from threading import Event, Thread
from .providers import discover_models
from .process_tree import WorkspaceLock
from .coordinators import COORDINATORS, CoordinatorOptions
from .diagnostics import trace
from .model_catalog import free_catalog

ASSETS = Path(__file__).with_name("web_assets")
STATIC = {'/': ('index.html','text/html'), '/app.css': ('app.css','text/css'),
          '/app.js': ('js/app.js','text/javascript'),
          '/brand-mark.svg': ('brand-mark.svg','image/svg+xml')}
STATIC.update({'/js/' + name: ('js/' + name,'text/javascript')
               for name in ('app.js','api.js','console.js','tasks.js','overview.js','agents.js','icons.js','history.js','topology.js')})


STREAM_SECONDS, HEARTBEAT_SECONDS, STORE_CACHE, PRUNE_SECONDS = 25, 15, 16, 3600


class UnknownProject(ValueError):
    pass


class BadQuery(ValueError):
    pass


ATTEMPT = re.compile(r'[0-9]{1,6}|[0-9a-f]{32}')


def attempt_rows(store, attempt=None, task_id=None, run_id=None, limit=500):
    """Attempts matching an attempt number or 32-hex id, optionally within one task/run (no db.py query needed)."""
    clauses, args = [], []
    if attempt:
        clauses.append('id=?' if len(attempt) == 32 else 'number=?')
        args.append(attempt if len(attempt) == 32 else int(attempt))
    if task_id:
        clauses.append('task_id=?')
        args.append(task_id)
    if run_id:
        clauses.append('task_id IN (SELECT id FROM tasks WHERE run_id=?)')
        args.append(run_id)
    where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
    with store.connect() as db:
        return [dict(row) for row in db.execute(
            f'SELECT task_id,number,model,started_at,ended_at,usage FROM attempts{where} ORDER BY started_at DESC LIMIT ?',
            (*args, limit))]


def attempt_usage(rows):
    groups = {}
    for row in rows:
        group = groups.setdefault(row['model'], {'model': row['model'], 'tasks': set(), 'attempts': 0})
        group['tasks'].add(row['task_id'])
        group['attempts'] += 1
        for key, value in (json.loads(row['usage']) if row['usage'] else {}).items():
            if key in ('input_tokens', 'output_tokens', 'cached_input_tokens', 'cost_usd') and isinstance(value, (int, float)):
                group[key] = (group.get(key) or 0) + value
    return sorted(({**g, 'tasks': len(g['tasks'])} for g in groups.values()), key=lambda g: -g['tasks'])


@dataclass
class Ctx:
    store: Store | None
    root: Path | None
    agent: object
    default: bool


def norm(path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


class Dashboard:
    def __init__(self, project: Path | None = None):
        self.control_lock = Lock()
        self.project = project
        self.agent = service(project) if project is not None else None
        if self.agent:
            self.agent.openrouter_only = True
        self.run = Run(self.agent.store if self.agent else None)
        self.stream_slots = BoundedSemaphore(8)
        self.chats = {}
        self.workspace_error = ""
        self.fixed_workspace = False
        self.native = NativeGateway(self)
        self.native_token = None
        # Per-process secret for every /api GET; served only inside index.html (same-origin pages can read it, other origins cannot).
        self.web_token = secrets.token_urlsafe(32)
        self.stream_token = hmac.new(self.web_token.encode(), b'stream', 'sha256').hexdigest()
        self.stores = OrderedDict()
        self.stores_lock = Lock()

    def setup(self):
        try:
            key_saved, key_error = bool(read_key()), ""
        except (OSError, RuntimeError) as exc:
            key_saved, key_error = False, redact(exc)
        settings = self.agent.settings if self.agent else None
        return {"key_saved": key_saved, "key_error": key_error,"sqlite_ready":self.agent is not None,
                'max_workers':settings.max_workers if settings else None,'retries':settings.retries if settings else None,
                'worker_harnesses':settings.worker_harnesses if settings else (),
                'available_harnesses':sorted(HARNESSES),
                'recovery':dict(settings.recovery or {}) if settings else {},
                'recovery_max_attempts':RecoveryPolicy.from_dict(settings.recovery if settings else None).max_attempts,
                'allowed_models':settings.allowed_models if settings else (),
                'coordinator':settings.coordinator if settings else 'codex',
                'coordinator_options':settings.coordinator_options if settings else None,
                'openrouter_model':settings.openrouter_model if settings else '',
                'worker_models':settings.worker_models if settings else (),
                'worker_fallbacks':settings.worker_fallbacks if settings else (),
                'worker_names':settings.worker_names if settings else (),
                'worker_roles':settings.worker_roles if settings else (),
                'openrouter_consent':settings.openrouter_consent is True if settings else False,
                'access_mode':settings.access_mode if settings else 'workspace',
                'worker_isolation':settings.worker_isolation if settings else 'best_effort',
                'native_mode':settings.native_mode if settings else 'auto',
                'access_directories':settings.access_directories if settings else (),
                'chat_launch':os.name=='nt',
                "git_installed":bool(shutil.which('git')),
                "codex_installed": bool(shutil.which("codex")), "opencode_installed": bool(shutil.which("opencode")),
                'claude_installed':bool(shutil.which('claude.exe') or shutil.which('claude')),
                'anthropic_api_configured':bool(os.environ.get('ANTHROPIC_API_KEY','').strip()),
                "project": str(self.project or default_path()),
                "workspace_ready": self.agent is not None and not self.workspace_error,
                "workspace_error": self.workspace_error}

    def roots(self) -> dict:
        found = {norm(self.project): self.project} if self.project else {}
        for path in known():
            try:
                found.setdefault(norm(path),Path(path))
            except (OSError, ValueError):
                pass
        return found

    def ctx(self, project=None) -> Ctx:
        """Store and live agent of the dashboard workspace (no `project`) or of one registered project root."""
        if not project:
            return Ctx(self.agent.store if self.agent else None,self.project,self.agent,True)
        try:
            key = norm(project)
        except (OSError, ValueError, TypeError):
            raise UnknownProject('Unknown project') from None
        root = self.roots().get(key)
        if root is None:
            raise UnknownProject('Unknown project')
        if self.project and key == norm(self.project):
            return Ctx(self.agent.store if self.agent else None,root,self.agent,True)
        with self.stores_lock:
            store = self.stores.pop(key,None)
            if store is None:
                file = root/'.agentforge'/'state.sqlite3'
                if not file.is_file():
                    raise UnknownProject('Unknown project')
                store = Store(file)
            self.stores[key] = store
            while len(self.stores) > STORE_CACHE:
                self.stores.popitem(last=False)
        hub = next((h for r,h in list(self.native.hubs.items()) if norm(r) == key),None)
        return Ctx(store,root,hub,False)

    def max_attempts(self, ctx: Ctx) -> int:
        try:
            settings = ctx.agent.settings if ctx.agent else Settings.load(ctx.root/'.agentforge'/'settings.json')
            return RecoveryPolicy.from_dict(settings.recovery).max_attempts
        except (OSError, ValueError, TypeError, AttributeError):
            return RecoveryPolicy().max_attempts

    def activity(self, root: Path, key: str):
        """Cheap per-project counts: only projects that already have a state DB, 1s lock timeout, errors skipped."""
        try:
            if self.agent and self.project and key == norm(self.project):
                return self.agent.store.activity()
            file = root/'.agentforge'/'state.sqlite3'
            if not file.is_file():
                return 0,None
            db = sqlite3.connect(f'{file.as_uri()}?mode=ro',uri=True,timeout=1)
            try:
                return (db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('starting','running','testing','retry_wait')").fetchone()[0],
                        db.execute('SELECT MAX(at) FROM events').fetchone()[0])
            finally:
                db.close()
        except (OSError, ValueError, sqlite3.Error, AttributeError):
            return 0,None

    def projects(self) -> list:
        live = {norm(root) for root in list(self.native.hubs)}
        result = []
        for key,root in self.roots().items():
            default = bool(self.project) and key == norm(self.project)
            active,seen = self.activity(root,key)
            result.append({'root':str(root),'name':root.name,'active':default or key in live,
                           'tasks_active':active,'last_seen':seen,'default':default})
        return sorted(result,key=lambda row:not row['default'])

    def prune_all(self):
        stores = {self.agent.store.path: self.agent.store} if self.agent else {}
        for path in known():
            file = Path(path)/'.agentforge'/'state.sqlite3'
            if file.is_file():
                stores.setdefault(file,Store(file))
        for store in stores.values():
            try:
                store.prune()
            except sqlite3.Error as exc:
                trace('prune.failed',error=type(exc).__name__)

    def configure(self, data):
        with self.control_lock:
            if not self.agent or self.run.snapshot()['state'] in ('starting','running','stopping'):
                raise ValueError('Зміни налаштування після завершення сесії.')
            workers, retries, models = data.get('max_workers'), data.get('retries'), data.get('allowed_models')
            if type(workers) is not int or not 1 <= workers <= 5 or type(retries) is not int or not 0 <= retries <= 2:
                raise ValueError('Потрібно вказати 1–5 воркерів і 0–2 повтори.')
            if not isinstance(models,list) or len(models) > 100 or any(
                    not isinstance(model,str) or len(model) > 160 or not model.startswith('openrouter/')
                    or not model.endswith(':free') for model in models):
                raise ValueError('Дозволені лише безкоштовні моделі OpenRouter.')
            settings = self.agent.settings
            slots = data.get('worker_models', list(settings.worker_models))
            fallbacks = data.get('worker_fallbacks', list(settings.worker_fallbacks))
            if any(not isinstance(values,list) or len(values)>5 or any(
                not isinstance(model,str) or (model and (len(model)>160 or
                not model.startswith('openrouter/') or not model.endswith(':free'))) for model in values
            ) for values in (slots,fallbacks)):
                raise ValueError('Для слотів дозволені лише безкоштовні моделі OpenRouter.')
            names = data.get('worker_names',list(settings.worker_names))
            roles = data.get('worker_roles',list(settings.worker_roles))
            if any(not isinstance(values,list) or len(values)>5 or any(
                not isinstance(value,str) or len(value)>80 or any(ord(char)<32 for char in value)
                for value in values
            ) for values in (names,roles)):
                raise ValueError('Назва й спеціалізація мають містити до 80 символів в одному рядку.')
            coordinator = data.get('coordinator',settings.coordinator)
            openrouter_model = data.get('openrouter_model',settings.openrouter_model)
            if coordinator not in ('codex','claude','openrouter') or not isinstance(openrouter_model,str) or (
                openrouter_model and (len(openrouter_model)>160 or not openrouter_model.startswith('openrouter/')
                                      or not openrouter_model.endswith(':free'))
            ) or (coordinator == 'openrouter' and not openrouter_model):
                raise ValueError('Оберіть координатора й безкоштовну модель OpenRouter.')
            coordinator_options = data.get('coordinator_options',settings.coordinator_options)
            if coordinator == 'openrouter':
                coordinator_options = None
            elif coordinator_options is not None:
                if not isinstance(coordinator_options,dict):
                    raise ValueError('Некоректні параметри координатора.')
                options = CoordinatorOptions.read(coordinator,{**coordinator_options,'api_approved':True})
                coordinator_options = dict(model=options.model,effort=options.effort,auth=options.auth)
            consent = data.get('openrouter_consent',settings.openrouter_consent)
            mode = data.get('access_mode',settings.access_mode)
            native_mode = data.get('native_mode',settings.native_mode)
            directories = data.get('access_directories',settings.access_directories)
            if type(consent) is not bool or mode not in ('workspace','custom','full') or native_mode not in ('auto','swarm','direct'):
                raise ValueError('Некоректні налаштування дозволів.')
            if mode=='custom':
                directories = access_directories(mode,directories)
            elif not isinstance(directories,(list,tuple)) or len(directories)>32 or any(not isinstance(path,str) for path in directories):
                raise ValueError('Некоректний список каталогів.')
            extra = {}
            if 'worker_isolation' in data:
                if data['worker_isolation'] not in ISOLATION_MODES:
                    raise ValueError('Невідомий режим ізоляції.')
                extra['worker_isolation'] = data['worker_isolation']
            if 'worker_harnesses' in data:
                harnesses = data['worker_harnesses']
                if not isinstance(harnesses,list) or len(harnesses) > 5 or any(h not in HARNESSES for h in harnesses):
                    raise ValueError('Невідомий harness воркера.')
                extra['worker_harnesses'] = tuple(harnesses)
            if 'openai_base_url' in data:
                url = data['openai_base_url']
                if not isinstance(url,str) or len(url) > 300 or (url and not re.fullmatch(r'https?://[^\s]+',url)):
                    raise ValueError('Некоректна адреса OpenAI-сумісного API.')
                extra['openai_base_url'] = url
            for key in ('worker_limits','recovery'):
                if data.get(key) is not None:
                    if not isinstance(data[key],dict):
                        raise ValueError(f'Некоректне поле {key}.')
                    worker_limits(data[key]) if key == 'worker_limits' else RecoveryPolicy.from_dict(data[key])
                    extra[key] = dict(data[key])
                elif key in data:
                    extra[key] = None
            settings = replace(settings,max_workers=workers,retries=retries,allowed_models=tuple(dict.fromkeys(models)),
                               allow_paid=False,openrouter_consent=consent,access_mode=mode,
                               access_directories=tuple(directories),native_mode=native_mode,worker_models=tuple(slots),
                               worker_fallbacks=tuple(fallbacks),coordinator=coordinator,openrouter_model=openrouter_model,
                               worker_names=tuple(names),worker_roles=tuple(roles),coordinator_options=coordinator_options,**extra)
            settings.save(self.agent.root / 'settings.json')
            self.agent.settings = settings
            self.agent.policy = RecoveryPolicy.from_dict(settings.recovery)

    def start_run(self, task, coordinator='codex', options=None, *, max_workers=None, configured=False, api_approved=False):
        with self.control_lock:
            if self.run.snapshot()["state"] in ("starting", "running", "stopping"):
                raise ValueError("A session is already active.")
            if not self.agent:
                raise ValueError(self.workspace_error or "Робоча папка недоступна.")
            if configured:
                settings = self.agent.settings
                coordinator = settings.coordinator
                if coordinator == 'openrouter':
                    raise ValueError('Для OpenRouter відкрий чат OpenCode командою python -m agentforge.cli openrouter-chat.')
                if not settings.openrouter_consent:
                    raise ValueError('Дозволь безкоштовних воркерів OpenRouter у налаштуваннях.')
                options = CoordinatorOptions.read(coordinator,{
                    **(settings.coordinator_options or {}),'api_approved':api_approved,
                })
            if self.agent._thread and self.agent._thread.is_alive():
                raise ValueError('Спочатку заверши або зупини чергу повторів.')
            if self.agent.store.dashboard_state(0)[1]:
                raise ValueError("У робочій папці ще є активні задачі. Перевір журнал.")
            if max_workers is not None and self.agent.settings.max_workers != max_workers:
                self.agent.settings.max_workers = max_workers
                self.agent.settings.save(self.agent.root / 'settings.json')
            self.agent.pause()
            directories = access_directories(self.agent.settings.access_mode,self.agent.settings.access_directories)
            options = replace(options or CoordinatorOptions(),directories=directories)
            self.run.start(str(self.project),task,coordinator,options)

    def launch_openrouter_chat(self, project, port, model=None):
        """Open `agentforge.cli openrouter-chat` in its own console. The key is read by that process from the credential
        store: never put it on argv or in the environment here."""
        if os.name != 'nt':
            raise ValueError('Автозапуск доступний на Windows. Виконай: python -m agentforge.cli openrouter-chat')
        ctx = self.ctx(project)  # raises UnknownProject unless the root is in the registry
        denied = delegation_denied(ctx.root)
        if denied:
            raise ValueError(denied)
        settings = ctx.agent.settings if ctx.agent else Settings.load(ctx.root/'.agentforge'/'settings.json')
        if model is None:
            model = settings.openrouter_model or (self.agent and self.agent.settings.openrouter_model)
        if not model:
            raise ValueError('Обери модель координатора OpenRouter.')
        if not isinstance(model,str) or len(model)>160 or not re.fullmatch(r'openrouter/[A-Za-z0-9][A-Za-z0-9._/-]*:free',model):
            raise ValueError('Обери безкоштовну модель OpenRouter з каталогу.')
        if not read_key():
            raise ValueError('Збережи ключ OpenRouter у налаштуваннях.')
        key = norm(ctx.root)
        with self.control_lock:
            if (old := self.chats.get(key)) and old.poll() is None:
                raise ValueError('Чат OpenRouter для цього проєкту вже відкрито.')
            self.chats[key] = subprocess.Popen(
                [sys.executable,'-m','agentforge.cli','openrouter-chat','--project',str(ctx.root),'--port',str(port),model],
                cwd=Path(__file__).resolve().parents[1],creationflags=subprocess.CREATE_NEW_CONSOLE)

    def task_action(self, task_id, action, project=None):
        ctx = self.ctx(project)
        if ctx.store is None:
            raise ValueError('Робоча папка недоступна.')
        with self.control_lock:
            store = ctx.store
            if action in ('accept','rework','integrate'):
                task = store.task(task_id)
                if task['status'] != 'completed' or task['integrated_at'] is not None:
                    raise ValueError('Дія доступна для завершеного завдання до підтвердження інтеграції.')
                if action == 'integrate':
                    if not ctx.agent or not task['reviewed'] or not task['accepted']:
                        raise ValueError('Потрібне прийняте рев’ю та доступ до робочої копії проєкту.')
                    integrate(ctx.agent,task_id)
                else:
                    store.record_review(task_id,accepted=action=='accept',rework=action=='rework')
                return task_id
            if action == 'cancel':
                status = store.task(task_id)['status']
                if status in ('queued','retry_wait','starting','running','testing'):
                    (ctx.agent.cancel_task if ctx.agent else store.request_cancel)(task_id)
                    return task_id
                return store.change_task(task_id,action)
            if action != 'retry' or not ctx.default:
                return store.change_task(task_id,action)
            task = store.task(task_id)
            run = self.run.snapshot()
            active = run['state'] in ('starting','running','stopping')
            if not task['run_id'] or (active and run['id'] != task['run_id']):
                raise ValueError('Повтор доступний для задач цієї вебсесії або після завершення поточної сесії.')
            if not read_key():
                raise ValueError('Збережи ключ OpenRouter перед повтором.')
            if not active and self.agent._thread and self.agent._thread.is_alive() and self.agent.run_id != task['run_id']:
                raise ValueError('Інша черга повторів уже активна.')
            new_id = store.change_task(task_id,action)
            if not active:
                self.agent.run_id = task['run_id']
                self.agent.stop_when_drained = True
                self.agent.start()
            return new_id

    def status(self, limit=200, project=None) -> dict:
        ctx = self.ctx(project)
        if ctx.agent is None and ctx.store is None:
            return {"run": self.run.snapshot(), "project": None, "queue": "unselected", "tasks": [],
                    "usage": {"input_tokens": None, "output_tokens": None, "cost_usd": None},
                    "active": 0, "max_workers": None}
        store, agent = ctx.store, ctx.agent
        attempts = self.max_attempts(ctx)
        tasks,agents,counts,usage,queue = store.dashboard_state(limit,attempts)
        run = self.run.snapshot() if ctx.default else {'id':None,'state':'idle'}
        finished = []
        settings = agent.settings if agent else Settings.load(ctx.root/'.agentforge'/'settings.json')
        if run['id']:
            candidates = [task for task in store.tasks(limit=20,run_id=run['id'],executions=True)
                          if task['status'] in ('completed','failed','validation_failed','cancelled')]
            finished = store.annotate(candidates[:max(0,settings.max_workers-len(agents))],attempts)
        for task in [*agents,*finished]:
            entries = store.logs(task['id'],limit=1)
            task['last_action'] = entries[0]['message'][:180] if entries else None
        return {'run':run,'project':str(ctx.root),'queue':queue,'tasks':tasks,'agents':agents,
                'finished_agents':finished,
                'usage':usage,'max_workers':settings.max_workers,'active':len(agents),'counts':counts,
                'stages':store.run_stages(run['id']),
                'local_scheduler':bool(agent and agent._thread and agent._thread.is_alive())}

    def task_detail(self, task_id, project=None, *, include_diff=False):
        ctx = self.ctx(project)
        task = ctx.store.task(task_id)
        task['last_event'] = ctx.store.logs(task_id,limit=1)
        ctx.store.annotate([task],self.max_attempts(ctx))
        task['recovery']['attempts'] = task['attempts']
        task['acceptance'] = json.loads(task['acceptance_json'] or '{}')
        task['project'] = str(ctx.root)
        task['integration_available'] = ctx.agent is not None
        task['changes'] = None
        root = self.task_worktree(task,ctx.agent)
        task['worktree_available'] = root is not None
        if root:
            command = ['git','-C',str(root),'status','--short','--untracked-files=all']
            base = task['base_commit']
            if base and re.fullmatch('[0-9a-f]{40,64}',base):
                command = ['git','-C',str(root),'diff','--no-ext-diff','--no-textconv','--name-status',base,'--']
            result = subprocess.run(command,capture_output=True,encoding='utf-8',errors='replace',timeout=5)
            if not result.returncode:
                changes = result.stdout.splitlines()
                if command[3] == 'diff':
                    untracked = subprocess.run(['git','-C',str(root),'ls-files','--others','--exclude-standard'],
                                               capture_output=True,encoding='utf-8',errors='replace',timeout=5)
                    if not untracked.returncode:
                        changes.extend('?? '+name for name in untracked.stdout.splitlines())
                task['changes'] = changes[:100]
                task['changed_count'] = len(changes)
            if include_diff and base and re.fullmatch('[a-f0-9]{40,64}',base):
                diff, _, _ = worktree_diff(root, base)
                task['diff'] = diff[:100_000]
                task['diff_truncated'] = len(diff) > 100_000
        return task

    def task_worktree(self, task, agent=None):
        agent = agent or self.agent
        if task['worktree'] and agent:
            root = Path(task['worktree']).resolve()
            if root.is_dir() and is_within(root,agent.worktrees) and root.parent == agent.worktrees.resolve():
                return root
        return None

    def claude_account(self):
        adapter = COORDINATORS['claude']
        executable = adapter.detect()
        checks = {'claude_installed':bool(executable),'claude_authenticated':False,'claude_checked_at':time.time()}
        if executable:
            try:
                options = CoordinatorOptions()
                checks['claude_version'] = adapter.version(executable)
                authorized, detail = adapter.check_auth(executable,self.project,adapter.environment(os.environ,options),options)
                checks['claude_authenticated'] = authorized
                checks['claude_auth_method' if authorized else 'claude_error'] = detail
            except (OSError, subprocess.TimeoutExpired) as exc:
                checks['claude_error'] = redact(exc)
        checks['claude_account_models'] = adapter.account_models(checks.get('claude_version'))
        return checks

    def diagnostics(self):
        checks = self.setup()
        codex = shutil.which('codex.exe') or shutil.which('codex')
        checks['codex_authenticated'] = False
        if codex:
            try:
                result = subprocess.run([codex,'login','status'],capture_output=True,encoding='utf-8',errors='replace',timeout=12)
                checks['codex_authenticated'] = result.returncode == 0 and 'chatgpt' in (result.stdout+result.stderr).lower()
            except (OSError, subprocess.TimeoutExpired) as exc:
                checks['codex_error'] = redact(exc)
            if checks['codex_authenticated']:
                try:
                    checks['codex_models'] = COORDINATORS['codex'].discover_models(codex)
                except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                    checks['codex_models_error'] = redact(exc)
        checks['checked_at'] = time.time()
        checks['anthropic_api_configured'] = bool(os.environ.get('ANTHROPIC_API_KEY','').strip())
        checks.update(self.claude_account())
        checks['models'] = []
        try:
            provider_status = probe_openrouter(read_key())
            checks['openrouter_reachable'] = True
            checks['openrouter_key_valid'] = provider_status == 200 if checks['key_saved'] else None
            if provider_status != 200:
                checks['openrouter_error'] = 'OpenRouter HTTP ' + str(provider_status)
        except CredentialError as exc:
            checks['openrouter_reachable'] = False
            checks['openrouter_error'] = redact(exc)
        if checks.get('openrouter_key_valid') and checks['opencode_installed']:
            models, checks['models_error'] = discover_models(timeout=12)
            checks['models'] = [model.id for model in models if model.provider == 'openrouter' and model.free]
        try:
            command = [sys.executable,'-X','utf8','-m','agentforge.cli','mcp']
            requests = [
                {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2024-11-05','capabilities':{},'clientInfo':{'name':'AgentForge','version':'1'}}},
                {'jsonrpc':'2.0','method':'notifications/initialized'},
                {'jsonrpc':'2.0','id':2,'method':'tools/list'},
            ]
            result = subprocess.run(command,input='\n'.join(map(json.dumps,requests))+'\n',capture_output=True,
                                    encoding='utf-8',errors='replace',timeout=8)
            replies = {row.get('id'):row.get('result',{}) for row in map(json.loads,result.stdout.splitlines())}
            tools = replies.get(2,{}).get('tools',[])
            checks['mcp_connected'] = result.returncode == 0 and bool(replies.get(1,{}).get('protocolVersion')) and bool(tools)
            checks['mcp_tools'] = [tool['name'] for tool in tools]
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            checks['mcp_connected'] = False
            checks['mcp_error'] = redact(exc)
        if self.agent:
            checks['queue'] = self.agent.store.get_control('queue')
            checks['active_workers'] = len(self.agent.store.dashboard_state(0)[1])
            try:
                with tempfile.TemporaryFile(dir=self.project) as probe:
                    probe.write(b'agentforge')
                    probe.seek(0)
                    checks['workspace_writable'] = probe.read() == b'agentforge'
            except OSError as exc:
                checks['workspace_writable'] = False
                checks['workspace_error'] = redact(exc)
            self.agent.store.event_cursor()
            checks['db_rows'] = self.agent.store.row_counts()
            checks['sqlite_verified'] = True
        for name in ('git','opencode'):
            executable = shutil.which(name)
            checks[name + '_verified'] = False
            if executable:
                try:
                    result = subprocess.run([executable,'--version'],capture_output=True,encoding='utf-8',errors='replace',timeout=6)
                    checks[name+'_verified'] = result.returncode == 0
                    checks[name+'_version'] = redact((result.stdout or result.stderr).strip())[:160]
                except (OSError, subprocess.TimeoutExpired) as exc:
                    checks[name+'_version'] = redact(exc)
        checks['checked_at'] = time.time()
        return checks

    def logs(self, task_id: str | None, project=None) -> list[dict]:
        store = self.ctx(project).store
        if not store:
            return []
        return [{key: row[key] for key in ("level", "message", "at")}
                for row in reversed(store.logs(task_id, limit=80))]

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

        def handle(self):
            self.request_started = time.monotonic()
            try:
                super().handle()
            except ConnectionError:
                trace('http.disconnect',phase='read')
                # A peer can disconnect before any request headers are read.
                self.close_connection = True

        def log_request(self, code='-', size='-'):
            path = self.path.partition('?')[0]
            routes = {'projects','status','setup','diagnostics','stream','events','tasks','task','overview','usage','history','model-catalog','metrics',
                      'coordinator-usage','runs','logs','run','run/stop','run/queue','key','settings',
                      'claude/account','claude/models','openrouter/launch','task/action','task/open','workspace/open','start','pause','stop'}
            trace('http.response',method=self.command if self.command in ('GET','POST') else 'other',
                  path=path if path in STATIC or path.removeprefix('/api/') in routes else '(other)',
                  status=code,ms=round((time.monotonic()-getattr(self,'request_started',time.monotonic()))*1000))

        def origin_allowed(self) -> bool:
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            return self.headers.get("Host") in hosts and (
                self.headers.get("Origin") is None or self.headers["Origin"] ==
                "http://" + self.headers["Host"]
            )

        def token_ok(self, url, params) -> bool:
            # EventSource cannot set headers, so /api/stream also takes a derived ticket (useless on other routes) in the query.
            ok = secrets.compare_digest((self.headers.get('X-AgentForge-Token') or '').encode(), dashboard.web_token.encode())
            if url.path == '/api/stream':
                ok |= secrets.compare_digest((params.get('token') or [''])[0].encode(), dashboard.stream_token.encode())
            return ok

        def respond(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            try:
                self.end_headers()
                self.wfile.write(body)
            except (ConnectionError, TimeoutError):
                self.close_connection = True
                trace('http.disconnect',phase='write')

        def json(self, status, data):
            self.respond(status, redact(json.dumps(data, ensure_ascii=False)).encode("utf-8"),
                         "application/json; charset=utf-8")

        def stream(self, store, cursor):
            if not dashboard.stream_slots.acquire(blocking=False):
                self.json(503, {'error':'Live stream capacity reached'})
                return
            try:
                self.send_response(200)
                self.send_header('Content-Type','text/event-stream; charset=utf-8')
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                self.wfile.write(b'retry: 1500\n: connected\n\n')
                self.wfile.flush()
                deadline = time.monotonic()+STREAM_SECONDS
                heartbeat = time.monotonic()+HEARTBEAT_SECONDS
                while time.monotonic() < deadline:
                    for row in store.events(after=cursor,limit=100):
                        cursor = row['id']
                        data = redact(json.dumps(row,ensure_ascii=False))
                        self.wfile.write(f'id: {cursor}\ndata: {data}\n\n'.encode('utf-8'))
                    if time.monotonic() >= heartbeat:
                        self.wfile.write(b': heartbeat\n\n')
                        heartbeat = time.monotonic()+HEARTBEAT_SECONDS
                    self.wfile.flush()
                    time.sleep(.45)
            except (OSError, sqlite3.Error):
                pass
            finally:
                dashboard.stream_slots.release()

        def do_GET(self):
            if not self.origin_allowed():
                self.json(403, {"error": "Local requests only."})
                return
            url = urlsplit(self.path)
            params = parse_qs(url.query)
            value = lambda key, default=None: params.get(key,[default])[0]
            if url.path.startswith('/api/') and not self.token_ok(url, params):
                self.json(401, {'error': 'Dashboard token required.'})
                return
            project = value('project')
            try:
                if url.path == '/api/projects':
                    self.json(200, dashboard.projects())
                elif url.path == "/api/status":
                    self.json(200, dashboard.status(min(200,max(0,int(value('limit',200)))),project))
                elif url.path == "/api/setup":
                    self.json(200, dashboard.setup())
                elif url.path == "/api/logs":
                    self.json(200, dashboard.logs(value('task'),project))
                elif url.path == '/api/diagnostics':
                    self.json(200,dashboard.diagnostics())
                elif url.path == '/api/native/sessions':
                    self.json(200,dashboard.native.summaries())
                elif url.path == '/api/model-catalog':
                    self.json(200,free_catalog(dashboard.agent.store.catalog_stats() if dashboard.agent else {}))
                elif url.path == '/api/claude/account':
                    self.json(200,dashboard.claude_account())
                elif url.path in {'/api/events','/api/stream','/api/runs','/api/history','/api/run','/api/tasks','/api/task','/api/usage','/api/overview','/api/coordinator-usage','/api/metrics'}:
                    ctx = dashboard.ctx(project)
                    store = ctx.store
                    limit = min(200,max(1,int(value('limit',50))))
                    offset = max(0,int(value('offset',0)))
                    run_id = value('run') or value('run_id')
                    task_id, model, attempt = value('task_id') or value('task'), value('model'), value('attempt')
                    if len(model or '') > 160 or len(task_id or '') > 64:
                        raise BadQuery('Invalid filter')
                    if attempt is not None and not ATTEMPT.fullmatch(attempt):
                        raise BadQuery('Invalid attempt')
                    if value('coordinator','') not in ('','codex','claude','openrouter'):
                        raise BadQuery('Invalid coordinator')
                    if not store:
                        self.json(503,{'error':'Workspace unavailable'})
                    elif url.path == '/api/stream':
                        cursor = max(0,int(self.headers.get('Last-Event-ID') or value('after') or store.event_cursor()))
                        self.stream(store,cursor)
                    elif url.path == '/api/events':
                        after, before = value('after'),value('before')
                        query = dict(after=int(after) if after else None,before=int(before) if before else None,
                                     run_id=run_id,model=model,limit=limit,errors=value('errors')=='1')
                        if not attempt:
                            self.json(200,store.events(task_id=task_id,**query))
                            return
                        # An attempt owns the events of its task inside its [started_at, ended_at] window.
                        found = []
                        rows = attempt_rows(store,attempt,task_id,run_id)[:50]
                        for tid in dict.fromkeys(row['task_id'] for row in rows):
                            windows = [(row['started_at'],row['ended_at'] or float('inf')) for row in rows if row['task_id']==tid]
                            found += [e for e in store.events(task_id=tid,**query) if any(a<=e['at']<=b for a,b in windows)]
                        found.sort(key=lambda e:e['id'])
                        self.json(200,found[:limit] if query['after'] is not None else found[-limit:])
                    elif url.path == '/api/history':
                        self.json(200,store.history(limit,offset,query=value('q',''),state=value('state',''),
                            coordinator=value('coordinator',''),since=float(value('since')) if value('since') else None,
                            until=float(value('until')) if value('until') else None,
                            run_id=run_id,task_id=task_id,model=model))
                    elif url.path == '/api/run':
                        row = store.run_detail(run_id)
                        self.json(200 if row else 404,row or {'error':'Сесію не знайдено.'})
                    elif url.path == '/api/runs':
                        self.json(200,store.runs(limit,offset))
                    elif url.path == '/api/tasks':
                        # shortcut: attempt filtering scans the newest 500 matching tasks, then pages; add a db.py filter if that is too few.
                        rows = store.tasks(500 if attempt else limit,0 if attempt else offset,value('session') or run_id,value('q',''),
                                           value('state',''),value('sort')=='old',model=model,executions=value('executions')=='1',
                                           id_query=value('task',''))
                        if attempt:
                            ids = {row['task_id'] for row in attempt_rows(store,attempt,limit=5000)}
                            rows = [row for row in rows if row['id'] in ids][offset:offset+limit]
                        self.json(200,store.annotate(rows,dashboard.max_attempts(ctx)))
                    elif url.path == '/api/task':
                        self.json(200,dashboard.task_detail(value('id'),project,include_diff=value('diff')=='1'))
                    elif url.path == '/api/metrics':
                        from .outcome_metrics import MAX_HOURS, report
                        try:
                            hours = int(value('hours',24))
                        except ValueError:
                            raise BadQuery('Invalid metrics window') from None
                        if not 1 <= hours <= MAX_HOURS or len(run_id or '') > 64:
                            raise BadQuery('Invalid metrics filter')
                        self.json(200,report(store,hours,run_id=run_id))
                    elif url.path == '/api/coordinator-usage':
                        self.json(200,store.coordinator_analytics(run_id))
                    elif url.path == '/api/overview':
                        period = value('period','session')
                        if period not in {'session','today','week','month','all'}:
                            self.json(400,{'error':'Невідомий період'})
                            return
                        run_id = (dashboard.run.snapshot()['id'] if ctx.default else None) if period == 'session' else None
                        since = {'today':datetime.now().replace(hour=0,minute=0,second=0,microsecond=0).timestamp(),
                                 'week':time.time()-7*86400,'month':time.time()-30*86400}.get(period)
                        empty = period=='session' and not run_id
                        data = store.overview(run_id,since,empty=empty)
                        data['usage_series'] = store.usage_series(run_id,since,empty)
                        data['project'] = str(ctx.root)
                        self.json(200,data)
                    elif url.path == '/api/usage' and (task_id or attempt):
                        self.json(200,attempt_usage(attempt_rows(store,attempt,task_id,run_id,5000)))
                    else:
                        self.json(200,store.analytics(run_id))
                elif url.path in STATIC:
                    file, kind = STATIC[url.path]
                    body = (ASSETS / file).read_bytes()
                    if url.path == '/':
                        body = body.replace(b'__AF_TOKEN__', dashboard.web_token.encode()).replace(b'__AF_STREAM__', dashboard.stream_token.encode())
                    self.respond(200, body, kind + "; charset=utf-8")
                else:
                    self.json(404, {"error": "Not found."})
            except UnknownProject:
                self.json(400, {'error': 'Unknown project'})
            except BadQuery as exc:
                self.json(400, {'error': str(exc)})
            except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError):
                self.json(500, {"error": "Could not read AgentForge state."})

        def do_POST(self):
            if self.path=='/api/native':
                expected = dashboard.native_token
                bearer = self.headers.get('Authorization','')
                if not expected or not self.origin_allowed() or self.headers.get('Origin') is not None or not secrets.compare_digest(bearer.encode(),('Bearer '+expected).encode()):
                    self.json(403,{'error':'Native gateway authentication required.'})
                    return
                try:
                    length = int(self.headers.get('Content-Length','0'))
                    if not 0 < length <= 65536 or self.headers.get_content_type()!='application/json':
                        raise ValueError('Invalid native request.')
                    data = json.loads(self.rfile.read(length))
                    if data['name']=='close':
                        dashboard.native.close(data['session'])
                        self.json(200,{'closed':True})
                    else:
                        self.json(200,dashboard.native.call(data['session'],data['coordinator'],data['name'],data['args']))
                except (KeyError,TypeError,ValueError,OSError,RuntimeError,sqlite3.Error,subprocess.SubprocessError) as exc:
                    self.json(400,{'error':redact(exc)})
                return
            if not self.origin_allowed() or self.headers.get("X-AgentForge") != "dashboard":
                self.json(403, {"error": "Local dashboard requests only."})
                return
            if self.path in {"/api/key", "/api/run", "/api/run/stop", "/api/workspace/open", '/api/task/action', '/api/run/queue','/api/settings','/api/task/open','/api/claude/models','/api/task','/api/openrouter/launch'}:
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
                        if os.name != "nt":
                            raise ValueError("Автоматичне відкриття папки підтримується на Windows.")
                        os.startfile(str(dashboard.project))
                        self.json(200, {"ok": True})
                        return
                    if self.path == "/api/key":
                        if not isinstance(data.get("key"), str):
                            raise ValueError("Invalid key.")
                        save_key(data["key"].strip())
                    elif self.path == '/api/settings':
                        dashboard.configure(data)
                    elif self.path == '/api/claude/models':
                        if data.get('approved') is not True:
                            raise ValueError('Підтвердь запит списку моделей до Anthropic API.')
                        key = os.environ.get('ANTHROPIC_API_KEY','').strip()
                        if not key:
                            raise ValueError('Встанови ANTHROPIC_API_KEY у середовищі AgentForge.')
                        self.json(200,COORDINATORS['claude'].discover_models(key))
                        return
                    elif self.path == '/api/openrouter/launch':
                        dashboard.launch_openrouter_chat(data.get('project'),self.server.server_port,data.get('model'))
                    elif self.path == '/api/task/open':
                        ctx = dashboard.ctx(data.get('project'))
                        root = dashboard.task_worktree(ctx.store.task(data.get('id')),ctx.agent) if ctx.agent else None
                        if not root or os.name != 'nt':
                            raise ValueError('Worktree недоступний.')
                        os.startfile(str(root))
                    elif self.path in ('/api/task/action','/api/task'):
                        if not isinstance(data.get('id'),str):
                            raise ValueError('Invalid task')
                        task_id = dashboard.task_action(data['id'],data.get('action'),data.get('project'))
                        self.json(200,{'id':task_id})
                        return
                    elif self.path == '/api/run/queue':
                        if not dashboard.agent or data.get('action') not in {'pause','resume'}:
                            raise ValueError('Invalid queue action')
                        dashboard.agent.store.set_control('queue','paused' if data['action']=='pause' else 'running')
                    elif self.path == "/api/run":
                        if not isinstance(data.get("task"), str) or not data["task"].strip():
                            raise ValueError("Введи завдання.")
                        approved = dashboard.agent is not None and dashboard.agent.settings.openrouter_consent is True
                        if not approved and data.get('approved') is not True:
                            raise ValueError('Дозволь безкоштовних воркерів OpenRouter у налаштуваннях.')
                        if data.get('configured') is True:
                            dashboard.start_run(data['task'],configured=True,api_approved=data.get('api_approved') is True)
                            self.json(200,{'ok':True})
                            return
                        coordinator = data.get('coordinator','codex')
                        if coordinator not in ('codex','claude'):
                            raise ValueError('Невідомий координатор.')
                        if 'max_workers' in data:
                            workers = data['max_workers']
                            if type(workers) is not int or not 1 <= workers <= 5:
                                raise ValueError('Вибери від 1 до 5 воркерів.')
                            options = CoordinatorOptions.read(coordinator,data.get('options',{}))
                            dashboard.start_run(data['task'],coordinator,options,max_workers=workers)
                        elif 'options' in data:
                            options = CoordinatorOptions.read(coordinator,data['options'])
                            dashboard.start_run(data['task'],coordinator,options)
                        elif coordinator == 'claude':
                            dashboard.start_run(data['task'],coordinator)
                        else:
                            dashboard.start_run(data['task'])
                    else:
                        dashboard.run.stop()
                        if dashboard.agent:
                            if dashboard.agent._thread and dashboard.agent._thread.is_alive():
                                dashboard.agent.stop()
                            else:
                                dashboard.agent.pause()
                    self.json(200, {"ok": True})
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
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
            except (ValueError,RuntimeError) as exc:
                self.json(409, {"error": str(exc)})
                return
            self.json(200, {"ok": True})

    return Handler


def exit_when_idle(http, dashboard, seconds):
    # shortcut: a client killed without closing its MCP keeps its session open and the service alive until Ctrl+C or reboot.
    idle = time.monotonic()
    while True:
        time.sleep(30)
        busy = dashboard.native.sessions or dashboard.run.snapshot()['state'] in ('starting','running','stopping')             or (dashboard.agent and dashboard.agent._thread and dashboard.agent._thread.is_alive())
        if busy:
            idle = time.monotonic()
        elif time.monotonic()-idle > seconds:
            http.shutdown()
            return


def serve(project: Path | None = None, *, port: int = DEFAULT_PORT, open_browser: bool = True, idle_exit: int = 0) -> None:
    # The standard web interface always uses the persistent local workspace.
    # Keep the legacy CLI parameter compatible, but do not let it change the target.
    if project is not None:
        print("Web mode uses the fixed workspace next to AgentForge.", flush=True)
    with ExitStack() as stack:
        try:
            root = prepare_workspace()
            stack.enter_context(WorkspaceLock(root / '.agentforge' / 'dashboard.lock'))
            dashboard = Dashboard(root)
            dashboard.native_token = secrets.token_urlsafe(32)
            token_file().write_text(dashboard.native_token,encoding='ascii')
            stack.callback(token_file().unlink,missing_ok=True)
            with scheduler_lease(root) as free:
                if free:
                    dashboard.agent.store.recover_runs()
            for item in recover_all(lambda: dashboard.agent.settings):
                if 'error' in item or 'skipped' in item:
                    print(f"Recovery skipped {item['project']}: {item.get('error') or item['skipped']}", flush=True)
            dashboard.prune_all()
            if not dashboard.agent.store.dashboard_state(0)[2]:
                dashboard.agent.pause()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            dashboard = Dashboard()
            dashboard.workspace_error = redact(exc)
            print("Workspace: " + dashboard.workspace_error, flush=True)
        dashboard.fixed_workspace = True
        http = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", port), handler(dashboard)))
        url = f"http://127.0.0.1:{http.server_port}/"
        print(f"AgentForge dashboard: {url}", flush=True)
        if open_browser:
            try:
                if not webbrowser.open(url):
                    print("Open the URL above in your browser.", flush=True)
            except (OSError, webbrowser.Error):
                print("Open the URL above in your browser.", flush=True)
        stop_prune = Event()
        stack.callback(stop_prune.set)
        def prune_hourly():
            while not stop_prune.wait(PRUNE_SECONDS):
                dashboard.prune_all()
        Thread(target=prune_hourly,daemon=True).start()
        if idle_exit:
            import threading
            threading.Thread(target=exit_when_idle,args=(http,dashboard,idle_exit),daemon=True).start()
        try:
            http.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            for session in list(dashboard.native.sessions):
                dashboard.native.close(session)
            dashboard.run.stop()
            if dashboard.agent and dashboard.agent._thread and dashboard.agent._thread.is_alive():
                dashboard.agent.stop()
                dashboard.agent._thread.join(timeout=10)
            if dashboard.run.thread:
                dashboard.run.thread.join(timeout=10)
