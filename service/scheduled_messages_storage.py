"""Persistent SQLite storage for abandoned-purchase reminders."""

import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from config import (
    MARKETING_CONSENT_URL,
    PROTOCOL_DB_PATH,
    PURCHASE_REMINDER_ENABLED,
)
from service.protocol_storage import INDIVIDUAL_PROTOCOL_CODES


SCHEDULED_MESSAGE_STATUSES = (
    "pending",
    "processing",
    "sent",
    "canceled",
    "failed",
    "skipped",
)
ACTIVE_MESSAGE_STATUSES = ("pending", "processing")
PURCHASE_REMINDER_MESSAGE_TYPE = "purchase_reminder"
logger = logging.getLogger(__name__)


def _database_path() -> str:
    return os.path.abspath(os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH))


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: Optional[datetime]) -> datetime:
    value = value or _utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _timestamp(value: Optional[datetime] = None) -> str:
    return _as_utc(value).isoformat()


def _marketing_consent_is_configured() -> bool:
    return isinstance(MARKETING_CONSENT_URL, str) and bool(
        MARKETING_CONSENT_URL.strip()
    )


def _database_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS scheduled_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            protocol_code TEXT NOT NULL
                CHECK (protocol_code IN ('back', 'shoulders', 'arms', 'all')),
            order_id TEXT,
            message_type TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK (status IN (
                    'pending', 'processing', 'sent', 'canceled',
                    'failed', 'skipped'
                )),
            scheduled_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            claimed_at TEXT,
            sent_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        );

        CREATE UNIQUE INDEX IF NOT EXISTS
            uq_scheduled_messages_active_user
        ON scheduled_messages(user_id)
        WHERE status IN ('pending', 'processing');

        CREATE INDEX IF NOT EXISTS ix_scheduled_messages_due
        ON scheduled_messages(status, scheduled_at, id);

        CREATE INDEX IF NOT EXISTS ix_scheduled_messages_recent
        ON scheduled_messages(user_id, message_type, status, sent_at);

        CREATE TABLE IF NOT EXISTS marketing_consents (
            user_id INTEGER PRIMARY KEY,
            allowed INTEGER NOT NULL CHECK (allowed IN (0, 1)),
            decided_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )


def _with_connection(operation):
    database_path = _database_path()
    os.makedirs(os.path.dirname(database_path), exist_ok=True)
    connection = sqlite3.connect(
        database_path,
        timeout=30,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    try:
        _database_schema(connection)
        return operation(connection)
    finally:
        connection.close()


def _row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
    return dict(row) if row is not None else None


def _cancel_active_in_transaction(
    connection: sqlite3.Connection,
    user_id: int,
    reason: str,
    protocol_codes: Optional[tuple[str, ...]] = None,
    exclude_message_id: Optional[int] = None,
) -> int:
    clauses = [
        "user_id = ?",
        "status IN ('pending', 'processing')",
    ]
    parameters: list[Any] = [user_id]
    if protocol_codes:
        placeholders = ",".join("?" for _ in protocol_codes)
        clauses.append(f"protocol_code IN ({placeholders})")
        parameters.extend(protocol_codes)
    if exclude_message_id is not None:
        clauses.append("id != ?")
        parameters.append(exclude_message_id)
    result = connection.execute(
        f"""
        UPDATE scheduled_messages
        SET status = 'canceled', last_error = ?, updated_at = ?
        WHERE {' AND '.join(clauses)}
        """,
        (reason, _timestamp(), *parameters),
    )
    return result.rowcount or 0


def _has_protocol_access_in_transaction(
    connection: sqlite3.Connection,
    user_id: int,
    protocol_code: str,
) -> bool:
    table_exists = connection.execute(
        """
        SELECT 1 FROM sqlite_master
        WHERE type = 'table' AND name = 'protocol_purchases'
        """
    ).fetchone()
    if table_exists is None:
        return False
    rows = connection.execute(
        """
        SELECT protocol_code FROM protocol_purchases
        WHERE user_id = ?
        """,
        (user_id,),
    ).fetchall()
    owned = {row["protocol_code"] for row in rows}
    if protocol_code == "all":
        return all(code in owned for code in INDIVIDUAL_PROTOCOL_CODES)
    return protocol_code in owned


async def initialize_scheduled_messages_storage() -> None:
    await asyncio.to_thread(_with_connection, lambda connection: None)


async def get_marketing_consent_status(user_id: int) -> Optional[bool]:
    def operation(connection):
        row = connection.execute(
            "SELECT allowed FROM marketing_consents WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return None if row is None else bool(row["allowed"])

    return await asyncio.to_thread(_with_connection, operation)


async def get_marketing_consent(user_id: int) -> bool:
    return bool(await get_marketing_consent_status(user_id))


async def set_marketing_consent(user_id: int, allowed: bool) -> None:
    def operation(connection):
        now = _timestamp()
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                INSERT INTO marketing_consents (
                    user_id, allowed, decided_at, updated_at
                )
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    allowed = excluded.allowed,
                    decided_at = excluded.decided_at,
                    updated_at = excluded.updated_at
                """,
                (user_id, int(bool(allowed)), now, now),
            )
            if not allowed:
                _cancel_active_in_transaction(
                    connection,
                    user_id,
                    "Marketing reminders disabled by user",
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def schedule_purchase_reminder(
    user_id: int,
    protocol_code: str,
    *,
    order_id: Optional[str] = None,
    scheduled_at: Optional[datetime] = None,
    now: Optional[datetime] = None,
    cooldown_hours: int = 24,
    force_reschedule: bool = False,
) -> Optional[dict[str, Any]]:
    if protocol_code not in (*INDIVIDUAL_PROTOCOL_CODES, "all"):
        raise ValueError("Unknown protocol")
    if cooldown_hours < 0:
        raise ValueError("Cooldown cannot be negative")
    if not PURCHASE_REMINDER_ENABLED or not _marketing_consent_is_configured():
        return None

    current = _as_utc(now)
    due_at = _as_utc(scheduled_at) if scheduled_at else current

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _has_protocol_access_in_transaction(
                connection,
                user_id,
                protocol_code,
            ):
                _cancel_active_in_transaction(
                    connection,
                    user_id,
                    "Product was already purchased",
                )
                connection.commit()
                return None

            consent = connection.execute(
                "SELECT allowed FROM marketing_consents WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if consent is None or not bool(consent["allowed"]):
                _cancel_active_in_transaction(
                    connection,
                    user_id,
                    "Marketing reminders require explicit consent",
                )
                connection.commit()
                return None

            cutoff = _timestamp(current - timedelta(hours=cooldown_hours))
            recent = connection.execute(
                """
                SELECT id FROM scheduled_messages
                WHERE user_id = ?
                  AND message_type = ?
                  AND status IN ('sent', 'failed')
                  AND sent_at >= ?
                LIMIT 1
                """,
                (user_id, PURCHASE_REMINDER_MESSAGE_TYPE, cutoff),
            ).fetchone()
            if recent is not None:
                connection.commit()
                return None

            active = connection.execute(
                """
                SELECT * FROM scheduled_messages
                WHERE user_id = ? AND status IN ('pending', 'processing')
                ORDER BY id DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if (
                active is not None
                and active["protocol_code"] == protocol_code
                and not force_reschedule
            ):
                connection.commit()
                return _row_to_dict(active)

            if active is not None:
                _cancel_active_in_transaction(
                    connection,
                    user_id,
                    "Replaced by a newer product selection",
                )
                logger.info(
                    "Replaced active purchase reminder for user %s with %s",
                    user_id,
                    protocol_code,
                )

            created_at = _timestamp(current)
            cursor = connection.execute(
                """
                INSERT INTO scheduled_messages (
                    user_id, protocol_code, order_id, message_type, status,
                    scheduled_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    user_id,
                    protocol_code,
                    order_id,
                    PURCHASE_REMINDER_MESSAGE_TYPE,
                    _timestamp(due_at),
                    created_at,
                    created_at,
                ),
            )
            row = connection.execute(
                "SELECT * FROM scheduled_messages WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
            connection.commit()
            logger.info(
                "Created purchase reminder for user %s / %s at %s",
                user_id,
                protocol_code,
                _timestamp(due_at),
            )
            return _row_to_dict(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def get_due_scheduled_messages(
    now: Optional[datetime] = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    current = _timestamp(now)

    def operation(connection):
        rows = connection.execute(
            """
            SELECT * FROM scheduled_messages
            WHERE status = 'pending' AND scheduled_at <= ?
            ORDER BY scheduled_at, id
            LIMIT ?
            """,
            (current, limit),
        ).fetchall()
        return [_row_to_dict(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def get_scheduled_message(message_id: int) -> Optional[dict[str, Any]]:
    def operation(connection):
        row = connection.execute(
            "SELECT * FROM scheduled_messages WHERE id = ?",
            (message_id,),
        ).fetchone()
        return _row_to_dict(row)

    return await asyncio.to_thread(_with_connection, operation)


async def claim_scheduled_message(
    message_id: int,
    now: Optional[datetime] = None,
) -> bool:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            now_text = _timestamp(now)
            result = connection.execute(
                """
                UPDATE scheduled_messages
                SET status = 'processing', claimed_at = ?, updated_at = ?
                WHERE id = ?
                  AND status = 'pending'
                  AND scheduled_at <= ?
                  AND NOT EXISTS (
                      SELECT 1 FROM scheduled_messages in_flight
                      WHERE in_flight.user_id = scheduled_messages.user_id
                        AND in_flight.id != scheduled_messages.id
                        AND (
                            in_flight.status = 'processing'
                            OR (
                                in_flight.status = 'canceled'
                                AND in_flight.claimed_at IS NOT NULL
                            )
                        )
                  )
                """,
                (now_text, now_text, message_id, now_text),
            )
            connection.commit()
            return result.rowcount == 1
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def defer_scheduled_message(
    message_id: int,
    scheduled_at: datetime,
    reason: Optional[str] = None,
) -> bool:
    def operation(connection):
        now_text = _timestamp()
        result = connection.execute(
            """
            UPDATE scheduled_messages
            SET status = 'pending', scheduled_at = ?, claimed_at = NULL,
                updated_at = ?, last_error = ?
            WHERE id = ? AND status = 'processing'
            """,
            (_timestamp(scheduled_at), now_text, reason, message_id),
        )
        return result.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def release_canceled_scheduled_message_claim(message_id: int) -> bool:
    """Release a claim that was canceled before delivery started."""

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            result = connection.execute(
                """
                UPDATE scheduled_messages
                SET claimed_at = NULL, updated_at = ?
                WHERE id = ? AND status = 'canceled' AND claimed_at IS NOT NULL
                """,
                (_timestamp(), message_id),
            )
            connection.commit()
            return result.rowcount == 1
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def mark_scheduled_message_sent(
    message_id: int,
    sent_at: Optional[datetime] = None,
) -> bool:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                """
                SELECT user_id, status, claimed_at
                FROM scheduled_messages
                WHERE id = ?
                """,
                (message_id,),
            ).fetchone()
            if row is None or not (
                row["status"] == "processing"
                or (
                    row["status"] == "canceled"
                    and row["claimed_at"] is not None
                )
            ):
                connection.commit()
                return False

            now_text = _timestamp()
            result = connection.execute(
                """
                UPDATE scheduled_messages
                SET status = 'sent', sent_at = ?, claimed_at = NULL,
                    updated_at = ?, last_error = NULL
                WHERE id = ?
                  AND (
                      status = 'processing'
                      OR (status = 'canceled' AND claimed_at IS NOT NULL)
                  )
                """,
                (_timestamp(sent_at), now_text, message_id),
            )
            if result.rowcount != 1:
                connection.commit()
                return False

            # The Telegram call may overlap a user's next product selection.
            # Keep this delivery as the source of truth and cancel the
            # replacement in the same transaction, preserving the 24-hour
            # cooldown for all future scheduling attempts.
            _cancel_active_in_transaction(
                connection,
                row["user_id"],
                "A reminder was delivered; 24-hour cooldown is active",
                exclude_message_id=message_id,
            )
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def mark_scheduled_message_skipped(
    message_id: int,
    reason: str,
) -> bool:
    def operation(connection):
        result = connection.execute(
            """
            UPDATE scheduled_messages
            SET status = 'skipped', claimed_at = NULL, updated_at = ?,
                last_error = ?
            WHERE id = ?
              AND (
                  status IN ('pending', 'processing')
                  OR (status = 'canceled' AND claimed_at IS NOT NULL)
              )
            """,
            (_timestamp(), reason[:4000], message_id),
        )
        return result.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def mark_scheduled_message_failed(
    message_id: int,
    error: str,
    *,
    cancel_user_active: bool = False,
    delivery_unknown: bool = False,
) -> bool:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT user_id FROM scheduled_messages WHERE id = ?",
                (message_id,),
            ).fetchone()
            if row is None:
                connection.commit()
                return False

            now_text = _timestamp()
            stored_error = (
                f"Delivery outcome is uncertain: {error}"
                if delivery_unknown
                else error
            )
            result = connection.execute(
                """
                UPDATE scheduled_messages
                SET status = 'failed', attempts = attempts + 1,
                    claimed_at = NULL, updated_at = ?, last_error = ?,
                    sent_at = CASE
                        WHEN ? THEN COALESCE(sent_at, ?)
                        ELSE sent_at
                    END
                WHERE id = ?
                  AND (
                      status IN ('pending', 'processing')
                      OR (status = 'canceled' AND claimed_at IS NOT NULL)
                  )
                """,
                (
                    now_text,
                    stored_error[:4000],
                    int(delivery_unknown),
                    now_text,
                    message_id,
                ),
            )
            if cancel_user_active:
                # A Telegram exception has an unknown delivery outcome. Any
                # replacement must be canceled as well, or it could resend
                # the same advertisement inside the cooldown window.
                _cancel_active_in_transaction(
                    connection,
                    row["user_id"],
                    "Delivery outcome is uncertain; automatic retry suppressed",
                    exclude_message_id=message_id,
                )
            connection.commit()
            return result.rowcount == 1
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def recover_processing_scheduled_messages(
    stale_before: Optional[datetime] = None,
) -> int:
    cutoff = _timestamp(stale_before or (_utc_now() - timedelta(minutes=5)))

    def operation(connection):
        now_text = _timestamp()
        connection.execute("BEGIN IMMEDIATE")
        try:
            stale_rows = connection.execute(
                """
                SELECT id, user_id
                FROM scheduled_messages
                WHERE (
                        status = 'processing'
                        OR (
                            status = 'canceled'
                            AND claimed_at IS NOT NULL
                        )
                    )
                  AND (claimed_at IS NULL OR claimed_at <= ?)
                """,
                (cutoff,),
            ).fetchall()
            reason = (
                "Worker restarted after claiming the reminder; automatic "
                "retry suppressed because delivery outcome is uncertain."
            )
            for row in stale_rows:
                connection.execute(
                    """
                    UPDATE scheduled_messages
                    SET status = 'failed', attempts = attempts + 1,
                        claimed_at = NULL, updated_at = ?,
                        last_error = ?, sent_at = COALESCE(sent_at, ?)
                    WHERE id = ?
                    """,
                    (now_text, reason, now_text, row["id"]),
                )
                _cancel_active_in_transaction(
                    connection,
                    row["user_id"],
                    "Delivery outcome is uncertain; automatic retry suppressed",
                )
            connection.commit()
            return len(stale_rows)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def cancel_user_purchase_reminders(
    user_id: int,
    reason: str = "Purchase reminders disabled",
) -> int:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            count = _cancel_active_in_transaction(connection, user_id, reason)
            connection.commit()
            if count:
                logger.info(
                    "Canceled %s purchase reminders for user %s: %s",
                    count,
                    user_id,
                    reason,
                )
            return count
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def cancel_purchase_reminders_after_purchase(
    user_id: int,
    protocol_code: str,
) -> int:
    if protocol_code not in (*INDIVIDUAL_PROTOCOL_CODES, "all"):
        raise ValueError("Unknown protocol")

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            table_exists = connection.execute(
                """
                SELECT 1 FROM sqlite_master
                WHERE type = 'table' AND name = 'protocol_purchases'
                """
            ).fetchone()
            owned = set()
            if table_exists is not None:
                owned_rows = connection.execute(
                    """
                    SELECT protocol_code FROM protocol_purchases
                    WHERE user_id = ?
                    """,
                    (user_id,),
                ).fetchall()
                owned = {row["protocol_code"] for row in owned_rows}
            bought_all = protocol_code == "all" or all(
                code in owned for code in INDIVIDUAL_PROTOCOL_CODES
            )
            codes = (
                (*INDIVIDUAL_PROTOCOL_CODES, "all")
                if bought_all
                else (protocol_code,)
            )
            count = _cancel_active_in_transaction(
                connection,
                user_id,
                "Product purchased",
                codes,
            )
            connection.commit()
            if count:
                logger.info(
                    "Canceled %s reminders after purchase for user %s / %s",
                    count,
                    user_id,
                    protocol_code,
                )
            return count
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)
