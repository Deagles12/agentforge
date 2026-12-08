"""EXPERIMENTAL bounded tool loop against an OpenAI-style /chat/completions endpoint.

Runs as `python -m agentforge.direct_worker` inside a worktree and prints OpenCode-like JSON event lines so the
orchestrator's supervision, usage parsing and failure classification work unchanged. No shell tool exists.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .config import DEFAULT_LIMITS
from .credentials import redact
from .isolation import FORBIDDEN, bad_part, is_link, walk_files, workspace_problem

OUTPUT_CAP = 6000
MAX_FILES_WRITTEN = 20
MAX_WRITE_CHARS = 200_000
SEARCH_MATCHES = 50
EXIT_LIMIT = 3
SYSTEM = ("You are a coding worker with tools read_file, write_file, list_dir and search. Paths are relative to the "
          "repository root. Writes outside the declared scope are denied; report any denial in your final message. "
          "When the task is done, answer with a short final message listing changed paths and checks.")
TOOLS = [{'type': 'function', 'function': {'name': name, 'description': desc, 'parameters': {
    'type': 'object', 'properties': {key: {'type': 'string'} for key in props}, 'required': list(req)}}}
    for name, desc, props, req in (
        ('read_file', 'Read a text file.', ('path',), ('path',)),
        ('write_file', 'Create or overwrite a file inside the declared scope.', ('path', 'content'), ('path', 'content')),
        ('list_dir', 'List a directory.', ('path',), ('path',)),
        ('search', 'Substring search in files under a directory.', ('text', 'path'), ('text',)))]


class Denied(Exception):
    pass


class Sandbox:
    def __init__(self, root: Path, scope: list[str]):
        self.root = root.resolve()
        self.problem = workspace_problem(self.root)
        self.scope = [entry.replace('\\', '/') for entry in scope]
        self.written: set[str] = set()
        self.seen: dict[str, str] = {}

    def resolve(self, raw) -> tuple[Path, str]:
        if self.problem:
            raise Denied('denied: out of scope (' + self.problem + ')')
        if not isinstance(raw, str) or not raw or '\0' in raw or ':' in raw or Path(raw).is_absolute() or raw[0] in '/\\':
            raise Denied('denied: out of scope (path must be relative)')
        parts = [part for part in raw.replace('\\', '/').split('/') if part not in ('', '.')]
        if '..' in parts or any(bad_part(part) for part in parts):
            raise Denied('denied: out of scope (path not allowed)')
        current = self.root
        for part in parts:
            current = current / part
            if is_link(current):
                raise Denied('denied: out of scope (symlink or junction)')
        try:
            real = Path(os.path.realpath(current)).relative_to(self.root)
        except (ValueError, OSError):
            raise Denied('denied: out of scope (escapes the worktree)') from None
        if any(bad_part(part) for part in real.parts):  # 8.3 short names such as GIT~1 only show up after resolving
            raise Denied('denied: out of scope (path not allowed)')
        return current, '' if real.parts == () else real.as_posix()

    def writable(self, rel: str) -> bool:
        return not self.scope or any(rel.startswith(entry) if entry.endswith('/') else rel == entry for entry in self.scope)

    def run(self, name: str, args: dict) -> str:
        try:
            if name == 'read_file':
                path, rel = self.resolve(args.get('path'))
                if _secret_name(path.name):
                    raise Denied('denied: out of scope (secret-looking file)')
                return self._once(name, args, lambda: path.read_text(encoding='utf-8', errors='replace'))
            if name == 'list_dir':
                path, _ = self.resolve(args.get('path') or '.')
                return self._once(name, args, lambda: '\n'.join(
                    sorted(e.name + ('/' if e.is_dir() else '') for e in path.iterdir() if e.name.casefold() not in FORBIDDEN)))
            if name == 'search':
                return self._once(name, args, lambda: self._search(str(args.get('text') or ''), args.get('path') or '.'))
            if name == 'write_file':
                path, rel = self.resolve(args.get('path'))
                content = args.get('content')
                if not isinstance(content, str) or len(content) > MAX_WRITE_CHARS:
                    return 'error: content must be a string of at most %d characters' % MAX_WRITE_CHARS
                if not self.writable(rel) or _secret_name(path.name):
                    raise Denied('denied: out of scope (not in the declared write scope)')
                if rel not in self.written and len(self.written) >= MAX_FILES_WRITTEN:
                    raise Denied('denied: out of scope (too many files written)')
                if path.is_dir():
                    return 'error: path is a directory'
                if path.exists() and path.stat().st_nlink > 1:
                    raise Denied('denied: out of scope (hard-linked file)')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding='utf-8', newline='')
                self.written.add(rel)
                self.seen.clear()
                return f'wrote {rel} ({len(content)} chars)'
            return f'error: unknown tool {name}'
        except Denied as exc:
            return str(exc)
        except OSError as exc:
            return f'error: {type(exc).__name__}'

    def _once(self, name, args, produce) -> str:
        key = json.dumps([name, args], sort_keys=True)
        if key in self.seen:
            return '(unchanged: identical to an earlier result in this conversation)'
        text = produce()
        if len(text) > OUTPUT_CAP:
            text = text[:OUTPUT_CAP] + f'\n[truncated {len(text) - OUTPUT_CAP} chars]'
        self.seen[key] = text
        return text

    def _search(self, needle: str, base) -> str:
        if not needle:
            return 'error: empty search text'
        start, _ = self.resolve(base)
        hits: list[str] = []
        for path in sorted(start.rglob('*')) if start.is_dir() else [start]:
            rel = path.relative_to(self.root).as_posix()
            if any(part.casefold() in FORBIDDEN for part in rel.split('/')) or path.is_symlink() or not path.is_file() \
                    or _secret_name(path.name) or path.stat().st_size > 200_000:
                continue
            try:
                lines = path.read_text(encoding='utf-8').splitlines()
            except (UnicodeDecodeError, OSError):
                continue
            for number, line in enumerate(lines, 1):
                if needle in line:
                    hits.append(f'{rel}:{number}: {line.strip()[:200]}')
                    if len(hits) >= SEARCH_MATCHES:
                        return '\n'.join(hits) + '\n[more matches omitted]'
        return '\n'.join(hits) or 'no matches'


def _secret_name(name: str) -> bool:
    low = name.casefold()
    return low in {'.env', 'secrets.json', 'credentials.json'} or low.endswith('.pem') or 'secret' in low or 'credential' in low


def _estimate(messages) -> int:
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages) // 4


def trim_context(messages: list[dict], limit: int) -> bool:
    """Drop the oldest tool results first; False when the conversation cannot be made to fit."""
    for message in messages:
        if _estimate(messages) <= limit:
            return True
        if message.get('role') == 'tool' and message.get('content') != '[dropped]':
            message['content'] = '[dropped]'
    return _estimate(messages) <= limit


class Worker:
    def __init__(self, args, limits: dict, key: str):
        self.args, self.limits, self.key = args, limits, key
        self.sandbox = Sandbox(Path.cwd(), args.scope)

    def emit(self, type_: str, **fields) -> None:
        line = json.dumps({'type': type_, **fields}, ensure_ascii=False)
        if self.key:
            line = line.replace(self.key, '[REDACTED KEY]')
        print(redact(line), flush=True)

    def fail(self, message: str, status: int | None = None, code: int = 1) -> int:
        data = {'statusCode': status} if status is not None else {}
        self.emit('error', error={'name': 'APIError' if status is not None else 'WorkerError', 'message': message, 'data': data})
        return code

    def request(self, messages: list[dict], timeout: float) -> dict:
        body = {'model': self.args.model, 'messages': messages, 'tools': TOOLS, 'max_tokens': int(self.limits['max_output_tokens'])}
        if 'openrouter.ai' in self.args.base_url:
            body['usage'] = {'include': True}
        headers = {'Content-Type': 'application/json'}
        if self.key:
            headers['Authorization'] = 'Bearer ' + self.key
        req = urllib.request.Request(self.args.base_url.rstrip('/') + '/chat/completions', json.dumps(body).encode(), headers)
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode('utf-8'))

    def step_finish(self, number: int, usage, finish) -> None:
        part: dict = {'id': f'step-{number}'}
        if isinstance(usage, dict):
            tokens: dict = {}
            prompt, completion = usage.get('prompt_tokens'), usage.get('completion_tokens')
            details = usage.get('prompt_tokens_details')
            cached = details.get('cached_tokens') if isinstance(details, dict) else None
            if isinstance(prompt, (int, float)):
                tokens['input'] = int(prompt) - (int(cached) if isinstance(cached, (int, float)) else 0)
            if isinstance(cached, (int, float)):
                tokens['cache'] = {'read': int(cached)}
            if isinstance(completion, (int, float)):
                tokens['output'] = int(completion)
            if tokens:
                part['tokens'] = tokens
            if isinstance(usage.get('cost'), (int, float)):
                part['cost'] = float(usage['cost'])
        self.emit('step_finish', part=part, reason=finish)

    def run(self, prompt: str) -> int:
        limits, began = self.limits, time.monotonic()
        messages = [{'role': 'system', 'content': SYSTEM}, {'role': 'user', 'content': prompt}]
        calls = 0
        for step in range(1, int(limits['max_iterations']) + 1):
            remaining = None if not limits['wall_seconds'] else limits['wall_seconds'] - (time.monotonic() - began)
            if remaining is not None and remaining <= 0:
                return self.fail('wall_seconds limit reached', code=EXIT_LIMIT)
            if not trim_context(messages, int(limits['max_context_tokens'])):
                return self.fail('max_context_tokens limit reached', code=EXIT_LIMIT)
            self.emit('step_start', part={'id': f'start-{step}'})
            try:
                reply = self.request(messages, min(120.0, remaining) if remaining else 120.0)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode('utf-8', 'replace')[:300].replace('\n', ' ')
                return self.fail(f'HTTP {exc.code}: {detail}', status=exc.code)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                return self.fail(f'request failed: {type(exc).__name__}: {exc}')
            choices = reply.get('choices') if isinstance(reply, dict) else None
            if not choices or not isinstance(choices[0].get('message'), dict):
                return self.fail('malformed response: no choices')
            message = choices[0]['message']
            self.step_finish(step, reply.get('usage'), choices[0].get('finish_reason'))
            text, tool_calls = message.get('content'), message.get('tool_calls') or []
            if text:
                self.emit('text', part={'text': text})
            if not tool_calls:
                return 0 if text else self.fail('empty final message')
            if calls + len(tool_calls) > int(limits['max_tool_calls']):
                return self.fail('max_tool_calls limit reached', code=EXIT_LIMIT)
            messages.append({'role': 'assistant', 'content': text, 'tool_calls': tool_calls})
            for call in tool_calls:
                calls += 1
                function = call.get('function') or {}
                try:
                    args = json.loads(function.get('arguments') or '{}')
                except ValueError:
                    args = None
                name = function.get('name')
                result = self.sandbox.run(name, args) if isinstance(args, dict) else 'error: arguments must be a JSON object'
                self.emit('tool_use', part={'tool': name, 'state': {'input': {k: str(v)[:80] for k, v in (args or {}).items()}}})
                self.emit('tool_result', part={'tool': name, 'output': result[:300]})
                messages.append({'role': 'tool', 'tool_call_id': call.get('id'), 'content': result})
        return self.fail('max_iterations limit reached', code=EXIT_LIMIT)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--scope', action='append', default=[])
    parser.add_argument('--limits', default='{}')
    parser.add_argument('--prompt', required=True)
    args = parser.parse_args(argv)
    limits = {**DEFAULT_LIMITS, **json.loads(args.limits)}
    return Worker(args, limits, os.environ.get('OPENROUTER_API_KEY', '')).run(args.prompt)


if __name__ == '__main__':
    sys.exit(main())
