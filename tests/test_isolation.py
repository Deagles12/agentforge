import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentforge import isolation
from agentforge.config import Settings, worker_environment
from agentforge.direct_worker import Sandbox
from agentforge.orchestrator import AgentForge
from agentforge.recovery import Category
from agentforge.validation import validation_environment

SECRETS = {'OPENROUTER_API_KEY': 'sk-or-v1-aaaaaaaaaaaaaaaaaaaaaaaa', 'GITHUB_TOKEN': 'ghp_aaaaaaaaaaaaaaaaaaaaaaaaaaaa',
           'ANTHROPIC_API_KEY': 'sk-ant-bbbbbbbbbbbbbbbbbbbb', 'AWS_SECRET_ACCESS_KEY': 'cccccccccccccccccccc',
           'MY_SERVICE_TOKEN': 'dddddddddddddddd', 'DB_PASSWORD': 'eeeeeeeeeeeeeeee', 'NPM_TOKEN': 'ffffffffffffffff',
           'GIT_ASKPASS': 'evil', 'GIT_DIR': 'C:/elsewhere'}


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), *args], capture_output=True, text=True, check=True).stdout.strip()


def make_repo(folder) -> Path:
    repo = Path(folder) / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-q', '--allow-empty', '-m', 'i')
    return repo


def junction(link: Path, target: Path) -> None:
    if os.name != 'nt':
        raise unittest.SkipTest('junctions exist only on Windows')
    result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], capture_output=True, text=True)
    if result.returncode:
        raise unittest.SkipTest('mklink /J unavailable: ' + result.stdout + result.stderr)


