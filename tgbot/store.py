"""SQLite persistence. Every operation uses its own short-lived connection."""
import asyncio
from contextlib import closing, asynccontextmanager
from weakref import WeakKeyDictionary
import json
import os
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .schedule import next_occurrence

UTC = timezone.utc
_LOCKS = WeakKeyDictionary()


class _DatabaseLock:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.owner = None

    @asynccontextmanager
    async def hold(self):
        task = asyncio.current_task()
        if self.owner is task:
            yield
            return
        async with self.lock:
            self.owner = task
            try:
                yield
            finally:
                self.owner = None



def stamp(value):
    if value.tzinfo is None:
        raise ValueError("Нужна дата с часовым поясом")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def record(row):
    if row is None:
        return None
    result = dict(row)
    result["params"] = json.loads(result["params"])
    for key in ("due", "last_sent"):
        if result[key]:
            result[key] = datetime.fromisoformat(result[key])
    return result


class ReminderStore:
    def __init__(self, path):
        self.path = str(path)

    @asynccontextmanager
    async def serialized(self):
        # The supported runtime has one event loop and one polling process.
        # Share the lock across store instances pointing to the same database.
        locks = _LOCKS.setdefault(asyncio.get_running_loop(), {})
        key = os.path.normcase(str(Path(self.path).resolve()))
        lock = locks.setdefault(key, _DatabaseLock())
        async with lock.hold():
            yield

    def _run(self, operation):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            return operation(db)

    async def run(self, operation):
        async with self.serialized():
            operation_task = asyncio.create_task(asyncio.to_thread(self._run, operation))
            try:
                return await asyncio.shield(operation_task)
            except asyncio.CancelledError:
                # A SQLite thread continues after cancellation. Keep serialization
                # until its commit or rollback finishes.
                await operation_task
                raise

    async def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        await self.run(lambda db: db.executescript("""
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER NOT NULL,
                text TEXT NOT NULL, kind TEXT NOT NULL, params TEXT NOT NULL,
                due TEXT NOT NULL, last_sent TEXT, status TEXT NOT NULL DEFAULT 'active',
                tz TEXT NOT NULL, token TEXT, lease_until TEXT, retry_at TEXT
            );
            CREATE INDEX IF NOT EXISTS reminders_due ON reminders(status, due);
            CREATE TABLE IF NOT EXISTS settings (owner INTEGER PRIMARY KEY, tz TEXT NOT NULL);
        """))

    async def timezone(self, owner):
        def op(db):
            row = db.execute("SELECT tz FROM settings WHERE owner=?", (owner,)).fetchone()
            return row[0] if row else "Asia/Bangkok"
        return await self.run(op)

    async def set_timezone(self, owner, tz):
        from zoneinfo import ZoneInfo
        ZoneInfo(tz)
        def op(db):
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT INTO settings(owner,tz) VALUES(?,?) ON CONFLICT(owner) DO UPDATE SET tz=excluded.tz", (owner, tz))
            now = datetime.now(UTC)
            rows = db.execute("SELECT * FROM reminders WHERE owner=? AND status IN ('active','paused')", (owner,)).fetchall()
            for row in rows:
                due = row["due"]
                if row["kind"] in ("daily", "weekly", "monthly", "yearly") and datetime.fromisoformat(due) > now and row["token"] is None:
                    due = stamp(next_occurrence(row["kind"], json.loads(row["params"]), now, tz))
                db.execute("UPDATE reminders SET tz=?,due=? WHERE id=?", (tz, due, row["id"]))
        await self.run(op)

    async def create(self, owner, text, kind, params, due, tz):
        return await self.run(lambda db: db.execute(
            "INSERT INTO reminders(owner,text,kind,params,due,tz) VALUES(?,?,?,?,?,?)",
            (owner, text, kind, json.dumps(params), stamp(due), tz)).lastrowid)

    async def get(self, owner, rid):
        return await self.run(lambda db: record(db.execute(
            "SELECT * FROM reminders WHERE owner=? AND id=?", (owner, rid)).fetchone()))

    async def list(self, owner):
        return await self.run(lambda db: [record(r) for r in db.execute(
            "SELECT * FROM reminders WHERE owner=? ORDER BY due,id", (owner,))])

    async def update(self, owner, rid, text, kind, params, due, tz):
        return await self.run(lambda db: db.execute(
            "UPDATE reminders SET text=?,kind=?,params=?,due=?,tz=?,status='active',token=NULL,lease_until=NULL,retry_at=NULL WHERE owner=? AND id=?",
            (text, kind, json.dumps(params), stamp(due), tz, owner, rid)).rowcount)

    async def pause(self, owner, rid):
        return await self.run(lambda db: db.execute(
            "UPDATE reminders SET status='paused',token=NULL,lease_until=NULL WHERE owner=? AND id=? AND status='active'",
            (owner, rid)).rowcount)

    async def resume(self, owner, rid, now):
        def op(db):
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM reminders WHERE owner=? AND id=? AND status='paused'", (owner, rid)).fetchone()
            if not row:
                return 0
            due = datetime.fromisoformat(row["due"])
            if due <= now and row["kind"] != "once":
                due = next_occurrence(row["kind"], json.loads(row["params"]), now, row["tz"])
            return db.execute("UPDATE reminders SET status='active',due=?,retry_at=NULL WHERE id=?",
                              (stamp(due), rid)).rowcount
        return await self.run(op)

    async def delete(self, owner, rid):
        return await self.run(lambda db: db.execute(
            "DELETE FROM reminders WHERE owner=? AND id=?", (owner, rid)).rowcount)

    async def claim_due(self, now, limit=100):
        def op(db):
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""SELECT id FROM reminders WHERE status='active' AND due<=?
                AND (retry_at IS NULL OR retry_at<=?) AND (token IS NULL OR lease_until<=?)
                ORDER BY due,id LIMIT ?""", (stamp(now), stamp(now), stamp(now), limit)).fetchall()
            result = []
            for row in rows:
                token = uuid.uuid4().hex
                db.execute("UPDATE reminders SET token=?,lease_until=? WHERE id=?",
                           (token, stamp(now + timedelta(seconds=120)), row["id"]))
                result.append(record(db.execute("SELECT * FROM reminders WHERE id=?", (row["id"],)).fetchone()))
            return result
        return await self.run(op)

    async def current(self, rid, token):
        return await self.run(lambda db: db.execute(
            "SELECT 1 FROM reminders WHERE id=? AND token=? AND status='active'",
            (rid, token)).fetchone() is not None)

    async def sent(self, rid, token, now):
        def op(db):
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM reminders WHERE id=? AND token=? AND status='active'", (rid, token)).fetchone()
            if not row:
                return 0
            if row["kind"] == "once":
                due, status = row["due"], "completed"
            else:
                due = stamp(next_occurrence(row["kind"], json.loads(row["params"]),
                                            max(now, datetime.fromisoformat(row["due"])), row["tz"]))
                status = "active"
            return db.execute("""UPDATE reminders SET due=?,status=?,last_sent=?,token=NULL,
                lease_until=NULL,retry_at=NULL WHERE id=? AND token=?""",
                (due, status, stamp(now), rid, token)).rowcount
        return await self.run(op)

    async def failed(self, rid, token, now, retry_seconds=60):
        return await self.run(lambda db: db.execute("""UPDATE reminders SET token=NULL,
            lease_until=NULL,retry_at=? WHERE id=? AND token=?""",
            (stamp(now + timedelta(seconds=retry_seconds)), rid, token)).rowcount)
