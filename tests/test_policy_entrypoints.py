import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge.cli import main as cli_main
from agentforge.config import Settings
from agentforge.mcp_server import Server
from agentforge.native import NativeGateway
from agentforge.orchestrator import AgentForge
from agentforge.providers import Model

SESSION = 'a'*32


class PolicyBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git = ['git','-C',str(self.root),'-c','user.name=t','-c','user.email=t@t']
        subprocess.run([*git,'init','-q'],check=True)
        (self.root/'a.txt').write_text('a\n')
        subprocess.run([*git,'add','.'],check=True)
        subprocess.run([*git,'commit','-qm','init'],check=True)
        self.global_settings = Settings()
        self.gateway = NativeGateway(SimpleNamespace(agent=SimpleNamespace(settings=self.global_settings)))
        launch = patch('agentforge.orchestrator.launch_worker',side_effect=AssertionError('worker launched'))
        discover = patch('agentforge.native.discover_models',side_effect=AssertionError('models discovered'))
        key = patch('agentforge.credentials.read_key',side_effect=AssertionError('key read'))
        glob = patch('agentforge.policy.load_global',return_value=Settings())
        self.launch, self.discover = launch.start(), discover.start()
        key.start(); glob.start()
        for p in (launch,discover,key,glob):
            self.addCleanup(p.stop)

    def consent(self, value=True):
        Settings(openrouter_consent=value).save(self.root/'.agentforge'/'settings.json')

    def call(self, name, **args):
        return self.gateway.call(SESSION,'codex',name,args)

    def bind(self):
        self.call('agentforge_set_project',path=str(self.root))
        self.agent = self.gateway.sessions[SESSION]
        self.addCleanup(self.stop_agent)

    def stop_agent(self):
        self.agent.stop()
        if self.agent._thread:
            self.agent._thread.join(10)

    def enqueue(self, **extra):
        return self.call('agentforge_enqueue',title='t',prompt='do it',**extra)['task_id']


class ConsentTests(PolicyBase):
    def test_w17_no_project_consent_is_rejected_everywhere(self):
        self.bind()
        with self.assertRaisesRegex(ValueError,'project-consent'):
            self.enqueue()
        with self.assertRaisesRegex(ValueError,'project-consent'):
            self.call('agentforge_start')
        self.assertEqual(self.agent.store.tasks(10),[])
        rec = self.call('agentforge_recommend',prompt='implement a parser',independent=True)
        self.assertEqual(rec['route'],'codex')
        self.assertIn('project-consent',rec['reason'])
        with patch.dict(os.environ,{'AGENTFORGE_PROJECT':str(self.root)}):
            with self.assertRaisesRegex(ValueError,'project-consent'):
                Server().call('agentforge_enqueue',{'title':'t','prompt':'p'})
            with self.assertRaisesRegex(ValueError,'project-consent'):
                Server().call('agentforge_start',{})
            self.assertEqual(Server().call('agentforge_recommend',{'prompt':'implement a parser','independent':True})['route'],'codex')
        argv = ['agentforge','enqueue','t','p','--project',str(self.root)]
        with patch.object(sys,'argv',argv), self.assertRaises(SystemExit) as caught:
            cli_main()
        self.assertIn('project-consent',str(caught.exception))
        self.launch.assert_not_called()
        self.discover.assert_not_called()

    def test_false_or_missing_key_in_settings_file_is_denied(self):
        self.bind()
        path = self.root/'.agentforge'/'settings.json'
        path.write_text(json.dumps({'max_workers':2}))
        with self.assertRaises(ValueError):
            self.enqueue()
        self.consent(False)
        with self.assertRaises(ValueError):
            self.enqueue()

    def test_consent_granted_is_allowed_everywhere(self):
        self.consent()
        self.bind()
        self.assertTrue(self.enqueue())
        with patch.dict(os.environ,{'AGENTFORGE_PROJECT':str(self.root)}):
            server = Server()
            self.assertTrue(server.call('agentforge_enqueue',{'title':'t','prompt':'p'})['task_id'])
        argv = ['agentforge','enqueue','t','p','--project',str(self.root)]
        out = io.StringIO()
        with patch.object(sys,'argv',argv), redirect_stdout(out):
            cli_main()
        self.assertTrue(out.getvalue().strip())

    def test_direct_mode_denies_and_needs_no_openrouter_key(self):
        self.consent()
        self.bind()
        self.global_settings.native_mode = 'direct'
        with self.assertRaisesRegex(ValueError,'Direct mode'):
            self.enqueue()
        rec = self.call('agentforge_recommend',prompt='implement a parser',independent=True)
        self.assertEqual(rec['route'],'codex')
        self.assertIn('Direct mode',rec['reason'])
        self.discover.assert_not_called()

    def test_w22_same_idempotency_key_returns_same_task(self):
        self.consent()
        self.bind()
        first, second = self.enqueue(idempotency_key='k1'), self.enqueue(idempotency_key='k1')
        self.assertEqual(first,second)
        self.assertNotEqual(first,self.enqueue(idempotency_key='k2'))
        self.assertEqual(len(self.agent.store.tasks(10)),2)

    def test_w24_revoking_consent_stops_new_attempts(self):
        self.consent()
        self.bind()
        task = self.enqueue()
        self.assertIsNone(self.agent.delegation_check())
        self.consent(False)
        self.assertIn('project-consent',self.agent.delegation_check())
        models = [Model('openrouter','openrouter/m1:free',True)]
        with patch.object(AgentForge,'_probe',lambda s:(sys.executable,[],models)):
            self.agent.start()
            end = time.time()+20
            while time.time()<end and self.agent.store.task(task)['status']!='recovery_exhausted':
                time.sleep(0.05)
        row = self.agent.store.task(task)
        self.assertEqual(row['status'],'recovery_exhausted')
        self.assertIn('permission',row['fallback_reason'])
        self.assertEqual(row['attempts'],[])
        self.launch.assert_not_called()


