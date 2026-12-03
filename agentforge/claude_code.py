"""Claude Code CLI adapter for the local coordinator."""
import json
import subprocess
import sys
from pathlib import Path

from .credentials import redact


def auth_status(executable, *, cwd=None, env=None, timeout=12):
    result = subprocess.run([executable,'auth','status'],cwd=cwd,env=env,capture_output=True,
                            encoding='utf-8',errors='replace',timeout=timeout)
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    if result.returncode == 0 and isinstance(data,dict) and data.get('loggedIn') is True:
        method = data.get('authMethod')
        if method in ('claude.ai','oauth_token'):
            return True,method
        return False,'Claude Code використовує API або зовнішнього провайдера. Вибери Anthropic API явно або виконай claude auth login.'
    return False, 'Виконай claude auth login і повтори запуск.'


def command(executable, config_path, env):
    keys = ('PYTHONPATH','AGENTFORGE_PROJECT','AGENTFORGE_OPENROUTER_ONLY','AGENTFORGE_RUN_ID')
    child_env = {key:env[key] for key in keys if key in env}
    child_env.update(ANTHROPIC_API_KEY='',ANTHROPIC_AUTH_TOKEN='')
    server = {'command':sys.executable,'args':['-X','utf8','-m','agentforge.cli','mcp'],'env':child_env}
    Path(config_path).write_text(json.dumps({'mcpServers':{'agentforge':server}}),encoding='utf-8')
    return [executable,'-p','--output-format','stream-json','--verbose','--strict-mcp-config',
            '--mcp-config',str(config_path),'--permission-mode','acceptEdits',
            '--allowedTools','mcp__agentforge__*']


def usage(event):
    data = event.get('usage')
    if not isinstance(data,dict):
        data = {}
    return {key:value for key,value in {
        'input_tokens':data.get('input_tokens'),
        'output_tokens':data.get('output_tokens'),
        'cached_input_tokens':data.get('cache_read_input_tokens'),
        'cache_creation_input_tokens':data.get('cache_creation_input_tokens'),
        'cost_usd':event.get('total_cost_usd'),
    }.items() if type(value) in (int,float) and value >= 0} or None


def consume(run, event, tool_calls):
    kind = event.get('type')
    if kind=='system' and event.get('subtype')=='init':
        if isinstance(event.get('model'),str):
            run.model = event['model']
        for server in event.get('mcp_servers') or []:
            if server.get('name')=='agentforge':
                status = server.get('status')
                run.mcp_state = 'connected' if status=='connected' else 'error' if status in ('failed','disabled','needs-auth') else 'pending'
                run.note(f'MCP AgentForge: {status}','mcp','error' if run.mcp_state=='error' else 'info','mcp.connection')
    if kind in ('assistant','user'):
        message = event.get('message') or {}
        for block in message.get('content') or []:
            if not isinstance(block,dict):
                continue
            name = block.get('name','')
            if block.get('type') == 'text' and kind == 'assistant':
                run.note(block.get('text',''))
            elif block.get('type') == 'tool_use' and name.startswith('mcp__agentforge__'):
                tool_calls[block.get('id')] = name
            elif block.get('type') == 'tool_result':
                tool = tool_calls.pop(block.get('tool_use_id'),None)
                if tool:
                    error = block.get('is_error',False)
                    run.mcp_state = 'error' if error else 'connected'
                    run.note(f"MCP: {tool} {'failed' if error else 'completed'}",'mcp',
                             'error' if error else 'info','mcp.tool')
    if kind != 'result':
        return None
    run.usage = usage(event)
    if run.usage is not None and type(event.get('num_turns')) is int:
        run.usage['turns'] = event['num_turns']
    failed = event.get('is_error') is True or event.get('subtype') != 'success'
    if failed:
        for error in event.get('errors') or ['Claude Code: ' + str(event.get('subtype','error'))]:
            run.note(error,level='error')
    else:
        run.result = redact(event.get('result') or '')[:8000]
        if run.result:
            run.note(run.result)
    return not failed
