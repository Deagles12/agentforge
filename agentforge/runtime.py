from __future__ import annotations

import os
from pathlib import Path

from .config import Settings, validate_workspace
from .db import Store
from .orchestrator import AgentForge


def app_home() -> Path:
    root = os.environ.get("AGENTFORGE_HOME")
    return Path(root) if root else Path.home() / "Documents" / "Codex" / "AgentForge"


def project_file() -> Path:
    return app_home() / "project.txt"


def set_project(path: str | Path) -> Path:
    root = validate_workspace(Path(path))
    fixed = os.environ.get("AGENTFORGE_PROJECT")
    if fixed and root != validate_workspace(Path(fixed)):
        raise ValueError("This session is locked to its selected Git project.")
    if fixed:
        return root
    app_home().mkdir(parents=True, exist_ok=True)
    project_file().write_text(str(root), encoding="utf-8")
    return root


def get_project() -> Path | None:
    fixed = os.environ.get("AGENTFORGE_PROJECT")
    if fixed:
        return validate_workspace(Path(fixed))
    file = project_file()
    if not file.exists():
        return None
    value = file.read_text(encoding="utf-8").strip()
    return validate_workspace(Path(value)) if value else None


def project_settings(workspace: Path) -> Settings:
    return Settings.load(workspace / ".agentforge" / "settings.json")


def service(workspace: Path | None = None) -> AgentForge:
    root = validate_workspace(workspace or get_project() or Path.cwd())
    return AgentForge(root, Store(root / ".agentforge" / "state.sqlite3"), project_settings(root))
