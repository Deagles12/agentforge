import unittest

from agentforge import native
from agentforge.credentials import redact
from agentforge.native import DIRECT_NOTE
from tests import test_policy_entrypoints as policy_tests
from tests.test_web_monitoring import MonitoringBase, StreamTests


class W19Tests(MonitoringBase):
    open = StreamTests.open
    read = staticmethod(StreamTests.read)

    def test_w19_cursor_replay_only_newer_events_no_duplicates(self):
        store = self.dashboard.agent.store
        start = store.event_cursor()
        for n in range(6):
            store.emit('mcp', 'mcp.tool', f'e{n}')
        conn, response = self.open(f'/api/stream?after={start}')
        first, _ = self.read(response, 2)
        conn.close()
        _, response = self.open(f'/api/stream?after={start}', **{'Last-Event-ID': str(first[-1])})
        rest, _ = self.read(response, 4)
        self.assertEqual(first + rest, list(range(start + 1, start + 7)))  # header wins over ?after=

    def test_w19_status_and_history_survive_reconnect_and_project_switch(self):
        other, ostore = self.project('other')
        store = self.dashboard.agent.store
        store.emit('mcp', 'mcp.tool', 'main-1')
        ostore.emit('mcp', 'mcp.tool', 'other-1')
        status, main_state = self.get('/api/status')
        self.assertEqual(status, 200)
        _, response = self.open('/api/stream?after=0')
        seen, _ = self.read(response, store.event_cursor())
        # switch to another project and back: each stream replays its own history, cursors are independent
        _, response = self.open(f'/api/stream?after=0&project={other}')
        other_ids, _ = self.read(response, ostore.event_cursor())
        self.assertEqual(other_ids, list(range(1, ostore.event_cursor() + 1)))
        store.emit('mcp', 'mcp.tool', 'main-2')
        _, response = self.open('/api/stream?after=0', **{'Last-Event-ID': str(seen[-1])})
        self.assertEqual(self.read(response, 1)[0], [seen[-1] + 1])
        self.assertEqual(self.get('/api/status')[1]['tasks'], main_state['tasks'])
        self.assertEqual(self.get(f'/api/status?project={other}')[0], 200)


class W20Tests(policy_tests.PolicyBase):
    def test_w20_direct_mode_starts_nothing_and_needs_no_key(self):
        self.consent()
        self.bind()
        self.global_settings.native_mode = 'direct'
        with self.assertRaisesRegex(ValueError, 'Direct mode'):
            self.call('agentforge_enqueue', title='t', prompt='p')
        with self.assertRaisesRegex(ValueError, 'Direct mode'):
            self.call('agentforge_start')
        rec = self.call('agentforge_recommend', prompt='implement a parser', independent=True)
        self.assertEqual(rec['route'], 'codex')
        self.assertEqual((rec['queue'], rec['note']), ('idle', DIRECT_NOTE))
        status = self.call('agentforge_status')
        self.assertEqual((status['queue'], status['note'], status['tasks']), ('idle', DIRECT_NOTE, []))
        self.assertEqual(self.agent.store.tasks(10), [])
        self.launch.assert_not_called()
        self.discover.assert_not_called()  # no model discovery, no key lookup (read_key patched to raise)


class RedactionTests(unittest.TestCase):
    def test_secret_patterns_are_masked_and_plain_text_is_not(self):
        pem = '-----BEGIN RSA PRIVATE KEY-----\nMIIEabcdef\n-----END RSA PRIVATE KEY-----'
        samples = ['api_key=abcdef123456', 'password: hunter2hunter2', 'client_secret = "x"*9'.replace('"x"*9', 'secretvalue'),
                   'access-token=tok_123456789', 'Authorization: Bearer abcdefghijklmnop12345', 'ghp_' + 'a' * 24,
                   'sk-' + 'b' * 24, 'sk-or-v1-' + 'c' * 24, pem]
        for text in samples:
            out = redact(f'+ before {text} after')
            self.assertIn('[REDACTED KEY]', out, text)
            self.assertNotIn('MIIEabcdef', out)
            for secret in ('abcdef123456', 'hunter2hunter2', 'secretvalue', 'tok_123456789', 'abcdefghijklmnop12345'):
                self.assertNotIn(secret, out)
        plain = 'def password_policy(): return "change the password soon" # api key docs'
        self.assertEqual(redact(plain), plain)

    def test_worktree_diff_output_is_redacted(self):
        self.assertNotIn('abcdef123456', redact('diff\n+api_key=abcdef123456\n'))


class FilesTruncationTests(unittest.TestCase):
    def test_listing_cut_reports_flag_and_total(self):
        import subprocess, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            git = ['git', '-C', folder, '-c', 'user.name=t', '-c', 'user.email=t@t']
            subprocess.run([*git, 'init', '-q'], check=True)
            (root / 'a.txt').write_text('a')
            subprocess.run([*git, 'add', '.'], check=True)
            subprocess.run([*git, 'commit', '-qm', 'i'], check=True)
            for n in range(400):
                (root / f'file_with_a_long_name_{n:04d}_padding_padding_padding.txt').write_text('x')
            _, files, total = native.worktree_diff(root, 'HEAD')
            self.assertEqual(total, 400)
            self.assertLess(len(files.splitlines()), total)
            self.assertLessEqual(len(files), native.FILES_LIMIT)
            self.assertTrue(all(line.endswith('.txt') for line in files.splitlines()))  # no half line
            (root / 'x').mkdir()
            for p in list(root.glob('file_with*'))[10:]:
                p.unlink()
            _, files, total = native.worktree_diff(root, 'HEAD')
            self.assertEqual(len(files.splitlines()), total)


if __name__ == '__main__':
    unittest.main()
