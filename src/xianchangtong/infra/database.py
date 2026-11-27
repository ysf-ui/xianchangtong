"""SQLite 连接、建表脚本与事务边界。

设计上只有这一层碰 ``sqlite3``。业务写入统一走 :meth:`Database.transaction`，
用 ``BEGIN IMMEDIATE`` 先拿写锁，再在同一个事务里改状态、占配额、写审计和
任务，避免出现“有报名没票”或者“占了名额没记录”的中间态。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    code          TEXT NOT NULL UNIQUE,
    nickname      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    password_salt TEXT NOT NULL,
    is_active     INTEGER NOT NULL DEFAULT 1,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    token       TEXT NOT NULL UNIQUE,
    account_id  INTEGER NOT NULL REFERENCES accounts(id),
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    revoked_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_account
    ON login_sessions(account_id);

CREATE TABLE IF NOT EXISTS events (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    code               TEXT NOT NULL UNIQUE,
    organizer_id       INTEGER NOT NULL REFERENCES accounts(id),
    category           TEXT NOT NULL,
    city               TEXT NOT NULL,
    status             TEXT NOT NULL,
    current_version    INTEGER NOT NULL DEFAULT 1,
    public_revision_id INTEGER,
    created_at         TEXT NOT NULL,
    published_at       TEXT,
    canceled_at        TEXT,
    cancel_reason      TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
CREATE INDEX IF NOT EXISTS idx_events_organizer ON events(organizer_id);

CREATE TABLE IF NOT EXISTS revisions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id      INTEGER NOT NULL REFERENCES events(id),
    version       INTEGER NOT NULL,
    title         TEXT NOT NULL,
    description   TEXT NOT NULL,
    review_status TEXT NOT NULL,
    review_reason TEXT,
    submitted_at  TEXT,
    reviewed_by   INTEGER REFERENCES accounts(id),
    reviewed_at   TEXT,
    created_at    TEXT NOT NULL,
    UNIQUE(event_id, version)
);
CREATE INDEX IF NOT EXISTS idx_revisions_event ON revisions(event_id, version);

CREATE TABLE IF NOT EXISTS event_sessions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id),
    sequence_no INTEGER NOT NULL,
    venue       TEXT NOT NULL,
    capacity    INTEGER NOT NULL CHECK(capacity > 0),
    open_at     TEXT NOT NULL,
    deadline    TEXT NOT NULL,
    starts_at   TEXT NOT NULL,
    ends_at     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE(event_id, sequence_no)
);

CREATE TABLE IF NOT EXISTS tiers (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id        INTEGER NOT NULL REFERENCES event_sessions(id),
    name              TEXT NOT NULL,
    quota             INTEGER NOT NULL CHECK(quota > 0),
    next_queue_number INTEGER NOT NULL DEFAULT 1,
    created_at        TEXT NOT NULL,
    UNIQUE(session_id, name)
);

CREATE TABLE IF NOT EXISTS grants (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    role       TEXT NOT NULL,
    event_id   INTEGER REFERENCES events(id),
    session_id INTEGER REFERENCES event_sessions(id),
    granted_by INTEGER REFERENCES accounts(id),
    granted_at TEXT NOT NULL,
    revoked_at TEXT,
    CHECK (
        (role = 'ORGANIZER' AND event_id IS NOT NULL AND session_id IS NULL)
        OR (role = 'GATE' AND session_id IS NOT NULL AND event_id IS NULL)
        OR (role = 'PLATFORM_ADMIN' AND event_id IS NULL AND session_id IS NULL)
        OR (role = 'PARTICIPANT' AND event_id IS NULL AND session_id IS NULL)
    )
);
CREATE INDEX IF NOT EXISTS idx_grants_account ON grants(account_id);
CREATE INDEX IF NOT EXISTS idx_grants_event ON grants(event_id);
CREATE INDEX IF NOT EXISTS idx_grants_session ON grants(session_id);

CREATE TABLE IF NOT EXISTS enrollments (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    code              TEXT NOT NULL UNIQUE,
    account_id        INTEGER NOT NULL REFERENCES accounts(id),
    event_id          INTEGER NOT NULL REFERENCES events(id),
    session_id        INTEGER NOT NULL REFERENCES event_sessions(id),
    tier_id           INTEGER NOT NULL REFERENCES tiers(id),
    status            TEXT NOT NULL,
    queue_number      INTEGER,
    withdrawal_reason TEXT,
    title_snapshot    TEXT NOT NULL,
    tier_snapshot     TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_enrollment
    ON enrollments(account_id, session_id)
    WHERE status IN ('WAITLISTED', 'CONFIRMED', 'CHECKED_IN');
CREATE INDEX IF NOT EXISTS idx_enrollments_tier_status
    ON enrollments(tier_id, status);
CREATE INDEX IF NOT EXISTS idx_enrollments_session
    ON enrollments(session_id);
CREATE INDEX IF NOT EXISTS idx_enrollments_account
    ON enrollments(account_id);

CREATE TABLE IF NOT EXISTS tickets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id INTEGER NOT NULL REFERENCES enrollments(id),
    opaque_code   TEXT NOT NULL UNIQUE,
    status        TEXT NOT NULL,
    issued_at     TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_current_ticket
    ON tickets(enrollment_id)
    WHERE status IN ('ACTIVE', 'USED');

CREATE TABLE IF NOT EXISTS checkins (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    enrollment_id INTEGER NOT NULL UNIQUE REFERENCES enrollments(id),
    scanner_id    INTEGER NOT NULL REFERENCES accounts(id),
    checked_in_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notices (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,
    recipient_id  INTEGER NOT NULL REFERENCES accounts(id),
    event_id      INTEGER NOT NULL REFERENCES events(id),
    session_id    INTEGER NOT NULL REFERENCES event_sessions(id),
    enrollment_id INTEGER NOT NULL REFERENCES enrollments(id),
    occurred_at   TEXT NOT NULL,
    dedup_key     TEXT NOT NULL UNIQUE,
    read_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_notices_recipient
    ON notices(recipient_id, occurred_at);

CREATE TABLE IF NOT EXISTS audits (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id     INTEGER REFERENCES accounts(id),
    action       TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_id    INTEGER,
    event_id     INTEGER,
    request_id   TEXT,
    result       TEXT NOT NULL,
    reason       TEXT,
    state_change TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audits_created ON audits(created_at);
CREATE INDEX IF NOT EXISTS idx_audits_event ON audits(event_id);
CREATE INDEX IF NOT EXISTS idx_audits_actor ON audits(actor_id);

CREATE TABLE IF NOT EXISTS jobs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    type         TEXT NOT NULL,
    business_ref INTEGER NOT NULL,
    event_id     INTEGER REFERENCES events(id),
    payload      TEXT,
    status       TEXT NOT NULL DEFAULT 'PENDING',
    attempts     INTEGER NOT NULL DEFAULT 0,
    next_run_at  TEXT NOT NULL,
    last_error   TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status, next_run_at);

CREATE TABLE IF NOT EXISTS requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id     TEXT NOT NULL UNIQUE,
    operation      TEXT NOT NULL,
    actor_id       INTEGER NOT NULL REFERENCES accounts(id),
    payload_digest TEXT NOT NULL,
    result_json    TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
"""


