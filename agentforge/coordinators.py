"""Coordinator-specific CLI behavior. Run owns processes and persisted state."""
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from . import claude_code
from .credentials import redact


@dataclass(frozen=True)
class CoordinatorOptions:
    model: str = ''
    effort: str = ''
    auth: str = 'account'
    directories: tuple[str, ...] = ()

    @classmethod
    def read(cls, coordinator, data):
        if not isinstance(data,dict):
            raise ValueError('Invalid coordinator options.')
        model,effort,auth = (data.get('model',''),data.get('effort',''),data.get('auth','account'))
        if not isinstance(model,str) or len(model)>100 or model.lower().startswith('sk-') or not re.fullmatch(r'(?:[a-zA-Z0-9][a-zA-Z0-9_.:-]*(?:\[[a-zA-Z0-9-]+\])?)?',model):
            raise ValueError('Invalid model ID.')
        efforts = ('','low','medium','high','xhigh','max') if coordinator=='claude' else ('','low','medium','high','xhigh')
        if effort not in efforts or auth not in (('account','api') if coordinator=='claude' else ('account',)):
            raise ValueError('Invalid coordinator configuration.')
        if auth=='api' and data.get('api_approved') is not True:
            raise ValueError('Підтвердь платне використання Anthropic API для цієї сесії.')
        if coordinator=='claude' and re.match(r'(?:claude-)?fable(?:$|[-\[])',model,re.I) and data.get('api_approved') is not True:
            raise ValueError('Підтвердь можливе використання платних кредитів Claude для Fable.')
        return cls(model,effort,auth)


class CoordinatorAdapter:
    def detect(self):
        return shutil.which(self.id+'.exe') or shutil.which(self.id)

    def version(self, executable):
        result = subprocess.run([executable,'--version'],capture_output=True,encoding='utf-8',errors='replace',timeout=8)
        return redact(result.stdout.strip())[:150] if result.returncode==0 else None

    def environment(self, env, options):
        return {key:value for key,value in env.items() if key.upper() not in (
            'OPENAI_API_KEY','CODEX_API_KEY','OPENROUTER_API_KEY','ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN',
            'ANTHROPIC_BASE_URL','ANTHROPIC_CUSTOM_HEADERS','CLAUDE_CODE_OAUTH_TOKEN')
            and not key.upper().startswith('CLAUDE_CODE_USE_')}

    def launch_command(self, executable, root, config_path, env, options):
        raise NotImplementedError

    def check_auth(self, executable, root, env, options):
        raise NotImplementedError

    def parse_event(self, run, event, tool_calls):
        raise NotImplementedError


class CodexAdapter(CoordinatorAdapter):
    id, name = 'codex','Codex'

    def discover_models(self, executable):
        result = subprocess.run([executable,'debug','models'],capture_output=True,
                                encoding='utf-8',errors='replace',timeout=10,
                                env=self.environment(os.environ,CoordinatorOptions()))
        if result.returncode:
            raise ValueError('Каталог моделей Codex недоступний.')
        return [row['slug'] for row in json.loads(result.stdout).get('models',[])
                if row.get('slug') and row.get('visibility')=='list']

    def check_auth(self, executable, root, env, options):
        result = subprocess.run([executable,'login','status'],cwd=root,env=env,capture_output=True,
                                encoding='utf-8',errors='replace',timeout=20)
        return (True,'chatgpt') if result.returncode==0 and 'chatgpt' in (result.stdout+result.stderr).lower() else (False,'Виконай codex login.')

    def launch_command(self, executable, root, config_path, env, options):
        if os.name=='nt':
            env.pop('CODEX_WINDOWS_REGISTERED_CORE',None)
            env.pop('CODEX_WINDOWS_SANDBOX_PACKAGE_FAMILY',None)
            powershell = Path(env.get('SystemRoot',r'C:\Windows'))/'System32/WindowsPowerShell/v1.0/powershell.exe'
            if powershell.is_file():
                env['CODEX_SHELL'] = str(powershell)
        values = {'model_provider':'openai','mcp_servers.agentforge.command':sys.executable,
                  'mcp_servers.agentforge.args':['-X','utf8','-m','agentforge.cli','mcp'],
                  'mcp_servers.agentforge.cwd':str(root),'mcp_servers.agentforge.enabled':True,
                  'mcp_servers.agentforge.required':True,'mcp_servers.agentforge.default_tools_approval_mode':'approve'}
        values.update({'mcp_servers.agentforge.env.'+key:env[key] for key in MCP_ENV if key in env})
        if os.name=='nt':
            values['windows.sandbox']='unelevated'
        if options.effort:
            values['model_reasoning_effort']=options.effort
        flags = [part for key,value in values.items() for part in ('-c',key+'='+json.dumps(value))]
        model = ['--model',options.model] if options.model else []
        directories = [part for directory in options.directories for part in ('--add-dir',directory)]
        return [executable,*flags,'-a','never','exec','--ignore-user-config','--json','--sandbox','workspace-write',*model,*directories,'-']

    def parse_event(self, run, event, tool_calls):
        kind = event.get('type')
        item = event.get('item') or {}
        if kind=='item.completed' and item.get('type')=='agent_message':
            run.result = redact(item.get('text',''))[:8000]
            run.response(run.result)
        elif kind=='item.completed' and item.get('type')=='mcp_tool_call':
            status = item.get('status')
            recorder = getattr(run,'record_tool_outcome',None)
            if recorder and status in ('completed','failed'):
                recorder(item.get('id'),status=='completed' and not item.get('error'))
            run.mcp_state = 'error' if status=='failed' else 'connected'
            error = item.get('error')
            reason = error.get('message') if isinstance(error,dict) else error
            run.note(f"MCP: {item.get('tool','')} {status}"+(f' · {reason}' if reason else ''),
                     'mcp','error' if status=='failed' else 'info','mcp.tool')
        elif kind=='turn.completed' and isinstance(event.get('usage'),dict):
            run.record_usage({key:event['usage'][key] for key in ('input_tokens','cached_input_tokens','output_tokens')
                              if type(event['usage'].get(key)) is int and event['usage'][key]>=0},final=True)
        elif kind in ('turn.failed','error'):
            error = event.get('message') or event.get('error') or kind
            run.note(error.get('message',kind) if isinstance(error,dict) else error,level='error')
        if kind=='thread.started' and isinstance(event.get('model'),str):
            run.model = event['model']
        return None


