from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .isolation import ACCESS_MODES, ISOLATION_MODES, git_env
from .recovery import RecoveryPolicy

log = logging.getLogger(__name__)
SECRET_PATTERN=re.compile(r"(?is)(?:-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:api[_-]?key|access[_-]?token|client[_-]?secret|password)\s*[:=]\s*[^\s,;]{8,}|\bBearer\s+[A-Za-z0-9._~+/-]{16,}|\b(?:sk-[A-Za-z0-9]{16,}|gh[pousr]_[A-Za-z0-9]{20,})\b)")
SCHEMA_VERSION = 2
DEFAULT_LIMITS = {'max_iterations':12,'max_tool_calls':30,'max_context_tokens':24000,'max_output_tokens':4000,'wall_seconds':None,
                  'memory_mb':None,'job_memory_mb':None,'cpu_percent':None}  # the last four are optional; resources.limits_from turns the OS ones into launch kwargs

OPTIONAL_LIMITS = ('wall_seconds','memory_mb','job_memory_mb','cpu_percent')


def worker_limits(value: dict | None) -> dict:
    """Defaults merged with overrides; every value must be a positive number (the optional ones may be None)."""
    extra = set(value or {}) - set(DEFAULT_LIMITS)
    if extra:
        raise ValueError(f"unknown worker_limits: {sorted(extra)}")
    limits = {**DEFAULT_LIMITS, **(value or {})}
    for key, item in limits.items():
        if item is None and key in OPTIONAL_LIMITS:
            continue
        if isinstance(item, bool) or not isinstance(item, (int, float)) or item <= 0:
            raise ValueError(f"worker_limits.{key} must be a positive number")
        if key == 'cpu_percent' and item is not None and item > 100:
            raise ValueError("worker_limits.cpu_percent must be at most 100")
    return limits


def migrate_settings(data: dict) -> dict:
    """Upgrade a settings dict to SCHEMA_VERSION; refuses files written by a newer version rather than downgrade them."""
    version = data.get('schema_version', 1)
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError(f"invalid settings schema_version: {version!r}")
    if version > SCHEMA_VERSION:
        raise ValueError(f"settings.json has schema_version {version}, newer than supported {SCHEMA_VERSION}; upgrade AgentForge")
    data = dict(data)
    if version < 2:  # v1 -> v2 only adds optional fields (worktree_retention_days)
        data['schema_version'] = 2
    return data


DEFAULT_PORT = 8766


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
    worker_harnesses: tuple[str, ...] = ()
    openai_base_url: str = ''
    worker_limits: dict | None = None
    worker_isolation: str = 'best_effort'
    worktree_retention_days: int = 14
    schema_version: int = SCHEMA_VERSION

    def __post_init__(self):
        self.unknown_keys: tuple[str, ...] = ()  # set by load(); deliberately not a field, so never persisted
        if self.schema_version != SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
        if isinstance(self.worktree_retention_days, bool) or not isinstance(self.worktree_retention_days, int) or self.worktree_retention_days <= 0:
            raise ValueError("worktree_retention_days must be a positive integer")
        if self.worker_isolation not in ISOLATION_MODES:
            raise ValueError(f"worker_isolation must be one of {ISOLATION_MODES}")
        if self.access_mode not in ACCESS_MODES:
            raise ValueError(f"access_mode must be one of {ACCESS_MODES}")
        if self.dependency_ready not in ('integrated','completed'):
            raise ValueError("dependency_ready must be 'integrated' or 'completed'")
        self.max_workers = max(1, min(5, int(self.max_workers)))
        self.retries = max(0, min(2, int(self.retries)))
        RecoveryPolicy.from_dict(self.recovery)
        if not all(isinstance(h, str) for h in self.worker_harnesses):
            raise ValueError('worker_harnesses must be strings')
        worker_limits(self.worker_limits)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or Path.home() / ".agentforge" / "settings.json"
        if not path.exists():
            return cls()
        data = migrate_settings(json.loads(path.read_text(encoding="utf-8")))
        allowed = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "preferred_providers" in allowed:
            allowed["preferred_providers"] = tuple(allowed["preferred_providers"])
        settings = cls(**allowed)
        settings.unknown_keys = tuple(sorted(set(data) - set(allowed)))
        if settings.unknown_keys:
            log.warning("ignoring unknown settings keys in %s: %s", path, ", ".join(settings.unknown_keys))
        return settings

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


def worker_environment(home: Path | None = None) -> dict[str, str]:
    """Allowlisted env: no API keys or tokens. Windows needs PATH, SystemRoot/windir, COMSPEC, TEMP/TMP and ProgramData
    to run anything, so those stay. With `home`, profile-based credential stores (USERPROFILE, APPDATA, CODEX_HOME,
    opencode config) are replaced by an empty scratch tree; harnesses that need their real config must pass None."""
    keep = {"path", "systemroot", "windir", "comspec", "programdata", "homedrive", "temp", "tmp"}
    profile = {"userprofile", "appdata", "localappdata", "homepath", "codex_home", "opencode_config", "opencode_config_dir"}
    env = {k: v for k, v in os.environ.items() if k.casefold() in keep or (home is None and k.casefold() in profile)}
    if home is not None:
        home = Path(home)
        drive, tail = os.path.splitdrive(str(home))
        (home / "AppData" / "Roaming").mkdir(parents=True, exist_ok=True)
        (home / "AppData" / "Local").mkdir(parents=True, exist_ok=True)
        env.update(USERPROFILE=str(home), HOME=str(home), HOMEPATH=tail, APPDATA=str(home / "AppData" / "Roaming"),
                   LOCALAPPDATA=str(home / "AppData" / "Local"))
        if drive:
            env["HOMEDRIVE"] = drive
    env = git_env(env)
    env["AGENTFORGE_WORKER"] = "1"
    # A worker must not inherit parent MCP registrations that could recurse.
    env["AGENTFORGE_MCP_DISABLED"] = "1"
    env["OPENCODE_CONFIG_CONTENT"] = '{"mcp":{}}'
    return env


def is_worker_process() -> bool:
    return os.environ.get("AGENTFORGE_WORKER") == "1"
