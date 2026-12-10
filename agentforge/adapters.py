"""Worker harness adapters: one place that knows how a harness is probed, launched, measured and limited."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from .credentials import CredentialError, read_key

LIMITS = ('max_iterations', 'max_tool_calls', 'max_context_tokens', 'max_output_tokens', 'wall_time', 'idle_time', 'scope')
LOOPBACK = {'127.0.0.1', 'localhost', '::1'}
OPENROUTER_URL = 'https://openrouter.ai/api/v1'
LOCAL_URL = 'http://127.0.0.1:11434/v1'


def _orchestrator():
    from . import orchestrator  # late: orchestrator imports this module; tests patch orchestrator.launch_worker
    return orchestrator


@dataclass(frozen=True)
class AdapterInfo:
    name: str
    available: bool
    detail: str = ''
    experimental: bool = False


@dataclass(frozen=True)
class LaunchSpec:
    argv: list[str]
    cwd: Path
    env: dict[str, str]
    limits: dict = field(default_factory=dict)  # resources.limits_from output: ProcessTree.launch kwargs


@dataclass(frozen=True)
class Event:
    type: str
    usage: dict | None = None
    error: str | None = None
    status: int | None = None


class WorkerAdapter(Protocol):
    name: str

    def probe(self, env: dict) -> AdapterInfo: ...
    def capabilities(self) -> dict[str, bool]: ...
    def command(self, model: str, prompt: str, **options) -> list[str]: ...
    def prepare_env(self, env: dict, model: str) -> dict: ...
    def start(self, spec: LaunchSpec): ...
    def events(self, line: str) -> Event | None: ...
    def cancel(self, handle) -> None: ...
    def normalize_usage(self, lines: list[str]) -> dict: ...
    def normalize_error(self, output: str) -> str: ...
    def collect_result(self, worktree: Path, base: str | None, lines: list[str] = ...) -> dict: ...


def check_base_url(url: str) -> str:
    parts = urlparse(url)
    if parts.scheme == 'https' and parts.hostname:
        return url
    if parts.scheme == 'http' and parts.hostname in LOOPBACK:
        return url
    raise ValueError(f'refusing endpoint {url!r}: use https, or http only on a loopback address')


class OpenCodeAdapter:
    name = 'opencode'
    file_tools_confined = False  # OpenCode has its own shell/file tools; AgentForge cannot confine them
    scratch_home = False  # needs the real profile for its config

    def probe(self, env):
        return AdapterInfo(self.name, True)

    def capabilities(self):
        return {limit: limit in ('wall_time', 'idle_time') for limit in LIMITS}

    def command(self, model, prompt, *, executable='opencode', flags=(), **_):
        return [executable, 'run', *flags, '--format', 'json', '--model', model, '--', prompt]

    def prepare_env(self, env, model):
        return env

    def start(self, spec):
        return _orchestrator().launch_worker(spec.argv, spec.cwd, spec.env, **({'limits': spec.limits} if spec.limits else {}))

    def events(self, line):
        try:
            data = json.loads(line)
        except (ValueError, TypeError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get('type'), str):
            return None
        kind = data['type']
        error = status = None
        if kind == 'error':
            err = data.get('error')
            err = err if isinstance(err, dict) else {}
            info = err.get('data') if isinstance(err.get('data'), dict) else {}
            error = str(err.get('message') or json.dumps({k: v for k, v in data.items() if k != 'part'}))
            status = info.get('statusCode') if type(info.get('statusCode')) is int else None
        usage = self.normalize_usage([line]) if kind == 'step_finish' else None
        return Event(kind, usage, error, status)

    def cancel(self, handle):
        handle.agentforge_tree.close()

    def normalize_usage(self, lines):
        return _orchestrator().parse_usage_events(lines, include_cache=True)

    def normalize_error(self, output):
        return output

    def collect_result(self, worktree, base, lines=()):
        result = _orchestrator().compute_acceptance(worktree, base, [])
        texts = []
        for line in lines:
            event = self.events(line)
            if event and event.type == 'text':
                texts.append(str((json.loads(line).get('part') or {}).get('text', '')))
        return {'changed': result['changed'], 'untracked': result['untracked'], 'text': '\n'.join(texts)[-2000:]}


class _DirectAdapter(OpenCodeAdapter):
    """Runs agentforge.direct_worker as a child process that prints OpenCode-shaped event lines."""
    experimental = True
    file_tools_confined = True  # direct_worker.Sandbox path checks, no shell tool
    scratch_home = True
    needs_key = True

    url = ''

    def capabilities(self):
        return {limit: True for limit in LIMITS}

    def probe(self, env):
        try:
            check_base_url(self.url)
        except ValueError as exc:
            return AdapterInfo(self.name, False, str(exc), True)
        if self.needs_key and not (env.get('OPENROUTER_API_KEY') or _key()):
            return AdapterInfo(self.name, False, 'OPENROUTER_API_KEY is not available', True)
        return AdapterInfo(self.name, True, self.url, True)

    def command(self, model, prompt, *, scope=(), limits=None, **_):
        argv = [sys.executable, '-m', 'agentforge.direct_worker', '--model', self.api_model(model), '--base-url', self.url,
                '--limits', json.dumps(limits or {}), '--prompt', prompt]
        for entry in scope:
            argv += ['--scope', entry]
        return argv

    def api_model(self, model: str) -> str:
        head, _, rest = model.partition('/')
        return rest if rest and head in ('openrouter', 'local', 'openai-compatible') else model

    def prepare_env(self, env, model):
        env = dict(env, PYTHONPATH=str(Path(__file__).resolve().parent.parent), PYTHONIOENCODING='utf-8')
        if self.needs_key and not env.get('OPENROUTER_API_KEY'):
            key = os.environ.get('OPENROUTER_API_KEY') or _key()
            if key:
                env['OPENROUTER_API_KEY'] = key
        return env

    def start(self, spec):
        return _orchestrator().launch_worker(spec.argv, spec.cwd, spec.env, **({'limits': spec.limits} if spec.limits else {}))

    def normalize_usage(self, lines):
        usage = super().normalize_usage(lines)
        known = usage['input_tokens'] is not None
        cached = (usage.get('cached_input_tokens') or 0) + (usage.get('cache_creation_tokens') or 0)
        usage['uncached_input_tokens'] = usage['input_tokens'] - cached if known else None
        return usage


def _key():
    try:
        return read_key()
    except CredentialError:
        return None


class DirectOpenRouterAdapter(_DirectAdapter):
    name = 'openrouter-direct'
    url = OPENROUTER_URL


class OpenAICompatibleAdapter(_DirectAdapter):
    name = 'openai-compatible'
    needs_key = False

    def __init__(self, base_url: str | None = None):
        self.url = base_url or LOCAL_URL


_REGISTRY = {'opencode': OpenCodeAdapter, 'openrouter-direct': DirectOpenRouterAdapter, 'openai-compatible': OpenAICompatibleAdapter}


def get_adapter(name: str | None, settings=None) -> WorkerAdapter:
    name = name or 'opencode'
    if name not in _REGISTRY:
        raise ValueError(f'unknown worker harness {name!r}; known: {", ".join(sorted(_REGISTRY))}')
    if name == 'openai-compatible':
        return OpenAICompatibleAdapter(getattr(settings, 'openai_base_url', '') or None)
    return _REGISTRY[name]()
