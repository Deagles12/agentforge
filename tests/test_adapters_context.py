import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from agentforge import adapters, direct_worker, orchestrator
from agentforge.adapters import DirectOpenRouterAdapter, OpenAICompatibleAdapter, OpenCodeAdapter, get_adapter
from agentforge.config import Settings, worker_limits
from agentforge.context import ContextBuilder, MARKER
from agentforge.db import Store
from agentforge.orchestrator import parse_usage_events
from agentforge.recovery import Category, classify_failure
from tests.test_recovery_flow import FlowBase, M1

ROOT = Path(__file__).resolve().parent.parent
KEY = 'sk-or-v1-' + 'a1b2c3d4' * 4


def call(name, **args):
    return {'id': 'c-' + name, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


def reply(content=None, calls=None, usage=None):
    message = {'role': 'assistant', 'content': content}
    if calls:
        message['tool_calls'] = calls
    return {'choices': [{'message': message, 'finish_reason': 'stop'}],
            'usage': usage or {'prompt_tokens': 100, 'completion_tokens': 10, 'prompt_tokens_details': {'cached_tokens': 40}}}


class FakeServer:
    """Serves scripted /chat/completions bodies in order; a (status, body) tuple sends an HTTP error."""

    def __init__(self, script, repeat_last=False):
        self.script, self.repeat_last, self.requests = list(script), repeat_last, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.requests.append({'body': body, 'auth': self.headers.get('Authorization')})
                item = outer.script[min(len(outer.requests) - 1, len(outer.script) - 1)] if outer.repeat_last or \
                    len(outer.requests) <= len(outer.script) else reply('done')
                status, payload = item if isinstance(item, tuple) else (200, item)
                data = (payload if isinstance(payload, str) else json.dumps(payload)).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.httpd.server_address[1]}/v1'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class AdapterTests(unittest.TestCase):
    def test_registry_and_unknown(self):
        self.assertIsInstance(get_adapter(None), OpenCodeAdapter)
        self.assertIsInstance(get_adapter('openrouter-direct'), DirectOpenRouterAdapter)
        self.assertEqual(get_adapter('openai-compatible', Settings(openai_base_url='http://localhost:1/v1')).url,
                         'http://localhost:1/v1')
        with self.assertRaises(ValueError):
            get_adapter('nope')

    def test_capabilities_are_honest(self):
        caps = OpenCodeAdapter().capabilities()
        self.assertEqual({k for k, v in caps.items() if v}, {'wall_time', 'idle_time'})
        for name in ('max_iterations', 'max_tool_calls', 'max_context_tokens', 'max_output_tokens', 'scope'):
            self.assertFalse(caps[name])
        self.assertTrue(all(get_adapter('openrouter-direct').capabilities().values()))

    def test_opencode_command_and_usage_parity(self):
        self.assertEqual(OpenCodeAdapter().command('m', 'p', executable='x', flags=['--pure']),
                         ['x', 'run', '--pure', '--format', 'json', '--model', 'm', '--', 'p'])
        rows = [json.dumps({'type': 'step_finish', 'part': {'cost': 0.5, 'tokens': {
            'input': 10, 'output': 4, 'cache': {'read': 7, 'write': 3}}}}), 'noise']
        adapter = OpenCodeAdapter()
        self.assertEqual(adapter.normalize_usage(rows), parse_usage_events(rows, include_cache=True))
        self.assertEqual(adapter.normalize_usage(rows)['input_tokens'], 20)
        self.assertEqual(adapter.normalize_usage(['x']), {'input_tokens': None, 'output_tokens': None, 'cost_usd': None,
                                                           'cached_input_tokens': None, 'cache_creation_tokens': None})

    def test_events_normalize_errors(self):
        line = json.dumps({'type': 'error', 'error': {'name': 'APIError', 'data': {'statusCode': 429}}})
        event = OpenCodeAdapter().events(line)
        self.assertEqual((event.type, event.status), ('error', 429))
        self.assertIsNone(OpenCodeAdapter().events('plain'))

    def test_direct_usage_separates_uncached_input(self):
        line = json.dumps({'type': 'step_finish', 'part': {'tokens': {'input': 60, 'output': 10, 'cache': {'read': 40}}}})
        usage = get_adapter('openrouter-direct').normalize_usage([line])
        self.assertEqual((usage['input_tokens'], usage['uncached_input_tokens'], usage['cached_input_tokens']), (100, 60, 40))
        self.assertIsNone(get_adapter('openrouter-direct').normalize_usage([])['uncached_input_tokens'])

    def test_openai_compatible_refuses_non_loopback_http(self):
        self.assertFalse(OpenAICompatibleAdapter('http://example.com/v1').probe({}).available)
        self.assertFalse(OpenAICompatibleAdapter('ftp://127.0.0.1/v1').probe({}).available)
        self.assertTrue(OpenAICompatibleAdapter('http://127.0.0.1:11434/v1').probe({}).available)
        self.assertTrue(OpenAICompatibleAdapter('https://example.com/v1').probe({}).available)
        self.assertTrue(OpenAICompatibleAdapter().probe({}).available)

    def test_openrouter_direct_needs_a_key(self):
        with patch.object(adapters, '_key', return_value=None):
            self.assertFalse(DirectOpenRouterAdapter().probe({}).available)
            self.assertTrue(DirectOpenRouterAdapter().probe({'OPENROUTER_API_KEY': KEY}).available)

    def test_settings_limits_and_harnesses(self):
        self.assertEqual(worker_limits(None)['max_iterations'], 12)
        for bad in ({'max_iterations': 0}, {'bogus': 1}, {'max_tool_calls': 'x'}):
            with self.assertRaises(ValueError):
                Settings(worker_limits=bad)
        self.assertEqual(Settings(worker_limits={'wall_seconds': 60}).worker_limits['wall_seconds'], 60)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 's.json'
            path.write_text(json.dumps({'worker_harnesses': ['openai-compatible'], 'unknown_key': 1}))
            self.assertEqual(Settings.load(path).worker_harnesses, ['openai-compatible'])


class DirectWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def run_worker(self, server, *, scope=(), limits=None, key=KEY):
        env = {k: v for k, v in os.environ.items() if k != 'OPENROUTER_API_KEY'}
        env.update(PYTHONPATH=str(ROOT), PYTHONIOENCODING='utf-8')
        if key:
            env['OPENROUTER_API_KEY'] = key
        argv = [sys.executable, '-m', 'agentforge.direct_worker', '--model', 'm', '--base-url', server.url,
                '--limits', json.dumps(limits or {}), '--prompt', 'do it']
        for entry in scope:
            argv += ['--scope', entry]
        done = subprocess.run(argv, cwd=self.work, env=env, capture_output=True, text=True, encoding='utf-8', timeout=60)
        return done.returncode, [json.loads(line) for line in done.stdout.splitlines()], done.stdout + done.stderr

    def serve(self, script, **kw):
        server = FakeServer(script, **kw)
        self.addCleanup(server.close)
        return server

    def test_write_inside_scope(self):
        server = self.serve([reply(calls=[call('write_file', path='out.txt', content='hello')]), reply('all done')])
        code, events, raw = self.run_worker(server, scope=['out.txt'], limits={'max_output_tokens': 321})
        self.assertEqual(code, 0)
        self.assertEqual((self.work / 'out.txt').read_text(), 'hello')
        self.assertEqual(server.requests[0]['body']['max_tokens'], 321)
        self.assertEqual(server.requests[0]['auth'], 'Bearer ' + KEY)
        finish = [e for e in events if e['type'] == 'step_finish'][0]['part']
        self.assertEqual(finish['tokens'], {'input': 60, 'output': 10, 'cache': {'read': 40}})
        self.assertEqual({e['type'] for e in events} >= {'step_start', 'text', 'tool_use', 'tool_result', 'step_finish'}, True)
        self.assertNotIn(KEY, raw)

    def test_missing_cached_usage_stays_absent(self):
        server = self.serve([reply('ok', usage={'prompt_tokens': 7, 'completion_tokens': 2})])
        _, events, _ = self.run_worker(server)
        self.assertEqual([e for e in events if e['type'] == 'step_finish'][0]['part']['tokens'], {'input': 7, 'output': 2})

    def test_out_of_scope_write_is_denied(self):
        server = self.serve([reply(calls=[call('write_file', path='other.txt', content='x')]), reply('could not write')])
        code, events, _ = self.run_worker(server, scope=['out.txt'])
        self.assertEqual(code, 0)
        self.assertFalse((self.work / 'other.txt').exists())
        self.assertIn('denied: out of scope', [e for e in events if e['type'] == 'tool_result'][0]['part']['output'])

    def test_escapes_are_denied(self):
        box = direct_worker.Sandbox(self.work, [])
        for path in ('../x', 'a/../../x', str(self.work / 'abs.txt'), '/etc/x', '.git/config', 'sub/.agentforge/x', 'C:\\x'):
            self.assertTrue(box.run('write_file', {'path': path, 'content': 'x'}).startswith('denied: out of scope'), path)
            self.assertTrue(box.run('read_file', {'path': path}).startswith('denied: out of scope'), path)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_symlink_escape_is_denied(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        (Path(outside.name) / 'secret.txt').write_text('s')
        try:
            os.symlink(outside.name, self.work / 'link', target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('symlinks unavailable')
        box = direct_worker.Sandbox(self.work, [])
        self.assertTrue(box.run('read_file', {'path': 'link/secret.txt'}).startswith('denied'))
        self.assertTrue(box.run('write_file', {'path': 'link/new.txt', 'content': 'x'}).startswith('denied'))
        self.assertFalse((Path(outside.name) / 'new.txt').exists())

    def test_read_dedup_truncation_and_search(self):
        (self.work / 'big.txt').write_text('needle\n' + 'x' * 20000)
        box = direct_worker.Sandbox(self.work, [])
        first = box.run('read_file', {'path': 'big.txt'})
        self.assertIn('[truncated', first)
        self.assertIn('unchanged', box.run('read_file', {'path': 'big.txt'}))
        self.assertIn('big.txt:1: needle', box.run('search', {'text': 'needle'}))
        (self.work / '.env').write_text('needle')
        self.assertNotIn('.env', box.run('search', {'text': 'needle', 'path': '.'}))

    def test_empty_scope_caps_files_written(self):
        box = direct_worker.Sandbox(self.work, [])
        for i in range(direct_worker.MAX_FILES_WRITTEN):
            self.assertTrue(box.run('write_file', {'path': f'f{i}.txt', 'content': 'x'}).startswith('wrote'))
        self.assertIn('too many files', box.run('write_file', {'path': 'extra.txt', 'content': 'x'}))

    def test_trim_drops_oldest_tool_results_first(self):
        messages = [{'role': 'system', 'content': 's'}, {'role': 'tool', 'content': 'a' * 4000},
                    {'role': 'tool', 'content': 'b' * 4000}]
        self.assertTrue(direct_worker.trim_context(messages, 1200))
        self.assertEqual((messages[1]['content'], messages[2]['content'][:1]), ('[dropped]', 'b'))
        self.assertFalse(direct_worker.trim_context([{'role': 'user', 'content': 'u' * 9000}], 100))

    def test_max_iterations(self):
        server = self.serve([reply(calls=[call('list_dir', path='.')])], repeat_last=True)
        code, events, _ = self.run_worker(server, limits={'max_iterations': 2})
        self.assertEqual(code, direct_worker.EXIT_LIMIT)
        self.assertEqual(len(server.requests), 2)
        self.assertIn('max_iterations', events[-1]['error']['message'])

    def test_max_tool_calls(self):
        server = self.serve([reply(calls=[call('list_dir', path='.'), call('list_dir', path='.')])])
        code, events, _ = self.run_worker(server, limits={'max_tool_calls': 1})
        self.assertEqual(code, direct_worker.EXIT_LIMIT)
        self.assertIn('max_tool_calls', events[-1]['error']['message'])

    def test_http_429_is_classifiable_and_key_is_redacted(self):
        server = self.serve([(429, f'rate limited for {KEY}')])
        code, events, raw = self.run_worker(server)
        self.assertNotEqual(code, 0)
        error = events[-1]
        self.assertEqual(error['type'], 'error')
        self.assertEqual(error['error']['data']['statusCode'], 429)
        self.assertNotIn(KEY, raw)
        failure = classify_failure(code, json.dumps(error))
        self.assertIs(failure.category, Category.MODEL_RATE_LIMIT)

    def test_no_final_message_is_not_success(self):
        server = self.serve([reply(None)])
        self.assertNotEqual(self.run_worker(server)[0], 0)

    def test_local_endpoint_needs_no_key(self):
        server = self.serve([reply('ok')])
        code, _, _ = self.run_worker(server, key=None)
        self.assertEqual((code, server.requests[0]['auth']), (0, None))


class ContextBuilderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git = ['git', '-C', str(self.repo), '-c', 'user.name=t', '-c', 'user.email=t@t']
        subprocess.run([*git, 'init', '-q'], check=True)
        (self.repo / 'small.py').write_text('def alpha():\n    return 1\n')
        (self.repo / 'big.py').write_text(''.join(f'line{i} filler\n' for i in range(400)) + 'def target_function():\n    pass\n')
        (self.repo / 'secrets.json').write_text('{"a": 1}')
        (self.repo / 'leaky.py').write_text('password = "hunter2hunter2"\n')
        (self.repo / 'bin.dat').write_bytes(b'\x00\x01\x02')
        subprocess.run([*git, 'add', '.'], check=True)
        subprocess.run([*git, 'commit', '-qm', 'i'], check=True)
        self.base = subprocess.run([*git, 'rev-parse', 'HEAD'], capture_output=True, text=True).stdout.strip()
        self.files = ['small.py', 'big.py', 'secrets.json', 'leaky.py', 'bin.dat', 'newfile.py']
        self.task = {'id': 't1', 'title': 'Fix target', 'prompt': 'Change target_function to return 2', 'context': 'ctx',
                     'files_json': json.dumps(self.files), 'tests_json': json.dumps(['tests.test_x'])}

    def build(self, builder=None, **kw):
        builder = builder or ContextBuilder(self.repo)
        args = dict(base=self.base, capabilities=OpenCodeAdapter().capabilities(), limits=worker_limits(None))
        return builder.build(self.task, **{**args, **kw})

    def test_deterministic_and_complete(self):
        text = self.build()
        self.assertEqual(text, self.build())
        self.assertTrue(text.startswith('You are an independent coding worker.'))
        self.assertIn('Task: Change target_function', text)
        self.assertIn('tests.test_x', text)
        self.assertIn('1: def alpha():', text)
        self.assertIn('target_function', text.split('--- big.py')[1])
        self.assertLess(len(text), 12000)

    def test_skips_secret_binary_and_missing_files(self):
        text = self.build()
        for name in ('secrets.json', 'leaky.py', 'bin.dat', 'newfile.py'):
            self.assertNotIn('--- ' + name, text)
        self.assertNotIn('hunter2', text)

    def test_large_file_is_excerpted_around_matches(self):
        text = self.build(ContextBuilder(self.repo, file_chars=600))
        part = text.split('--- big.py')[1]
        self.assertIn('[excerpt of 402 lines]', part)
        self.assertIn('401: def target_function', part)

    def test_total_cap_has_visible_marker(self):
        text = self.build(ContextBuilder(self.repo, max_chars=900))
        self.assertLessEqual(len(text), 900)
        self.assertTrue(text.endswith(MARKER))

    def test_history_and_unsupported_limits(self):
        attempts = [{'number': 1, 'model': 'openrouter/a:free', 'category': 'transient', 'error': 'boom\nline2'}]
        text = self.build(attempts=attempts)
        self.assertIn('attempt 1 on openrouter/a:free: transient (boom line2)', text)
        self.assertIn('Not enforced by this harness', text)
        self.assertIn('model turns', text.split('Not enforced by this harness')[1])
        direct = self.build(capabilities=get_adapter('openrouter-direct').capabilities())
        self.assertNotIn('Not enforced by this harness', direct)
        self.assertIn('max_iterations=12', direct)

    def test_dependencies_listed_with_changed_files(self):
        store = Store(self.repo / 'state.sqlite3')
        dep = store.add_task('Dep title', 'p')
        main = store.add_task('Main', 'p', depends_on=[dep])
        store.record_acceptance(dep, {'changed': ['src/a.py']})
        self.task['id'] = main
        text = self.build(ContextBuilder(self.repo, store))
        self.assertIn(f'- {dep} Dep title', text)
        self.assertIn('changed src/a.py', text)


class DirectHarnessFlowTests(FlowBase):
    def run_direct(self, script, **settings):
        server = FakeServer(script, repeat_last=True)
        self.addCleanup(server.close)
        for target in (patch.object(DirectOpenRouterAdapter, 'url', server.url), patch.object(adapters, '_key', lambda: KEY),
                       patch.object(orchestrator, 'read_key', lambda: KEY)):
            target.start()
            self.addCleanup(target.stop)
        agent, task, row = self.run_one('t', worker_harnesses=('openrouter-direct',), worker_models=(M1,), **settings)
        return server, agent, task, row

    def test_openrouter_direct_end_to_end(self):
        server, agent, task, row = self.run_direct([reply(calls=[call('write_file', path='out.txt', content='hi')]), reply('done')])
        self.assertEqual(row['status'], 'completed', row['error'])
        self.assertEqual([a['harness'] for a in row['attempts']], ['openrouter-direct'])
        self.assertEqual((Path(row['worktree']) / 'out.txt').read_text(), 'hi')
        self.assertIn('out.txt', agent.store.acceptance(task)['changed'])
        self.assertEqual(server.requests[0]['body']['model'], 'm1:free')
        self.assertIn('Harness openrouter-direct', ' '.join(l['message'] for l in agent.store.logs(task)))
        self.assertGreater(row['input_tokens'], 0)

    def test_direct_429_rotates_via_recovery(self):
        server, agent, task, row = self.run_direct([(429, 'rate limit')], worker_fallbacks=())
        self.assertEqual(row['attempts'][0]['category'], 'model_rate_limit')

    def test_unknown_harness_is_one_fatal_handoff(self):
        agent, task, row = self.run_one('t', worker_harnesses=('bogus',))
        self.assertEqual(row['status'], 'recovery_exhausted')
        self.assertEqual(row['error_category'], 'config_fatal')
        self.assertIn('unknown worker harness', row['error'])
        self.assertEqual(row['attempts'], [])
        self.assertEqual(self.launches(), [])

    def test_unavailable_harness_is_fatal(self):
        with patch.object(adapters, '_key', lambda: None):
            _, _, row = self.run_one('t', worker_harnesses=('openrouter-direct',), worker_models=(M1,))
        self.assertEqual(row['error_category'], 'config_fatal')
        self.assertIn('unavailable', row['error'])

    def test_openai_compatible_needs_configured_model(self):
        _, _, row = self.run_one('t', worker_harnesses=('openai-compatible',))
        self.assertEqual(row['error_category'], 'config_fatal')


if __name__ == '__main__':
    unittest.main()