class Database:
    """封装一个 SQLite 连接。"""

    def __init__(self, path: str = ":memory:") -> None:
        self.path = path
        self._connection = sqlite3.connect(
            path,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        if path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
        self.initialize()

    @property
    def connection(self) -> sqlite3.Connection:
        """底层连接，仅供仓储层使用。"""
        return self._connection

    def initialize(self) -> None:
        """执行建表脚本，可重复调用。"""
        self._connection.executescript(SCHEMA_SQL)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """开启一个立即写事务，异常时整体回滚。"""
        self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield self._connection
        except BaseException:
            self._connection.execute("ROLLBACK")
            raise
        else:
            self._connection.execute("COMMIT")

    def query(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        """执行查询并返回全部行。"""
        return list(self._connection.execute(sql, params))

    def query_one(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Row | None:
        """执行查询并返回第一行。"""
        cursor = self._connection.execute(sql, params)
        return cursor.fetchone()

    def scalar(self, sql: str, params: Sequence[object] = ()) -> object:
        """返回第一行第一列。"""
        row = self.query_one(sql, params)
        return None if row is None else row[0]

    def execute(self, sql: str, params: Sequence[object] = ()) -> sqlite3.Cursor:
        """执行一条写语句，调用方负责事务。"""
        return self._connection.execute(sql, params)

    def close(self) -> None:
        """关闭连接。"""
        self._connection.close()
