"""Registry of known project roots and startup recovery. Recovery only marks state; it never launches workers."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from .config import Settings
from .db import Store
from .process_tree import WorkspaceLock
from .policy import delegation_denied, load_global
from .recovery import RecoveryPolicy
from .workspace import default_path

_lock = threading.RLock()


MAX_PROJECTS = 64


def registry_file() -> Path:
    override = os.environ.get('AGENTFORGE_REGISTRY')
    return Path(override) if override else default_path()/'.agentforge'/'projects.json'


def _write(paths: list[str]) -> None:
    file = registry_file()
    file.parent.mkdir(parents=True,exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=file.parent,prefix='projects.',suffix='.tmp')
    try:
        with os.fdopen(handle,'w',encoding='utf-8') as stream:
            json.dump(paths,stream)
        os.replace(temp,file)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def known() -> list[str]:
    """Registered project roots that still exist as git repos (newest last); rewrites the file when it pruned."""
    try:
        data = json.loads(registry_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data,list):
        return []
    raw = [p for p in data if isinstance(p,str)]
    alive = [p for p in raw if (Path(p)/'.git').exists()][-MAX_PROJECTS:]
    if alive != raw:
        with _lock:
            try:
                _write(alive)
            except OSError:
                pass
    return alive


def register(root: Path) -> None:
    value = str(Path(root).resolve())
    with _lock:
        paths = known()
        if value in paths:
            return
        _write([*paths,value][-MAX_PROJECTS:])


@contextmanager
def scheduler_lease(root: Path):
    """Yields True while holding the project's scheduler.lock, False if a live process owns it (OS-level, never a DB pid)."""
    lock = WorkspaceLock(Path(root)/'.agentforge'/'scheduler.lock')
    try:
        lock.__enter__()
    except RuntimeError:
        yield False
        return
    try:
        yield True
    finally:
        lock.__exit__()


def recover_project(root: Path, glob: Settings) -> dict:
    state = root/'.agentforge'/'state.sqlite3'
    if not state.is_file():
        raise FileNotFoundError('no AgentForge state in project')
    with scheduler_lease(root) as free:
        if not free:
            return {'project':str(root),'skipped':'owner alive'}
        return _recover(root,glob)


def _recover(root: Path, glob: Settings) -> dict:
    state = root/'.agentforge'/'state.sqlite3'
    store = Store(state)
    interrupted = sum(r['state'] in ('starting','running','stopping') for r in store.runs(1000))
    store.recover_runs()
    max_attempts = RecoveryPolicy.from_dict(Settings.load(root/'.agentforge'/'settings.json').recovery).max_attempts
    orphans = sum(bool(store.recover_orphan(t['id'],max_attempts)) for t in store.orphaned_attempts())
    denied = delegation_denied(root,global_settings=glob)
    exhausted = 0
    if denied:
        reason = f'fatal: permission: {denied}'
        for task in store.tasks(1000,state='retry_wait'):
            exhausted += store.mark_recovery_exhausted(task['id'],task['generation'],reason[:500],'auth')
    summary = {'project':str(root),'interrupted_runs':interrupted,'orphans':orphans,'permission_exhausted':exhausted}
    if interrupted or orphans or exhausted:
        store.emit('system','recovery.startup',json.dumps(summary,ensure_ascii=False),level='warning')
    return summary


def recover_all(settings_provider: Callable[[], Settings] | None = None) -> list[dict]:
    """One summary per known project; a failing project is reported as {'project', 'error'} and does not stop the rest."""
    glob = (settings_provider or load_global)()
    result = []
    for path in known():
        root = Path(path)
        try:
            result.append(recover_project(root,glob))
        except Exception as exc:
            result.append({'project':path,'error':f'{type(exc).__name__}: {exc}'[:300]})
    return result
