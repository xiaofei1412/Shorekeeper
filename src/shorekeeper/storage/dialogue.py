from contextlib import closing
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from uuid import uuid4


TERMINAL = {"succeeded", "failed", "cancelled"}

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE desktop_identity (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    person_id TEXT NOT NULL,
    profile_id TEXT NOT NULL,
    conversation_id TEXT NOT NULL,
    next_seq INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE dialogue_events (
    event_id TEXT PRIMARY KEY,
    scope_seq INTEGER NOT NULL UNIQUE,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    received_at TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    reply_to_event_id TEXT UNIQUE REFERENCES dialogue_events(event_id)
);
CREATE TABLE dialogue_jobs (
    job_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE REFERENCES dialogue_events(event_id),
    response_id TEXT NOT NULL UNIQUE,
    delivery_id TEXT NOT NULL UNIQUE,
    segment_id TEXT NOT NULL UNIQUE,
    request_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled'))
);
CREATE TABLE dialogue_stream (
    job_id TEXT NOT NULL REFERENCES dialogue_jobs(job_id),
    seq INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (job_id, seq)
);
PRAGMA user_version = 1;
COMMIT;
"""


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def lock_file(handle) -> None:
    # Startup recovery and the scheduler have exactly one owner per database.
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


class DialogueStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = path.with_name(path.name + ".lock").open("a+b")
        self.db = None
        try:
            lock_file(self.lock)
            existed = path.is_file() and path.stat().st_size > 0
            self.db = sqlite3.connect(path, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                if existed:
                    backup = path.with_name(f"{path.name}.v0-{uuid4().hex}.bak")
                    with closing(sqlite3.connect(backup)) as target:
                        self.db.backup(target)
                self.db.executescript(SCHEMA)
            elif version != 1:
                raise ValueError("Unsupported dialogue database version")
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO desktop_identity VALUES (1, ?, ?, ?, 1)",
                    tuple(str(uuid4()) for _ in range(3)),
                )
            identity = self.db.execute("SELECT * FROM desktop_identity").fetchone()
            self.person_id = identity["person_id"]
            self.conversation_id = identity["conversation_id"]
            self.scope_id = "desktop:" + identity["profile_id"]
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        try:
            if self.db is not None:
                self.db.close()
        finally:
            self.lock.close()

    def _event(self, role: str, text: str, key: str | None = None,
               reply_to: str | None = None) -> tuple[str, int]:
        seq = self.db.execute(
            "UPDATE desktop_identity SET next_seq = next_seq + 1 RETURNING next_seq - 1"
        ).fetchone()[0]
        event_id = str(uuid4())
        self.db.execute("INSERT INTO dialogue_events VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (event_id, seq, role, text, utc(), key, reply_to))
        return event_id, seq

    def find_input(self, key: str) -> sqlite3.Row | None:
        return self.db.execute("""
            SELECT e.text, e.scope_seq, j.* FROM dialogue_events e
            JOIN dialogue_jobs j USING (event_id) WHERE e.idempotency_key = ?
        """, (key,)).fetchone()

    def accept(self, text: str, key: str, request_id: str) -> sqlite3.Row:
        with self.db:
            event_id, _ = self._event("user", text, key)
            job_id = str(uuid4())
            self.db.execute("INSERT INTO dialogue_jobs VALUES (?, ?, ?, ?, ?, ?, 'queued')",
                            (job_id, event_id, *(str(uuid4()) for _ in range(3)), request_id))
            self._frame(self.job(job_id), "queued", status="queued")
        return self.find_input(key)

    def job(self, job_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM dialogue_jobs WHERE job_id = ?", (job_id,)).fetchone()

    def unfinished(self) -> list[sqlite3.Row]:
        return self.db.execute("""
            SELECT j.*, e.scope_seq, e.text FROM dialogue_jobs j
            JOIN dialogue_events e USING (event_id)
            WHERE j.status IN ('queued', 'running', 'cancelling') ORDER BY e.scope_seq
        """).fetchall()

    def pending_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM dialogue_jobs WHERE status = 'queued'").fetchone()[0]

    def next_job(self) -> sqlite3.Row | None:
        return self.db.execute("""
            SELECT j.*, e.scope_seq, e.text FROM dialogue_jobs j
            JOIN dialogue_events e USING (event_id) WHERE j.status = 'queued'
            ORDER BY e.scope_seq LIMIT 1
        """).fetchone()

    def history(self, after: int, limit: int) -> list[dict]:
        rows = self.db.execute("""
            SELECT e.*, j.job_id, j.response_id, j.delivery_id, j.segment_id, j.status, j.request_id FROM dialogue_events e
            JOIN dialogue_jobs j ON j.event_id = COALESCE(e.reply_to_event_id, e.event_id)
            WHERE e.scope_seq > ? ORDER BY e.scope_seq LIMIT ?
        """, (after, limit))
        return [{
            "event_id": row["event_id"], "schema_version": 1, "channel": "desktop",
            "conversation_id": self.conversation_id, "scope_id": self.scope_id,
            "scope_seq": row["scope_seq"], "kind": "message", "role": row["role"],
            "person_id": self.person_id if row["role"] == "user" else None,
            "parts": [{"type": "text", "text": row["text"]}],
            "occurred_at": row["received_at"], "received_at": row["received_at"],
            "reply_to_event_id": row["reply_to_event_id"], "job_id": row["job_id"],
            "response_id": row["response_id"], "delivery_id": row["delivery_id"],
            "segment_id": row["segment_id"], "status": row["status"],
            "request_id": row["request_id"],
        } for row in rows]

    def recent_turns(self, before: int) -> list[tuple[str, str]]:
        rows = self.db.execute("""
            SELECT u.text, a.text FROM dialogue_events u
            JOIN dialogue_events a ON a.reply_to_event_id = u.event_id
            WHERE u.scope_seq < ? ORDER BY u.scope_seq DESC LIMIT 12
        """, (before,)).fetchall()
        return [tuple(row) for row in reversed(rows)]

    def _frame(self, job: sqlite3.Row, kind: str, **fields) -> None:
        seq = self.last_frame(job["job_id"]) + 1
        data = {"type": kind, "seq": seq, "schema_version": 1, "scope_id": self.scope_id,
                "job_id": job["job_id"], "request_id": job["request_id"],
                "reply_to_event_id": job["event_id"], "response_id": job["response_id"],
                "delivery_id": job["delivery_id"], "segment_id": job["segment_id"], **fields}
        self.db.execute("INSERT INTO dialogue_stream VALUES (?, ?, ?)",
                        (job["job_id"], seq, json.dumps(data, ensure_ascii=False)))

    def change(self, job: sqlite3.Row, status: str, kind: str, **fields) -> None:
        with self.db:
            if kind == "completed":
                event_id, scope_seq = self._event("assistant", fields["text"], reply_to=job["event_id"])
                fields.update(event_id=event_id, scope_seq=scope_seq)
            self.db.execute("UPDATE dialogue_jobs SET status = ? WHERE job_id = ?", (status, job["job_id"]))
            self._frame(job, kind, status=status, **fields)

    def frame(self, job: sqlite3.Row, kind: str, **fields) -> None:
        with self.db:
            self._frame(job, kind, **fields)

    def last_frame(self, job_id: str) -> int:
        return self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM dialogue_stream WHERE job_id = ?",
                               (job_id,)).fetchone()[0]

    def frames(self, job_id: str, after: int) -> list[dict]:
        rows = self.db.execute("""
            SELECT payload FROM dialogue_stream WHERE job_id = ? AND seq > ? ORDER BY seq LIMIT 64
        """, (job_id, after))
        return [json.loads(row[0]) for row in rows]
