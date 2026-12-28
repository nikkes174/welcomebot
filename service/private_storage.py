"""SQLite persistence for the private-channel subscription bot."""

import asyncio
import os
import sqlite3
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from config import PROTOCOL_DB_PATH


MAX_STARS_PRICE = 1_000_000_000
MAX_ACCESS_DAYS = 36_500
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
SUBSCRIPTION_EXPIRY_MIGRATION_KEY = "calendar_expiry_version"
SUBSCRIPTION_EXPIRY_MIGRATION_VERSION = "1"
TARIFF_EDITABLE_FIELDS = frozenset(
    {"name_ru", "name_en", "price_stars", "duration_days", "sort_order"}
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: datetime | None = None) -> str:
    return (value or _now()).astimezone(timezone.utc).isoformat(
        timespec="seconds"
    )


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def subscription_end_date(expires_at: str | datetime) -> date:
    """Return the final Moscow calendar date covered by a subscription."""
    deadline = (
        _parse_timestamp(expires_at)
        if isinstance(expires_at, str)
        else _as_utc(expires_at)
    )
    return deadline.astimezone(MOSCOW_TZ).date() - timedelta(days=1)


def _subscription_reminder_schedule(
    expires_at: str,
) -> tuple[tuple[str, datetime], ...]:
    end_date = subscription_end_date(expires_at)
    return (
        (
            "day_before",
            datetime.combine(
                end_date - timedelta(days=1),
                time(hour=12),
                MOSCOW_TZ,
            ),
        ),
        (
            "last_day",
            datetime.combine(end_date, time(hour=12), MOSCOW_TZ),
        ),
    )


def _schedule_subscription_reminders(
    connection: sqlite3.Connection,
    user_id: int,
    expires_at: str,
    created_at: str | None = None,
) -> None:
    now = created_at or _timestamp()
    for reminder_type, scheduled_at in _subscription_reminder_schedule(
        expires_at
    ):
        connection.execute(
            """
            INSERT INTO private_subscription_reminders (
                user_id, expires_at, reminder_type, scheduled_at, status,
                attempts, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, 'pending', 0, ?, ?)
            ON CONFLICT(user_id, expires_at, reminder_type) DO NOTHING
            """,
            (
                user_id,
                expires_at,
                reminder_type,
                _timestamp(scheduled_at),
                now,
                now,
            ),
        )


def _database_path() -> str:
    return os.path.abspath(os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH))