class SurfaceTests(PolicyBase):
    def setUp(self):
        super().setUp()
        self.consent()
        self.bind()

    def test_status_exposes_recovery_fields(self):
        task = self.enqueue()
        status = self.call('agentforge_status')
        self.assertEqual(status['recovery_active'],0)
        self.assertEqual(status['coordinator_may_take'],[])
        recovery = status['tasks'][0]['recovery']
        for key in ('status','attempt','attempts_remaining','next_retry_at','fallback_allowed','fallback_reason','error_category','owner'):
            self.assertIn(key,recovery)
        self.agent.store.mark_recovery_exhausted(task,self.agent.store.task(task)['generation'],'no model left')
        status = self.call('agentforge_status')
        self.assertEqual(status['coordinator_may_take'],[task])
        self.assertTrue(status['tasks'][0]['recovery']['fallback_allowed'])

    def test_wait_times_out_quickly_and_is_capped(self):
        task = self.enqueue()
        started = time.monotonic()
        reply = self.call('agentforge_wait',task_ids=[task],timeout_seconds=0.6)
        self.assertTrue(reply['timed_out'])
        self.assertLess(time.monotonic()-started,5)
        self.assertEqual(reply['tasks'][0]['recovery']['status'],'queued')
        with patch('agentforge.native.MAX_WAIT',0.3):
            started = time.monotonic()
            self.assertTrue(self.call('agentforge_wait',timeout_seconds=1000)['timed_out'])
            self.assertLess(time.monotonic()-started,5)

    def test_wait_returns_early_when_a_task_becomes_terminal(self):
        task = self.enqueue()
        threading.Timer(0.4,lambda:self.agent.store.update_task(task,status='completed')).start()
        started = time.monotonic()
        reply = self.call('agentforge_wait',timeout_seconds=20)
        self.assertLess(time.monotonic()-started,10)
        self.assertFalse(reply['timed_out'])
        self.assertEqual(reply['tasks'][0]['status'],'completed')

    def test_cancel_task_cancels_a_queued_task(self):
        task = self.enqueue()
        reply = self.call('agentforge_cancel_task',task_id=task)
        self.assertEqual(reply['status'],'cancelled')
        self.assertEqual(self.agent.store.task(task)['status'],'cancelled')
        self.assertEqual(reply['recovery']['status'],'cancelled')

    def test_w18_result_pages_and_includes_untracked_files(self):
        task = self.enqueue()
        tree = self.agent.worktrees/task
        head = subprocess.run(['git','-C',str(self.root),'rev-parse','HEAD'],capture_output=True,text=True,check=True).stdout.strip()
        subprocess.run(['git','-C',str(self.root),'worktree','add','-q','-b','agentforge/'+task,str(tree),head],check=True)
        (tree/'a.txt').write_text('changed\n'*200)
        (tree/'brand_new.txt').write_text('hello\n')
        self.agent.store.update_task(task,worktree=str(tree),base_commit=head)
        page = self.call('agentforge_result',task_id=task,limit=100)
        self.assertTrue(page['truncated'])
        self.assertEqual(page['next_offset'],100)
        rest = self.call('agentforge_result',task_id=task,offset=100,limit=64000)
        self.assertFalse(rest['truncated'])
        self.assertIsNone(rest['next_offset'])
        self.assertIn('brand_new.txt',page['diff']+rest['diff'])
        self.assertIn('recovery',rest)
        with self.assertRaises(ValueError):
            self.call('agentforge_result',task_id=task,limit=64001)


if __name__ == '__main__':
    unittest.main()
