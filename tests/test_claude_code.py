import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from agentforge.claude_code import auth_status, consume
from agentforge.db import Store
from agentforge.runner import Run
from agentforge.coordinators import ClaudeAdapter, CoordinatorOptions
from agentforge.coordinators import CodexAdapter
from agentforge.config import Settings, access_directories


class ClaudeCodeTests(unittest.TestCase):
    def test_custom_directories_survive_restart_and_use_cli_permissions(self):
        with tempfile.TemporaryDirectory(prefix='agentforge access ') as folder:
            root = Path(folder).resolve()
            external = root/'external files'
            external.mkdir()
            path = root/'settings.json'
            Settings(openrouter_consent=True,access_mode='custom',access_directories=(str(external),)).save(path)
            settings = Settings.load(path)
            self.assertTrue(settings.openrouter_consent)
            options = CoordinatorOptions(directories=access_directories(settings.access_mode,settings.access_directories))
            for adapter in (CodexAdapter(),ClaudeAdapter()):
                args = adapter.launch_command(adapter.id,root,root/'mcp.json',{},options)
                self.assertEqual(args[args.index('--add-dir')+1],str(external))
                self.assertNotIn('--dangerously-skip-permissions',args)
            self.assertEqual(access_directories('workspace',settings.access_directories),())
            with self.assertRaises(ValueError):
                access_directories('custom',['relative'])
    def test_mcp_failure_includes_provider_detail_in_run_feedback(self):
        run = Run()
        run.coordinator = 'claude'
        calls = {'tool1':'mcp__agentforge__agentforge_models'}
        consume(run,{'type':'user','message':{'content':[{'type':'tool_result','tool_use_id':'tool1',
            'is_error':True,'content':[{'type':'text','text':'OpenCode catalog timed out'}]}]}},calls)
        self.assertIn('OpenCode catalog timed out',run.snapshot()['error'])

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

    def test_cli_alias_and_effort_are_passed_as_arguments(self):
        adapter = ClaudeAdapter()
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)/'mcp.json'
            options = CoordinatorOptions.read('claude',{'model':'opusplan[1m]','effort':'medium'})
            command = adapter.launch_command('claude',Path(folder),config,{},options)
            self.assertEqual(command[command.index('--model')+1],'opusplan[1m]')
            self.assertEqual(command[command.index('--effort')+1],'medium')
            self.assertIn('--include-partial-messages',command)
        models = adapter.account_models('2.1.321 (Claude Code)')
        self.assertIn('fable',[model['id'] for model in models])
        self.assertTrue(all(model['availability']=='unverified' for model in models))
        with self.assertRaises(ValueError):
            CoordinatorOptions.read('claude',{'model':'fable'})

    def test_model_catalog_follows_pagination(self):
        pages = [
            {'data':[{'id':'claude-1','display_name':'First'}],'has_more':True,'last_id':'claude-1'},
            {'data':[{'id':'claude-2','capabilities':{'effort':{'high':{'supported':True}}}}],'has_more':False},
        ]
        with patch('agentforge.coordinators.http.client.HTTPSConnection') as connect:
            conn = connect.return_value
            conn.getresponse.side_effect = [SimpleNamespace(status=200,read=lambda page=page:json.dumps(page)) for page in pages]
            models = ClaudeAdapter().discover_models('fixture')
            self.assertIn('after_id=claude-1',conn.request.call_args.args[1])
        self.assertEqual([model['id'] for model in models],['claude-1','claude-2'])
        self.assertEqual(models[1]['effort'],['high'])

    def test_streaming_deltas_and_final_usage_are_not_counted_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder)/'state.sqlite3')
            run = Run(store)
            run.coordinator = 'claude'
            run.id = store.begin_run('Stream','claude',requested_model='sonnet',effort='low')
            calls = {}
            consume(run,{'type':'stream_event','event':{'type':'message_start','message':{
                'id':'m1','model':'claude-sonnet-fixture','usage':{'input_tokens':10,'cache_read_input_tokens':4}
            }}},calls)
            delta = {'type':'stream_event','event':{'type':'message_delta','usage':{'output_tokens':2}}}
            consume(run,delta,calls)
            consume(run,delta,calls)
            self.assertEqual(store.runs()[0]['usage']['output_tokens'],2)
            consume(run,{'type':'assistant','message':{'id':'m1','usage':{'input_tokens':10,'output_tokens':3}}},calls)
            consume(run,{'type':'result','subtype':'success','usage':{'input_tokens':10,'output_tokens':3,
                         'cache_read_input_tokens':4}},calls)
            points = Store(store.path).usage_series(run_id=run.id)
            self.assertEqual(sum(row.get('input_tokens',0) for row in points),10)
            self.assertEqual(sum(row.get('output_tokens',0) for row in points),3)
            self.assertEqual(sum(row.get('cached_input_tokens',0) for row in points),4)
            self.assertEqual(len([row for row in store.events(run_id=run.id) if row['type']=='usage.snapshot']),4)
