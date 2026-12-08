"""Deterministic, size-capped worker prompt: contract, scope, limits, dependencies, attempt history, file fragments."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .config import SECRET_PATTERN
from .credentials import redact

HEADER = (
    "You are an independent coding worker. Work only in this repository. "
    "Do not push, publish, or access files outside this workspace. Do not invoke AgentForge or recursively spawn workers. "
    "Read only the scoped files below. Do not search unrelated directories or load broad project context. "
    "Do not solve unrelated issues. Make the smallest complete change and report changed paths and checks.\n\n")
LIMIT_TEXT = {'max_iterations': 'model turns', 'max_tool_calls': 'tool calls', 'max_context_tokens': 'context tokens',
              'max_output_tokens': 'output tokens per reply', 'wall_time': 'wall time', 'idle_time': 'idle time'}
MARKER = '\n[... truncated to fit the context budget]'


def _secret_path(name: str) -> bool:
    low = name.casefold()
    return low in {'.env', 'secrets.json', 'credentials.json'} or low.endswith('.pem') or 'secret' in low or 'credential' in low


class ContextBuilder:
    def __init__(self, workspace: Path, store=None, *, max_chars: int = 12000, file_chars: int = 2500, files_total: int = 6000):
        self.workspace, self.store = Path(workspace), store
        self.max_chars, self.file_chars, self.files_total = max_chars, file_chars, files_total

    def build(self, task: dict, *, base: str | None, capabilities: dict, limits: dict, attempts=()) -> str:
        files = json.loads(task.get('files_json') or '[]')
        tests = json.loads(task.get('tests_json') or '[]')
        head = (HEADER + (f"Specialization: {task['worker_role']}\n\n" if task.get('worker_role') else '') +
                f"Task: {task['prompt']}" + (f"\n\nRelevant context (concise):\n{task['context']}" if task.get('context') else ''))
        sections = [head]
        if task.get('title'):
            sections.append(f"Title: {task['title']}")
        if tests:
            sections.append('Acceptance: these test modules must pass after the change:\n' + '\n'.join('- ' + t for t in tests))
        sections.append(self._scope(files, capabilities, limits))
        if deps := self._dependencies(task['id']):
            sections.append(deps)
        if past := self._history(attempts):
            sections.append(past)
        text = '\n\n'.join(sections)
        budget = min(self.files_total, self.max_chars - len(text) - 200)
        fragments = self._fragments(files, base, task, budget) if budget > 200 else ''
        text = redact(text + ('\n\n' + fragments if fragments else ''))
        return text if len(text) <= self.max_chars else text[:self.max_chars - len(MARKER)] + MARKER

    @staticmethod
    def _scope(files, capabilities, limits) -> str:
        lines = ['Scope:', '- Read: the files listed below and the rest of this repository only as far as the task needs.',
                 '- Write: ' + (', '.join(files) if files else 'anywhere inside the repository (keep changes minimal)')]
        enforced = [f'{name}={limits[name]}' for name in LIMIT_TEXT if capabilities.get(name) and limits.get(name)]
        lines.append('Limits enforced by this harness: ' + (', '.join(enforced) or 'none'))
        missing = [LIMIT_TEXT[name] for name in LIMIT_TEXT if not capabilities.get(name)]
        if missing:
            lines.append('Not enforced by this harness (stay within them yourself): ' + ', '.join(missing))
        if not capabilities.get('scope'):
            lines.append('Scope is not enforced by this harness: do not touch files outside the declared scope.')
        return '\n'.join(lines)

    def _dependencies(self, task_id: str) -> str:
        if self.store is None:
            return ''
        with self.store.connect() as db:
            rows = db.execute("""SELECT p.id,p.title,p.status FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                WHERE d.task_id=? ORDER BY p.id""", (task_id,)).fetchall()
        lines = []
        for dep_id, title, status in rows:
            changed = self.store.acceptance(dep_id).get('changed') or []
            lines.append(f"- {dep_id} {title} [{status}]" + (f": changed {', '.join(changed[:10])}" if changed else ''))
        return 'Dependencies:\n' + '\n'.join(lines) if lines else ''

    @staticmethod
    def _history(attempts) -> str:
        lines = [f"- attempt {a['number']} on {a['model']}: {a['category'] or 'ok'}" +
                 (f" ({' '.join(str(a['error']).split())[:120]})" if a.get('error') else '') for a in attempts]
        return 'Previous attempts (avoid repeating their failures):\n' + '\n'.join(lines[-5:]) if lines else ''

    def _fragments(self, files, base, task, budget: int) -> str:
        words = sorted({w for w in re.findall(r'[A-Za-z_][A-Za-z0-9_]{4,}', f"{task.get('title', '')} {task['prompt']}".lower())})[:30]
        out, used = [], 0
        for entry in files:
            if entry.endswith('/') or _secret_path(Path(entry).name):
                continue
            shown = self._excerpt(self._read(entry, base), words, min(self.file_chars, budget - used))
            if shown:
                out.append(f'--- {entry}\n{shown}')
                used += len(shown)
            if used >= budget:
                break
        return 'File excerpts (base commit, line-numbered):\n' + '\n'.join(out) if out else ''

    def _read(self, path: str, base: str | None) -> str | None:
        if not base:
            return None
        done = subprocess.run(['git', '-C', str(self.workspace), 'show', f'{base}:{path}'], capture_output=True, timeout=15)
        if done.returncode or b'\0' in done.stdout[:8000]:
            return None
        text = done.stdout.decode('utf-8', 'replace')
        return None if SECRET_PATTERN.search(text) else text

    @staticmethod
    def _excerpt(text: str | None, words: list[str], cap: int) -> str:
        if not text or cap < 100:
            return ''
        lines = text.splitlines()
        numbered = [f'{i}: {line}' for i, line in enumerate(lines, 1)]
        if len('\n'.join(numbered)) <= cap:
            return '\n'.join(numbered)
        keep = set()
        for i, line in enumerate(lines):
            if any(w in line.lower() for w in words):
                keep.update(range(max(0, i - 2), min(len(lines), i + 3)))
        picked = sorted(keep) or list(range(len(lines)))
        out, size, last = [], 0, None
        for i in picked:
            row = numbered[i][:200]
            if size + len(row) + 1 > cap - 40:
                break
            if last is not None and i != last + 1:
                out.append('...')
            out.append(row)
            size += len(row) + 1
            last = i
        return '\n'.join(out) + f'\n[excerpt of {len(lines)} lines]'
