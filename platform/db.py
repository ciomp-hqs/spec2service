"""持久化:run / stage / attempt / artifact / review / event。

只用标准库 sqlite3。数据库是唯一真相来源——进程重启后 worker 从表里恢复,
内存里不存任何必须活过重启的状态。
"""
import contextlib
import datetime
import json
import os
import sqlite3
import uuid

DB_PATH = os.environ.get(
    "PLATFORM_DB",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "platform.sqlite3"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id              TEXT PRIMARY KEY,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL,
  spec_name       TEXT NOT NULL,
  spec_text       TEXT NOT NULL,
  status          TEXT NOT NULL,          -- queued|running|awaiting_review|verifying|succeeded|failed|cancelled
  current_stage   TEXT,
  budget_usd      REAL NOT NULL DEFAULT 2.0,
  spent_usd       REAL NOT NULL DEFAULT 0,
  cancel_requested INTEGER NOT NULL DEFAULT 0,
  engine          TEXT NOT NULL,
  fail_digest     TEXT,
  escalations     INTEGER NOT NULL DEFAULT 0,
  error           TEXT,
  paused          INTEGER NOT NULL DEFAULT 0,
  pause_reason    TEXT,
  resume_from     TEXT,
  feedback        TEXT
);
CREATE TABLE IF NOT EXISTS stages (
  id            TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL,
  kind          TEXT NOT NULL,            -- contract|tests|impl|verify
  seq           INTEGER NOT NULL,
  status        TEXT NOT NULL,            -- pending|running|awaiting_review|done|failed
  attempt_count INTEGER NOT NULL DEFAULT 0,
  lease_owner   TEXT,
  lease_expires_at TEXT,
  updated_at    TEXT NOT NULL,
  UNIQUE(run_id, seq)
);
CREATE TABLE IF NOT EXISTS attempts (
  id            TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL,
  stage_id      TEXT NOT NULL,
  n             INTEGER NOT NULL,
  status        TEXT NOT NULL,            -- running|succeeded|failed|aborted
  started_at    TEXT NOT NULL,
  ended_at      TEXT,
  tokens_in     INTEGER NOT NULL DEFAULT 0,
  tokens_out    INTEGER NOT NULL DEFAULT 0,
  cost_usd      REAL NOT NULL DEFAULT 0,
  failure_digest TEXT,
  summary       TEXT
);
CREATE TABLE IF NOT EXISTS artifacts (
  id          TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL,
  stage_kind  TEXT NOT NULL,
  attempt_n   INTEGER NOT NULL,
  path        TEXT NOT NULL,
  sha256      TEXT NOT NULL,
  content     TEXT,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
  id          TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL,
  stage_id    TEXT NOT NULL,
  attempt_n   INTEGER NOT NULL,
  status      TEXT NOT NULL,              -- pending|approved|rejected
  reviewer    TEXT,
  note        TEXT,
  created_at  TEXT NOT NULL,
  decided_at  TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  stage_id    TEXT,
  attempt_id  TEXT,
  seq         INTEGER NOT NULL,
  ts          TEXT NOT NULL,
  type        TEXT NOT NULL,              -- model|tool|review|stage|run|verify
  title       TEXT NOT NULL,
  detail      TEXT,
  duration_ms INTEGER,
  tokens_in   INTEGER,
  tokens_out  INTEGER,
  cost_usd    REAL
);
CREATE TABLE IF NOT EXISTS tasks (
  id          TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL,
  parent_id   TEXT,
  code        TEXT NOT NULL,          -- a / b.1 / c.2
  ordinal     INTEGER NOT NULL DEFAULT 0,
  title       TEXT NOT NULL,
  kind        TEXT NOT NULL,          -- infra|endpoint|rule|verify
  ref         TEXT,                   -- 对应的端点或规则标识
  status      TEXT NOT NULL,          -- pending|running|done|failed|paused|skipped
  note        TEXT,
  stage_id    TEXT,
  updated_at  TEXT NOT NULL,
  UNIQUE(run_id, code)
);
CREATE TABLE IF NOT EXISTS lifecycle (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id      TEXT NOT NULL,
  ts          TEXT NOT NULL,
  actor       TEXT NOT NULL,          -- statemgr|classifier|user|system
  kind        TEXT NOT NULL,          -- observe|classify|decide|act|resume
  reason      TEXT,                   -- user_paused|network|rate_limit|crash|budget|timeout|fatal|done
  detail      TEXT,
  decision    TEXT,                   -- resume_now|resume_backoff|wait_for_user|give_up|none
  rationale   TEXT,
  duration_ms INTEGER
);
CREATE TABLE IF NOT EXISTS settings (
  k TEXT PRIMARY KEY,
  v TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_run ON events(run_id, seq);
CREATE INDEX IF NOT EXISTS ix_tasks_run ON tasks(run_id, ordinal);
CREATE INDEX IF NOT EXISTS ix_life_run ON lifecycle(run_id, id);
CREATE INDEX IF NOT EXISTS ix_stages_run ON stages(run_id, seq);
CREATE INDEX IF NOT EXISTS ix_attempts_stage ON attempts(stage_id, n);
"""


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


@contextlib.contextmanager
def conn():
    c = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA synchronous=NORMAL")
    try:
        yield c
    finally:
        c.close()


MIGRATIONS = [
    ("lifecycle", "duration_ms", "INTEGER"),
    ("runs", "paused", "INTEGER NOT NULL DEFAULT 0"),
    ("runs", "pause_reason", "TEXT"),
    ("runs", "resume_from", "TEXT"),
    ("runs", "feedback", "TEXT"),
]


def init():
    with conn() as c:
        c.executescript(SCHEMA)
        for table, col, decl in MIGRATIONS:
            have = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")


def setting_get(k, default=None):
    r = one("SELECT v FROM settings WHERE k=?", (k,))
    return r["v"] if r else default


def setting_set(k, v):
    with conn() as c:
        c.execute("INSERT INTO settings(k,v) VALUES(?,?) "
                  "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def one(sql, args=()):
    with conn() as c:
        r = c.execute(sql, args).fetchone()
    return dict(r) if r else None


def all_(sql, args=()):
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args).fetchall()]


def run(sql, args=()):
    with conn() as c:
        return c.execute(sql, args)


def emit(c, run_id, ev_type, title, detail=None, *, stage_id=None, attempt_id=None,
         duration_ms=None, tokens_in=None, tokens_out=None, cost_usd=None, ts=None):
    """按 run 内的自增 seq 追加事件。seq 在同一事务里取,保证时间线严格有序。"""
    nxt = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?",
                    (run_id,)).fetchone()[0]
    c.execute(
        "INSERT INTO events(run_id,stage_id,attempt_id,seq,ts,type,title,detail,"
        "duration_ms,tokens_in,tokens_out,cost_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, stage_id, attempt_id, nxt, ts or now(), ev_type, title,
         detail if detail is None or isinstance(detail, str) else json.dumps(detail, ensure_ascii=False),
         duration_ms, tokens_in, tokens_out, cost_usd),
    )
    return nxt