def _with_connection(operation):
    path = _database_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    connection = sqlite3.connect(path, timeout=30, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    try:
        return operation(connection)
    finally:
        connection.close()


def _row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


async def initialize_private_storage() -> None:
    def operation(connection: sqlite3.Connection) -> None:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS private_users (
                user_id INTEGER PRIMARY KEY,
                language TEXT NOT NULL DEFAULT 'ru'
                    CHECK (language IN ('ru', 'en')),
                username TEXT,
                display_name TEXT NOT NULL,
                language_selected_at TEXT,
                age_confirmed_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS private_tariffs (
                tariff_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name_ru TEXT NOT NULL,
                name_en TEXT NOT NULL,
                price_stars INTEGER NOT NULL CHECK (price_stars > 0),
                duration_days INTEGER NOT NULL CHECK (duration_days > 0),
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS private_orders (
                order_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                tariff_id INTEGER NOT NULL,
                tariff_name_ru TEXT NOT NULL,
                tariff_name_en TEXT NOT NULL,
                amount_stars INTEGER NOT NULL CHECK (amount_stars > 0),
                duration_days INTEGER NOT NULL CHECK (duration_days > 0),
                currency TEXT NOT NULL DEFAULT 'XTR',
                status TEXT NOT NULL,
                payment_charge_id TEXT UNIQUE,
                created_at TEXT NOT NULL,
                paid_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_private_orders_created
            ON private_orders(created_at DESC);
            CREATE INDEX IF NOT EXISTS ix_private_orders_user_status
            ON private_orders(user_id, status);

            CREATE TABLE IF NOT EXISTS private_subscriptions (
                user_id INTEGER PRIMARY KEY,
                tariff_id INTEGER NOT NULL,
                tariff_name_ru TEXT NOT NULL,
                tariff_name_en TEXT NOT NULL,
                last_order_id TEXT NOT NULL,
                paid_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS ix_private_subscriptions_expiry
            ON private_subscriptions(status, expires_at);

            CREATE TABLE IF NOT EXISTS private_subscription_reminders (
                user_id INTEGER NOT NULL,
                expires_at TEXT NOT NULL,
                reminder_type TEXT NOT NULL
                    CHECK (reminder_type IN ('day_before', 'last_day')),
                scheduled_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending', 'sending', 'sent', 'canceled',
                            'skipped', 'failed'
                        )
                    ),
                attempts INTEGER NOT NULL DEFAULT 0,
                retry_at TEXT,
                claimed_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, expires_at, reminder_type)
            );
            CREATE INDEX IF NOT EXISTS ix_private_subscription_reminders_due
            ON private_subscription_reminders(status, scheduled_at, retry_at);

            CREATE TABLE IF NOT EXISTS private_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        user_columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(private_users)"
            ).fetchall()
        }
        if "language_selected_at" not in user_columns:
            connection.execute(
                "ALTER TABLE private_users ADD COLUMN language_selected_at TEXT"
            )

        connection.execute("BEGIN IMMEDIATE")
        try:
            migration = connection.execute(
                """
                SELECT setting_value FROM private_settings
                WHERE setting_key = ?
                """,
                (SUBSCRIPTION_EXPIRY_MIGRATION_KEY,),
            ).fetchone()
            if (
                migration is None
                or migration["setting_value"]
                != SUBSCRIPTION_EXPIRY_MIGRATION_VERSION
            ):
                rows = connection.execute(
                    """
                    SELECT user_id, expires_at FROM private_subscriptions
                    WHERE status = 'active'
                    """
                ).fetchall()
                for row in rows:
                    old_expiry = _parse_timestamp(row["expires_at"])
                    deadline_date = (
                        old_expiry.astimezone(MOSCOW_TZ).date()
                        + timedelta(days=1)
                    )
                    new_expiry = datetime.combine(
                        deadline_date,
                        time.min,
                        MOSCOW_TZ,
                    )
                    connection.execute(
                        """
                        UPDATE private_subscriptions
                        SET expires_at = ?
                        WHERE user_id = ? AND status = 'active'
                        """,
                        (_timestamp(new_expiry), row["user_id"]),
                    )
                connection.execute(
                    """
                    INSERT INTO private_settings (
                        setting_key, setting_value, updated_at
                    )
                    VALUES (?, ?, ?)
                    ON CONFLICT(setting_key) DO UPDATE SET
                        setting_value = excluded.setting_value,
                        updated_at = excluded.updated_at
                    """,
                    (
                        SUBSCRIPTION_EXPIRY_MIGRATION_KEY,
                        SUBSCRIPTION_EXPIRY_MIGRATION_VERSION,
                        _timestamp(),
                    ),
                )

            active_subscriptions = connection.execute(
                """
                SELECT user_id, expires_at FROM private_subscriptions
                WHERE status = 'active'
                """
            ).fetchall()
            for subscription in active_subscriptions:
                _schedule_subscription_reminders(
                    connection,
                    subscription["user_id"],
                    subscription["expires_at"],
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def register_user(
    user_id: int,
    *,
    username: str | None,
    display_name: str,
) -> dict[str, Any]:
    now = _timestamp()

    def operation(connection: sqlite3.Connection):
        connection.execute(
            """
            INSERT INTO private_users (
                user_id, language, username, display_name, created_at,
                updated_at
            )
            VALUES (?, 'ru', ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                display_name = excluded.display_name,
                updated_at = excluded.updated_at
            """,
            (user_id, username, display_name, now, now),
        )
        return _row_dict(
            connection.execute(
                "SELECT * FROM private_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        )

    return await asyncio.to_thread(_with_connection, operation)


async def set_user_language(user_id: int, language: str) -> None:
    if language not in {"ru", "en"}:
        raise ValueError("Unsupported language")
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            INSERT INTO private_users (
                user_id, language, display_name, language_selected_at,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                language = excluded.language,
                language_selected_at = excluded.language_selected_at,
                updated_at = excluded.updated_at
            """,
            (user_id, language, str(user_id), now, now, now),
        )

    await asyncio.to_thread(_with_connection, operation)


async def get_user(user_id: int) -> dict[str, Any] | None:
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        ),
    )


async def get_user_language(user_id: int) -> str:
    user = await get_user(user_id)
    return user["language"] if user else "ru"


async def confirm_user_age(user_id: int) -> str:
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> str:
        connection.execute(
            """
            INSERT INTO private_users (
                user_id, language, display_name, age_confirmed_at,
                created_at, updated_at
            )
            VALUES (?, 'ru', ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                age_confirmed_at = COALESCE(
                    private_users.age_confirmed_at, excluded.age_confirmed_at
                ),
                updated_at = excluded.updated_at
            """,
            (user_id, str(user_id), now, now, now),
        )
        row = connection.execute(
            "SELECT age_confirmed_at FROM private_users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row["age_confirmed_at"]

    return await asyncio.to_thread(_with_connection, operation)


async def has_confirmed_age(user_id: int) -> bool:
    user = await get_user(user_id)
    return bool(user and user["age_confirmed_at"])


async def create_tariff(
    name_ru: str,
    name_en: str,
    price_stars: int,
    duration_days: int,
    sort_order: int | None = None,
) -> dict[str, Any]:
    name_ru = _validate_name(name_ru, "на русском")
    name_en = _validate_name(name_en, "на английском")
    _validate_price(price_stars)
    _validate_duration(duration_days)
    if sort_order is not None and type(sort_order) is not int:
        raise ValueError("Sort order must be an integer")
    now = _timestamp()

    def operation(connection: sqlite3.Connection):
        order = sort_order
        if order is None:
            row = connection.execute(
                "SELECT COALESCE(MAX(sort_order), -10) + 10 AS next_order "
                "FROM private_tariffs"
            ).fetchone()
            order = int(row["next_order"])
        cursor = connection.execute(
            """
            INSERT INTO private_tariffs (
                name_ru, name_en, price_stars, duration_days, sort_order,
                is_active, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (name_ru, name_en, price_stars, duration_days, order, now, now),
        )
        return _row_dict(
            connection.execute(
                "SELECT * FROM private_tariffs WHERE tariff_id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        )

    return await asyncio.to_thread(_with_connection, operation)


def _validate_name(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Название {label} обязательно.")
    value = value.strip()
    if not value or len(value) > 120 or any(ord(char) < 32 for char in value):
        raise ValueError(
            f"Название {label} должно содержать от 1 до 120 печатных символов."
        )
    return value


def _validate_price(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_STARS_PRICE:
        raise ValueError(
            "Стоимость в Stars должна быть целым числом от 1 до "
            f"{MAX_STARS_PRICE}."
        )


def _validate_duration(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_ACCESS_DAYS:
        raise ValueError(
            "Длительность доступа должна быть целым числом от 1 до "
            f"{MAX_ACCESS_DAYS} дней."
        )


def _validate_field(field: str, value: Any) -> Any:
    if field not in TARIFF_EDITABLE_FIELDS:
        raise ValueError("Tariff field cannot be edited")
    if field in {"name_ru", "name_en"}:
        language_label = "на русском" if field == "name_ru" else "на английском"
        return _validate_name(value, language_label)
    if field == "price_stars":
        _validate_price(value)
    elif field == "duration_days":
        _validate_duration(value)
    elif field == "sort_order" and (
        type(value) is not int or abs(value) > 1_000_000_000
    ):
        raise ValueError("Порядок отображения должен быть целым числом.")
    return value


async def get_tariff(tariff_id: int) -> dict[str, Any] | None:
    result = await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_tariffs WHERE tariff_id = ?",
                (tariff_id,),
            ).fetchone()
        ),
    )
    if result is not None:
        result["is_active"] = bool(result["is_active"])
    return result


async def list_tariffs(*, active_only: bool = False) -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        where = "WHERE is_active = 1" if active_only else ""
        rows = connection.execute(
            f"""
            SELECT * FROM private_tariffs {where}
            ORDER BY sort_order, tariff_id
            """
        ).fetchall()
        result = [dict(row) for row in rows]
        for item in result:
            item["is_active"] = bool(item["is_active"])
        return result

    return await asyncio.to_thread(_with_connection, operation)


async def update_tariff(
    tariff_id: int,
    field: str,
    value: Any,
) -> bool:
    value = _validate_field(field, value)
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        cursor = connection.execute(
            f"""
            UPDATE private_tariffs
            SET {field} = ?, updated_at = ?
            WHERE tariff_id = ?
            """,
            (value, now, tariff_id),
        )
        return cursor.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def set_tariff_active(tariff_id: int, is_active: bool) -> bool:
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        cursor = connection.execute(
            """
            UPDATE private_tariffs
            SET is_active = ?, updated_at = ?
            WHERE tariff_id = ?
            """,
            (int(is_active), now, tariff_id),
        )
        return cursor.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def move_tariff(tariff_id: int, direction: int) -> bool:
    if direction not in {-1, 1}:
        raise ValueError("Invalid tariff direction")
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                "SELECT tariff_id FROM private_tariffs "
                "ORDER BY sort_order, tariff_id"
            ).fetchall()
            identifiers = [row["tariff_id"] for row in rows]
            if tariff_id not in identifiers:
                connection.commit()
                return False
            index = identifiers.index(tariff_id)
            target = index + direction
            if not 0 <= target < len(identifiers):
                connection.commit()
                return False
            identifiers[index], identifiers[target] = (
                identifiers[target],
                identifiers[index],
            )
            for order, identifier in enumerate(identifiers):
                connection.execute(
                    """
                    UPDATE private_tariffs
                    SET sort_order = ?, updated_at = ?
                    WHERE tariff_id = ?
                    """,
                    (order * 10, now, identifier),
                )
            connection.commit()
            return True
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def delete_tariff(tariff_id: int) -> bool:
    def operation(connection: sqlite3.Connection) -> bool:
        cursor = connection.execute(
            "DELETE FROM private_tariffs WHERE tariff_id = ?",
            (tariff_id,),
        )
        return cursor.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def set_setting(key: str, value: str) -> None:
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            INSERT INTO private_settings (setting_key, setting_value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(setting_key) DO UPDATE SET
                setting_value = excluded.setting_value,
                updated_at = excluded.updated_at
            """,
            (key, value, now),
        )

    await asyncio.to_thread(_with_connection, operation)


async def get_setting(key: str) -> str | None:
    def operation(connection: sqlite3.Connection) -> str | None:
        row = connection.execute(
            "SELECT setting_value FROM private_settings WHERE setting_key = ?",
            (key,),
        ).fetchone()
        return row["setting_value"] if row is not None else None

    return await asyncio.to_thread(
        _with_connection,
        operation,
    )


async def create_star_order(
    user_id: int,
    tariff_id: int,
) -> dict[str, Any]:
    order_id = uuid.uuid4().hex
    now = _timestamp()

    def operation(connection: sqlite3.Connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            user = connection.execute(
                "SELECT age_confirmed_at FROM private_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if user is None or not user["age_confirmed_at"]:
                raise PermissionError("Age confirmation is required")
            tariff = connection.execute(
                """
                SELECT * FROM private_tariffs
                WHERE tariff_id = ? AND is_active = 1
                """,
                (tariff_id,),
            ).fetchone()
            if tariff is None:
                raise LookupError("Tariff is unavailable")
            connection.execute(
                """
                INSERT INTO private_orders (
                    order_id, user_id, tariff_id, tariff_name_ru,
                    tariff_name_en, amount_stars, duration_days, currency,
                    status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'XTR', 'pending', ?)
                """,
                (
                    order_id,
                    user_id,
                    tariff_id,
                    tariff["name_ru"],
                    tariff["name_en"],
                    tariff["price_stars"],
                    tariff["duration_days"],
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            connection.commit()
            return _row_dict(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def get_star_order(order_id: str) -> dict[str, Any] | None:
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        ),
    )


async def validate_pre_checkout(
    order_id: str,
    user_id: int,
    currency: str,
    total_amount: int,
) -> bool:
    def operation(connection: sqlite3.Connection) -> bool:
        row = connection.execute(
            """
            SELECT o.status, o.user_id, o.currency, o.amount_stars,
                   u.age_confirmed_at
            FROM private_orders o
            LEFT JOIN private_users u ON u.user_id = o.user_id
            WHERE o.order_id = ?
            """,
            (order_id,),
        ).fetchone()
        return bool(
            row
            and row["status"] == "pending"
            and row["user_id"] == user_id
            and row["currency"] == currency == "XTR"
            and row["amount_stars"] == total_amount
            and row["age_confirmed_at"]
        )

    return await asyncio.to_thread(_with_connection, operation)


async def mark_star_order_failed(order_id: str) -> None:
    await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_orders
            SET status = 'failed'
            WHERE order_id = ? AND status = 'pending'
            """,
            (order_id,),
        ),
    )


async def fail_pre_checkout(order_id: str, user_id: int) -> None:
    await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_orders
            SET status = 'failed'
            WHERE order_id = ? AND user_id = ? AND status = 'pending'
            """,
            (order_id, user_id),
        ),
    )


async def settle_star_payment(
    order_id: str,
    *,
    user_id: int,
    currency: str,
    total_amount: int,
    payment_charge_id: str,
    paid_at: datetime | None = None,
) -> dict[str, Any]:
    now = paid_at or _now()
    paid_at_text = _timestamp(now)

    def operation(connection: sqlite3.Connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            order = connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if order is None:
                connection.commit()
                return {"accepted": False, "reason": "not_found"}
            if (
                order["user_id"] != user_id
                or order["currency"] != currency
                or currency != "XTR"
                or order["amount_stars"] != total_amount
                or not payment_charge_id
            ):
                connection.commit()
                return {"accepted": False, "reason": "payment_mismatch"}
            if order["status"] == "paid":
                subscription = connection.execute(
                    "SELECT * FROM private_subscriptions WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if order["payment_charge_id"] == payment_charge_id:
                    connection.commit()
                    return {
                        "accepted": True,
                        "duplicate": True,
                        "order": _row_dict(order),
                        "subscription": _row_dict(subscription),
                    }
                connection.commit()
                return {"accepted": False, "reason": "already_paid"}
            if order["status"] != "pending":
                connection.commit()
                return {"accepted": False, "reason": "not_pending"}

            user = connection.execute(
                "SELECT age_confirmed_at FROM private_users WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if user is None or not user["age_confirmed_at"]:
                connection.commit()
                return {"accepted": False, "reason": "age_not_confirmed"}

            existing = connection.execute(
                "SELECT * FROM private_subscriptions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            now_utc = _as_utc(now)
            base_date = now_utc.astimezone(MOSCOW_TZ).date()
            if existing and existing["status"] == "active":
                current_expiry = _parse_timestamp(existing["expires_at"])
                if current_expiry > now_utc:
                    base_date = current_expiry.astimezone(MOSCOW_TZ).date()
            expires_at = datetime.combine(
                base_date + timedelta(days=order["duration_days"]),
                time.min,
                MOSCOW_TZ,
            )
            expires_at_utc = expires_at.astimezone(timezone.utc)
            expires_at_text = _timestamp(expires_at_utc)

            connection.execute(
                """
                UPDATE private_orders
                SET status = 'paid', paid_at = ?, payment_charge_id = ?
                WHERE order_id = ? AND status = 'pending'
                """,
                (paid_at_text, payment_charge_id, order_id),
            )
            connection.execute(
                """
                INSERT INTO private_subscriptions (
                    user_id, tariff_id, tariff_name_ru, tariff_name_en,
                    last_order_id, paid_at, expires_at, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'active')
                ON CONFLICT(user_id) DO UPDATE SET
                    tariff_id = excluded.tariff_id,
                    tariff_name_ru = excluded.tariff_name_ru,
                    tariff_name_en = excluded.tariff_name_en,
                    last_order_id = excluded.last_order_id,
                    paid_at = excluded.paid_at,
                    expires_at = excluded.expires_at,
                    status = 'active'
                """,
                (
                    user_id,
                    order["tariff_id"],
                    order["tariff_name_ru"],
                    order["tariff_name_en"],
                    order_id,
                    paid_at_text,
                    expires_at_text,
                ),
            )
            connection.execute(
                """
                UPDATE private_subscription_reminders
                SET status = 'canceled', claimed_at = NULL, retry_at = NULL,
                    updated_at = ?
                WHERE user_id = ? AND expires_at <> ?
                  AND status IN ('pending', 'sending')
                """,
                (paid_at_text, user_id, expires_at_text),
            )
            _schedule_subscription_reminders(
                connection,
                user_id,
                expires_at_text,
                paid_at_text,
            )
            stored_order = connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            subscription = connection.execute(
                "SELECT * FROM private_subscriptions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            connection.commit()
            return {
                "accepted": True,
                "duplicate": False,
                "order": _row_dict(stored_order),
                "subscription": _row_dict(subscription),
            }
        except sqlite3.IntegrityError:
            connection.rollback()
            return {"accepted": False, "reason": "duplicate_payment_id"}
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def get_subscription(user_id: int) -> dict[str, Any] | None:
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_subscriptions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        ),
    )


async def has_valid_subscription(user_id: int) -> bool:
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        row = connection.execute(
            """
            SELECT 1
            FROM private_users u
            JOIN private_subscriptions s ON s.user_id = u.user_id
            WHERE u.user_id = ?
              AND u.age_confirmed_at IS NOT NULL
              AND s.status = 'active'
              AND s.expires_at > ?
            """,
            (user_id, now),
        ).fetchone()
        return row is not None

    return await asyncio.to_thread(_with_connection, operation)


async def get_due_subscriptions(
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    cutoff = _timestamp(now)

    def operation(connection: sqlite3.Connection):
        return [
            dict(row)
            for row in connection.execute(
                """
                SELECT * FROM private_subscriptions
                WHERE status = 'active' AND expires_at <= ?
                ORDER BY expires_at
                """,
                (cutoff,),
            ).fetchall()
        ]

    return await asyncio.to_thread(_with_connection, operation)


async def mark_subscription_expired(
    user_id: int,
    expected_expires_at: str,
) -> bool:
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            UPDATE private_subscriptions
            SET status = 'expired'
            WHERE user_id = ? AND status = 'active' AND expires_at = ?
              AND expires_at <= ?
            """,
            (user_id, expected_expires_at, now),
        )
        if cursor.rowcount == 1:
            connection.execute(
                """
                UPDATE private_subscription_reminders
                SET status = 'canceled', claimed_at = NULL, retry_at = NULL,
                    updated_at = ?
                WHERE user_id = ? AND expires_at = ?
                  AND status IN ('pending', 'sending')
                """,
                (now, user_id, expected_expires_at),
            )
        connection.commit()
        return cursor.rowcount == 1

    return await asyncio.to_thread(_with_connection, operation)


async def get_due_subscription_reminders(
    now: datetime | None = None,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    current = _timestamp(_as_utc(now or _now()))
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: [
            dict(row)
            for row in connection.execute(
                """
                SELECT * FROM private_subscription_reminders
                WHERE status = 'pending' AND scheduled_at <= ?
                  AND (retry_at IS NULL OR retry_at <= ?)
                ORDER BY scheduled_at, user_id
                LIMIT ?
                """,
                (current, current, limit),
            ).fetchall()
        ],
    )


async def claim_subscription_reminder(
    user_id: int,
    expires_at: str,
    reminder_type: str,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    current = _timestamp(_as_utc(now or _now()))

    def operation(connection: sqlite3.Connection):
        cursor = connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'sending', attempts = attempts + 1,
                claimed_at = ?, updated_at = ?
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
              AND status = 'pending' AND scheduled_at <= ?
              AND (retry_at IS NULL OR retry_at <= ?)
            """,
            (
                current,
                current,
                user_id,
                expires_at,
                reminder_type,
                current,
                current,
            ),
        )
        if cursor.rowcount != 1:
            return None
        row = connection.execute(
            """
            SELECT * FROM private_subscription_reminders
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
            """,
            (user_id, expires_at, reminder_type),
        ).fetchone()
        return dict(row) if row is not None else None

    return await asyncio.to_thread(_with_connection, operation)


async def mark_subscription_reminder_sent(
    user_id: int,
    expires_at: str,
    reminder_type: str,
    now: datetime | None = None,
) -> bool:
    current = _timestamp(_as_utc(now or _now()))
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'sent', claimed_at = NULL, retry_at = NULL,
                last_error = NULL, updated_at = ?
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
              AND status = 'sending'
            """,
            (current, user_id, expires_at, reminder_type),
        ).rowcount
        == 1,
    )


async def defer_subscription_reminder(
    user_id: int,
    expires_at: str,
    reminder_type: str,
    retry_at: datetime,
    error: str,
) -> bool:
    now = _timestamp()
    retry_at_text = _timestamp(_as_utc(retry_at))
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'pending', claimed_at = NULL, retry_at = ?,
                last_error = ?, updated_at = ?
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
              AND status = 'sending'
            """,
            (
                retry_at_text,
                error[:1000],
                now,
                user_id,
                expires_at,
                reminder_type,
            ),
        ).rowcount
        == 1,
    )


async def mark_subscription_reminder_failed(
    user_id: int,
    expires_at: str,
    reminder_type: str,
    error: str,
) -> bool:
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'failed', claimed_at = NULL, retry_at = NULL,
                last_error = ?, updated_at = ?
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
              AND status = 'sending'
            """,
            (
                error[:1000],
                now,
                user_id,
                expires_at,
                reminder_type,
            ),
        ).rowcount
        == 1,
    )


async def skip_subscription_reminder(
    user_id: int,
    expires_at: str,
    reminder_type: str,
    reason: str,
) -> bool:
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'skipped', claimed_at = NULL, retry_at = NULL,
                last_error = ?, updated_at = ?
            WHERE user_id = ? AND expires_at = ? AND reminder_type = ?
              AND status = 'pending'
            """,
            (
                reason[:1000],
                now,
                user_id,
                expires_at,
                reminder_type,
            ),
        ).rowcount
        == 1,
    )


async def fail_unresolved_subscription_reminders() -> int:
    """Suppress retries when a prior send's outcome is unknown after restart."""
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> int:
        cursor = connection.execute(
            """
            UPDATE private_subscription_reminders
            SET status = 'failed', claimed_at = NULL, retry_at = NULL,
                last_error = 'Delivery outcome unknown after restart',
                updated_at = ?
            WHERE status = 'sending'
            """,
            (now,),
        )
        return cursor.rowcount

    return await asyncio.to_thread(_with_connection, operation)


async def list_subscriptions(
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        rows = connection.execute(
            """
            SELECT s.*, u.username, u.display_name
            FROM private_subscriptions s
            LEFT JOIN private_users u ON u.user_id = s.user_id
            ORDER BY s.expires_at DESC, s.user_id DESC
            LIMIT ?
            OFFSET ?
            """,
            (max(1, min(limit, 200)), max(0, offset)),
        ).fetchall()
        return [dict(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def list_payment_history(
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        rows = connection.execute(
            """
            SELECT o.*, u.username, u.display_name
            FROM private_orders o
            LEFT JOIN private_users u ON u.user_id = o.user_id
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT ?
            OFFSET ?
            """,
            (max(1, min(limit, 200)), max(0, offset)),
        ).fetchall()
        return [dict(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)
