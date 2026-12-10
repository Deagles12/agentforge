from __future__ import annotations

import json
import os
import random
import re
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, fields
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence


class Category(str, Enum):
    TRANSIENT = "transient"
    MODEL_RATE_LIMIT = "model_rate_limit"
    GLOBAL_QUOTA = "global_quota"
    MODEL_UNAVAILABLE = "model_unavailable"
    CONFIG_FATAL = "config_fatal"
    AUTH = "auth"
    CANCELLED = "cancelled"
    INVALID_RESULT = "invalid_result"
    VALIDATION_FAILED = "validation_failed"
    STARTUP_TIMEOUT = "startup_timeout"
    IDLE_TIMEOUT = "idle_timeout"
    EXEC_TIMEOUT = "exec_timeout"


@dataclass(frozen=True)
class RecoveryPolicy:
    max_attempts: int = 4
    same_model_retries: int = 1
    backoff: tuple[float, ...] = (3.0, 8.0, 15.0)
    jitter: float = 0.2
    startup_timeout: float = 60.0
    idle_timeout: float = 180.0
    exec_timeout: float = 900.0
    recovery_budget: float = 300.0
    cooldown_seconds: float = 600.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.same_model_retries < 0:
            raise ValueError("same_model_retries must be >= 0")
        if not 0 <= self.jitter <= 1:
            raise ValueError("jitter must be within 0..1")
        if not self.backoff or any(b <= 0 for b in self.backoff):
            raise ValueError("backoff must be a non-empty list of positive numbers")
        for name in ("startup_timeout", "idle_timeout", "exec_timeout", "recovery_budget", "cooldown_seconds"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be > 0")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "RecoveryPolicy":
        known = {f.name for f in fields(cls)}
        kwargs = {k: v for k, v in (data or {}).items() if k in known}
        try:
            if "backoff" in kwargs:
                kwargs["backoff"] = tuple(float(b) for b in kwargs["backoff"])
            for k, v in kwargs.items():
                if k in ("max_attempts", "same_model_retries"):
                    if isinstance(v, bool) or int(v) != v:
                        raise ValueError(f"{k} must be an integer")
                    kwargs[k] = int(v)
                elif k != "backoff":
                    if isinstance(v, bool):
                        raise ValueError(f"{k} must be a number")
                    kwargs[k] = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid recovery policy: {exc}") from exc
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["backoff"] = list(self.backoff)
        return d


@dataclass(frozen=True)
class Failure:
    category: Category
    retry_after: float | None
    detail: str


_RETRY_AFTER = re.compile(r"retry[- ]after:?\s*(\d+(?:\.\d+)?)")
_RULES: tuple[tuple[Category, re.Pattern[str]], ...] = (
    (Category.AUTH, re.compile(r"\b40[13]\b|unauthorized|forbidden|invalid api key|permission revoked")),
    (Category.GLOBAL_QUOTA, re.compile(r"free-models-per-day|daily limit|quota exceeded")),
    (Category.MODEL_RATE_LIMIT, re.compile(r"\b429\b|rate[ -]limit|provider\.rate")),
    (Category.MODEL_UNAVAILABLE, re.compile(
        r"model not found|no longer available|does not support tool|tool use.{0,20}not supported|not supported.{0,20}tool use")),
    (Category.CONFIG_FATAL, re.compile(r"executable not found|not recognized as|unsupported version|invalid config")),
)
_TIMEOUTS = {"startup": Category.STARTUP_TIMEOUT, "idle": Category.IDLE_TIMEOUT, "exec": Category.EXEC_TIMEOUT}


def classify_failure(exit_code: int, output: str = "", *, timeout_kind: str | None = None,
                     cancelled: bool = False) -> Failure:
    text = (output or "").lower()
    detail = (output or "").strip()[-300:]
    if cancelled:
        return Failure(Category.CANCELLED, None, detail)
    if timeout_kind in _TIMEOUTS:
        return Failure(_TIMEOUTS[timeout_kind], None, detail)
    if exit_code == 0:
        raise ValueError("exit code 0 is not a failure")
    for category, pattern in _RULES:
        if pattern.search(text):
            retry_after = None
            if category is Category.MODEL_RATE_LIMIT and (m := _RETRY_AFTER.search(text)):
                retry_after = float(m.group(1))
            return Failure(category, retry_after, detail)
    return Failure(Category.TRANSIENT, None, detail)


class CooldownRegistry:
    MAX_SECONDS = 3600.0

    def __init__(self, clock: Callable[[], float] = time.monotonic, default_seconds: float = 600.0,
                 path: str | os.PathLike | None = None, wall: Callable[[], float] = time.time) -> None:
        """`path` turns persistence on (see `persistent()`); the file stores wall-clock expiry because `clock`
        (monotonic) means nothing after a restart."""
        self._clock = clock
        self._wall = wall
        self._default = default_seconds
        self._path = Path(path) if path else None
        self._loaded = self._path is None
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}

    @classmethod
    def persistent(cls, default_seconds: float = 600.0) -> "CooldownRegistry":
        from .projects import registry_file  # lazy: projects imports this module
        return cls(default_seconds=default_seconds, path=registry_file().parent / "cooldowns.json")

    def _load(self) -> None:
        # An entry that expired is kept as half-open (its duration seeds the next backoff) until a further
        # `duration` has passed, then it is dropped.
        if self._loaded:
            return
        self._loaded = True
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            now_wall, now = self._wall(), self._clock()
            for key, e in data.items():
                until_wall, duration = float(e["until_wall"]), float(e["duration"])
                if until_wall + duration > now_wall:
                    self._entries[str(key)] = {"until": now + (until_wall - now_wall), "duration": duration,
                                               "probing": False}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            self._entries = {}

    def _save(self) -> None:
        if self._path is None:
            return
        offset = self._wall() - self._clock()
        data = {k: {"until_wall": e["until"] + offset, "duration": e["duration"]} for k, e in self._entries.items()}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle, temp = tempfile.mkstemp(dir=self._path.parent, prefix="cooldowns.", suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as stream:
                    json.dump(data, stream)
                os.replace(temp, self._path)
            except BaseException:
                Path(temp).unlink(missing_ok=True)
                raise
        except OSError:
            pass  # persistence is best effort; the in-memory breaker still works

    def trip(self, key: str, seconds: float | None = None) -> None:
        duration = self._default if seconds is None else seconds
        with self._lock:
            self._load()
            self._entries[key] = {"until": self._clock() + duration, "duration": duration, "probing": False}
            self._save()

    def _state(self, key: str) -> str:
        self._load()
        e = self._entries.get(key)
        if e is None:
            return "closed"
        return "open" if self._clock() < e["until"] else "half_open"

    def is_open(self, key: str) -> bool:
        with self._lock:
            return self._state(key) == "open"

    def remaining(self, key: str) -> float:
        with self._lock:
            self._load()
            e = self._entries.get(key)
            return max(0.0, e["until"] - self._clock()) if e else 0.0

    def allow(self, key: str) -> bool:
        with self._lock:
            state = self._state(key)
            if state == "closed":
                return True
            if state == "half_open" and not self._entries[key]["probing"]:
                self._entries[key]["probing"] = True
                return True
            return False

    def record_success(self, key: str) -> None:
        with self._lock:
            self._load()
            if self._entries.pop(key, None) is not None:
                self._save()

    def record_failure(self, key: str) -> None:
        with self._lock:
            self._load()
            e = self._entries.get(key)
            duration = min((e["duration"] if e else self._default / 2) * 2, self.MAX_SECONDS)
            self._entries[key] = {"until": self._clock() + duration, "duration": duration, "probing": False}
            self._save()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._load()
            return {k: {"state": self._state(k), "remaining": max(0.0, e["until"] - self._clock())}
                    for k, e in self._entries.items()}


@dataclass(frozen=True)
class Attempt:
    number: int
    model: str
    category: Category | None
    started: float
    ended: float


@dataclass(frozen=True)
class Decision:
    action: str  # retry | switch | exhausted | fatal | cancelled
    model: str | None
    delay: float
    reason: str
    attempts_remaining: int


def plan_next(history: Sequence[Attempt], failure: Failure, candidates: Sequence[str], policy: RecoveryPolicy,
              registry: CooldownRegistry, *, first_failure_at: float, now: float,
              rng: random.Random | None = None, pinned_fallback: str | None = None) -> Decision:
    rng = rng or random.Random()
    failed = history[-1].model
    cat = failure.category

    def remaining(action: str) -> int:
        return max(0, policy.max_attempts - len(history) - (1 if action in ("retry", "switch") else 0))

    def done(action: str, reason: str, model: str | None = None, delay: float = 0.0) -> Decision:
        return Decision(action, model, delay, reason, remaining(action))

    if cat is Category.CANCELLED:
        return done("cancelled", "cancelled by user")
    if cat in (Category.AUTH, Category.CONFIG_FATAL):
        return done("fatal", f"{cat.value}: not recoverable")
    if len(history) >= policy.max_attempts:
        return done("exhausted", f"max attempts ({policy.max_attempts}) reached")
    budget_left = policy.recovery_budget - (now - first_failure_at)
    if budget_left < 0:
        return done("exhausted", "recovery budget exhausted")

    base = policy.backoff[min(len(history) - 1, len(policy.backoff) - 1)]
    delay = base * (1 + rng.uniform(-policy.jitter, policy.jitter))

    def switch(pool: Sequence[str], why: str) -> Decision:
        for model in pool:
            if model != failed and registry.allow(f"model:{model}"):
                return done("switch", why, model, delay if delay <= budget_left else 0.0)
        return done("exhausted", f"{why}; no usable alternative model")

    ordered = list(dict.fromkeys(([pinned_fallback] if pinned_fallback else []) + list(candidates)))

    if cat is Category.GLOBAL_QUOTA:
        registry.trip("account:openrouter")
        provider = failed.split("/")[0]
        return switch([m for m in ordered if m.split("/")[0] != provider], "global quota hit")
    if cat is Category.MODEL_RATE_LIMIT:
        registry.trip(f"model:{failed}", failure.retry_after or policy.cooldown_seconds)
        return switch(ordered, f"{failed} rate limited")
    if cat is Category.MODEL_UNAVAILABLE:
        registry.trip(f"model:{failed}", 3600.0)
        return switch(ordered, f"{failed} unavailable")

    tried = sum(1 for a in history if a.model == failed)
    if tried < 1 + policy.same_model_retries and not registry.is_open(f"model:{failed}"):
        delay = max(delay, failure.retry_after or 0.0)
        if delay > budget_left:
            return done("exhausted", "retry delay exceeds recovery budget")
        return done("retry", f"{cat.value}: retrying {failed}", failed, delay)
    return switch(ordered, f"{cat.value}: switching after {tried} attempt(s) on {failed}")
