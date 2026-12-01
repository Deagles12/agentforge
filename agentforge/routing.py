from __future__ import annotations

import re

from .providers import Model


SCRIPT_PATTERNS = (
    r"\b(run|execute)\b.*\b(existing|current)\b.*\b(tests?|test suite|lint|formatter)\b",
    r"\b(git status|list files|search for|count lines|format files)\b",
)
HIGH_RISK = re.compile(r"\b(auth|authentication|authorization|security|migration|database schema|architecture|deployment|billing|payment|permission|crypto|concurren(?:cy|t))\b", re.I)


def recommend_route(prompt: str, *, independent: bool = False, complexity: str | None = None,
                    risk: str | None = None, accepted_rate: float = 0.0, samples: int = 0) -> dict:
    text=prompt.strip()
    if any(re.search(pattern,text,re.I) for pattern in SCRIPT_PATTERNS):
        return {"route":"script","reason":"A deterministic local command covers this request; no model call is needed."}
    if HIGH_RISK.search(text) or risk=="high" or complexity=="high":
        return {"route":"codex","reason":"High-risk or architectural decisions stay with Codex."}
    if not independent or complexity not in {"low","medium"} or risk not in {"low","medium"}:
        return {"route":"codex","reason":"The task is not yet bounded and low-risk enough to delegate."}
    minimum_samples=3 if complexity=="low" and risk=="low" else 5
    threshold=0.75 if minimum_samples==3 else 0.85
    if samples<minimum_samples:
        return {"route":"trial","reason":f"Collect a measured quality sample first ({samples}/{minimum_samples} reviewed workers)."}
    if accepted_rate<threshold:
        return {"route":"codex","reason":f"Observed worker acceptance {accepted_rate:.0%} is below the {threshold:.0%} threshold."}
    return {"route":"worker","reason":f"Observed quality supports delegation ({accepted_rate:.0%} acceptance across {samples} reviews)."}


def rank_models(models: list[dict | Model], stats: dict[str,dict], *, free_only: bool = True) -> list[dict]:
    rows=[]
    for item in models:
        if isinstance(item,Model):
            row={"id":item.id,"provider":item.provider,"free":item.free}
        else:row=dict(item)
        if free_only and not row.get("free",False):continue
        observed=stats.get(row["id"],{})
        reviewed=int(observed.get("reviewed",0)); accepted=int(observed.get("accepted",0)); tokens=int(observed.get("tokens",0))
        success=accepted/reviewed if reviewed else 0.0
        efficiency=success/(1+tokens/1000) if reviewed else 0.0
        row.update({"reviewed":reviewed,"accepted_rate":success,"observed_tokens":tokens,"efficiency_score":efficiency})
        rows.append(row)
    return sorted(rows,key=lambda row:(row["efficiency_score"],row["accepted_rate"],row["id"]),reverse=True)
