"""SQLite record of every email, draft, decision and outgoing write."""

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS emails (
  n INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, thread TEXT DEFAULT '', raw TEXT DEFAULT '', received_at TEXT NOT NULL,
  sender TEXT DEFAULT '', sender_name TEXT DEFAULT '', subject TEXT DEFAULT '', body TEXT DEFAULT '', attachments TEXT DEFAULT '[]',
  -- received, working, waiting (draft ready), sending, held (a person must answer), done
  status TEXT NOT NULL DEFAULT 'received',
  category TEXT DEFAULT '', urgent INTEGER DEFAULT 0, language TEXT DEFAULT '', summary TEXT DEFAULT '', note TEXT DEFAULT '', sorted_at TEXT,
  draft_id TEXT DEFAULT '', draft TEXT DEFAULT '', sources TEXT DEFAULT '[]', warnings TEXT DEFAULT '[]', prompt_version INTEGER DEFAULT 0,
  slack_channel TEXT DEFAULT '', slack_ts TEXT DEFAULT '', edit_started_at TEXT,
  outcome TEXT DEFAULT '', reason TEXT DEFAULT '', final TEXT DEFAULT '', changed_sentences INTEGER, decided_by TEXT DEFAULT '', decided_at TEXT,
  attempts INTEGER DEFAULT 0, next_at REAL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS lessons (
  id INTEGER PRIMARY KEY, email INTEGER UNIQUE NOT NULL, category TEXT NOT NULL, question TEXT NOT NULL, before TEXT NOT NULL, after TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new', decided_by TEXT DEFAULT '', version INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS versions (version INTEGER PRIMARY KEY, at TEXT NOT NULL, who TEXT NOT NULL, change TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, email INTEGER, step TEXT NOT NULL, detail TEXT DEFAULT '', error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, dedupe TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
  attempts INTEGER DEFAULT 0, next_at REAL NOT NULL, error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, folder: Path):
        self.path = folder / "triage.db"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    def rows(self, sql: str, *args) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql: str, *args) -> int:
        with self.connect() as db:
            return db.execute(sql, args).rowcount

    def email(self, n: int) -> dict | None:
        return self.one("SELECT * FROM emails WHERE n=?", n)

    def update(self, n: int, only_if: tuple = (), **fields) -> bool:
        """With only_if, the change happens only from one of those statuses. This is what makes a second click harmless."""
        sets = ", ".join(f"{k}=?" for k in fields)
        where = f" AND status IN ({','.join('?' * len(only_if))})" if only_if else ""
        return bool(self.run(f"UPDATE emails SET {sets} WHERE n=?{where}", *fields.values(), n, *only_if))

    def log(self, email: int | None, step: str, detail="", error: str = "") -> None:
        text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
        self.run(
            "INSERT INTO log (at, email, step, detail, error) VALUES (?,?,?,?,?)", now_iso(), email, step, text, error
        )

    def enqueue(self, dedupe: str, kind: str, payload: dict, again: bool = False) -> None:
        """One row per dedupe key. With again, a finished row is opened again with the new content."""
        on_conflict = (
            "DO UPDATE SET payload=excluded.payload, status='waiting', attempts=0, next_at=excluded.next_at"
            if again
            else "DO NOTHING"
        )
        self.run(
            f"INSERT INTO outbox (dedupe, kind, payload, next_at) VALUES (?,?,?,?) ON CONFLICT(dedupe) {on_conflict}",
            dedupe,
            kind,
            json.dumps(payload, ensure_ascii=False),
            time.time(),
        )

    def setting(self, key: str, default: str = "") -> str:
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.run("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)
