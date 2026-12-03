import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge.claude_code import auth_status
from agentforge.db import Store
from agentforge.runner import Run
from agentforge.coordinators import ClaudeAdapter, CoordinatorOptions


class ClaudeCodeTests(unittest.TestCase):
    def test_claude_session_records_mcp_result_usage_and_identity(self):
        events = [
            {'type':'system','subtype':'init','model':'claude-fixture',
             'mcp_servers':[{'name':'agentforge','status':'connected'}]},
            {'type':'assistant','message':{'content':[
                {'type':'tool_use','id':'tool1','name':'mcp__agentforge__agentforge_status'},
            ]}},
            {'type':'user','message':{'content':[{'type':'tool_result','tool_use_id':'tool1'}]}},
            {'type':'result','subtype':'success','result':'Fixture result','is_error':False,
             'total_cost_usd':0.01,'num_turns':2,
             'usage':{'input_tokens':10,'output_tokens':3,'cache_read_input_tokens':4}},
        ]
        self.check_session(events,'completed')

    def test_error_result_fails_even_if_cli_exit_is_zero(self):
        self.check_session([{'type':'result','subtype':'error_during_execution','is_error':True,
                             'errors':['Local fixture failure']}],'failed')

    def check_session(self, events, expected):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = Store(root/'state.sqlite3')
            run = Run(store)
            run.coordinator = 'claude'
            run.id = store.begin_run('Test','claude')
            process = SimpleNamespace(stdin=io.StringIO(),stdout=io.StringIO('\n'.join(map(json.dumps,events))),
                                      wait=lambda:0)

            def launch(command, **options):
                config = Path(command[command.index('--mcp-config')+1])
                mcp = json.loads(config.read_text())['mcpServers']['agentforge']
                self.assertEqual(mcp['env']['AGENTFORGE_RUN_ID'],run.id)
                self.assertEqual(mcp['env']['AGENTFORGE_PROJECT'],str(root))
                self.assertIn('--strict-mcp-config',command)
                self.assertIn('acceptEdits',command)
                self.assertNotIn('--dangerously-skip-permissions',command)
                return process

            with patch('agentforge.coordinators.claude_code.auth_status',return_value=(True,'claude.ai')), \
                 patch('agentforge.runner.ProcessTree.launch',side_effect=launch):
                run._run('claude',root,'Local fixture')
            row = store.runs()[0]
            self.assertEqual(row['coordinator'],'claude')
            self.assertEqual(row['state'],expected)
            if expected == 'completed':
                self.assertEqual(row['result'],'Fixture result')
                self.assertEqual(row['usage']['cached_input_tokens'],4)
                self.assertEqual(row['usage']['cost_usd'],0.01)
                self.assertEqual(row['model'],'claude-fixture')
                self.assertEqual(row['auth_method'],'claude.ai')
                self.assertEqual(store.coordinator_analytics()[0]['turns'],2)
                self.assertEqual(store.overview()['coordinator'][0]['coordinator'],'claude')
                self.assertTrue(any(event['source']=='mcp' for event in store.events(run_id=run.id)))

    def test_auth_status_requires_confirmed_login(self):
        for data,expected in [('{"loggedIn":true,"authMethod":"claude.ai"}',True),
                              ('{"loggedIn":true,"authMethod":"api_key"}',False),
                              ('{"loggedIn":false}',False),('unknown',False)]:
            with patch('agentforge.claude_code.subprocess.run',return_value=SimpleNamespace(returncode=0,stdout=data)):
                self.assertEqual(auth_status('claude')[0],expected)

    def test_paid_api_requires_opt_in_and_account_environment_ignores_key(self):
        adapter = ClaudeAdapter()
        with self.assertRaises(ValueError):
            CoordinatorOptions.read('claude',{'auth':'api'})
        with self.assertRaises(ValueError):
            CoordinatorOptions.read('claude',{'model':'sk-ant-secret'})
        env = {'ANTHROPIC_API_KEY':'fixture-secret','ANTHROPIC_BASE_URL':'https://example.test',
               'CLAUDE_CODE_USE_BEDROCK':'1'}
        account = adapter.environment(env,CoordinatorOptions())
        self.assertNotIn('ANTHROPIC_API_KEY',account)
        self.assertNotIn('CLAUDE_CODE_USE_BEDROCK',account)
        paid = CoordinatorOptions.read('claude',{'auth':'api','api_approved':True,'model':'claude-fixture','effort':'low'})
        explicit = adapter.environment(env,paid)
        self.assertEqual(explicit['ANTHROPIC_API_KEY'],'fixture-secret')
        self.assertEqual(explicit['ANTHROPIC_BASE_URL'],'https://api.anthropic.com')
