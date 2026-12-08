from __future__ import annotations

import shutil
import subprocess
import os
import threading
import time
from pathlib import Path
from dataclasses import dataclass

from .config import Settings, worker_environment
from .credentials import read_key, redact, CredentialError
from .diagnostics import trace


@dataclass(frozen=True)
class Model:
    provider: str
    id: str
    free: bool
    source: str = "opencode"
    available: bool = True


def parse_opencode_models(output: str) -> list[Model]:
    models = []
    for raw in output.splitlines():
        value = raw.strip().strip("\x1b[0m")
        if not value or "/" not in value or value.startswith("Error"):
            continue
        provider, name = value.split("/", 1)
        free = name.casefold().endswith(":free") or (provider.casefold() == "opencode" and name.casefold().endswith("-free"))
        models.append(Model(provider, value, free))
    return models


def resolve_opencode(command: str, path: str | None = None) -> str:
    executable = shutil.which(command, path=path)
    if executable is None:
        raise FileNotFoundError(f"OpenCode executable not found: {command}")
    if os.name == "nt" and Path(executable).suffix.lower() in {".cmd", ".bat"}:
        # The npm launcher forwards arguments through cmd.exe. Use its binary
        # directly so the task prompt is passed as data, including shell metacharacters.
        native = Path(executable).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
        if not native.is_file():
            raise FileNotFoundError("Configure OpenCode with the path to opencode.exe.")
        return str(native)
    return executable


CATALOG_TTL = 300.0
_catalog_lock = threading.Lock()  # held across the subprocess so concurrent callers share one `opencode models` call
_catalog_cache: dict[tuple, tuple[float, list[Model]]] = {}
_flags_lock = threading.Lock()
_flags_cache: dict[tuple, list[str]] = {}


def _signature(path: str) -> tuple[str, int, int]:
    try:
        info = os.stat(path)
        return path, info.st_mtime_ns, info.st_size
    except OSError:
        return path, 0, 0


def invalidate_catalog() -> None:
    with _catalog_lock:
        _catalog_cache.clear()


def _run_catalog(executable: str, env: dict, timeout: int) -> tuple[list[Model], str | None]:
    started = time.monotonic()
    trace('opencode.catalog.start',timeout=timeout)
    try:
        result = subprocess.run([executable, "models"], capture_output=True, encoding="utf-8",
                                errors="replace", timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        trace('opencode.catalog.failed',error=type(exc).__name__,ms=round((time.monotonic()-started)*1000))
        return [], redact(exc)
    models = parse_opencode_models(result.stdout)
    if os.environ.get("AGENTFORGE_OPENROUTER_ONLY") == "1":
        models = [m for m in models if m.provider == "openrouter" and m.free]
    error = redact(result.stderr.strip() or f"OpenCode exited with status {result.returncode}") if result.returncode else None
    trace('opencode.catalog.result',exit_code=result.returncode,models=len(models),ms=round((time.monotonic()-started)*1000))
    return models, error


def discover_models(command: str = "opencode", timeout: int = 20, *, force: bool = False) -> tuple[list[Model], str | None]:
    try:
        env = worker_environment()
        key = read_key()
        if key:
            env["OPENROUTER_API_KEY"] = key
        executable = resolve_opencode(command, env.get("PATH"))
    except (OSError, CredentialError) as exc:
        return [], redact(exc)
    cache_key = (*_signature(executable), bool(key), os.environ.get("AGENTFORGE_OPENROUTER_ONLY"))
    with _catalog_lock:
        hit = _catalog_cache.get(cache_key)
        age = time.monotonic() - hit[0] if hit else None
        if hit and not force and age < CATALOG_TTL:
            return list(hit[1]), None
        models, error = _run_catalog(executable, env, timeout)
        if error is None:
            _catalog_cache[cache_key] = (time.monotonic(), list(models))
        elif hit and age < 2 * CATALOG_TTL:
            return list(hit[1]), f"stale catalog served; refresh failed: {error}"
        return models, error


def cached_isolation_flags(executable: str, env: dict) -> list[str]:
    cache_key = _signature(executable)
    with _flags_lock:
        if cache_key not in _flags_cache:
            help_result = subprocess.run([executable, "run", "--help"], env=env, capture_output=True,
                                         encoding="utf-8", errors="replace", timeout=10, check=True)
            _flags_cache[cache_key] = [flag for flag in ("--standalone", "--pure") if flag in help_result.stdout]
        return list(_flags_cache[cache_key])


def choose_model(models: list[Model], settings: Settings) -> Model:
    candidates = [m for m in models if m.available and (m.free or settings.allow_paid)]
    if not candidates:
        raise RuntimeError("No approved model is available; configure a free/local provider or explicitly enable paid models")
    priorities = {name: i for i, name in enumerate(settings.preferred_providers)}
    return min(candidates, key=lambda m: (not m.free, priorities.get(m.provider, 99), m.id.casefold()))
