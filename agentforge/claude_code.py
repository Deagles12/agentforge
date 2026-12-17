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
    keys = ('PYTHONPATH','AGENTFORGE_PROJECT','AGENTFORGE_OPENROUTER_ONLY','AGENTFORGE_RUN_ID','AGENTFORGE_DEBUG_DIR')
    child_env = {key:env[key] for key in keys if key in env}
    child_env.update(ANTHROPIC_API_KEY='',ANTHROPIC_AUTH_TOKEN='')
    server = {'command':sys.executable,'args':['-X','utf8','-m','agentforge.cli','mcp'],'env':child_env}
    Path(config_path).write_text(json.dumps({'mcpServers':{'agentforge':server}}),encoding='utf-8')
    return [executable,'-p','--output-format','stream-json','--verbose','--include-partial-messages','--strict-mcp-config',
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
            requested = run.options.model
            if requested.startswith('claude-') and requested.split('[',1)[0]!=run.model:
                run.note(f'Запитано {requested}; CLI повідомляє модель {run.model}.',level='warning')
        for server in event.get('mcp_servers') or []:
            if server.get('name')=='agentforge':
                status = server.get('status')
                run.mcp_state = 'connected' if status=='connected' else 'error' if status in ('failed','disabled','needs-auth') else 'pending'
                run.note(f'MCP AgentForge: {status}','mcp','error' if run.mcp_state=='error' else 'info','mcp.connection')
    if kind=='stream_event':
        stream = event.get('event') or {}
        parent = event.get('parent_tool_use_id')
        if stream.get('type')=='message_start':
            message = stream.get('message') or {}
            run.stream_messages[parent] = message.get('id')
            update_message_usage(run,message.get('id'),message.get('usage'),message.get('model'))
        elif stream.get('type')=='message_delta':
            update_message_usage(run,run.stream_messages.get(parent),stream.get('usage'))
        elif stream.get('type')=='message_stop':
            run.stream_messages.pop(parent,None)
    if kind in ('assistant','user'):
        message = event.get('message') or {}
        if kind=='assistant':
            update_message_usage(run,message.get('id'),message.get('usage'),message.get('model'))
            report = event.get('usage_report') or {}
            rates = report.get('rate_limits') or {}
            if isinstance(rates.get('limits'),list):
                run.subscription_limits = rates['limits']
                run.note('Claude Code повідомив ліміти підписки.','claude','info','claude.subscription_limits')
        for block in message.get('content') or []:
            if not isinstance(block,dict):
                continue
            name = block.get('name','')
            if block.get('type') == 'text' and kind == 'assistant':
                run.response(block.get('text',''))
            elif block.get('type') == 'tool_use' and name.startswith('mcp__agentforge__'):
                tool_calls[block.get('id')] = name
            elif block.get('type') == 'tool_result':
                tool = tool_calls.pop(block.get('tool_use_id'),None)
                if tool:
                    error = block.get('is_error',False)
                    recorder = getattr(run,'record_tool_outcome',None)
                    if recorder and type(error) is bool:
                        recorder(block.get('tool_use_id'),not error)
                    run.mcp_state = 'error' if error else 'connected'
                    content = block.get('content')
                    if isinstance(content,list):
                        content = '\n'.join(part['text'] for part in content
                                            if isinstance(part,dict) and isinstance(part.get('text'),str))
                    detail = f' · {content.strip()}' if error and isinstance(content,str) and content.strip() else ''
                    run.note(f"MCP: {tool} {'failed' if error else 'completed'}{detail}",'mcp',
                             'error' if error else 'info','mcp.tool')
    if kind != 'result':
        return None
    totals = {**(run.usage or {}),**(usage(event) or {})}
    if type(event.get('num_turns')) is int:
        totals['turns'] = event['num_turns']
    run.record_usage(totals,final=True)
    failed = event.get('is_error') is True or event.get('subtype') != 'success'
    if failed:
        for error in event.get('errors') or ['Claude Code: ' + str(event.get('subtype','error'))]:
            run.note(error,level='error')
    else:
        run.result = redact(event.get('result') or '')[:8000]
        if run.result:
            run.response(run.result)
    return not failed


def update_message_usage(run, message_id, reported, model=None):
    if isinstance(model,str) and model != run.model:
        if run.model:
            run.note(f'Claude Code повідомив зміну моделі: {run.model} → {model}.',level='warning')
        run.model = model
    if not message_id or not isinstance(reported,dict):
        return
    measured = usage({'usage':reported})
    if not measured:
        return
    part = run.usage_parts.setdefault(message_id,{})
    for key,value in measured.items():
        part[key] = max(part.get(key,0),value)
    sums = {}
    for item in run.usage_parts.values():
        for key,value in item.items():
            sums[key] = sums.get(key,0)+value
    run.record_usage(sums)
