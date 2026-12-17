from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from contextlib import contextmanager

from .validation import STATES
from .outcome_metrics import initialize as initialize_outcome_metrics


TERMINAL = {'completed','failed','validation_failed','cancelled','blocked','recovery_exhausted'}
DEAD = {'failed','recovery_exhausted','cancelled','blocked'}
TASK_KINDS = ('code_change','research','review','test','command')


def recovery_view(task, attempt, max_attempts):
    terminal = task['status'] in TERMINAL
    return {'status':task['status'],'owner':task.get('owner'),'attempt':attempt,
            'attempts_remaining':0 if terminal else max(0,max_attempts-attempt),'next_retry_at':task.get('next_retry_at'),
            'fallback_allowed':task['status']=='recovery_exhausted' and task.get('owner')=='coordinator',
            'fallback_reason':task.get('fallback_reason'),'error_category':task.get('error_category')}


STACK_BY_EXT = {"py":"py","js":"js","jsx":"js","mjs":"js","ts":"ts","tsx":"ts","cs":"cs","gd":"gd","md":"md"}


def stack_of(files_json: str | None) -> str | None:
    """Most common known language tag among a task's files (first seen wins ties); None when no file is recognised."""
    try:files=json.loads(files_json or "[]")
    except ValueError:return None
    tags=[STACK_BY_EXT[f.rsplit(".",1)[-1].lower()] for f in files if isinstance(f,str) and "." in f and f.rsplit(".",1)[-1].lower() in STACK_BY_EXT]
    return max(tags,key=tags.count) if tags else None


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.wake_file = self.path.with_name('wake')  # touched by every enqueue so another process's scheduler notices within ~0.1 s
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
            db.execute("BEGIN IMMEDIATE")
            columns={row[1] for row in db.execute("PRAGMA table_info(tasks)")}
            migrations={"context":"TEXT NOT NULL DEFAULT ''","files_json":"TEXT NOT NULL DEFAULT '[]'",
                        "tests_json":"TEXT NOT NULL DEFAULT '[]'","validation_status":"TEXT NOT NULL DEFAULT 'not_requested'",
                        "reviewed":"INTEGER NOT NULL DEFAULT 0","accepted":"INTEGER NOT NULL DEFAULT 0",
                        "rework":"INTEGER NOT NULL DEFAULT 0", "run_id":"TEXT",
                        "started_at":"REAL", "ended_at":"REAL", "cached_input_tokens":"INTEGER", "cache_creation_tokens":"INTEGER",
                        "worker_pid":"INTEGER", "integrated_at":"REAL", "retry_of":"TEXT", "base_commit":"TEXT",
                        "owner":"TEXT NOT NULL DEFAULT 'worker'", "generation":"INTEGER NOT NULL DEFAULT 0",
                        "next_retry_at":"REAL", "recovery_started_at":"REAL", "error_category":"TEXT", "fallback_reason":"TEXT",
                        "task_kind":"TEXT NOT NULL DEFAULT 'code_change'", "idempotency_key":"TEXT",
                        "cancel_requested":"INTEGER NOT NULL DEFAULT 0",
                        "integrated_commit":"TEXT", "acceptance_json":"TEXT", "attempt_floor":"INTEGER NOT NULL DEFAULT 0"}
            for name,definition in migrations.items():
                if name not in columns:db.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                id TEXT PRIMARY KEY, task_id TEXT NOT NULL, number INTEGER, generation INTEGER, model TEXT,
                harness TEXT, slot INTEGER, started_at REAL, ended_at REAL, heartbeat_at REAL, exit_code INTEGER,
                category TEXT, error TEXT, usage TEXT, next_retry_at REAL, fallback_reason TEXT, worktree TEXT, base_commit TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS attempts_task ON attempts(task_id,number)")
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, prompt TEXT NOT NULL, state TEXT NOT NULL,
                started_at REAL NOT NULL, ended_at REAL, usage TEXT, result TEXT)""")
            run_columns = {row[1] for row in db.execute('PRAGMA table_info(runs)')}
            for name, definition in {'coordinator':"TEXT NOT NULL DEFAULT 'codex'",'requested_model':'TEXT',
                                     'model':'TEXT','auth_method':'TEXT','effort':'TEXT'}.items():
                if name not in run_columns:
                    db.execute(f'ALTER TABLE runs ADD COLUMN {name} {definition}')
            existing_events = db.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone()
            db.execute("""CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, task_id TEXT,
                at REAL NOT NULL, source TEXT NOT NULL, level TEXT NOT NULL,
                type TEXT NOT NULL, message TEXT NOT NULL)""")
            if not existing_events:
                db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                    SELECT tasks.run_id,logs.task_id,logs.at,'worker',lower(logs.level),'worker.log',logs.message
                    FROM logs LEFT JOIN tasks ON tasks.id=logs.task_id ORDER BY logs.id""")
            db.execute("CREATE INDEX IF NOT EXISTS events_run ON events(run_id,id)")
            db.execute("CREATE INDEX IF NOT EXISTS events_task ON events(task_id,id)")
            db.execute('''CREATE TABLE IF NOT EXISTS usage_samples (
                id INTEGER PRIMARY KEY, entity TEXT NOT NULL, run_id TEXT, task_id TEXT,
                provider TEXT NOT NULL, model TEXT, at REAL NOT NULL, usage TEXT NOT NULL, final INTEGER NOT NULL)''')
            db.execute('CREATE INDEX IF NOT EXISTS samples_entity ON usage_samples(entity,id)')
            db.execute("CREATE INDEX IF NOT EXISTS tasks_run ON tasks(run_id,created)")
            db.execute("CREATE INDEX IF NOT EXISTS tasks_model ON tasks(model,created)")
            db.execute("CREATE INDEX IF NOT EXISTS tasks_retry ON tasks(retry_of)")
            initialize_outcome_metrics(db)
            db.execute("DROP TRIGGER IF EXISTS event_task_update")
            db.execute("""CREATE TRIGGER event_task_update AFTER UPDATE ON tasks BEGIN
                INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES(NEW.run_id,NEW.id,NEW.updated,
                    CASE WHEN NEW.reviewed != OLD.reviewed OR NEW.accepted != OLD.accepted THEN 'review'
                         WHEN NEW.validation_status != OLD.validation_status OR NEW.status='testing' THEN 'validation'
                         ELSE 'worker' END,
                    CASE WHEN NEW.status IN ('failed','validation_failed','recovery_exhausted') THEN 'error' ELSE 'info' END,
                    'task.changed',NEW.title || ' · ' || NEW.status);
            END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS event_log_insert AFTER INSERT ON logs BEGIN
                INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES((SELECT run_id FROM tasks WHERE id=NEW.task_id),NEW.task_id,NEW.at,
                       CASE WHEN (SELECT status FROM tasks WHERE id=NEW.task_id)='testing'
                            THEN 'validation' ELSE 'worker' END,
                       lower(NEW.level),'worker.log',NEW.message);
            END""")

    def emit(self, source, kind, message, *, run_id=None, level='info'):
        with self.connect() as db:
            db.execute("INSERT INTO events(run_id,at,source,level,type,message) VALUES(?,?,?,?,?,?)",
                       (run_id,time.time(),source,level,kind,str(message)[:8000]))

    def events(self, *, after=None, before=None, run_id=None, task_id=None, limit=100, errors=False, model=None):
        clauses, args = [], []
        for condition, value in [('id>?', after), ('id<?', before), ('run_id=?', run_id), ('task_id=?', task_id)]:
            if value is not None:
                clauses.append(condition)
                args.append(value)
        if errors:
            clauses.append("level='error'")
        if model:
            clauses.append('task_id IN (SELECT id FROM tasks WHERE model=?)')
            args.append(model)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        order = 'ASC' if after is not None else 'DESC'
        with self.connect() as db:
            rows = db.execute(f'SELECT * FROM events{where} ORDER BY id {order} LIMIT ?',
                              (*args, max(1,min(500,limit))))
            result = [dict(row) for row in rows]
        return result if after is not None else result[::-1]

    def event_cursor(self):
        with self.connect() as db:
            return db.execute('SELECT COALESCE(MAX(id),0) FROM events').fetchone()[0]

    def begin_run(self, prompt, coordinator='codex', *, requested_model=None, effort=None):
        run_id = uuid.uuid4().hex
        with self.connect() as db:
            now = time.time()
            db.execute("INSERT INTO runs(id,prompt,state,started_at,coordinator,requested_model,effort) VALUES(?,?,'starting',?,?,?,?)",
                       (run_id,prompt,now,coordinator,requested_model,effort))
            db.execute("""INSERT INTO events(run_id,at,source,level,type,message)
                         VALUES(?,?,'system','info','run.starting','Сесія створена')""",(run_id,now))
        return run_id

    def update_run(self, run_id, state, *, ended_at=None, usage=None, result=None,model=None,auth_method=None):
        with self.connect() as db:
            db.execute('UPDATE runs SET state=?,ended_at=?,usage=?,result=?,model=COALESCE(?,model),auth_method=COALESCE(?,auth_method) WHERE id=?',
                       (state,ended_at,json.dumps(usage) if usage is not None else None,result,model,auth_method,run_id))
            if ended_at is not None:
                db.execute("""UPDATE tasks SET status='cancelled',updated=?,ended_at=?,error='Session ended'
                    WHERE run_id=? AND status IN ('queued','starting','running','testing','retry_wait')""",(ended_at,ended_at,run_id))
        self.emit('system','run.' + state,state,run_id=run_id)

    def record_usage(self, usage, *, run_id=None, task_id=None, provider='codex', model=None, final=False):
        if not usage or (not run_id and not task_id):
            return
        entity = ('task:' + task_id) if task_id else ('run:' + run_id)
        payload = json.dumps(usage,sort_keys=True)
        now = time.time()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT usage,model,final FROM usage_samples WHERE entity=? ORDER BY id DESC LIMIT 1',(entity,)).fetchone()
            if previous and tuple(previous)==(payload,model,int(final)):
                return
            if task_id:
                row = db.execute('SELECT run_id FROM tasks WHERE id=?',(task_id,)).fetchone()
                run_id = row['run_id'] if row else run_id
                keys = ('input_tokens','output_tokens','cached_input_tokens','cache_creation_tokens','cost_usd')
                db.execute('UPDATE tasks SET '+','.join(key+'=?' for key in keys)+' WHERE id=?',
                           (*[usage.get(key) for key in keys],task_id))
            else:
                db.execute('UPDATE runs SET usage=?, model=COALESCE(?,model) WHERE id=?',(payload,model,run_id))
            db.execute('INSERT INTO usage_samples(entity,run_id,task_id,provider,model,at,usage,final) VALUES(?,?,?,?,?,?,?,?)',
                       (entity,run_id,task_id,provider,model,now,payload,int(final)))
            db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                       VALUES(?,?,?,?,'info','usage.snapshot','Показники використання оновлено')""",
                       (run_id,task_id,now,'worker' if task_id else provider))

    def usage_series(self, run_id=None, since=None, empty=False):
        if empty:
            return []
        with self.connect() as db:
            rows = db.execute('''WITH samples AS (
                SELECT * FROM usage_samples WHERE (? IS NULL OR run_id=?) AND (? IS NULL OR at>=?) ORDER BY id DESC LIMIT 4000
                ) SELECT s.*, (SELECT p.usage FROM usage_samples p WHERE p.entity=s.entity AND p.id<s.id ORDER BY p.id DESC LIMIT 1) previous_usage
                    FROM samples s ORDER BY s.id''',(run_id,run_id,since,since))
            points = []
            for row in rows:
                data = json.loads(row['usage'])
                before = json.loads(row['previous_usage']) if row['previous_usage'] else {}
                delta = {key:value-(before.get(key) or 0) for key,value in data.items()
                         if isinstance(value,(int,float)) and (key!='turns')}
                points.append(dict(delta,at=row['at'],provider=row['provider'],model=row['model'],task_id=row['task_id'],run_id=row['run_id']))
            task_rows = db.execute('''SELECT id,run_id,model,COALESCE(ended_at,updated) at,input_tokens,output_tokens,
                cached_input_tokens,cache_creation_tokens,cost_usd FROM tasks t WHERE (? IS NULL OR t.run_id=?)
                AND (? IS NULL OR COALESCE(ended_at,updated)>=?) AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL OR cost_usd IS NOT NULL)
                AND NOT EXISTS (SELECT 1 FROM usage_samples s WHERE s.entity='task:'||t.id) ORDER BY at DESC LIMIT 1000''',
                (run_id,run_id,since,since))
            points.extend(dict(row,provider='openrouter',task_id=row['id']) for row in task_rows)
            run_rows = db.execute('''SELECT id,coordinator,model,COALESCE(ended_at,started_at) at,usage FROM runs r
                WHERE (? IS NULL OR r.id=?) AND (? IS NULL OR COALESCE(ended_at,started_at)>=?) AND usage IS NOT NULL
                AND NOT EXISTS (SELECT 1 FROM usage_samples s WHERE s.entity='run:'||r.id) ORDER BY at DESC LIMIT 1000''',
                (run_id,run_id,since,since))
            points.extend(dict(json.loads(row['usage']),provider=row['coordinator'],model=row['model'],at=row['at'],run_id=row['id']) for row in run_rows)
        return sorted(points,key=lambda point:point['at'])

    def runs(self, limit=50, offset=0):
        with self.connect() as db:
            rows = [dict(row) for row in db.execute('SELECT * FROM runs ORDER BY started_at DESC LIMIT ? OFFSET ?',
                                                    (limit,offset))]
        for row in rows:
            row['usage'] = json.loads(row['usage']) if row['usage'] else None
        return rows

    def history(self, limit, offset, *, query='', state='', coordinator='', since=None, until=None, run_id=None, task_id=None, model=None):
        query = query.casefold()
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT id,state,coordinator,model,requested_model,
                started_at,ended_at,substr(prompt,1,240) preview FROM runs
                WHERE (?='' OR instr(casefold(prompt),?)>0 OR instr(casefold(COALESCE(model,'')),?)>0
                    OR instr(casefold(COALESCE(requested_model,'')),?)>0)
                AND (?='' OR state=?) AND (?='' OR coordinator=?)
                AND (? IS NULL OR started_at>=?) AND (? IS NULL OR started_at<?)
                AND (? IS NULL OR id=?) AND (? IS NULL OR id IN (SELECT run_id FROM tasks WHERE id=?))
                AND (? IS NULL OR model=? OR requested_model=? OR id IN (SELECT run_id FROM tasks WHERE model=?))
                ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?''',
                (query,query,query,query,state,state,coordinator,coordinator,since,since,until,until,
                 run_id,run_id,task_id,task_id,model,model,model,model,limit,offset))]

    def run_detail(self, run_id):
        with self.connect() as db:
            row = db.execute('SELECT * FROM runs WHERE id=?',(run_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result['usage'] = json.loads(result['usage']) if result['usage'] else None
        return result

    def tasks(self, limit=50, offset=0, run_id=None, query='', state='', oldest=False, *, model=None, executions=False, id_query=''):
        filters = {
            'running': "status IN ('starting','running')",
            'integrated': 'integrated_at IS NOT NULL',
            'reviewing': "status='completed' AND reviewed=0",
            'accepted': 'reviewed=1 AND accepted=1',
            'failed': "status IN ('failed','validation_failed','blocked','recovery_exhausted')",
            'retrying': "status='retry_wait'",
            'exhausted': "status='recovery_exhausted'",
        }
        condition = filters.get(state, "(?='' OR status=?)")
        status_args = () if state in filters else (state,state)
        order = 'ASC' if oldest else 'DESC'
        with self.connect() as db:
            rows = db.execute(f'''SELECT * FROM tasks WHERE (? IS NULL OR run_id=?)
                AND (? IS NULL OR model=?) AND (?=0 OR model IS NOT NULL OR started_at IS NOT NULL)
                AND (instr(casefold(title),?)>0 OR instr(id,?)>0 OR ?='') AND (?='' OR instr(id,?)>0) AND {condition}
                ORDER BY created {order},id LIMIT ? OFFSET ?''',
                              (run_id,run_id,model,model,int(executions),query.casefold(),query,query,id_query,id_query,*status_args,limit,offset))
            return [dict(row) for row in rows]

    def pending_native_reviews(self, run_prompt, reviewable_states):
        with self.connect() as db:
            rows = db.execute('''SELECT t.id,t.run_id,t.title,t.model,t.status,t.validation_status,t.ended_at
                FROM tasks t JOIN runs r ON r.id=t.run_id
                WHERE r.prompt=? AND r.ended_at IS NOT NULL
                    AND t.status IN (?,?) AND t.reviewed=0
                ORDER BY t.ended_at DESC,t.id LIMIT 50''', (run_prompt, *reviewable_states))
            return [dict(row) for row in rows]

    def task(self, task_id):
        if not isinstance(task_id,str):
            raise ValueError('Unknown task id')
        with self.connect() as db:
            row = db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
            if row is None:
                raise ValueError('Unknown task id')
            result = dict(row)
            result['dependencies'] = [r[0] for r in db.execute('SELECT depends_on FROM dependencies WHERE task_id=?',(task_id,))]
            result['attempts'] = self._attempts(db,task_id)
            return result

    def change_task(self, task_id, action):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM tasks WHERE id=?',(task_id,)).fetchone()
            if row is None:
                raise ValueError('Unknown task id')
            now = time.time()
            if action == 'cancel' and row['status'] in ('queued','retry_wait','blocked'):
                db.execute("""UPDATE tasks SET cancel_requested=1,status='cancelled',updated=?,ended_at=?,next_retry_at=NULL,
                    owner='worker',fallback_reason=NULL WHERE id=?""",(now,now,task_id))
                return task_id
            if action != 'retry' or row['status'] not in {'failed','validation_failed','cancelled','blocked','recovery_exhausted'}:
                raise ValueError('Task state does not allow this action')
            floor = db.execute('SELECT COALESCE(MAX(number),0) FROM attempts WHERE task_id=?',(task_id,)).fetchone()[0]
            db.execute("""UPDATE tasks SET status='queued',owner='worker',error=NULL,error_category=NULL,fallback_reason=NULL,
                next_retry_at=NULL,recovery_started_at=NULL,cancel_requested=0,attempts=0,attempt_floor=?,generation=generation+1,
                ended_at=NULL,worker_pid=NULL,base_commit=NULL,validation_status='not_requested',reviewed=0,accepted=0,rework=0,
                integrated_at=NULL,integrated_commit=NULL,acceptance_json=NULL,updated=? WHERE id=?""",(floor,now,task_id))
            self._unblock_descendants(db,task_id,now)
            db.execute('INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)',(task_id,now,'INFO','Retry requested'))
            return task_id

    @staticmethod
    def _unblock_descendants(db, task_id, now):
        below, pending = set(), [task_id]
        while pending:
            for row in db.execute('SELECT task_id FROM dependencies WHERE depends_on=?',(pending.pop(),)):
                if row[0] not in below:
                    below.add(row[0])
                    pending.append(row[0])
        while True:
            ids = [r[0] for r in db.execute("""SELECT t.id FROM tasks t WHERE t.status='blocked' AND NOT EXISTS (
                SELECT 1 FROM dependencies d JOIN tasks p ON p.id=d.depends_on WHERE d.task_id=t.id AND p.status IN
                ('recovery_exhausted','failed','validation_failed','cancelled','blocked'))""") if r[0] in below]
            if not ids:
                return
            db.executemany("UPDATE tasks SET status='queued',error=NULL,ended_at=NULL,updated=? WHERE id=?",[(now,i) for i in ids])

    def analytics(self, run_id=None):
        with self.connect() as db:
            return [dict(row) for row in db.execute('''SELECT model,COUNT(*) AS tasks,
                SUM(input_tokens) AS input_tokens,SUM(output_tokens) AS output_tokens,SUM(cost_usd) AS cost_usd,
                SUM(cached_input_tokens) AS cached_input_tokens,
                SUM(reviewed) AS reviewed,SUM(accepted) AS accepted,SUM(rework) AS rework,
                SUM(attempts > 1) AS retried,SUM(status IN ('failed','validation_failed','recovery_exhausted')) AS failed
                FROM tasks WHERE (? IS NULL OR run_id=?) GROUP BY model ORDER BY tasks DESC''',(run_id,run_id))]

    def catalog_stats(self):
        with self.connect() as db:
            return {row['model']:dict(row) for row in db.execute('''SELECT model,COUNT(*) tasks,
                SUM(reviewed) reviewed,SUM(accepted) accepted,
                SUM(status IN ('failed','validation_failed','recovery_exhausted')) failed,
                AVG(ended_at-started_at) duration FROM tasks WHERE model IS NOT NULL GROUP BY model''')}

    def coordinator_analytics(self, run_id=None):
        with self.connect() as db:
            return [dict(row) for row in db.execute('''WITH sessions AS (
                SELECT * FROM runs WHERE (? IS NULL OR id=?)
            ), usage AS (
                SELECT coordinator, COUNT(*) sessions, COUNT(ended_at) ended,
                    SUM(state='completed') completed,SUM(state='failed') failed,
                    AVG(ended_at-started_at) duration,
                    SUM(json_extract(usage,'$.input_tokens')) input_tokens,
                    SUM(json_extract(usage,'$.output_tokens')) output_tokens,
                    SUM(json_extract(usage,'$.cached_input_tokens')) cached_input_tokens,
                    SUM(json_extract(usage,'$.cache_creation_input_tokens')) cache_creation_input_tokens,
                    SUM(json_extract(usage,'$.turns')) turns,
                    SUM(json_extract(usage,'$.cost_usd')) cost_usd
                FROM sessions GROUP BY coordinator
            ), delegated AS (
                SELECT s.coordinator,COUNT(*) delegated, SUM(t.reviewed) reviewed,
                    SUM(t.accepted) accepted,SUM(t.attempts>1 OR t.retry_of IS NOT NULL) retried,
                    SUM(t.status='completed') tasks_completed
                FROM sessions s JOIN tasks t ON t.run_id=s.id GROUP BY s.coordinator
            ) SELECT usage.*,COALESCE(delegated.delegated,0) delegated,COALESCE(delegated.reviewed,0) reviewed,
                    COALESCE(delegated.accepted,0) accepted,COALESCE(delegated.retried,0) retried,
                    COALESCE(delegated.tasks_completed,0) tasks_completed
                FROM usage LEFT JOIN delegated USING (coordinator) ORDER BY coordinator''',(run_id,run_id))]

    def overview(self, run_id=None, since=None, empty=False):
        """Aggregate recorded results. Null usage remains null, including empty periods."""
        task_filter = '(? IS NULL OR run_id=?) AND (? IS NULL OR created>=?) AND ?=0'
        run_filter = '(? IS NULL OR id=?) AND (? IS NULL OR started_at>=?) AND ?=0'
        args = (run_id,run_id,since,since,int(empty))
        with self.connect() as db:
            totals = dict(db.execute(f'''SELECT COUNT(*) total,
                COUNT(CASE WHEN status='completed' THEN 1 END) completed,
                COUNT(CASE WHEN status='completed' AND reviewed=0 THEN 1 END) reviewing,
                COUNT(CASE WHEN status='completed' AND accepted=1 THEN 1 END) accepted,
                COUNT(CASE WHEN status='completed' AND reviewed=1 AND accepted=0 THEN 1 END) rejected,
                COUNT(CASE WHEN status IN ('failed','validation_failed','blocked','recovery_exhausted') THEN 1 END) failed,
                COUNT(CASE WHEN status IN ('starting','running') THEN 1 END) running,
                COUNT(CASE WHEN status='testing' THEN 1 END) testing,
                COUNT(CASE WHEN status='queued' THEN 1 END) queued,
                COUNT(CASE WHEN status='cancelled' THEN 1 END) cancelled,
                COUNT(CASE WHEN status='retry_wait' THEN 1 END) retry_wait,
                COUNT(CASE WHEN status='recovery_exhausted' THEN 1 END) recovery_exhausted,
                SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,SUM(cost_usd) cost_usd
                FROM tasks WHERE {task_filter}''',args).fetchone())
            models = [dict(row) for row in db.execute(f'''SELECT model,COUNT(*) tasks,
                COUNT(CASE WHEN status='completed' THEN 1 END) completed,
                SUM(reviewed) reviewed,SUM(accepted) accepted,
                SUM(status IN ('failed','validation_failed','blocked','recovery_exhausted')) failed,
                SUM(attempts>1 OR retry_of IS NOT NULL) retried,
                SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,
                SUM(cost_usd) cost_usd,AVG(ended_at-started_at) duration
                FROM tasks WHERE {task_filter} AND model IS NOT NULL GROUP BY model ORDER BY tasks DESC,model''',args)]
            runs = [dict(row) for row in db.execute(f'''SELECT id,started_at,ended_at,usage,coordinator FROM runs
                WHERE {run_filter} ORDER BY started_at''',args)]
            workers = [dict(row) for row in db.execute(f'''SELECT
                CAST(COALESCE(ended_at,updated)/3600 AS INTEGER)*3600 at,
                SUM(input_tokens) input_tokens,SUM(output_tokens) output_tokens,
                SUM(cached_input_tokens) cached_input_tokens FROM tasks WHERE {task_filter}
                AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL OR cached_input_tokens IS NOT NULL)
                GROUP BY 1 ORDER BY 1 DESC LIMIT 168''',args)][::-1]
            costs = [dict(row) for row in db.execute(f'''SELECT run_id,SUM(cost_usd) cost_usd
                FROM tasks WHERE {task_filter} AND run_id IS NOT NULL AND cost_usd IS NOT NULL
                GROUP BY run_id ORDER BY MIN(created) DESC LIMIT 12''',args)]
            recent = [dict(row) for row in db.execute('''SELECT * FROM events WHERE type IN
                ('run.starting','run.running','run.completed','run.cancelled','run.failed','run.interrupted','task.changed','task.integrated')
                OR (type='worker.log' AND message='Task queued') OR level IN ('error','warning','warn')
                ORDER BY id DESC LIMIT 80''')]
        distinct = {}
        for event in recent:
            key = (event['run_id'],event['task_id'],event['type'],event['source'],event['message'])
            distinct.setdefault(key,event)
            if len(distinct) == 8:
                break
        coordinator = [dict(json.loads(row['usage']),at=row['ended_at'] or row['started_at'],coordinator=row['coordinator'])
                       for row in runs if row['usage']]
        codex_totals = {}
        for metric in ('input_tokens','output_tokens','cached_input_tokens'):
            known = [row[metric] for row in coordinator if row.get(metric) is not None]
            codex_totals[metric] = sum(known) if known else None
        return dict(totals=totals,models=models,workers=workers,coordinator=coordinator[-168:],
                    codex_totals=codex_totals,costs=costs,recent=list(distinct.values()))

    def recover_runs(self):
        """Startup cleanup for runs whose owning process is gone: no session remains to drive their queued or
        retry_wait tasks, so those are cancelled with the run. Tasks of a live run are resumed in-process by
        AgentForge.start() through recover_orphan(), not here."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            ids = [row[0] for row in db.execute("SELECT id FROM runs WHERE state IN ('starting','running','stopping')")]
            now = time.time()
            for run_id in ids:
                db.execute("UPDATE runs SET state='interrupted',ended_at=? WHERE id=?",(now,run_id))
                db.execute("""UPDATE attempts SET ended_at=?,error='Session interrupted' WHERE ended_at IS NULL AND task_id IN
                    (SELECT id FROM tasks WHERE run_id=? AND status IN ('queued','starting','running','testing','retry_wait'))""",(now,run_id))
                db.execute("""UPDATE tasks SET status='cancelled',updated=?,ended_at=?,error='Session interrupted',next_retry_at=NULL
                    WHERE run_id=? AND status IN ('queued','starting','running','testing','retry_wait')""",(now,now,run_id))
                db.execute("""INSERT INTO events(run_id,at,source,level,type,message)
                    VALUES(?,?,'system','warning','run.interrupted','Сесію перервано')""",(run_id,now))
            if ids:
                db.execute("UPDATE control SET value='paused' WHERE key='queue'")

    def dashboard_state(self, limit, max_attempts=4):
        with self.connect() as db:
            rows = db.execute('SELECT status,COUNT(*) FROM tasks GROUP BY status')
            counts = dict(rows)
            fields = 'id,title,status,model,worktree,attempts,error,input_tokens,output_tokens,cost_usd,validation_status,reviewed,accepted,rework,created,updated,run_id,started_at,ended_at,worker_pid,integrated_at,owner,next_retry_at,error_category,fallback_reason,generation,recovery_started_at,attempt_floor,task_kind'
            tasks = [dict(row) for row in db.execute(f'SELECT {fields} FROM tasks ORDER BY created DESC LIMIT ?',(limit,))]
            agents = [dict(row) for row in db.execute(f"SELECT {fields} FROM tasks WHERE status IN ('starting','running','testing','retry_wait') ORDER BY started_at")]
            totals = db.execute('SELECT SUM(input_tokens),SUM(output_tokens),SUM(cost_usd) FROM tasks').fetchone()
            queue = db.execute("SELECT value FROM control WHERE key='queue'").fetchone()[0]
        self.annotate(tasks+agents,max_attempts)
        return tasks,agents,counts,dict(zip(('input_tokens','output_tokens','cost_usd'),totals)),queue

    def annotate(self, tasks, max_attempts=4):
        """Add attempt counters, last harness and the recovery view to task rows, without a live agent."""
        ids = list({t['id'] for t in tasks})
        by: dict = {}
        if ids:
            with self.connect() as db:
                for row in db.execute(f"SELECT task_id,number,harness FROM attempts WHERE task_id IN ({','.join('?'*len(ids))}) ORDER BY number",ids):
                    by.setdefault(row['task_id'],[]).append((row['number'],row['harness']))
        for task in tasks:
            seen = by.get(task['id'],[])
            task['attempt'] = sum(n > (task.get('attempt_floor') or 0) for n,_ in seen)
            task['harness'] = seen[-1][1] if seen else None
            task['recovery'] = recovery_view(task,task['attempt'],max_attempts)
            task['attempts_remaining'] = task['recovery']['attempts_remaining']
        return tasks

    def activity(self):
        with self.connect() as db:
            active = db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('starting','running','testing','retry_wait')").fetchone()[0]
            seen = db.execute('SELECT MAX(at) FROM events').fetchone()[0]
        return active,seen

    def row_counts(self):
        with self.connect() as db:
            return {name:db.execute(f'SELECT COUNT(*) FROM {name}').fetchone()[0]
                    for name in ('tasks','attempts','events','logs','usage_samples','runs')}

    def prune(self, max_events=50000, max_logs=50000, max_age_days=30, max_samples=50000):
        """Delete the oldest events, logs and usage samples past the caps or the age limit. Rows of tasks that are
        not terminal, or completed but not yet reviewed, are never deleted."""
        cutoff = time.time()-max_age_days*86400
        keep = "(task_id IS NOT NULL AND task_id IN (SELECT id FROM tasks WHERE status NOT IN ({}) OR (status='completed' AND reviewed=0)))".format(
            ','.join(f"'{s}'" for s in sorted(TERMINAL)))
        removed = {}
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for table,cap in (('events',max_events),('logs',max_logs),('usage_samples',max_samples)):
                edge = db.execute(f'SELECT id FROM {table} ORDER BY id DESC LIMIT 1 OFFSET ?',(max(0,cap),)).fetchone()
                removed[table] = db.execute(f'DELETE FROM {table} WHERE NOT {keep} AND (at<? OR id<=?)',
                                            (cutoff,edge[0] if edge else 0)).rowcount
            removed['metric_tool_outcomes'] = db.execute(
                'DELETE FROM metric_tool_outcomes WHERE at<?', (cutoff,)).rowcount
        return removed

    def run_stages(self, run_id):
        if not run_id:
            return None
        with self.connect() as db:
            return dict(db.execute('''SELECT COUNT(*) AS tasks,
                COALESCE(SUM(validation_status='passed'),0) AS tests_passed,
                COALESCE(SUM(validation_status IN ('failed','timed_out')),0) AS tests_failed,
                  COUNT(CASE WHEN status='completed' THEN 1 END) AS completed,
                COUNT(CASE WHEN status='retry_wait' THEN 1 END) AS retry_wait,
                COUNT(CASE WHEN status='recovery_exhausted' THEN 1 END) AS recovery_exhausted,
                COALESCE(SUM(reviewed),0) AS reviewed,COALESCE(SUM(accepted),0) AS accepted,
                COUNT(integrated_at) AS integrated FROM tasks WHERE run_id=?''',(run_id,)).fetchone())

    def record_integration(self, task_id, commit=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now = time.time()
            row = db.execute("SELECT run_id,integrated_at FROM tasks WHERE id=? AND status='completed' AND reviewed=1 AND accepted=1",
                             (task_id,)).fetchone()
            if not row:
                raise ValueError('Only an accepted, completed task can be integrated')
            if row['integrated_at'] is not None:
                if commit:
                    db.execute('UPDATE tasks SET integrated_commit=? WHERE id=?',(commit,task_id))
                return
            db.execute('UPDATE tasks SET integrated_at=?,integrated_commit=?,updated=? WHERE id=?',(now,commit,now,task_id))
            db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES(?,?,?,'review','info','task.integrated','Зміни інтегровано')""",(row['run_id'],task_id,now))

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.create_function('casefold',1,str.casefold,deterministic=True)
        try:
            with db:
                yield db
        finally:
            db.close()

    def wake_stamp(self) -> int:
        try:
            return self.wake_file.stat().st_mtime_ns
        except OSError:
            return 0

    def _touch_wake(self) -> None:
        try:
            with open(self.wake_file, 'ab'):
                pass
            os.utime(self.wake_file)
        except OSError:
            pass

    def add_task(self, title: str, prompt: str, depends_on: list[str] | None = None,
                 context: str = "", files: list[str] | None = None, tests: list[str] | None = None,
                 run_id: str | None = None, idempotency_key: str | None = None, task_kind: str = 'code_change') -> str:
        if task_kind not in TASK_KINDS:
            raise ValueError('task_kind must be one of: ' + ', '.join(TASK_KINDS))
        task_id = uuid.uuid4().hex[:12]
        now = time.time()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if idempotency_key:
                existing = db.execute('SELECT id,status FROM tasks WHERE run_id IS ? AND idempotency_key=? ORDER BY created DESC LIMIT 1',
                                      (run_id,idempotency_key)).fetchone()
                if existing and existing['status'] not in DEAD:
                    return existing['id']
            for parent in set(depends_on or []):
                row = db.execute('SELECT run_id FROM tasks WHERE id=?',(parent,)).fetchone()
                if not row:
                    raise ValueError('Unknown task dependency')
                if row['run_id'] != run_id:
                    raise ValueError('cross-session dependency not allowed')
            db.execute("INSERT INTO tasks(id,title,prompt,context,files_json,tests_json,created,updated,run_id,task_kind,idempotency_key) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (task_id,title,prompt,context[:8000],json.dumps((files or [])[:40]),json.dumps((tests or [])[:10]),now,now,run_id,task_kind,idempotency_key))
            db.executemany('INSERT INTO dependencies(task_id,depends_on) VALUES(?,?)',
                           [(task_id,parent) for parent in set(depends_on or [])])
            db.execute('INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)',(task_id,now,'INFO','Task queued'))
        self._touch_wake()
        return task_id

    def add_dependency(self, task_id: str, depends_on: str) -> None:
        with self.connect() as db:
            runs = {r[0]: r[1] for r in db.execute("SELECT id,run_id FROM tasks")}
            if task_id not in runs or depends_on not in runs or task_id == depends_on:
                raise ValueError("Dependency must reference two distinct existing tasks")
            if runs[task_id] != runs[depends_on]:
                raise ValueError('cross-session dependency not allowed')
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

    def _unmet(self, db) -> str:
        """SQL predicate: a predecessor that still blocks its successor. Code changes must be integrated, not just completed."""
        row = db.execute("SELECT value FROM control WHERE key='dependency_ready'").fetchone()
        if row and row[0] == 'completed':
            return "p.status!='completed'"
        return "(p.status!='completed' OR (p.task_kind='code_change' AND p.integrated_at IS NULL))"

    def ready_tasks(self, limit: int) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(f"""
                SELECT t.* FROM tasks t WHERE t.status='queued'
                AND NOT EXISTS (
                    SELECT 1 FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                    WHERE d.task_id=t.id AND {self._unmet(db)}
                ) ORDER BY t.created LIMIT ?
            """, (limit,)).fetchall()
            return [dict(r) for r in rows]

    def claim_ready_tasks(self, max_workers: int, run_id=None, *, available=None) -> list[dict]:
        """Atomically claim queued tasks so GUI and MCP schedulers share one limit; runs take turns, paused runs wait."""
        maximum = max(1, min(5, int(max_workers)))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.block_dependents(db)
            if db.execute("SELECT value FROM control WHERE key='queue'").fetchone()[0] != 'running':
                return []
            active = db.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('starting','running','testing','retry_wait')").fetchone()[0]
            slots = maximum - active
            if available is not None:
                slots = min(slots, available)
            if slots <= 0:
                return []
            paused = self._paused(db)
            candidates = db.execute(f"""
                SELECT t.* FROM tasks t WHERE t.status='queued' AND (? IS NULL OR run_id=?)
                AND NOT EXISTS (
                    SELECT 1 FROM dependencies d JOIN tasks p ON p.id=d.depends_on
                    WHERE d.task_id=t.id AND {self._unmet(db)}
                ) ORDER BY t.created,t.id
            """, (run_id,run_id)).fetchall()
            per_run: dict = {}
            for row in candidates:
                if row['run_id'] not in paused:
                    per_run.setdefault(row['run_id'],[]).append(row)
            rows = []
            while len(rows) < slots and per_run:
                for key in sorted(per_run,key=lambda k:per_run[k][0]['created']):
                    if len(rows) < slots:
                        rows.append(per_run[key].pop(0))
                    if not per_run[key]:
                        del per_run[key]
            for row in rows:
                now=time.time()
                db.execute("UPDATE tasks SET status='starting',started_at=?,updated=? WHERE id=? AND status='queued'", (now,now,row['id']))
            return [dict(r) for r in rows]

    @staticmethod
    def _paused(db) -> set:
        row = db.execute("SELECT value FROM control WHERE key='paused_runs'").fetchone()
        return set(json.loads(row[0])) if row else set()

    def paused_runs(self) -> set:
        with self.connect() as db:
            return self._paused(db)

    def set_run_paused(self, run_id: str, paused: bool) -> None:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            runs = self._paused(db)
            runs.add(run_id) if paused else runs.discard(run_id)
            db.execute("INSERT INTO control(key,value) VALUES('paused_runs',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (json.dumps(sorted(runs)),))

    def cancel_run_tasks(self, run_id: str) -> list[str]:
        """Cancel one run's waiting tasks and flag its live ones; other runs are untouched."""
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            waiting = [r[0] for r in db.execute("SELECT id FROM tasks WHERE run_id=? AND status IN ('queued','retry_wait','blocked')",(run_id,))]
            live = [r[0] for r in db.execute("SELECT id FROM tasks WHERE run_id=? AND status IN ('starting','running','testing')",(run_id,))]
            db.executemany("""UPDATE tasks SET cancel_requested=1,status='cancelled',ended_at=?,next_retry_at=NULL,
                owner='worker',fallback_reason=NULL,updated=? WHERE id=?""",[(now,now,i) for i in waiting])
            db.executemany("UPDATE tasks SET cancel_requested=1,updated=? WHERE id=?",[(now,i) for i in live])
        return waiting+live

    def update_task(self, task_id: str, *, generation=None, force=False, **fields) -> bool:
        allowed = {"status","model","worktree","attempts","error","input_tokens","output_tokens","cost_usd","cached_input_tokens","worker_pid","base_commit",
                   "next_retry_at","recovery_started_at","error_category","fallback_reason","owner"}
        updates = {k:v for k,v in fields.items() if k in allowed}
        if not updates: return True
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,generation FROM tasks WHERE id=?",(task_id,)).fetchone()
            if row is None or (generation is not None and generation != row['generation']): return False
            if row['status'] == 'cancelled' and not force and updates.get('status') not in (None,'cancelled'):
                del updates['status']
                if not updates: return False
            updates["updated"] = time.time()
            if updates.get('status') in TERMINAL:
                updates['ended_at'] = updates['updated']
            sql = ",".join(f"{k}=?" for k in updates)
            db.execute(f"UPDATE tasks SET {sql} WHERE id=?", [*updates.values(),task_id])
        return True

    @staticmethod
    def _attempts(db, task_id):
        rows = [dict(r) for r in db.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY number",(task_id,))]
        for row in rows:
            row['usage'] = json.loads(row['usage']) if row['usage'] else None
        return rows

    def attempts(self, task_id: str) -> list[dict]:
        with self.connect() as db:
            return self._attempts(db,task_id)

    def begin_attempt(self, task_id, model, *, harness='opencode', slot=None, worktree=None, base_commit=None) -> dict:
        now = time.time()
        attempt_id = uuid.uuid4().hex
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM tasks WHERE id=?",(task_id,)).fetchone()
            if row is None: raise ValueError('Unknown task id')
            if row['status'] == 'cancelled': raise ValueError('Task is cancelled')
            db.execute("""UPDATE tasks SET generation=generation+1,attempts=attempts+1,status='starting',model=?,next_retry_at=NULL,
                worktree=COALESCE(?,worktree),base_commit=COALESCE(?,base_commit),started_at=COALESCE(started_at,?),updated=? WHERE id=?""",
                       (model,worktree,base_commit,now,now,task_id))
            generation,run_id = db.execute("SELECT generation,run_id FROM tasks WHERE id=?",(task_id,)).fetchone()
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM attempts WHERE task_id=?",(task_id,)).fetchone()[0]
            db.execute("""INSERT INTO attempts(id,task_id,number,generation,model,harness,slot,started_at,heartbeat_at,worktree,base_commit)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(attempt_id,task_id,number,generation,model,harness,slot,now,now,worktree,base_commit))
            db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES(?,?,?,'worker','info','attempt.started',?)""",(run_id,task_id,now,f'Attempt {number} started on {model}'))
        return dict(attempt_id=attempt_id,number=number,generation=generation)

    @staticmethod
    def _current_attempt(db, attempt_id, generation):
        return db.execute("""SELECT a.task_id FROM attempts a JOIN tasks t ON t.id=a.task_id
            WHERE a.id=? AND a.generation=? AND t.generation=?""",(attempt_id,generation,generation)).fetchone()

    def heartbeat(self, attempt_id, generation) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._current_attempt(db,attempt_id,generation): return False
            db.execute("UPDATE attempts SET heartbeat_at=? WHERE id=?",(time.time(),attempt_id))
        return True

    def finish_attempt(self, attempt_id, generation, *, exit_code=None, category=None, error=None, usage=None,
                       next_retry_at=None, fallback_reason=None) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self._current_attempt(db,attempt_id,generation): return False
            db.execute("""UPDATE attempts SET ended_at=?,exit_code=?,category=?,error=?,usage=?,next_retry_at=?,fallback_reason=? WHERE id=?""",
                       (time.time(),exit_code,category,error,json.dumps(usage) if usage is not None else None,next_retry_at,fallback_reason,attempt_id))
        return True

    def mark_retry_wait(self, task_id, generation, *, next_retry_at, category, error, recovery_started_at=None) -> bool:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,generation,attempts,run_id FROM tasks WHERE id=?",(task_id,)).fetchone()
            if row is None or row['generation'] != generation or row['status'] in TERMINAL: return False
            db.execute("""UPDATE tasks SET status='retry_wait',next_retry_at=?,error_category=?,error=?,
                recovery_started_at=COALESCE(recovery_started_at,?),updated=? WHERE id=?""",
                       (next_retry_at,category,error,recovery_started_at if recovery_started_at is not None else now,now,task_id))
            db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES(?,?,?,'worker','warning','task.retry_wait',?)""",
                       (row['run_id'],task_id,now,f"Attempt {row['attempts']} failed ({category}); retry at {next_retry_at}"))
        return True

    def mark_recovery_exhausted(self, task_id, generation, reason, category=None, log=None) -> bool:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,generation FROM tasks WHERE id=?",(task_id,)).fetchone()
            if row is None or row['generation'] != generation: return False
            if row['status'] == 'recovery_exhausted': return True
            if row['status'] in TERMINAL: return False
            db.execute("""UPDATE tasks SET status='recovery_exhausted',owner='coordinator',fallback_reason=?,
                error_category=COALESCE(?,error_category),ended_at=?,next_retry_at=NULL,updated=? WHERE id=?""",
                       (reason,category,now,now,task_id))
            if log:  # same transaction: a reader seeing the terminal status always sees the log line
                db.execute("INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)",(task_id,now,'ERROR',log[:8000]))
        return True

    def request_cancel(self, task_id) -> str:
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM tasks WHERE id=?",(task_id,)).fetchone()
            if row is None: raise ValueError('Unknown task id')
            status = row['status']
            if status in ('queued','retry_wait'):
                status = 'cancelled'
                db.execute("""UPDATE tasks SET cancel_requested=1,status='cancelled',ended_at=?,next_retry_at=NULL,
                    owner='worker',fallback_reason=NULL,updated=? WHERE id=?""",(now,now,task_id))
            else:
                db.execute("UPDATE tasks SET cancel_requested=1,updated=? WHERE id=?",(now,task_id))
        return status

    def orphaned_attempts(self) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute("SELECT * FROM tasks WHERE status IN ('starting','running','testing') ORDER BY started_at")]

    def recover_orphan(self, task_id, max_attempts) -> str | None:
        """Close the dangling attempt of a task whose worker is gone; retry_wait (due now) or recovery_exhausted."""
        now = time.time()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status,attempts FROM tasks WHERE id=? AND status IN ('starting','running','testing')",
                             (task_id,)).fetchone()
            if row is None: return None
            db.execute("UPDATE attempts SET ended_at=?,error='worker process lost',category='transient' WHERE task_id=? AND ended_at IS NULL",
                       (now,task_id))
            if row['attempts'] >= max_attempts:
                status = 'recovery_exhausted'
                db.execute("""UPDATE tasks SET status=?,owner='coordinator',fallback_reason='exhausted: worker process lost',
                    error='worker process lost',error_category='transient',generation=generation+1,ended_at=?,next_retry_at=NULL,updated=? WHERE id=?""",
                           (status,now,now,task_id))
            else:
                status = 'retry_wait'
                db.execute("""UPDATE tasks SET status=?,error='worker process lost',error_category='transient',generation=generation+1,
                    next_retry_at=?,recovery_started_at=COALESCE(recovery_started_at,?),updated=? WHERE id=?""",
                           (status,now,now,now,task_id))
            run_id = db.execute("SELECT run_id FROM tasks WHERE id=?",(task_id,)).fetchone()[0]
            db.execute("""INSERT INTO events(run_id,task_id,at,source,level,type,message)
                VALUES(?,?,?,'worker','warning','task.orphaned',?)""",(run_id,task_id,now,f'Worker process lost; task moved to {status}'))
        return status

    def block_dependents(self, db=None) -> int:
        if db is None:
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                return self.block_dependents(db)
        count = 0
        while True:
            rows = db.execute("""SELECT t.id,d.depends_on,p.status FROM tasks t JOIN dependencies d ON d.task_id=t.id
                JOIN tasks p ON p.id=d.depends_on WHERE t.status='queued'
                AND p.status IN ('recovery_exhausted','failed','validation_failed','cancelled','blocked') GROUP BY t.id""").fetchall()
            if not rows: return count
            now = time.time()
            for row in rows:
                db.execute("UPDATE tasks SET status='blocked',error=?,ended_at=?,updated=? WHERE id=?",
                           (f"Dependency {row['depends_on']} {row['status']}",now,now,row['id']))
            count += len(rows)

    def record_acceptance(self, task_id: str, acceptance: dict) -> None:
        with self.connect() as db:
            db.execute("UPDATE tasks SET acceptance_json=?,updated=? WHERE id=?",(json.dumps(acceptance),time.time(),task_id))

    def acceptance(self, task_id: str) -> dict:
        return json.loads(self.task(task_id)['acceptance_json'] or '{}')

    def record_review(self, task_id: str, *, accepted: bool, rework: bool) -> None:
        with self.connect() as db:
            cursor=db.execute("UPDATE tasks SET reviewed=1,accepted=?,rework=?,updated=? WHERE id=?",
                              (int(accepted),int(rework),time.time(),task_id))
            if not cursor.rowcount:raise ValueError("Unknown task id")

    def record_validation(self, task_id: str, status: str) -> None:
        if status not in STATES:raise ValueError("Invalid validation status")
        with self.connect() as db:
            db.execute("UPDATE tasks SET validation_status=?,updated=? WHERE id=?",(status,time.time(),task_id))

    def model_stats(self, kind: str | None = None, stack: str | None = None) -> dict[str,dict]:
        """Per-model quality: review outcomes plus attempt reliability, token cost per success and latency.

        kind/stack narrow every count to one segment; stack is derived from the task's file extensions.
        """
        with self.connect() as db:
            db.create_function('stack_of',1,stack_of,deterministic=True)
            stats: dict[str,dict] = {}
            def entry(model):
                return stats.setdefault(model,{"reviewed":0,"accepted":0,"rework":0,"tokens":0,"attempts":0,"ok_attempts":0,
                    "fail_by_category":{},"failure_rate":0.0,"avg_duration":None,"tokens_per_success":None,"tasks_by_kind":{}})
            for r in db.execute("""
                SELECT model,COUNT(*) reviewed,SUM(accepted) accepted,SUM(rework) rework,
                       SUM(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)) tokens
                FROM tasks WHERE reviewed=1 AND model IS NOT NULL AND (? IS NULL OR task_kind=?) AND (? IS NULL OR stack_of(files_json)=?) GROUP BY model
            """,(kind,kind,stack,stack)):
                entry(r["model"]).update(reviewed=r["reviewed"],accepted=r["accepted"],rework=r["rework"],tokens=r["tokens"])
            for r in db.execute("""
                SELECT a.model,COALESCE(a.category,CASE WHEN a.exit_code=0 THEN NULL ELSE 'unknown' END) failure,COUNT(*) n
                FROM attempts a JOIN tasks t ON t.id=a.task_id
                WHERE a.model IS NOT NULL AND a.ended_at IS NOT NULL AND (? IS NULL OR t.task_kind=?) AND (? IS NULL OR stack_of(t.files_json)=?)
                GROUP BY a.model,failure
            """,(kind,kind,stack,stack)):
                e=entry(r["model"]); e["attempts"]+=r["n"]
                if r["failure"] is None:e["ok_attempts"]+=r["n"]
                else:e["fail_by_category"][r["failure"]]=r["n"]
            for model,e in stats.items():
                if e["attempts"]:e["failure_rate"]=(e["attempts"]-e["ok_attempts"])/e["attempts"]
            for r in db.execute("""
                SELECT a.model,AVG(a.ended_at-a.started_at) duration FROM attempts a JOIN tasks t ON t.id=a.task_id
                WHERE a.model IS NOT NULL AND a.ended_at IS NOT NULL AND a.started_at IS NOT NULL AND (? IS NULL OR t.task_kind=?) AND (? IS NULL OR stack_of(t.files_json)=?)
                GROUP BY a.model
            """,(kind,kind,stack,stack)):
                entry(r["model"])["avg_duration"]=r["duration"]
            for r in db.execute("""
                SELECT model,AVG(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)) per_success FROM tasks
                WHERE model IS NOT NULL AND (accepted=1 OR status='completed') AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL)
                      AND (? IS NULL OR task_kind=?) AND (? IS NULL OR stack_of(files_json)=?) GROUP BY model
            """,(kind,kind,stack,stack)):
                entry(r["model"])["tokens_per_success"]=r["per_success"] or None
            for r in db.execute("""SELECT model,task_kind,COUNT(*) n FROM tasks WHERE model IS NOT NULL
                AND (? IS NULL OR task_kind=?) AND (? IS NULL OR stack_of(files_json)=?) GROUP BY model,task_kind""",(kind,kind,stack,stack)):
                entry(r["model"])["tasks_by_kind"][r["task_kind"]]=r["n"]
            return stats

    def log(self, task_id: str, level: str, message: str) -> None:
        with self.connect() as db:
            db.execute("INSERT INTO logs(task_id,at,level,message) VALUES(?,?,?,?)", (task_id,time.time(),level,message[:8000]))

    def rate_limited_since(self, since: float) -> bool:
        """True when a worker failed after a provider rate limit (OpenRouter free quota) since `since`."""
        with self.connect() as db:
            return db.execute("""
                SELECT 1 FROM tasks t WHERE t.status IN ('failed','blocked','recovery_exhausted') AND t.updated>=?
                AND (casefold(COALESCE(t.error,'')) LIKE '%rate%limit%' OR COALESCE(t.error,'') LIKE '%429%'
                     OR EXISTS (SELECT 1 FROM logs l WHERE l.task_id=t.id AND
                        (l.message LIKE '%provider.rate%' OR l.message LIKE '%free-models-per-day%')))
                LIMIT 1""",(since,)).fetchone() is not None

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
        if key == 'queue':
            self.emit('system','queue.' + value,value)

    def get_control(self, key: str, default: str = "") -> str:
        with self.connect() as db:
            row = db.execute("SELECT value FROM control WHERE key=?",(key,)).fetchone()
            return row[0] if row else default

    def snapshot(self) -> dict:
        with self.connect() as db:
            tasks = [dict(r) for r in db.execute("SELECT id,title,status,model,worktree,attempts,error,input_tokens,output_tokens,cost_usd,validation_status,reviewed,accepted,rework,created,updated,owner,next_retry_at,error_category,fallback_reason,generation,recovery_started_at FROM tasks ORDER BY created DESC")]
            deps = [dict(task_id=r[0],depends_on=r[1]) for r in db.execute("SELECT task_id,depends_on FROM dependencies")]
            totals = db.execute("SELECT SUM(input_tokens),SUM(output_tokens),SUM(cost_usd) FROM tasks").fetchone()
            queue = self.get_control("queue","running")
            workers = self.get_control("max_workers","3")
        return {"tasks":tasks,"dependencies":deps,"queue":queue,"max_workers":int(workers),"usage":{"input_tokens":totals[0],"output_tokens":totals[1],"cost_usd":totals[2]},"logs":self.logs(limit=100)}
