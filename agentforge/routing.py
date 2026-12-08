from __future__ import annotations

import math
import re
import statistics

from .providers import Model


SCRIPT_PATTERNS = (
    r"\b(run|execute)\b.*\b(existing|current)\b.*\b(tests?|test suite|lint|formatter)\b",
    r"\b(git status|list files|search for|count lines|format files)\b",
)
HIGH_RISK = re.compile(r"\b(auth|authentication|authorization|security|migration|database schema|architecture|deployment|billing|payment|permission|crypto|concurren(?:cy|t))\b", re.I)
MAX_FILES = 8
MAX_CONTEXT_TOKENS = 60000
TRIAL_SAMPLES = 3


def recommend_route(prompt: str, *, independent: bool = False, complexity: str | None = None,
                    risk: str | None = None, accepted_rate: float = 0.0, samples: int = 0,
                    task_kind: str | None = None, deterministic: bool | None = None,
                    files: list | None = None, needs_tools: bool | None = None,
                    context_tokens: int | None = None) -> dict:
    """Structured coordinator fields win; the English keyword regexes only apply when a field is missing.

    task_kind and needs_tools are accepted for callers that filter models by them; they do not change the route.
    """
    text=prompt.strip()
    if deterministic is True:
        return {"route":"script","reason":"Coordinator marked the task deterministic; no model call is needed."}
    if deterministic is None and any(re.search(pattern,text,re.I) for pattern in SCRIPT_PATTERNS):
        return {"route":"script","reason":"A deterministic local command covers this request (keyword fallback: the coordinator gave no `deterministic` value); no model call is needed."}
    if files is not None and len(files)>MAX_FILES:
        return {"route":"codex","reason":f"The task touches {len(files)} files, over the {MAX_FILES}-file cap for delegated workers."}
    if context_tokens is not None and context_tokens>MAX_CONTEXT_TOKENS:
        return {"route":"codex","reason":f"The task needs about {context_tokens} context tokens, over the {MAX_CONTEXT_TOKENS}-token cap for delegated workers."}
    keyword_risk = risk is None and HIGH_RISK.search(text)
    if keyword_risk or risk=="high" or complexity=="high":
        suffix=" (keyword fallback: the coordinator gave no `risk` value)." if keyword_risk else ""
        return {"route":"codex","reason":"High-risk or architectural decisions stay with Codex"+(suffix or ".")}
    if not independent or complexity not in {"low","medium"} or risk not in {"low","medium"}:
        return {"route":"codex","reason":"The task is not yet bounded and low-risk enough to delegate."}
    minimum_samples=3 if complexity=="low" and risk=="low" else 5
    threshold=0.75 if minimum_samples==3 else 0.85
    if samples<minimum_samples:
        return {"route":"trial","reason":f"Collect a measured quality sample first ({samples}/{minimum_samples} reviewed workers)."}
    if accepted_rate<threshold:
        return {"route":"codex","reason":f"Observed worker acceptance {accepted_rate:.0%} is below the {threshold:.0%} threshold."}
    return {"route":"worker","reason":f"Observed quality supports delegation ({accepted_rate:.0%} acceptance across {samples} reviews)."}


ROUTE_KEYS = ("independent","complexity","risk","task_kind","deterministic","files","needs_tools","context_tokens")


def route_args(args: dict) -> dict:
    return {key:args[key] for key in ROUTE_KEYS if args.get(key) is not None}


def _wilson(successes: float, total: float, z: float = 1.96) -> tuple[float, float]:
    p = successes / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


def _penalty(value, known: list[float], cap: float) -> float:
    if value is None or len(known) < 2:
        return 0.0
    median = statistics.median(known)
    return cap * min(1.0, max(0.0, value / median - 1) / 2) if median > 0 else 0.0


def rank_models(models: list[dict | Model], stats: dict[str,dict], *, free_only: bool = True,
                kind: str | None = None, cooldowns=None) -> list[dict]:
    """Rank by a lower confidence bound on success, so a model is never penalised for having run more tasks.

    Review acceptance and attempt success each get a Beta(3,1) prior (optimistic but uncertain for unknown
    models), are Wilson-bounded, then blended by sample weight. Token and latency penalties are bounded.
    """
    rows=[]
    for item in models:
        if isinstance(item,Model):
            row={"id":item.id,"provider":item.provider,"free":item.free}
        else:row=dict(item)
        if free_only and not row.get("free",False):continue
        rows.append(row)
    observed={row["id"]:stats.get(row["id"],{}) for row in rows}
    tokens_known=[s["tokens_per_success"] for s in observed.values() if s.get("tokens_per_success")]
    latency_known=[s["avg_duration"] for s in observed.values() if s.get("avg_duration")]
    for row in rows:
        s=observed[row["id"]]
        reviewed=int(s.get("reviewed",0)); accepted=int(s.get("accepted",0)); tokens=int(s.get("tokens",0))
        attempts=int(s.get("attempts",0)); ok=int(s.get("ok_attempts",0))
        review_bound=_wilson(accepted+3,reviewed+4)[0]
        attempt_bound=_wilson(ok+3,attempts+4)[0]
        weight_review,weight_attempt=2*reviewed,attempts
        if weight_review+weight_attempt:
            base=(weight_review*review_bound+weight_attempt*attempt_bound)/(weight_review+weight_attempt)
        else:base=_wilson(3,4)[0]
        low,high=_wilson(accepted+ok+3,reviewed+attempts+4)
        score=base-_penalty(s.get("tokens_per_success"),tokens_known,0.15)-_penalty(s.get("avg_duration"),latency_known,0.1)
        row.update({"reviewed":reviewed,"accepted_rate":accepted/reviewed if reviewed else 0.0,"observed_tokens":tokens,
                    "efficiency_score":score,"score":score,"uncertainty":high-low,"attempts":attempts,
                    "failure_rate":float(s.get("failure_rate",0.0)),"trial":reviewed<TRIAL_SAMPLES,
                    "cooling":bool(cooldowns is not None and cooldowns.is_open(f"model:{row['id']}"))})
        if kind is not None:row["kind_tasks"]=int(s.get("tasks_by_kind",{}).get(kind,0))
    return sorted(rows,key=lambda row:(row["cooling"],-row["score"],row["id"]))