def symlink(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        raise unittest.SkipTest(f'symlinks need privileges here: {exc}')


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / 'wt'
        self.outside = Path(self.tmp.name).resolve() / 'outside'
        self.root.mkdir()
        self.outside.mkdir()
        (self.outside / 'secret.txt').write_text('TOPSECRET')
        self.addCleanup(self.tmp.cleanup)

    def test_junction_is_a_link_and_escape_is_found(self):
        junction(self.root / 'j', self.outside)
        self.assertTrue(isolation.is_link(self.root / 'j'))
        self.assertEqual(isolation.escaping_links(self.root), ['j'])

    def test_symlink_escape_is_found(self):
        symlink(self.root / 's', self.outside / 'secret.txt')
        self.assertEqual(isolation.escaping_links(self.root), ['s'])

    def test_link_inside_the_tree_is_not_an_escape(self):
        (self.root / 'real').mkdir()
        junction(self.root / 'j', self.root / 'real')
        self.assertEqual(isolation.escaping_links(self.root), [])

    def test_worktree_that_is_itself_a_junction_is_refused(self):
        junction(Path(self.tmp.name) / 'alias', self.root)
        self.assertIn('symlink or junction', isolation.workspace_problem(Path(self.tmp.name) / 'alias'))

    def test_home_and_drive_root_are_refused(self):
        self.assertIsNotNone(isolation.workspace_problem(Path.home()))
        self.assertIsNotNone(isolation.workspace_problem(Path.home().parent))
        self.assertIsNotNone(isolation.workspace_problem(Path(Path.home().anchor)))
        self.assertIsNone(isolation.workspace_problem(self.root))


class GitHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = make_repo(self.tmp.name)

    def test_git_env_drops_inherited_git_state_and_disables_user_config(self):
        env = isolation.git_env({'PATH': 'x', **{k: v for k, v in SECRETS.items() if k.startswith('GIT_')}})
        self.assertNotEqual(env.get('GIT_ASKPASS'), 'evil')
        self.assertNotIn('GIT_DIR', env)
        self.assertEqual(env['GIT_CONFIG_GLOBAL'], os.devnull)
        self.assertEqual(env['GIT_CONFIG_NOSYSTEM'], '1')
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['GIT_CONFIG_VALUE_0'], os.devnull)

    def test_hooks_do_not_run_for_hardened_git_but_do_for_plain_git(self):
        hook = self.repo / '.git' / 'hooks' / 'post-checkout'
        hook.write_text('#!/bin/sh\necho ran >> "$(dirname "$0")/marker"\n', newline='\n')
        marker = hook.parent / 'marker'
        plain = subprocess.run(['git', '-C', str(self.repo), 'worktree', 'add', '-q', str(Path(self.tmp.name) / 'plain')],
                               capture_output=True, text=True)
        if not marker.exists():
            self.skipTest('git hooks do not run on this host, so the control case proves nothing')
        marker.unlink()
        done = isolation.git_run(self.repo, 'worktree', 'add', '-q', str(Path(self.tmp.name) / 'hard'), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(marker.exists(), 'post-checkout hook ran under hardened git')

    def test_unsafe_config_keys_are_reported(self):
        self.assertEqual(isolation.unsafe_git_config(self.repo), [])
        for key, value in (('core.hooksPath', 'hooks'), ('alias.x', '!calc'), ('credential.helper', 'store'),
                           ('core.fsmonitor', 'true'), ('filter.l.smudge', 'cmd'), ('core.sshCommand', 'evil'),
                           ('extensions.worktreeConfig', 'true')):
            git(self.repo, 'config', '--local', key, value)
        found = {key.casefold() for key in isolation.unsafe_git_config(self.repo)}
        self.assertEqual(found, {'core.hookspath', 'alias.x', 'credential.helper', 'core.fsmonitor', 'filter.l.smudge',
                                 'core.sshcommand'})

    def test_fsmonitor_false_and_worktree_extension_are_allowed(self):
        git(self.repo, 'config', '--local', 'core.fsmonitor', 'false')
        git(self.repo, 'config', '--local', 'extensions.worktreeConfig', 'true')
        self.assertEqual(isolation.unsafe_git_config(self.repo), [])

    def test_worktree_creation_refuses_a_repo_with_code_executing_config(self):
        git(self.repo, 'config', '--local', 'core.hooksPath', 'x')
        forge = AgentForge(self.repo)
        base = git(self.repo, 'rev-parse', 'HEAD')
        with mock.patch('agentforge.orchestrator.time.sleep'), self.assertRaisesRegex(RuntimeError, 'Workspace refused'):
            forge._create_worktree('t', forge.worktrees / 't', base)
        self.assertFalse((forge.worktrees / 't').exists())

    def test_post_run_scope_check_flags_a_new_junction_and_a_config_change(self):
        forge = AgentForge(self.repo)
        base = git(self.repo, 'rev-parse', 'HEAD')
        wt = forge.worktrees / 't'
        forge._create_worktree('t', wt, base)
        self.assertIsNone(isolation.worktree_problem(wt))
        task = {'id': 'x'}
        with mock.patch.object(forge, '_cancel_requested', return_value=False):
            git(wt, 'config', '--local', 'alias.pwn', '!calc')
            failure = forge._failure(task, 'exit', 0, [], None, wt, base)
            self.assertIs(failure.category, Category.INVALID_RESULT)
            self.assertIn('alias.pwn', failure.detail)
            git(wt, 'config', '--local', '--unset', 'alias.pwn')
            outside = Path(self.tmp.name) / 'outside'
            outside.mkdir()
            junction(wt / 'jx', outside)
            failure = forge._failure(task, 'exit', 0, [], None, wt, base)
            self.assertIs(failure.category, Category.INVALID_RESULT)
            self.assertIn('jx', failure.detail)


class EnvironmentTests(unittest.TestCase):
    def test_no_tokens_or_keys_reach_worker_or_validation_env(self):
        with mock.patch.dict(os.environ, SECRETS):
            for env in (worker_environment(), validation_environment(), worker_environment(Path(tempfile.gettempdir()) / 'afhome-test')):
                text = json.dumps(env)
                for name, value in SECRETS.items():
                    self.assertNotIn(value, text, name)
                self.assertFalse([k for k in env if k.upper().endswith(('_KEY', '_TOKEN', '_PASSWORD', '_SECRET_ACCESS_KEY'))])
        self.assertTrue(any(k.casefold() == 'path' for k in worker_environment()))

    def test_scratch_home_replaces_profile_credential_stores(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
                os.environ, {'USERPROFILE': 'C:/Users/real', 'APPDATA': 'C:/Users/real/AppData/Roaming', 'CODEX_HOME': 'C:/codex',
                             'OPENCODE_CONFIG': 'C:/oc'}):
            real = worker_environment()
            self.assertEqual(real.get('USERPROFILE'), 'C:/Users/real')  # opencode harness keeps its profile: documented gap
            home = Path(folder) / 'h'
            env = worker_environment(home)
            self.assertEqual(Path(env['USERPROFILE']), home)
            self.assertEqual(Path(env['HOME']), home)
            self.assertTrue(Path(env['APPDATA']).is_relative_to(home))
            self.assertNotIn('CODEX_HOME', env)
            self.assertNotIn('OPENCODE_CONFIG', env)
            self.assertEqual(env['GIT_CONFIG_GLOBAL'], os.devnull)


class SettingsAndReportTests(unittest.TestCase):
    def test_worker_isolation_validation_and_roundtrip(self):
        self.assertEqual(Settings().worker_isolation, 'best_effort')
        with self.assertRaises(ValueError):
            Settings(worker_isolation='sandboxed')
        with self.assertRaises(ValueError):
            Settings(access_mode='root')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 's.json'
            Settings(worker_isolation='strict').save(path)
            self.assertEqual(Settings.load(path).worker_isolation, 'strict')

    def test_strict_refuses_host_execution_it_cannot_isolate(self):
        best, strict = Settings(), Settings(worker_isolation='strict')
        self.assertIsNone(isolation.blocker(best, 'worker'))
        self.assertIsNone(isolation.blocker(best, 'validation'))
        self.assertTrue(isolation.blocker(strict, 'worker').startswith('isolation_unavailable'))
        self.assertTrue(isolation.blocker(strict, 'validation', confined=True).startswith('isolation_unavailable'))
        self.assertIsNone(isolation.blocker(strict, 'worker', confined=True))
        bad = Settings()
        bad.access_mode = 'root'
        self.assertTrue(isolation.blocker(bad, 'validation').startswith('access_mode_not_allowed'))

    def test_report_is_honest(self):
        for kwargs in ({}, {'confined_tools': True, 'home_scrubbed': True, 'validation': True}):
            report = isolation.isolation_report('best_effort', **kwargs)
            self.assertIs(report['os_sandbox'], False)
            self.assertTrue(any('no OS-level' in item for item in report['not_enforced']))
            self.assertNotIn('sandboxed', json.dumps(report).casefold())
            json.dumps(report)
        self.assertTrue(any('not confined' in i for i in isolation.isolation_report()['not_enforced']))
        self.assertFalse(any('not confined' in i for i in isolation.isolation_report(confined_tools=True)['not_enforced']))


class SandboxPathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name).resolve()
        self.root, self.outside = base / 'wt', base / 'outside'
        (self.root / 'src').mkdir(parents=True)
        (self.root / '.git').mkdir()
        (self.root / '.git' / 'config').write_text('GITSECRET')
        (self.root / 'src' / 'a.py').write_text('print(1)')
        self.outside.mkdir()
        (self.outside / 'secret.txt').write_text('TOPSECRET')
        self.box = Sandbox(self.root, ['src/'])

    def read(self, path):
        return self.box.run('read_file', {'path': path})

    def test_traversal_and_absolute_paths_are_denied(self):
        outside = str(self.outside / 'secret.txt')
        for path in ('../outside/secret.txt', 'src/../../outside/secret.txt', '..\\outside\\secret.txt', outside,
                     outside.replace('\\', '/'), '/etc/passwd', '\\Windows\\win.ini', 'C:win.ini', 'C:\\Windows\\win.ini',
                     'src/a.py:stream', '\\\\?\\' + outside, '\\\\localhost\\c$\\Windows'):
            result = self.read(path)
            self.assertTrue(result.startswith('denied'), (path, result))
        self.assertEqual(self.read('src/a.py'), 'print(1)')
        self.assertEqual(self.read('./src//a.py'), 'print(1)')

    def test_git_internals_in_every_spelling_are_denied(self):
        for path in ('.git/config', '.GIT/config', '.Git\\config', '.git./config', '.git /config', 'src/../.git/config'):
            result = self.read(path)
            self.assertNotIn('GITSECRET', result, path)
            self.assertTrue(result.startswith('denied'), (path, result))
        self.assertNotIn('GITSECRET', self.read('GIT~1/config'))  # 8.3 alias of .git, when the volume has short names
        self.assertTrue(self.box.run('write_file', {'path': '.git/hooks/pre-commit', 'content': 'x'}).startswith('denied'))
        self.assertNotIn('.git', self.box.run('list_dir', {'path': '.'}))

    def test_windows_device_names_are_denied(self):
        for path in ('NUL', 'con.txt', 'src/AUX', 'COM1', 'lpt1.log'):
            self.assertTrue(self.read(path).startswith('denied'), path)

    def test_write_scope_uses_the_real_case_and_blocks_other_paths(self):
        self.assertTrue(self.box.run('write_file', {'path': 'other.txt', 'content': 'x'}).startswith('denied'))
        self.assertTrue(self.box.run('write_file', {'path': 'Other/x.txt', 'content': 'x'}).startswith('denied'))
        self.assertTrue(self.box.run('write_file', {'path': '../outside/new.txt', 'content': 'x'}).startswith('denied'))
        self.assertFalse((self.outside / 'new.txt').exists())
        if os.name == 'nt':
            self.assertTrue(self.box.run('write_file', {'path': 'SRC/b.py', 'content': 'x'}).startswith('wrote src/b.py'))

    def test_junction_is_not_followed(self):
        junction(self.root / 'j', self.outside)
        self.assertTrue(self.read('j/secret.txt').startswith('denied'))
        self.assertTrue(self.box.run('list_dir', {'path': 'j'}).startswith('denied'))
        self.assertTrue(self.box.run('write_file', {'path': 'src/../j/x.txt', 'content': 'x'}).startswith('denied'))
        self.assertTrue(self.box.run('write_file', {'path': 'j/x.txt', 'content': 'x'}).startswith('denied'))
        self.assertFalse((self.outside / 'x.txt').exists())
        self.assertNotIn('TOPSECRET', self.box.run('search', {'text': 'TOPSECRET', 'path': '.'}))

    def test_symlink_is_not_followed(self):
        symlink(self.root / 'src' / 'link.txt', self.outside / 'secret.txt')
        self.assertTrue(self.read('src/link.txt').startswith('denied'))
        self.assertTrue(self.box.run('write_file', {'path': 'src/link.txt', 'content': 'pwn'}).startswith('denied'))
        self.assertEqual((self.outside / 'secret.txt').read_text(), 'TOPSECRET')
        self.assertNotIn('TOPSECRET', self.box.run('search', {'text': 'TOPSECRET', 'path': '.'}))

    def test_write_through_a_hardlink_is_denied(self):
        try:
            os.link(self.outside / 'secret.txt', self.root / 'src' / 'hard.txt')
        except OSError as exc:
            self.skipTest(f'hard links unavailable: {exc}')
        self.assertTrue(self.box.run('write_file', {'path': 'src/hard.txt', 'content': 'pwn'}).startswith('denied'))
        self.assertEqual((self.outside / 'secret.txt').read_text(), 'TOPSECRET')

    def test_home_and_drive_root_workspaces_are_refused_for_every_tool(self):
        for root in (Path.home(), Path(Path.home().anchor)):
            box = Sandbox(root, [])
            for name, args in (('read_file', {'path': 'x'}), ('list_dir', {'path': '.'}), ('search', {'text': 'a'}),
                               ('write_file', {'path': 'x', 'content': 'x'})):
                self.assertTrue(box.run(name, args).startswith('denied'), (root, name))


if __name__ == '__main__':
    unittest.main()
