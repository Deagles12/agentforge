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
        return True,''
    return False, 'Виконай claude auth login і повтори запуск.'


def command(executable, config_path, env):
    keys = ('PYTHONPATH','AGENTFORGE_PROJECT','AGENTFORGE_OPENROUTER_ONLY','AGENTFORGE_RUN_ID')
    server = {'command':sys.executable,'args':['-X','utf8','-m','agentforge.cli','mcp'],
              'env':{key:env[key] for key in keys if key in env}}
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
                    run.note(f"MCP: {tool} {'failed' if error else 'completed'}",'mcp',
                             'error' if error else 'info','mcp.tool')
    if kind != 'result':
        return None
    run.usage = usage(event)
    failed = event.get('is_error') is True or event.get('subtype') != 'success'
    if failed:
        for error in event.get('errors') or ['Claude Code: ' + str(event.get('subtype','error'))]:
            run.note(error,level='error')
    else:
        run.result = redact(event.get('result') or '')[:8000]
        if run.result:
            run.note(run.result)
    return not failed
