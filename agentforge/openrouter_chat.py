"""Start an interactive OpenCode coordinator using one verified free model."""
import json
import subprocess
import sys
from pathlib import Path

from .config import validate_workspace, worker_environment
from .credentials import read_key
from .model_catalog import free_catalog
from .native import token_file
from .providers import resolve_opencode
from .runtime import project_settings


def launch(project, model, port):
    root = validate_workspace(project)
    settings = project_settings(root)
    model = model or settings.openrouter_model or project_settings(token_file().parent.parent).openrouter_model
    if not token_file().is_file():
        raise ValueError('Start the AgentForge background service first.')
    if not model or not any(row['id'] == model and row['tools'] for row in free_catalog({})):
        raise ValueError('Select a current free OpenRouter model with tool support.')
    key = read_key()
    if not key:
        raise ValueError('Save an OpenRouter key in AgentForge settings first.')
    executable = resolve_opencode(settings.opencode_command)
    config = {
        'model': model,
        'small_model': model,
        'instructions': [str(Path(__file__).resolve().parents[1] / 'skills' / 'agentforge-native' / 'SKILL.md')],
        'autoupdate': False,
        'enabled_providers': ['openrouter'],
        'provider': {'openrouter': {
            'whitelist': [model.removeprefix('openrouter/')],
            'options': {'baseURL': 'https://openrouter.ai/api/v1'},
        }},
        'permission': {'external_directory': 'ask', 'task': 'deny', 'bash': 'ask'},
        'mcp': {'agentforge': {
            'type': 'local',
            'command': [sys.executable, '-m', 'agentforge.cli', 'native-mcp', 'openrouter',
                        '--port', str(port), '--model', model],
            'environment': {'PYTHONPATH': str(Path(__file__).resolve().parents[1])},
        }},
    }
    excluded = {'agentforge_worker','agentforge_mcp_disabled','opencode_config','opencode_config_dir'}
    env = {name:value for name,value in worker_environment().items() if name.casefold() not in excluded}
    env.update(OPENROUTER_API_KEY=key, OPENCODE_CONFIG_CONTENT=json.dumps(config),
               OPENCODE_DISABLE_PROJECT_CONFIG='1')
    visible_models = subprocess.run(
        [executable, 'models', '--pure'], cwd=root, env=env, capture_output=True,
        encoding='utf-8', errors='replace', timeout=25,
    )
    available = {line.strip() for line in visible_models.stdout.splitlines() if '/' in line}
    if visible_models.returncode != 0 or available != {model}:
        raise ValueError('OpenCode did not confirm an isolated catalog containing only the selected free model.')
    return subprocess.call([executable, str(root), '--pure', '--model', model], cwd=root, env=env)
