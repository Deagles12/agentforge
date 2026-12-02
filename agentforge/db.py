from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from contextlib import contextmanager


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, prompt TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued', model TEXT, worktree TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0, error TEXT,
                    input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
                    context TEXT NOT NULL DEFAULT '', files_json TEXT NOT NULL DEFAULT '[]',
                    tests_json TEXT NOT NULL DEFAULT '[]', validation_status TEXT NOT NULL DEFAULT 'not_requested',
                    reviewed INTEGER NOT NULL DEFAULT 0, accepted INTEGER NOT NULL DEFAULT 0,
                    rework INTEGER NOT NULL DEFAULT 0,
                    created REAL NOT NULL, updated REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dependencies (
                    task_id TEXT NOT NULL, depends_on TEXT NOT NULL,
                    PRIMARY KEY(task_id, depends_on)
                );
                CREATE TABLE IF NOT EXISTS logs (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL, at REAL NOT NULL,
                    level TEXT NOT NULL, message TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS control (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT OR IGNORE INTO control(key,value) VALUES ('queue','running');
                INSERT OR IGNORE INTO control(key,value) VALUES ('max_workers','3');
            """)
            columns={row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            migrations={"context":"TEXT NOT NULL DEFAULT ''","files_json":"TEXT NOT NULL DEFAULT '[]'",
                        "tests_json":"TEXT NOT NULL DEFAULT '[]'","validation_status":"TEXT NOT NULL DEFAULT 'not_requested'",
                        "reviewed":"INTEGER NOT NULL DEFAULT 0","accepted":"INTEGER NOT NULL DEFAULT 0",
                        "rework":"INTEGER NOT NULL DEFAULT 0"}
            for name,definition in migrations.items():
                if name not in columns:db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def add_task(self, title: str, prompt: str, depends_on: list[str] | None = None,
                 context: str = "", files: list[str] | None = None, tests: list[str] | None = None) -> str:
        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self.connect() as db:
            db.execute("INSERT INTO tasks(id,title,prompt,context,files_json,tests_json,created,updated) VALUES(?,?,?,?,?,?,?,?)",
                       (task_id,title,prompt,context[:8000],json.dumps((files or [])[:40]),json.dumps((tests or [])[:10]),now,now))
        for parent in depends_on or []:
            self.add_dependency(task_id, parent)
        self.log(task_id, "INFO", "Task queued")
        return task_id

    def add_dependency(self, task_id: str, depends_on: str) -> None:
        with self.connect() as db:
            ids = {r[0] for r in db.execute("SELECT id FROM tasks")}
            if task_id not in ids or depends_on not in ids or task_id == depends_on:
                raise ValueError("Dependency must reference two distinct existing tasks")
            graph = {}
            for child, parent in db.execute("SELECT task_id,depends_on FROM dependencies"):
                graph.setdefault(child, set()).add(parent)
            graph.setdefault(task_id, set()).add(depends_on)
            pending = [depends_on]
            seen = set()
            while pending:
                node = pending.pop()
                if node == task_id:
                    raise ValueError("Dependency would create a cycle")
                if node not in seen:
                    seen.add(node)
                    pending.extend(graph.get(node, ()))
            db.execute("INSERT OR IGNORE INTO dependencies(task_id,depends_on) VALUES(?,?)", (task_id, depends_on))

    def ready_tasks(self, limit: int) -> list[dict]:
        with self.connect() as db:
            rows = db.execute("""
                SELECT t.* FROM tasks t WHERE t.status='queued'
                AND NOT EXISTS (
                    SELECT 1 FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                    WHERE d.task_id=t.id AND p.status!='completed'
                ) ORDER BY t.created LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    def claim_ready_tasks(self, max_workers: int) -> list[dict]:
        """Atomically claim queued tasks so GUI and MCP schedulers share one limit."""
        maximum = max(1, min(5, int(max_workers)))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('starting','running')").fetchone()[0]
            slots = maximum - active
            if slots <= 0:
                return []
            rows = db.execute("""
                SELECT t.* FROM tasks t WHERE t.status='queued'
                AND NOT EXISTS (
                    SELECT 1 FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                    WHERE d.task_id=t.id AND p.status!='completed'
                ) ORDER BY t.created LIMIT ?
            """, (slots,)).fetchall()
            for row in rows:
                db.execute("UPDATE tasks SET status='starting',updated=? WHERE id=? AND status='queued'", (time.time(),row['id']))
            return [dict(r) for r in rows]

    def update_task(self, task_id: str, **fields) -> None:
        allowed = {"status","model","worktree","attempts","error","input_tokens","output_tokens","cost_usd"}
        updates = {k:v for k,v in fields.items() if k in allowed}
        if not updates: return
        updates["updated"] = time.time()
        sql = ",".join(f"{k}=?" for k in updates)
        with self.connect() as db:
            db.execute(f"UPDATE tasks SET {sql} WHERE id=?", [*updates.values(),task_id])

    def record_review(self, task_id: str, *, accepted: bool, rework: bool) -> None:
        with self.connect() as db:
            cursor=db.execute("UPDATE tasks SET reviewed=1,accepted=?,rework=?,updated=? WHERE id=?",
                              (int(accepted),int(rework),time.time(),task_id))
            if not cursor.rowcount:raise ValueError("Unknown task id")

    def record_validation(self, task_id: str, status: str) -> None:
        if status not in {"passed","failed","not_requested"}:raise ValueError("Invalid validation status")
        with self.connect() as db:
            db.execute("UPDATE tasks SET validation_status=?,updated=? WHERE id=?",(status,time.time(),task_id))

    def model_stats(self) -> dict[str,dict]:
        with self.connect() as db:
            rows=db.execute("""
                SELECT model,COUNT(*) reviewed,SUM(accepted) accepted,SUM(rework) rework,
                       SUM(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)) tokens
                FROM tasks WHERE reviewed=1 AND model IS NOT NULL GROUP BY model
            """).fetchall()
            return {r["model"]:{"reviewed":r["reviewed"],"accepted":r["accepted"],"rework":r["rework"],"tokens":r["tokens"]} for r in rows}

    def log(self, task_id: str, level: str, message: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)", (task_id,time.time(),level,message[:8000]))

    def logs(self, task_id: str | None = None, limit: int = 300) -> list[dict]:
        with self.connect() as db:
            if task_id:
                rows = db.execute("SELECT * FROM logs WHERE task_id=? ORDER BY id DESC LIMIT ?",(task_id,limit))
            else:
                rows = db.execute("SELECT * FROM logs ORDER BY id DESC LIMIT ?",(limit,))
            return [dict(r) for r in rows]

    def set_control(self, key: str, value: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO control(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,value))

    def get_control(self, key: str, default: str = "") -> str:
        with self.connect() as db:
            row = db.execute("SELECT value FROM control WHERE key=?",(key,)).fetchone()
            return row[0] if row else default

    def snapshot(self) -> dict:
        with self.connect() as db:
            tasks = [dict(r) for r in db.execute("SELECT id,title,status,model,worktree,attempts,error,input_tokens,output_tokens,cost_usd,validation_status,reviewed,accepted,rework,created,updated FROM tasks ORDER BY created DESC")]
            deps = [dict(task_id=r[0],depends_on=r[1]) for r in db.execute("SELECT task_id,depends_on FROM dependencies")]
            totals = db.execute("SELECT SUM(input_tokens),SUM(output_tokens),SUM(cost_usd) FROM tasks").fetchone()
            queue = self.get_control("queue","running")
            workers = self.get_control("max_workers","3")
        return {"tasks":tasks,"dependencies":deps,"queue":queue,"max_workers":int(workers),"usage":{"input_tokens":totals[0],"output_tokens":totals[1],"cost_usd":totals[2]},"logs":self.logs(limit=100)}
