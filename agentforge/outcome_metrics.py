"""Versioned, local-only outcome metrics; unknown usage is not zero."""
from __future__ import annotations

import json
import math
import time

MCP_SOURCES = ("codex", "claude")
MAX_HOURS = 90 * 24


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS metric_tool_outcomes (
        run_id TEXT NOT NULL, source TEXT NOT NULL, call_id TEXT NOT NULL,
        at REAL NOT NULL, ok INTEGER NOT NULL CHECK(ok IN (0,1)),
        PRIMARY KEY(run_id,source,call_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS metric_tool_window ON metric_tool_outcomes(at,run_id)")
    db.execute("CREATE INDEX IF NOT EXISTS metric_task_end ON tasks(ended_at,run_id)")


def record(store, run_id, source, call_id, ok, *, at=None):
    if (not isinstance(run_id, str) or not run_id or source not in MCP_SOURCES
        or not isinstance(call_id, str) or not 1 <= len(call_id) <= 256 or type(ok) is not bool):
        return
    with store.connect() as db:
        db.execute("INSERT OR IGNORE INTO metric_tool_outcomes VALUES(?,?,?,?,?)",
                   (run_id, source, call_id, time.time() if at is None else at, int(ok)))


def _amount(value, *, tokens=False):
    if tokens:
        return value if type(value) is int and 0 <= value <= 2**63-1 else None
    return value if type(value) in (int, float) and 0 <= value <= 1e12 else None


def _usage(raw):
    try:
        d = json.loads(raw or "{}")
    except (ValueError, TypeError):
        d = {}
    if not isinstance(d, dict):
        d = {}
    i = _amount(d.get("input_tokens"), tokens=True)
    o = _amount(d.get("output_tokens"), tokens=True)
    return (i + o if i is not None and o is not None else None, _amount(d.get("cost_usd")))


def report(store, hours=24, *, run_id=None, now=None):
    from .db import TERMINAL

    if type(hours) is not int or not 1 <= hours <= MAX_HOURS:
        raise ValueError(f"Hours must be an integer from 1 to {MAX_HOURS}")
    end = time.time() if now is None else now
    start = end - hours * 3600
    terminal = tuple(sorted(TERMINAL))
    placeholders = ",".join("?" for _ in terminal)
    scope_task = " AND t.run_id=?" if run_id else ""
    scope_tool = " AND run_id=?" if run_id else ""
    extra = (run_id,) if run_id else ()
    units = {}
    with store.connect() as db:
        db.execute("BEGIN")  # One SQLite snapshot for the cohort and the tool denominator.
        rows = db.execute(f"""
            SELECT t.id,t.status,t.reviewed,t.accepted,t.rework,t.validation_status,t.task_kind,t.integrated_at,
                   a.id AS attempt_id,a.ended_at AS attempt_end,a.usage AS attempt_usage
            FROM tasks t JOIN attempts a ON a.task_id=t.id
            WHERE t.ended_at>=? AND t.ended_at<? AND t.status IN ({placeholders}){scope_task}
            """, (start, end, *terminal, *extra))
        for r in rows:
            success = (r["status"] == "completed" and r["reviewed"] == 1 and r["accepted"] == 1
                       and r["rework"] == 0 and r["validation_status"] in ("passed", "not_requested")
                       and (r["task_kind"] != "code_change" or r["integrated_at"] is not None))
            task = units.setdefault(r["id"], [success, 0, 0.0])
            t, c = _usage(r["attempt_usage"]) if r["attempt_end"] is not None else (None, None)
            task[1] = task[1] + t if task[1] is not None and t is not None else None
            task[2] = task[2] + c if task[2] is not None and c is not None else None
        tools = {r["source"]: {"observed": r["n"], "successful": r["ok"]} for r in db.execute(
            f"SELECT source,COUNT(*) n,SUM(ok) ok FROM metric_tool_outcomes "
            f"WHERE at>=? AND at<?{scope_tool} GROUP BY source", (start, end, *extra))}
    successes = sum(t[0] for t in units.values())
    tok = [t[1] for t in units.values() if t[1] is not None]
    cost = [t[2] for t in units.values() if t[2] is not None]
    calls = sum(r["observed"] for r in tools.values())
    ok = sum(r["successful"] for r in tools.values())
    return {"schema_version": 1, "window": {"start": start,"end": end,"hours": hours,"run_id": run_id},
            "successful_tasks": successes, "terminal_attempted_tasks":len(units),
            "successful_tasks_per_hour": successes / hours,
            "tokens_per_successful_task": sum(tok) / successes if successes and len(tok) == len(units) else None,
            "cost_per_successful_task_usd": math.fsum(cost) / successes if successes and len(cost) == len(units) else None,
            "tool_call_success_rate": ok / calls if calls else None,
            "coverage": {"tasks_with_tokens":len(tok), "tasks_with_cost":len(cost),
                         "observed_tool_calls":calls, "successful_tool_calls":ok,
                         "tool_calls_by_coordinator":tools}}