MCP_ENV = ('PYTHONPATH','AGENTFORGE_PROJECT','AGENTFORGE_OPENROUTER_ONLY','AGENTFORGE_RUN_ID','AGENTFORGE_DEBUG_DIR')


class ClaudeAdapter(CoordinatorAdapter):
    id, name = 'claude','Claude Code'

    def account_models(self, version):
        aliases = [('opus','Opus'),('sonnet','Sonnet'),('haiku','Haiku'),('opusplan','Opus Plan')]
        match = re.search(r'\b(\d+)\.(\d+)\.(\d+)\b',version or '')
        if match and tuple(map(int,match.groups())) >= (2,1,265):
            aliases.extend((('sonnet[1m]','Sonnet · 1M'),('opusplan[1m]','Opus Plan · 1M')))
        if match and tuple(map(int,match.groups())) >= (2,1,321):
            aliases.append(('fable','Fable'))
        return [{'id':alias,'name':name,'availability':'unverified','effort':None} for alias,name in aliases]

    def environment(self, env, options):
        cleaned = super().environment(env,options)
        # Pin the explicit Anthropic route independently of inherited gateways.
        cleaned['ANTHROPIC_BASE_URL'] = 'https://api.anthropic.com'
        if options.auth=='api':
            key = env.get('ANTHROPIC_API_KEY','').strip()
            if not key:
                raise ValueError('Встанови ANTHROPIC_API_KEY у середовищі AgentForge.')
            cleaned['ANTHROPIC_API_KEY'] = key
        return cleaned

    def check_auth(self, executable, root, env, options):
        if options.auth=='api':
            self.discover_models(env['ANTHROPIC_API_KEY'])
            return True,'anthropic_api'
        return claude_code.auth_status(executable,cwd=root,env=env,timeout=20)

    def discover_models(self, key):
        from urllib.parse import urlencode

        conn = http.client.HTTPSConnection('api.anthropic.com',timeout=10)
        try:
            models = {}
            seen = set()
            cursor = None
            while True:
                params = {'limit':100}
                if cursor:
                    params['after_id'] = cursor
                conn.request('GET','/v1/models?'+urlencode(params),headers={'Authorization':'Bearer '+key,'anthropic-version':'2026-10-21'})
                response = conn.getresponse()
                if response.status != 200:
                    detail = {401:'перевір ключ',403:'ключ не має доступу',429:'повтори після обмеження частоти запитів'}.get(response.status,'запит відхилено')
                    raise ValueError(f'Anthropic Models API: HTTP {response.status}, {detail}.')
                page = json.loads(response.read())
                for row in page['data']:
                    capabilities = row.get('capabilities') or {}
                    effort = capabilities.get('effort')
                    models[row['id']] = {'id':row['id'],'name':row.get('display_name') or row['id'],
                                         'availability':'listed','capabilities':capabilities,'effort':None if effort is None else [
                                             level for level,info in effort.items() if isinstance(info,dict) and info.get('supported') is True]}
                if not page.get('has_more'):
                    return list(models.values())
                cursor = page.get('last_id')
                if not cursor or cursor in seen:
                    raise ValueError('Anthropic Models API повернув недійсний курсор.')
                seen.add(cursor)
        except http.client.HTTPException as exc:
            raise ValueError('Не вдалося прочитати відповідь Anthropic Models API.') from exc
        finally:
            conn.close()

    def launch_command(self, executable, root, config_path, env, options):
        flags = []
        if options.model:
            flags.extend(('--model',options.model))
        if options.effort:
            flags.extend(('--effort',options.effort))
        if options.directories:
            flags.extend(('--add-dir',*options.directories))
        return claude_code.command(executable, config_path, env)+flags

    def parse_event(self, run, event, tool_calls):
        return claude_code.consume(run,event,tool_calls)


COORDINATORS = {adapter.id:adapter for adapter in (CodexAdapter(),ClaudeAdapter())}
