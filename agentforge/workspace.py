"""Create a dedicated, persistent workspace next to AgentForge."""
from __future__ import annotations

from pathlib import Path
import subprocess

from .config import validate_workspace


def default_path() -> Path:
    return Path(__file__).resolve().parent.parent / "workspace"


def prepare_workspace(path: Path | None = None) -> Path:
    root = Path(path or default_path())
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink() or root.resolve() != root.absolute():
        raise ValueError("Робоча папка не повинна бути перенаправлена в інший каталог.")
    root = root.resolve()

    def git(*args: str, check: bool = True):
        result = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if check and result.returncode:
            raise RuntimeError("Не вдалося підготувати Git у workspace: " + result.stderr.strip()[:500])
        return result

    # Never initialize or change the application's parent Git repository.
    if not (root / ".git").exists():
        git("init")
    if validate_workspace(root) != root:
        raise ValueError("workspace має бути окремим Git-репозиторієм.")
    # Exclude AgentForge internals without overwriting a user's .gitignore.
    exclude = root / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        raise ValueError("workspace має бути звичайним локальним Git-репозиторієм.")
    existing = exclude.read_text(encoding="utf-8", errors="replace") if exclude.exists() else ""
    patterns = [".agentforge/", ".env", ".env.*", "credentials.json", "auth.json", "secrets.json", "*.pem", "*.key"]
    missing = [item for item in patterns if item not in existing.splitlines()]
    if missing:
        with exclude.open("a", encoding="utf-8") as stream:
            stream.write("\n" + "\n".join(missing) + "\n")
    if git("rev-parse", "--verify", "HEAD", check=False).returncode:
        # Empty initial commit permits Git worktrees. Never stage existing files.
        git("-c", "user.name=AgentForge", "-c", "user.email=agentforge@localhost",
            "-c", "commit.gpgsign=false", "commit", "--allow-empty", "--only", "-m", "Initialize AgentForge workspace")
    return root
