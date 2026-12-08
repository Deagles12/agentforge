from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .recovery import RecoveryPolicy


@dataclass
class Settings:
    max_workers: int = 3
    budget_usd: float | None = None
    allow_paid: bool = False
    preferred_providers: tuple[str, ...] = ("opencode", "openrouter", "bonsai")
    retries: int = 1
    opencode_command: str = "opencode"
    allowed_models: tuple[str, ...] = ()
    openrouter_consent: bool = True
    access_mode: str = 'workspace'
    access_directories: tuple[str, ...] = ()
    native_mode: str = 'auto'
    coordinator: str = "codex"
    coordinator_options: dict | None = None
    openrouter_model: str = ""
    worker_models: tuple[str, ...] = ()
    worker_fallbacks: tuple[str, ...] = ()
    worker_names: tuple[str, ...] = ()
    worker_roles: tuple[str, ...] = ()
    recovery: dict | None = None
    dependency_ready: str = 'integrated'

    def __post_init__(self):
        if self.dependency_ready not in ('integrated','completed'):
            raise ValueError("dependency_ready must be 'integrated' or 'completed'")
        self.max_workers = max(1, min(5, int(self.max_workers)))
        self.retries = max(0, min(2, int(self.retries)))
        RecoveryPolicy.from_dict(self.recovery)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or Path.home() / ".agentforge" / "settings.json"
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        allowed = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "preferred_providers" in allowed:
            allowed["preferred_providers"] = tuple(allowed["preferred_providers"])
        return cls(**allowed)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name+'.', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(json.dumps(asdict(self), indent=2))
            os.replace(temp, path)
        except BaseException:
            Path(temp).unlink(missing_ok=True)
            raise


def access_directories(mode, directories):
    if mode not in ('workspace','custom','full') or not isinstance(directories,(list,tuple)) or len(directories)>32:
        raise ValueError('Некоректні налаштування доступу.')
    if mode=='workspace':
        return ()
    if mode=='full':
        if os.name!='nt':
            return ('/',)
        import ctypes
        kernel = ctypes.windll.kernel32
        mask = kernel.GetLogicalDrives()
        roots = tuple(f'{chr(65+index)}:\\' for index in range(26) if mask & (1 << index))
        return tuple(root for root in roots if kernel.GetDriveTypeW(ctypes.c_wchar_p(root)) in (2,3))
    resolved = []
    for raw in directories:
        if not isinstance(raw,str) or not Path(raw).is_absolute():
            raise ValueError('Вкажи абсолютний шлях до каталогу.')
        try:
            directory = Path(raw).resolve(strict=True)
        except (OSError,ValueError,RuntimeError) as exc:
            raise ValueError(f'Каталог недоступний: {raw}') from exc
        if not directory.is_dir():
            raise ValueError(f'Шлях не є каталогом: {raw}')
        resolved.append(str(directory))
    if not resolved:
        raise ValueError('Додай хоча б один дозволений каталог.')
    return tuple(dict.fromkeys(resolved))


def validate_workspace(path: Path) -> Path:
    """Require a real Git worktree; callers must keep generated files within it."""
    candidate = path.expanduser().resolve(strict=True)
    if not candidate.is_dir():
        raise ValueError("Project path must be a directory")
    result = subprocess.run(
        ["git", "-C", str(candidate), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode:
        raise ValueError("Project path must be a Git repository")
    root = Path(result.stdout.strip()).resolve(strict=True)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("Project path is outside its Git repository") from exc
    return root


def is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def worker_environment() -> dict[str, str]:
    # Keep Windows runtime paths but do not forward API keys or arbitrary secrets.
    env = {k: v for k, v in os.environ.items()
           if k.casefold() in {"path", "systemroot", "windir", "comspec", "userprofile", "appdata",
                               "localappdata", "programdata", "homedrive", "homepath", "temp", "tmp",
                               "codex_home", "opencode_config", "opencode_config_dir"}}
    env["AGENTFORGE_WORKER"] = "1"
    # A worker must not inherit parent MCP registrations that could recurse.
    env["AGENTFORGE_MCP_DISABLED"] = "1"
    env["OPENCODE_CONFIG_CONTENT"] = '{"mcp":{}}'
    return env


def is_worker_process() -> bool:
    return os.environ.get("AGENTFORGE_WORKER") == "1"
