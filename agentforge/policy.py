"""Single permission check for sending work to external (OpenRouter) models, used by every entrypoint."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

from .config import Settings


def load_global() -> Settings:
    return Settings.load()


def delegation_denied(workspace: Path, *, global_settings: Settings | None = None, mode: str | None = None) -> str | None:
    """Human reason when external-model delegation is not allowed, else None.

    Project consent must be written explicitly in <workspace>/.agentforge/settings.json;
    the Settings dataclass default (True) does not count.
    """
    glob = global_settings if global_settings is not None else load_global()
    if (mode or glob.native_mode) == 'direct':
        return 'Direct mode: free worker delegation is off.'
    if glob.openrouter_consent is not True:
        return 'Free OpenRouter worker access is disabled in global settings.'
    try:
        data = json.loads((Path(workspace)/'.agentforge'/'settings.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get('openrouter_consent') is not True:
        return ('No explicit project consent for free OpenRouter workers. '
                f'Run once: python -m agentforge.cli project-consent "{workspace}" allow')
    return None


def revalidate(workspace: Path, **kwargs) -> Callable[[], str | None]:
    """Callable for AgentForge.delegation_check: re-reads consent before every attempt, so revoking stops retries."""
    return lambda: delegation_denied(workspace, **kwargs)
