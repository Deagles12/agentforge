"""Orphan worktree/branch cleanup. Conservative: anything uncertain is kept; nothing is ever force-removed."""
from __future__ import annotations

import re
import time
from pathlib import Path

from .db import TERMINAL
from .isolation import git_run, is_link

PREFIX = 'agentforge/'
_ATTEMPT = re.compile(r'^(?P<id>.+)-a\d+$')


def _git(repo, *args):
    return git_run(repo, *args, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60)


def _owner(name: str, tasks: dict) -> dict | None:
    if name in tasks:
        return tasks[name]
    match = _ATTEMPT.match(name)
    return tasks.get(match['id']) if match else None


def _verdict(task: dict | None, retention_days: float, now: float) -> str | None:
    """None when the task allows removal, else the reason to keep."""
    if task is None:
        return 'no matching task'
    status = task['status']
    if status not in TERMINAL:
        return f'task is {status} (live attempt)'
    if status == 'completed':
        return None if task.get('integrated_at') else 'completed but not integrated (awaiting review or integration)'
    if status == 'cancelled' or task.get('reviewed'):
        return None
    age = (now - (task.get('ended_at') or task.get('updated') or now)) / 86400
    return None if age >= retention_days else f'{status} and unreviewed, younger than {retention_days:g} days'


def _dirty(path: Path) -> str | None:
    if is_link(path):
        return 'worktree is a symlink or junction'
    status = _git(path, 'status', '--porcelain', '--untracked-files=all')
    if status.returncode:
        return 'worktree state unreadable'
    return 'uncommitted or untracked changes' if status.stdout.strip() else None


def find_orphans(workspace, store_tasks, *, retention_days: float = 14, now: float | None = None) -> dict:
    """Classify every AgentForge worktree dir and `agentforge/*` branch as {'remove': [...], 'keep': [...]}.
    Entries: {name, worktree: Path|None, branch: str|None, reason}."""
    workspace, now = Path(workspace), now or time.time()
    tasks = {t['id']: t for t in store_tasks}
    root = workspace / '.agentforge' / 'worktrees'
    dirs = {p.name: p for p in root.iterdir()} if root.is_dir() else {}
    listed = _git(workspace, 'for-each-ref', '--format=%(refname:short)', 'refs/heads/' + PREFIX)
    branches = {line[len(PREFIX):] for line in listed.stdout.splitlines() if line.startswith(PREFIX)}
    out = {'remove': [], 'keep': []}
    for name in sorted(set(dirs) | branches):
        path = dirs.get(name)
        reason = _verdict(_owner(name, tasks), retention_days, now) or (path and _dirty(path))
        entry = {'name': name, 'worktree': path, 'branch': PREFIX + name if name in branches else None}
        if reason:
            out['keep'].append({**entry, 'reason': reason})
        else:
            out['remove'].append({**entry, 'reason': 'task finished and worktree clean'})
    return out


def remove_orphans(workspace, orphans: list[dict], *, dry_run: bool = True) -> list[dict]:
    """Remove via `git worktree remove` (no --force) and `git branch -d`; failures are reported, never forced.
    dry_run returns the entries untouched."""
    if dry_run:
        return orphans
    results = []
    for entry in orphans:
        errors = []
        if entry['worktree']:
            done = _git(workspace, 'worktree', 'remove', str(entry['worktree']))
            if done.returncode:
                errors.append('worktree kept: ' + done.stderr.strip())
        if entry['branch'] and not errors:
            done = _git(workspace, 'branch', '-d', entry['branch'])
            if done.returncode:
                errors.append('branch kept: ' + done.stderr.strip())
        results.append({**entry, 'removed': not errors, 'errors': errors})
    _git(workspace, 'worktree', 'prune')
    return results
