"""Single permission check for sending work to external (OpenRouter) models, used by every entrypoint."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable

from .config import Settings
from .workspace import default_path


def settings_file(workspace: Path) -> Path:
    return Path(workspace)/'.agentforge'/'settings.json'


def _read_retrying(read: Callable):
    """None when the file is missing; a transient read error is retried twice (e.g. while it is being replaced)."""
    for attempt in range(3):
        try:
            return read()
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError):
            if attempt == 2:
                raise
            time.sleep(0.1)


def load_global() -> Settings:
    """Global settings are the dashboard workspace's file: the one the dashboard saves, so every entrypoint agrees."""
    try:
        return _read_retrying(lambda: Settings.load(settings_file(default_path()))) or Settings()
    except (OSError, ValueError, TypeError):
        return Settings(openrouter_consent=False)


def delegation_denied(workspace: Path, *, global_settings: Settings | None = None, mode: str | None = None) -> str | None:
    """Human reason when external-model delegation is not allowed, else None.

    Project consent must be written explicitly in <workspace>/.agentforge/settings.json (the dashboard writes the
    key whenever settings are saved there; the Settings dataclass default (True) does not count). An unreadable
    file counts as no consent after retries.
    """
    glob = global_settings if global_settings is not None else load_global()
    if (mode or glob.native_mode) == 'direct':
        return 'Direct mode: free worker delegation is off.'
    if glob.openrouter_consent is not True:
        return 'Free OpenRouter worker access is disabled in global settings.'
    try:
        data = _read_retrying(lambda: json.loads(settings_file(workspace).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or data.get('openrouter_consent') is not True:
        return ('No explicit project consent for free OpenRouter workers. '
                f'Run once: python -m agentforge.cli project-consent "{workspace}" allow')
    return None


def revalidate(workspace: Path, **kwargs) -> Callable[[], str | None]:
    """Callable for AgentForge.delegation_check: re-reads consent before every attempt, so revoking stops retries."""
    return lambda: delegation_denied(workspace, **kwargs)
