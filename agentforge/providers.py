from __future__ import annotations

import subprocess
from dataclasses import dataclass

from .config import Settings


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
        free = provider.casefold() == "opencode" or name.casefold().endswith(":free") or name.casefold().endswith("-free")
        models.append(Model(provider, value, free))
    return models


def discover_models(command: str = "opencode", timeout: int = 20) -> tuple[list[Model], str | None]:
    try:
        result = subprocess.run([command, "models"], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], str(exc)
    models = parse_opencode_models(result.stdout)
    error = result.stderr.strip() if result.returncode else None
    return models, error


def choose_model(models: list[Model], settings: Settings) -> Model:
    candidates = [m for m in models if m.available and (m.free or settings.allow_paid)]
    if not candidates:
        raise RuntimeError("No approved model is available; configure a free/local provider or explicitly enable paid models")
    priorities = {name: i for i, name in enumerate(settings.preferred_providers)}
    return min(candidates, key=lambda m: (not m.free, priorities.get(m.provider, 99), m.id.casefold()))
