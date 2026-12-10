from __future__ import annotations

import os
import subprocess
from pathlib import Path

from .config import Settings, validate_workspace
from .db import Store
from .orchestrator import AgentForge
from .policy import revalidate
from .projects import register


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
    register(root)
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


def exclude_state(root: Path) -> None:
    """Keep AgentForge state out of the project's git status without touching its .gitignore."""
    result = subprocess.run(['git','-C',str(root),'rev-parse','--git-path','info/exclude'],
                            capture_output=True,text=True,timeout=10)
    if result.returncode:
        return
    path = Path(result.stdout.strip())
    path = path if path.is_absolute() else root/path
    lines = path.read_text(encoding='utf-8').splitlines() if path.exists() else []
    if '.agentforge/' not in lines:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text('\n'.join(lines+['.agentforge/'])+'\n',encoding='utf-8')


def service(workspace: Path | None = None) -> AgentForge:
    """Entrypoints build agents here. Workers only start while the project's settings.json holds explicit consent."""
    root = validate_workspace(workspace or get_project() or Path.cwd())
    exclude_state(root)
    agent = AgentForge(root, Store(root / ".agentforge" / "state.sqlite3"), project_settings(root))
    agent.delegation_check = revalidate(root)  # every attempt of every entrypoint re-checks project + global consent
    return agent
