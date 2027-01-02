"""SQLite persistence for the private-channel subscription bot."""

import asyncio
import os
import sqlite3
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from config import ADMINS, PROTOCOL_DB_PATH


MAX_TARIFF_PRICE_RUB = 1_000_000_000
MAX_ACCESS_DAYS = 36_500
MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS = 5
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
SUBSCRIPTION_EXPIRY_MIGRATION_KEY = "calendar_expiry_version"
SUBSCRIPTION_EXPIRY_MIGRATION_VERSION = "1"
LIFETIME_SCHEMA_MIGRATION_KEY = "private_lifetime_schema_version"
LIFETIME_SCHEMA_MIGRATION_VERSION = "1"
PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY = "private_payment_provider_schema_version"
PAYMENT_PROVIDER_SCHEMA_MIGRATION_VERSION = "1"
TARIFF_EDITABLE_FIELDS = frozenset(
    {"name_ru", "name_en", "price_rub", "price_crypto", "duration_days", "sort_order"}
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


def format_moscow_datetime(
    value: str | datetime,
    *,
    language: str = "ru",
) -> str:
    deadline = (
        _parse_timestamp(value)
        if isinstance(value, str)
        else _as_utc(value)
    ).astimezone(MOSCOW_TZ)
    date_time = deadline.strftime("%d.%m.%Y %H:%M")
    if language == "en":
        return f"{date_time.replace(' ', ' at ', 1)} (MSK)"
    return f"{date_time.replace(' ', ' в ', 1)} (МСК)"


def _subscription_reminder_schedule(
    expires_at: str,
) -> tuple[tuple[str, datetime], ...]:
    deadline = _parse_timestamp(expires_at)
    expiry_local = deadline.astimezone(MOSCOW_TZ)
    last_day_at = datetime.combine(
        expiry_local.date(),
        time(hour=9),
        MOSCOW_TZ,
    )
    if deadline <= last_day_at:
        last_day_at = deadline - timedelta(hours=1)
    return (
        (
            "day_before",
            deadline - timedelta(hours=24),
        ),
        (
            "last_day",
            last_day_at,
        ),
    )


def next_subscription_reminder_at(
    expires_at: str,
    reminder_type: str,
) -> datetime | None:
    schedule = _subscription_reminder_schedule(expires_at)
    for index, (scheduled_type, _) in enumerate(schedule):
        if scheduled_type == reminder_type and index + 1 < len(schedule):
            return schedule[index + 1][1]
    return None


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
            ON CONFLICT(user_id, expires_at, reminder_type) DO UPDATE SET
                scheduled_at = excluded.scheduled_at,
                retry_at = CASE
                    WHEN private_subscription_reminders.scheduled_at
                         <> excluded.scheduled_at
                    THEN NULL
                    ELSE private_subscription_reminders.retry_at
                END,
                updated_at = excluded.updated_at
            WHERE private_subscription_reminders.status = 'pending'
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


def _migrate_lifetime_schema(connection: sqlite3.Connection) -> None:
    migration = connection.execute(
        """
        SELECT setting_value FROM private_settings WHERE setting_key = ?
        """,
        (LIFETIME_SCHEMA_MIGRATION_KEY,),
    ).fetchone()
    if (
        migration is not None
        and migration["setting_value"] == LIFETIME_SCHEMA_MIGRATION_VERSION
    ):
        return

    tariff_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(private_tariffs)")
    }
    custom_emoji_id_ru = (
        "custom_emoji_id_ru"
        if "custom_emoji_id_ru" in tariff_columns
        else "NULL"
    )
    custom_emoji_id_en = (
        "custom_emoji_id_en"
        if "custom_emoji_id_en" in tariff_columns
        else "NULL"
    )
    connection.execute(
        """
        CREATE TABLE private_tariffs_lifetime_new (
            tariff_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name_ru TEXT NOT NULL,
            name_en TEXT NOT NULL,
            custom_emoji_id_ru TEXT,
            custom_emoji_id_en TEXT,
            price_stars INTEGER NOT NULL CHECK (price_stars > 0),
            duration_days INTEGER,
            is_lifetime INTEGER NOT NULL DEFAULT 0
                CHECK (is_lifetime IN (0, 1)),
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
                CHECK (is_active IN (0, 1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (
                (is_lifetime = 1 AND duration_days IS NULL)
                OR (is_lifetime = 0 AND duration_days > 0)
            )
        )
        """
    )
    connection.execute(
        f"""
        INSERT INTO private_tariffs_lifetime_new (
            tariff_id, name_ru, name_en, custom_emoji_id_ru,
            custom_emoji_id_en, price_stars, duration_days, is_lifetime,
            sort_order, is_active, created_at, updated_at
        )
        SELECT tariff_id, name_ru, name_en, {custom_emoji_id_ru},
               {custom_emoji_id_en}, price_stars, duration_days, 0,
               sort_order, is_active, created_at, updated_at
        FROM private_tariffs
        """
    )
    connection.execute("DROP TABLE private_tariffs")
    connection.execute(
        """
        ALTER TABLE private_tariffs_lifetime_new RENAME TO private_tariffs
        """
    )

    connection.execute(
        """
        CREATE TABLE private_orders_lifetime_new (
            order_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            tariff_id INTEGER NOT NULL,
            tariff_name_ru TEXT NOT NULL,
            tariff_name_en TEXT NOT NULL,
            amount_stars INTEGER NOT NULL CHECK (amount_stars > 0),
            duration_days INTEGER,
            is_lifetime INTEGER NOT NULL DEFAULT 0
                CHECK (is_lifetime IN (0, 1)),
            currency TEXT NOT NULL DEFAULT 'XTR',
            status TEXT NOT NULL,
            payment_charge_id TEXT UNIQUE,
            created_at TEXT NOT NULL,
            paid_at TEXT,
            CHECK (
                (is_lifetime = 1 AND duration_days IS NULL)
                OR (is_lifetime = 0 AND duration_days > 0)
            )
        )
        """
    )
    connection.execute(
        """
        INSERT INTO private_orders_lifetime_new (
            order_id, user_id, tariff_id, tariff_name_ru, tariff_name_en,
            amount_stars, duration_days, is_lifetime, currency, status,
            payment_charge_id, created_at, paid_at
        )
        SELECT order_id, user_id, tariff_id, tariff_name_ru, tariff_name_en,
               amount_stars, duration_days, 0, currency, status,
               payment_charge_id, created_at, paid_at
        FROM private_orders
        """
    )
    connection.execute("DROP TABLE private_orders")
    connection.execute(
        """
        ALTER TABLE private_orders_lifetime_new RENAME TO private_orders
        """
    )
    connection.execute(
        """
        CREATE INDEX ix_private_orders_created
        ON private_orders(created_at DESC)
        """
    )
    connection.execute(
        """
        CREATE INDEX ix_private_orders_user_status
        ON private_orders(user_id, status)
        """
    )

    connection.execute(
        """
        CREATE TABLE private_subscriptions_lifetime_new (
            user_id INTEGER PRIMARY KEY,
            tariff_id INTEGER NOT NULL,
            tariff_name_ru TEXT NOT NULL,
            tariff_name_en TEXT NOT NULL,
            last_order_id TEXT NOT NULL,
            paid_at TEXT NOT NULL,
            expires_at TEXT,
            is_lifetime INTEGER NOT NULL DEFAULT 0
                CHECK (is_lifetime IN (0, 1)),
            status TEXT NOT NULL,
            CHECK (
                (is_lifetime = 1 AND expires_at IS NULL)
                OR (is_lifetime = 0 AND expires_at IS NOT NULL)
            )
        )
        """
    )
    connection.execute(
        """
        INSERT INTO private_subscriptions_lifetime_new (
            user_id, tariff_id, tariff_name_ru, tariff_name_en, last_order_id,
            paid_at, expires_at, is_lifetime, status
        )
        SELECT user_id, tariff_id, tariff_name_ru, tariff_name_en, last_order_id,
               paid_at, expires_at, 0, status
        FROM private_subscriptions
        """
    )
    connection.execute("DROP TABLE private_subscriptions")
    connection.execute(
        """
        ALTER TABLE private_subscriptions_lifetime_new
        RENAME TO private_subscriptions
        """
    )
    connection.execute(
        """
        CREATE INDEX ix_private_subscriptions_expiry
        ON private_subscriptions(status, expires_at)
        """
    )
    connection.execute(
        """
        INSERT INTO private_settings (setting_key, setting_value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(setting_key) DO UPDATE SET
            setting_value = excluded.setting_value,
            updated_at = excluded.updated_at
        """,
        (
            LIFETIME_SCHEMA_MIGRATION_KEY,
            LIFETIME_SCHEMA_MIGRATION_VERSION,
            _timestamp(),
        ),
    )


def _migrate_payment_provider_schema(connection: sqlite3.Connection) -> None:
    migration = connection.execute(
        """
        SELECT setting_value FROM private_settings WHERE setting_key = ?
        """,
        (PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY,),
    ).fetchone()
    tariff_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(private_tariffs)")
    }
    order_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(private_orders)")
    }
    custom_emoji_id_ru = (
        "custom_emoji_id_ru"
        if "custom_emoji_id_ru" in tariff_columns
        else "NULL"
    )
    custom_emoji_id_en = (
        "custom_emoji_id_en"
        if "custom_emoji_id_en" in tariff_columns
        else "NULL"
    )
    schema_is_current = (
        "price_rub" in tariff_columns
        and {
            "amount_rub",
            "payment_id",
            "idempotency_key",
            "confirmation_url",
        }
        <= order_columns
    )
    if schema_is_current:
        if (
            migration is None
            or migration["setting_value"]
            != PAYMENT_PROVIDER_SCHEMA_MIGRATION_VERSION
        ):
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
                    PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY,
                    PAYMENT_PROVIDER_SCHEMA_MIGRATION_VERSION,
                    _timestamp(),
                ),
            )
        return

    connection.execute(
        """
        CREATE TABLE private_tariffs_payment_new (
            tariff_id INTEGER PRIMARY KEY AUTOINCREMENT,
            name_ru TEXT NOT NULL,
            name_en TEXT NOT NULL,
            custom_emoji_id_ru TEXT,
            custom_emoji_id_en TEXT,
            price_stars INTEGER
                CHECK (price_stars IS NULL OR price_stars > 0),
            price_rub INTEGER
                CHECK (price_rub IS NULL OR price_rub > 0),
            duration_days INTEGER,
            is_lifetime INTEGER NOT NULL DEFAULT 0
                CHECK (is_lifetime IN (0, 1)),
            sort_order INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1
                CHECK (is_active IN (0, 1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (
                (is_lifetime = 1 AND duration_days IS NULL)
                OR (is_lifetime = 0 AND duration_days > 0)
            )
        )
        """
    )
    connection.execute(
        f"""
        INSERT INTO private_tariffs_payment_new (
            tariff_id, name_ru, name_en, custom_emoji_id_ru,
            custom_emoji_id_en, price_stars, price_rub, duration_days,
            is_lifetime, sort_order, is_active, created_at, updated_at
        )
        SELECT tariff_id, name_ru, name_en, {custom_emoji_id_ru},
               {custom_emoji_id_en}, price_stars, NULL, duration_days,
               is_lifetime, sort_order, is_active, created_at, updated_at
        FROM private_tariffs
        """
    )
    connection.execute("DROP TABLE private_tariffs")
    connection.execute(
        """
        ALTER TABLE private_tariffs_payment_new RENAME TO private_tariffs
        """
    )

    connection.execute(
        """
        CREATE TABLE private_orders_payment_new (
            order_id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            tariff_id INTEGER NOT NULL,
            tariff_name_ru TEXT NOT NULL,
            tariff_name_en TEXT NOT NULL,
            amount_stars INTEGER
                CHECK (amount_stars IS NULL OR amount_stars > 0),
            amount_rub INTEGER
                CHECK (amount_rub IS NULL OR amount_rub > 0),
            duration_days INTEGER,
            is_lifetime INTEGER NOT NULL DEFAULT 0
                CHECK (is_lifetime IN (0, 1)),
            currency TEXT NOT NULL,
            status TEXT NOT NULL,
            payment_charge_id TEXT UNIQUE,
            payment_id TEXT UNIQUE,
            idempotency_key TEXT UNIQUE,
            confirmation_url TEXT,
            review_reason TEXT,
            created_at TEXT NOT NULL,
            paid_at TEXT,
            CHECK (
                (currency = 'XTR' AND amount_stars IS NOT NULL
                    AND amount_rub IS NULL)
                OR
                (currency = 'RUB' AND amount_stars IS NULL
                    AND amount_rub IS NOT NULL)
            ),
            CHECK (
                (is_lifetime = 1 AND duration_days IS NULL)
                OR (is_lifetime = 0 AND duration_days > 0)
            )
        )
        """
    )
    connection.execute(
        """
        INSERT INTO private_orders_payment_new (
            order_id, user_id, tariff_id, tariff_name_ru, tariff_name_en,
            amount_stars, amount_rub, duration_days, is_lifetime, currency,
            status, payment_charge_id, created_at, paid_at
        )
        SELECT order_id, user_id, tariff_id, tariff_name_ru, tariff_name_en,
               amount_stars, NULL, duration_days, is_lifetime, currency,
               status, payment_charge_id, created_at, paid_at
        FROM private_orders
        """
    )
    connection.execute("DROP TABLE private_orders")
    connection.execute(
        """
        ALTER TABLE private_orders_payment_new RENAME TO private_orders
        """
    )
    connection.execute(
        """
        CREATE INDEX ix_private_orders_created
        ON private_orders(created_at DESC)
        """
    )
    connection.execute(
        """
        CREATE INDEX ix_private_orders_user_status
        ON private_orders(user_id, status)
        """
    )
    connection.execute(
        """
        CREATE UNIQUE INDEX uq_private_orders_active_rub_user
        ON private_orders(user_id)
        WHERE currency = 'RUB'
          AND status IN ('creating', 'pending', 'waiting_for_capture', 'review')
        """
    )
    connection.execute(
        """
        INSERT INTO private_settings (setting_key, setting_value, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(setting_key) DO UPDATE SET
            setting_value = excluded.setting_value,
            updated_at = excluded.updated_at
        """,
        (
            PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY,
            PAYMENT_PROVIDER_SCHEMA_MIGRATION_VERSION,
            _timestamp(),
        ),
    )


def _migrate_private_payment_notification_schema(
    connection: sqlite3.Connection,
) -> None:
    table = connection.execute(
        """
        SELECT sql FROM sqlite_master
        WHERE type = 'table' AND name = 'private_payment_notifications'
        """
    ).fetchone()
    if table is None:
        return

    schema = (table["sql"] or "").lower()
    if "'failed'" not in schema or "'uncertain'" not in schema:
        connection.execute(
            """
            CREATE TABLE private_payment_notifications_new (
                order_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending', 'sending', 'sent', 'failed', 'uncertain'
                        )
                    ),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                claimed_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                sent_at TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO private_payment_notifications_new (
                order_id, user_id, status, attempts, next_attempt_at,
                claimed_at, last_error, created_at, updated_at, sent_at
            )
            SELECT order_id, user_id, status, attempts, next_attempt_at,
                   claimed_at, last_error, created_at, updated_at, sent_at
            FROM private_payment_notifications
            """
        )
        connection.execute("DROP TABLE private_payment_notifications")
        connection.execute(
            """
            ALTER TABLE private_payment_notifications_new
            RENAME TO private_payment_notifications
            """
        )
        connection.execute(
            """
            CREATE INDEX ix_private_payment_notifications_due
            ON private_payment_notifications(status, next_attempt_at)
            """
        )

    now = _timestamp()
    connection.execute(
        """
        UPDATE private_payment_notifications
        SET status = 'failed', claimed_at = NULL,
            last_error = COALESCE(last_error, 'Maximum attempts reached'),
            updated_at = ?
        WHERE status = 'pending' AND attempts >= ?
        """,
        (now, MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS),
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


def _with_lifetime_flag(
    row: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if row is not None and "is_lifetime" in row:
        row["is_lifetime"] = bool(row["is_lifetime"])
    return row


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
                custom_emoji_id_ru TEXT,
                custom_emoji_id_en TEXT,
                price_stars INTEGER NOT NULL CHECK (price_stars > 0),
                duration_days INTEGER,
                is_lifetime INTEGER NOT NULL DEFAULT 0
                    CHECK (is_lifetime IN (0, 1)),
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_active INTEGER NOT NULL DEFAULT 1
                    CHECK (is_active IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                CHECK (
                    (is_lifetime = 1 AND duration_days IS NULL)
                    OR (is_lifetime = 0 AND duration_days > 0)
                )
            );

            CREATE TABLE IF NOT EXISTS private_orders (
                order_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                tariff_id INTEGER NOT NULL,
                tariff_name_ru TEXT NOT NULL,
                tariff_name_en TEXT NOT NULL,
                amount_stars INTEGER NOT NULL CHECK (amount_stars > 0),
                duration_days INTEGER,
                is_lifetime INTEGER NOT NULL DEFAULT 0
                    CHECK (is_lifetime IN (0, 1)),
                currency TEXT NOT NULL DEFAULT 'XTR',
                status TEXT NOT NULL,
                payment_charge_id TEXT UNIQUE,
                created_at TEXT NOT NULL,
                paid_at TEXT,
                CHECK (
                    (is_lifetime = 1 AND duration_days IS NULL)
                    OR (is_lifetime = 0 AND duration_days > 0)
                )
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
                expires_at TEXT,
                is_lifetime INTEGER NOT NULL DEFAULT 0
                    CHECK (is_lifetime IN (0, 1)),
                status TEXT NOT NULL,
                CHECK (
                    (is_lifetime = 1 AND expires_at IS NULL)
                    OR (is_lifetime = 0 AND expires_at IS NOT NULL)
                )
            );
            CREATE INDEX IF NOT EXISTS ix_private_subscriptions_expiry
            ON private_subscriptions(status, expires_at);

            CREATE TABLE IF NOT EXISTS private_subscription_invite_links (
                invite_link TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL
                    REFERENCES private_users(user_id),
                expires_at TEXT,
                created_at TEXT NOT NULL,
                revoked_at TEXT,
                provider_revoked_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_private_subscription_invites_user
            ON private_subscription_invite_links(user_id, created_at DESC);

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

            CREATE TABLE IF NOT EXISTS private_payment_notifications (
                order_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (
                        status IN (
                            'pending', 'sending', 'sent', 'failed', 'uncertain'
                        )
                    ),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                claimed_at TEXT,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_private_payment_notifications_due
            ON private_payment_notifications(status, next_attempt_at);

            CREATE TABLE IF NOT EXISTS private_admin_payment_notifications (
                order_id TEXT NOT NULL,
                admin_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                user_label TEXT NOT NULL,
                duration_days INTEGER,
                is_lifetime INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending','sending','sent','failed','uncertain')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at TEXT NOT NULL,
                last_error TEXT,
                PRIMARY KEY (order_id, admin_id)
            );
            CREATE INDEX IF NOT EXISTS ix_private_admin_payment_due
            ON private_admin_payment_notifications(status, next_attempt_at);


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
            _migrate_lifetime_schema(connection)
            tariff_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(private_tariffs)"
                ).fetchall()
            }
            for column in ("custom_emoji_id_ru", "custom_emoji_id_en"):
                if column not in tariff_columns:
                    connection.execute(
                        f"ALTER TABLE private_tariffs ADD COLUMN {column} TEXT"
                    )
            _migrate_payment_provider_schema(connection)
            _migrate_private_payment_notification_schema(connection)
            from service.crypto_payments import migrate

            migrate(connection)
            invite_link_columns = {
                row["name"]
                for row in connection.execute(
                    "PRAGMA table_info(private_subscription_invite_links)"
                ).fetchall()
            }
            if "provider_revoked_at" not in invite_link_columns:
                connection.execute(
                    """
                    ALTER TABLE private_subscription_invite_links
                    ADD COLUMN provider_revoked_at TEXT
                    """
                )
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
                    WHERE status = 'active' AND is_lifetime = 0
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
                WHERE status = 'active' AND is_lifetime = 0
                  AND expires_at IS NOT NULL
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
    price_rub: int,
    duration_days: int | None,
    sort_order: int | None = None,
    *,
    is_lifetime: bool = False,
    custom_emoji_id_ru: str | None = None,
    custom_emoji_id_en: str | None = None,
) -> dict[str, Any]:
    name_ru = _validate_name(name_ru, "на русском")
    name_en = _validate_name(name_en, "на английском")
    _validate_price_rub(price_rub)
    _validate_subscription_term(duration_days, is_lifetime)
    custom_emoji_id_ru = _validate_custom_emoji_id(custom_emoji_id_ru)
    custom_emoji_id_en = _validate_custom_emoji_id(custom_emoji_id_en)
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
                name_ru, name_en, custom_emoji_id_ru, custom_emoji_id_en,
                price_rub, duration_days, is_lifetime, sort_order, is_active,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (
                name_ru,
                name_en,
                custom_emoji_id_ru,
                custom_emoji_id_en,
                price_rub,
                duration_days,
                int(is_lifetime),
                order,
                now,
                now,
            ),
        )
        return _row_dict(
            connection.execute(
                "SELECT * FROM private_tariffs WHERE tariff_id = ?",
                (cursor.lastrowid,),
            ).fetchone()
        )

    result = await asyncio.to_thread(_with_connection, operation)
    if result is not None:
        result["is_active"] = bool(result["is_active"])
        result["is_lifetime"] = bool(result["is_lifetime"])
    return result


def _validate_name(value: str, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Название {label} обязательно.")
    value = value.strip()
    if not value or len(value) > 120 or any(ord(char) < 32 for char in value):
        raise ValueError(
            f"Название {label} должно содержать от 1 до 120 печатных символов."
        )
    return value


def _validate_custom_emoji_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("ID кастомного эмодзи должен быть непустой строкой.")
    return value.strip()


def _validate_price_rub(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_TARIFF_PRICE_RUB:
        raise ValueError(
            "Стоимость в рублях должна быть целым числом от 1 до "
            f"{MAX_TARIFF_PRICE_RUB}."
        )


def _validate_duration(value: int) -> None:
    if type(value) is not int or not 1 <= value <= MAX_ACCESS_DAYS:
        raise ValueError(
            "Длительность доступа должна быть целым числом от 1 до "
            f"{MAX_ACCESS_DAYS} дней."
        )


def _validate_subscription_term(
    duration_days: int | None,
    is_lifetime: bool,
) -> None:
    if type(is_lifetime) is not bool:
        raise ValueError("Тип подписки должен быть finite или lifetime")
    if is_lifetime:
        if duration_days is not None:
            raise ValueError("Бессрочный тариф не должен иметь срок в днях")
        return
    _validate_duration(duration_days)


def _validate_field(field: str, value: Any) -> Any:
    if field not in TARIFF_EDITABLE_FIELDS:
        raise ValueError("Tariff field cannot be edited")
    if field in {"name_ru", "name_en"}:
        language_label = "на русском" if field == "name_ru" else "на английском"
        return _validate_name(value, language_label)
    if field == "price_crypto":
        from service.crypto_payments import parse_amount
        return None if value is None else parse_amount(value)
    if field == "price_rub":
        _validate_price_rub(value)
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
        result["is_lifetime"] = bool(result["is_lifetime"])
    return result


async def list_tariffs(
    *,
    active_only: bool = False,
    purchasable_only: bool = False,
) -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        conditions = []
        if active_only:
            conditions.append("is_active = 1")
        if purchasable_only:
            conditions.append("price_rub IS NOT NULL")
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = connection.execute(
            f"""
            SELECT * FROM private_tariffs {where}
            ORDER BY sort_order, tariff_id
            """
        ).fetchall()
        result = [dict(row) for row in rows]
        for item in result:
            item["is_active"] = bool(item["is_active"])
            item["is_lifetime"] = bool(item["is_lifetime"])
        return result

    return await asyncio.to_thread(_with_connection, operation)


async def update_tariff(
    tariff_id: int,
    field: str,
    value: Any,
    *,
    custom_emoji_id: str | None = None,
) -> bool:
    value = _validate_field(field, value)
    if field in {"name_ru", "name_en"}:
        custom_emoji_id = _validate_custom_emoji_id(custom_emoji_id)
    now = _timestamp()

    def operation(connection: sqlite3.Connection) -> bool:
        if field in {"name_ru", "name_en"}:
            emoji_field = (
                "custom_emoji_id_ru"
                if field == "name_ru"
                else "custom_emoji_id_en"
            )
            cursor = connection.execute(
                f"""
                UPDATE private_tariffs
                SET {field} = ?, {emoji_field} = ?, updated_at = ?
                WHERE tariff_id = ?
                """,
                (value, custom_emoji_id, now, tariff_id),
            )
            return cursor.rowcount == 1
        if field == "duration_days":
            cursor = connection.execute(
                """
                UPDATE private_tariffs
                SET duration_days = ?, is_lifetime = 0, updated_at = ?
                WHERE tariff_id = ?
                """,
                (value, now, tariff_id),
            )
            return cursor.rowcount == 1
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


async def create_rub_order(
    user_id: int,
    tariff_id: int,
) -> dict[str, Any]:
    order_id = uuid.uuid4().hex
    idempotency_key = uuid.uuid4().hex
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
            subscription = connection.execute(
                """
                SELECT is_lifetime, status, expires_at
                FROM private_subscriptions
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            if (
                subscription is not None
                and subscription["status"] == "active"
                and (
                    subscription["is_lifetime"]
                    or subscription["expires_at"] is None
                )
            ):
                raise PermissionError("Lifetime access is already active")

            tariff = connection.execute(
                """
                SELECT * FROM private_tariffs
                WHERE tariff_id = ? AND is_active = 1 AND price_rub IS NOT NULL
                """,
                (tariff_id,),
            ).fetchone()
            if tariff is None:
                raise LookupError("Tariff is unavailable or has no RUB price")

            existing = connection.execute(
                """
                SELECT * FROM private_orders
                WHERE user_id = ? AND currency = 'RUB'
                  AND status IN (
                      'creating', 'pending', 'waiting_for_capture', 'review'
                  )
                ORDER BY created_at DESC, order_id DESC
                LIMIT 1
                """,
                (user_id,),
            ).fetchone()
            if existing is not None:
                matches_tariff = (
                    existing["tariff_id"] == tariff["tariff_id"]
                    and existing["amount_rub"] == tariff["price_rub"]
                    and existing["duration_days"] == tariff["duration_days"]
                    and bool(existing["is_lifetime"])
                    == bool(tariff["is_lifetime"])
                )
                connection.commit()
                result = _row_dict(existing)
                if not matches_tariff:
                    result["_needs_reconciliation"] = True
                return result

            connection.execute(
                """
                INSERT INTO private_orders (
                    order_id, user_id, tariff_id, tariff_name_ru, tariff_name_en,
                    amount_stars, amount_rub, duration_days, is_lifetime,
                    currency, status, idempotency_key, created_at
                )
                VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, 'RUB', 'creating', ?, ?)
                """,
                (
                    order_id,
                    user_id,
                    tariff_id,
                    tariff["name_ru"],
                    tariff["name_en"],
                    tariff["price_rub"],
                    tariff["duration_days"],
                    tariff["is_lifetime"],
                    idempotency_key,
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

    result = await asyncio.to_thread(_with_connection, operation)
    if result is not None:
        result["is_lifetime"] = bool(result["is_lifetime"])
    return result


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
            subscription = connection.execute(
                """
                SELECT is_lifetime, status, expires_at
                FROM private_subscriptions
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()
            if (
                subscription is not None
                and subscription["status"] == "active"
                and (
                    subscription["is_lifetime"]
                    or subscription["expires_at"] is None
                )
            ):
                raise PermissionError("Lifetime access is already active")
            connection.execute(
                """
                INSERT INTO private_orders (
                    order_id, user_id, tariff_id, tariff_name_ru,
                    tariff_name_en, amount_stars, duration_days, is_lifetime,
                    currency, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'XTR', 'pending', ?)
                """,
                (
                    order_id,
                    user_id,
                    tariff_id,
                    tariff["name_ru"],
                    tariff["name_en"],
                    tariff["price_stars"],
                    tariff["duration_days"],
                    tariff["is_lifetime"],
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

    return _with_lifetime_flag(
        await asyncio.to_thread(_with_connection, operation)
    )


async def get_private_order(order_id: str) -> dict[str, Any] | None:
    result = await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        ),
    )
    return _with_lifetime_flag(result)


async def get_open_rub_orders(limit: int = 100) -> list[dict[str, Any]]:
    rows = await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            SELECT * FROM private_orders
            WHERE currency = 'RUB'
              AND status IN (
                  'creating', 'pending', 'waiting_for_capture', 'superseded'
              )
            ORDER BY created_at, order_id
            LIMIT ?
            """,
            (max(1, min(limit, 500)),),
        ).fetchall(),
    )
    result = [_row_dict(row) for row in rows]
    for order in result:
        order["is_lifetime"] = bool(order["is_lifetime"])
    return result


async def bind_rub_provider_payment(
    order_id: str,
    payment_id: str,
    confirmation_url: str | None,
    status: str,
) -> dict[str, Any] | None:
    def operation(connection: sqlite3.Connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            updated = connection.execute(
                """
                UPDATE private_orders
                SET payment_id = ?, confirmation_url = ?, status = ?,
                    review_reason = NULL
                WHERE order_id = ? AND currency = 'RUB'
                  AND status IN ('creating', 'pending', 'waiting_for_capture')
                  AND (payment_id IS NULL OR payment_id = ?)
                """,
                (payment_id, confirmation_url, status, order_id, payment_id),
            )
            if updated.rowcount != 1:
                connection.rollback()
                return None
            row = connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            connection.commit()
            return _row_dict(row)
        except sqlite3.IntegrityError:
            connection.rollback()
            return None
        except Exception:
            connection.rollback()
            raise

    result = await asyncio.to_thread(_with_connection, operation)
    return _with_lifetime_flag(result)


async def update_rub_order_status(
    order_id: str,
    status: str,
    review_reason: str | None = None,
) -> bool:
    if status not in {
        "creating",
        "pending",
        "waiting_for_capture",
        "canceled",
        "review",
        "superseded",
    }:
        raise ValueError("Unsupported private payment status")
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_orders
            SET status = ?, review_reason = ?
            WHERE order_id = ? AND currency = 'RUB' AND status != 'paid'
            """,
            (status, review_reason, order_id),
        ).rowcount
        == 1,
    )


async def get_star_order(order_id: str) -> dict[str, Any] | None:
    result = await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        ),
    )
    if result is not None:
        result["is_lifetime"] = bool(result["is_lifetime"])
    return result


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
              AND NOT EXISTS (
                  SELECT 1
                  FROM private_subscriptions s
                  WHERE s.user_id = o.user_id
                    AND s.status = 'active'
                    AND s.is_lifetime = 1
              )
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


async def _settle_private_order(
    order_id: str,
    *,
    user_id: int,
    currency: str,
    amount: int,
    payment_reference: str,
    amount_column: str,
    payment_column: str,
    allowed_statuses: tuple[str, ...],
    paid_at: datetime | None,
    require_bound_payment: bool,
) -> dict[str, Any]:
    if amount_column not in {"amount_stars", "amount_rub", "amount_crypto"}:
        raise ValueError("Unsupported order amount column")
    if payment_column not in {"payment_charge_id", "payment_id"}:
        raise ValueError("Unsupported payment reference column")
    if not allowed_statuses:
        raise ValueError("At least one payable status is required")

    paid_at = paid_at or _now()
    paid_at_text = _timestamp(paid_at)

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
                or order[amount_column] != amount
                or not payment_reference
            ):
                connection.commit()
                return {"accepted": False, "reason": "payment_mismatch"}
            if order["status"] == "paid":
                subscription = connection.execute(
                    "SELECT * FROM private_subscriptions WHERE user_id = ?",
                    (user_id,),
                ).fetchone()
                if order[payment_column] == payment_reference:
                    connection.commit()
                    return {
                        "accepted": True,
                        "duplicate": True,
                        "order": _row_dict(order),
                        "subscription": _row_dict(subscription),
                    }
                connection.commit()
                return {"accepted": False, "reason": "already_paid"}
            if order["status"] not in allowed_statuses:
                connection.commit()
                return {"accepted": False, "reason": "not_pending"}
            if (
                require_bound_payment
                and order[payment_column] != payment_reference
            ):
                connection.commit()
                return {"accepted": False, "reason": "payment_mismatch"}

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
            now_utc = _as_utc(paid_at)
            existing_is_lifetime = bool(
                existing
                and existing["status"] == "active"
                and (
                    existing["is_lifetime"]
                    or existing["expires_at"] is None
                )
            )
            order_is_lifetime = bool(order["is_lifetime"])
            preserve_lifetime = existing_is_lifetime and not order_is_lifetime
            if preserve_lifetime or order_is_lifetime:
                expires_at_text = None
            else:
                base = now_utc
                if (
                    existing is not None
                    and not existing["is_lifetime"]
                    and existing["expires_at"] is not None
                ):
                    current_expiry = _parse_timestamp(existing["expires_at"])
                    if current_expiry > now_utc:
                        base = current_expiry
                expires_at_text = _timestamp(
                    base + timedelta(days=order["duration_days"])
                )

            placeholders = ",".join("?" for _ in allowed_statuses)
            updated = connection.execute(
                f"""
                UPDATE private_orders
                SET status = 'paid', paid_at = ?, {payment_column} = ?
                WHERE order_id = ? AND status IN ({placeholders})
                """,
                (
                    paid_at_text,
                    payment_reference,
                    order_id,
                    *allowed_statuses,
                ),
            )
            if updated.rowcount != 1:
                connection.commit()
                return {"accepted": False, "reason": "not_pending"}

            if not preserve_lifetime:
                connection.execute(
                    """
                    INSERT INTO private_subscriptions (
                        user_id, tariff_id, tariff_name_ru, tariff_name_en,
                        last_order_id, paid_at, expires_at, is_lifetime, status
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active')
                    ON CONFLICT(user_id) DO UPDATE SET
                        tariff_id = excluded.tariff_id,
                        tariff_name_ru = excluded.tariff_name_ru,
                        tariff_name_en = excluded.tariff_name_en,
                        last_order_id = excluded.last_order_id,
                        paid_at = excluded.paid_at,
                        expires_at = excluded.expires_at,
                        is_lifetime = excluded.is_lifetime,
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
                        int(order_is_lifetime),
                    ),
                )
                connection.execute(
                    """
                    UPDATE private_subscription_reminders
                    SET status = 'canceled', claimed_at = NULL, retry_at = NULL,
                        updated_at = ?
                    WHERE user_id = ? AND expires_at IS NOT ?
                      AND status IN ('pending', 'sending')
                    """,
                    (paid_at_text, user_id, expires_at_text),
                )
                if not order_is_lifetime:
                    _schedule_subscription_reminders(
                        connection,
                        user_id,
                        expires_at_text,
                        paid_at_text,
                    )

            if currency == "RUB":
                person = connection.execute(
                    "SELECT username, display_name FROM private_users WHERE user_id=?",
                    (user_id,),
                ).fetchone()
                label = ("@" + person["username"].lstrip("@") if person["username"]
                         else person["display_name"] or str(user_id))
                for admin_id in set(ADMINS):
                    connection.execute(
                        """INSERT INTO private_admin_payment_notifications
                        (order_id,admin_id,user_id,user_label,duration_days,is_lifetime,next_attempt_at)
                        VALUES (?,?,?,?,?,?,?) ON CONFLICT(order_id,admin_id) DO NOTHING""",
                        (order_id, admin_id, user_id, label, order["duration_days"],
                         order["is_lifetime"], paid_at_text),
                    )
                connection.execute(
                    """
                    INSERT INTO private_payment_notifications (
                        order_id, user_id, status, attempts, next_attempt_at,
                        created_at, updated_at
                    )
                    VALUES (?, ?, 'pending', 0, ?, ?, ?)
                    ON CONFLICT(order_id) DO NOTHING
                    """,
                    (
                        order_id,
                        user_id,
                        paid_at_text,
                        paid_at_text,
                        paid_at_text,
                    ),
                )

            stored_order = connection.execute(
                "SELECT * FROM private_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            subscription = connection.execute(
                "SELECT * FROM private_subscriptions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            if currency == "CRYPTO" and subscription is not None:
                connection.execute(
                    """UPDATE private_crypto_receipts SET access_until=?, access_snapshot_set=1
                    WHERE order_id=? AND access_snapshot_set=0""",
                    (subscription["expires_at"], order_id),
                )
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

    result = await asyncio.to_thread(_with_connection, operation)
    for key in ("order", "subscription"):
        _with_lifetime_flag(result.get(key))
    return result


async def get_due_private_payment_notifications(
    limit: int = 100,
) -> list[dict[str, Any]]:
    now = _timestamp()
    rows = await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            SELECT * FROM private_payment_notifications
            WHERE status = 'pending' AND next_attempt_at <= ?
              AND attempts < ?
            ORDER BY created_at, order_id
            LIMIT ?
            """,
            (
                now,
                MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS,
                max(1, min(limit, 500)),
            ),
        ).fetchall(),
    )
    return [_row_dict(row) for row in rows]


async def claim_private_payment_notification(
    order_id: str,
) -> dict[str, Any] | None:
    now = _timestamp()

    def operation(connection: sqlite3.Connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            updated = connection.execute(
                """
                UPDATE private_payment_notifications
                SET status = 'sending', attempts = attempts + 1,
                    claimed_at = ?, updated_at = ?, last_error = NULL
                WHERE order_id = ? AND status = 'pending'
                  AND next_attempt_at <= ?
                  AND attempts < ?
                """,
                (
                    now,
                    now,
                    order_id,
                    now,
                    MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS,
                ),
            )
            if updated.rowcount != 1:
                connection.rollback()
                return None
            row = connection.execute(
                """
                SELECT * FROM private_payment_notifications
                WHERE order_id = ?
                """,
                (order_id,),
            ).fetchone()
            connection.commit()
            return _row_dict(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def mark_private_payment_notification_sent(order_id: str) -> bool:
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_payment_notifications
            SET status = 'sent', sent_at = ?, claimed_at = NULL,
                updated_at = ?, last_error = NULL
            WHERE order_id = ? AND status = 'sending'
            """,
            (now, now, order_id),
        ).rowcount
        == 1,
    )


async def defer_private_payment_notification(
    order_id: str,
    error: str,
    retry_after_seconds: int,
) -> bool:
    now = _now()
    retry_at = _timestamp(now + timedelta(seconds=max(0, retry_after_seconds)))
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_payment_notifications
            SET status = CASE
                    WHEN attempts >= ? THEN 'failed'
                    ELSE 'pending'
                END,
                next_attempt_at = CASE
                    WHEN attempts >= ? THEN next_attempt_at
                    ELSE ?
                END,
                claimed_at = NULL, updated_at = ?, last_error = ?
            WHERE order_id = ? AND status = 'sending'
            """,
            (
                MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS,
                MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS,
                retry_at,
                _timestamp(now),
                error[:500],
                order_id,
            ),
        ).rowcount
        == 1,
    )


async def _finish_private_payment_notification(
    order_id: str,
    status: str,
    error: str,
) -> bool:
    if status not in {"failed", "uncertain"}:
        raise ValueError("Unsupported terminal notification status")
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_payment_notifications
            SET status = ?, claimed_at = NULL, updated_at = ?, last_error = ?
            WHERE order_id = ? AND status = 'sending'
            """,
            (status, now, error[:500], order_id),
        ).rowcount
        == 1,
    )


async def mark_private_payment_notification_failed(
    order_id: str,
    error: str,
) -> bool:
    return await _finish_private_payment_notification(order_id, "failed", error)


async def mark_private_payment_notification_uncertain(
    order_id: str,
    error: str,
) -> bool:
    return await _finish_private_payment_notification(
        order_id,
        "uncertain",
        error,
    )


async def recover_inflight_private_payment_notifications() -> int:
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_payment_notifications
            SET status = 'uncertain', claimed_at = NULL,
                updated_at = ?,
                last_error = COALESCE(
                    last_error,
                    'Notification outcome unknown after process restart'
                )
            WHERE status = 'sending'
            """,
            (now,),
        ).rowcount,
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
    if currency != "XTR":
        return {"accepted": False, "reason": "payment_mismatch"}
    return await _settle_private_order(
        order_id,
        user_id=user_id,
        currency="XTR",
        amount=total_amount,
        payment_reference=payment_charge_id,
        amount_column="amount_stars",
        payment_column="payment_charge_id",
        allowed_statuses=("pending",),
        paid_at=paid_at,
        require_bound_payment=False,
    )


async def settle_yookassa_payment(
    order_id: str,
    *,
    user_id: int,
    amount_rub: int,
    payment_id: str,
    paid_at: datetime | None = None,
) -> dict[str, Any]:
    return await _settle_private_order(
        order_id,
        user_id=user_id,
        currency="RUB",
        amount=amount_rub,
        payment_reference=payment_id,
        amount_column="amount_rub",
        payment_column="payment_id",
        allowed_statuses=(
            "creating",
            "pending",
            "waiting_for_capture",
            "review",
            "superseded",
        ),
        paid_at=paid_at,
        require_bound_payment=True,
    )


async def get_subscription(user_id: int) -> dict[str, Any] | None:
    result = await asyncio.to_thread(
        _with_connection,
        lambda connection: _row_dict(
            connection.execute(
                "SELECT * FROM private_subscriptions WHERE user_id = ?",
                (user_id,),
            ).fetchone()
        ),
    )
    if result is not None:
        result["is_lifetime"] = bool(result["is_lifetime"]) or (
            result["expires_at"] is None
        )
    return result


async def has_lifetime_subscription(user_id: int) -> bool:
    def operation(connection: sqlite3.Connection) -> bool:
        row = connection.execute(
            """
            SELECT 1
            FROM private_users u
            JOIN private_subscriptions s ON s.user_id = u.user_id
            WHERE u.user_id = ?
              AND u.age_confirmed_at IS NOT NULL
              AND s.status = 'active'
              AND (s.is_lifetime = 1 OR s.expires_at IS NULL)
            """,
            (user_id,),
        ).fetchone()
        return row is not None

    return await asyncio.to_thread(_with_connection, operation)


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
              AND (
                    s.is_lifetime = 1
                    OR s.expires_at IS NULL
                    OR s.expires_at > ?
              )
            """,
            (user_id, now),
        ).fetchone()
        return row is not None

    return await asyncio.to_thread(_with_connection, operation)


async def save_subscription_invite_link(
    user_id: int,
    invite_link: str,
    expires_at: str | None,
) -> None:
    if not invite_link:
        raise ValueError("Invite link must be non-empty")
    created_at = _timestamp()
    await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            INSERT INTO private_subscription_invite_links (
                invite_link, user_id, expires_at, created_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (invite_link, user_id, expires_at, created_at),
        ),
    )


async def can_use_subscription_invite_link(
    user_id: int,
    invite_link: str,
    *,
    now: datetime | None = None,
) -> bool:
    if not invite_link:
        return False
    current_time = _as_utc(now or _now())

    def operation(connection: sqlite3.Connection) -> bool:
        row = connection.execute(
            """
            SELECT links.user_id AS invite_user_id,
                   links.expires_at AS invite_expires_at,
                   links.revoked_at,
                   users.age_confirmed_at,
                   subscriptions.status AS subscription_status,
                   subscriptions.expires_at AS subscription_expires_at,
                   subscriptions.is_lifetime
            FROM private_subscription_invite_links AS links
            LEFT JOIN private_users AS users
              ON users.user_id = links.user_id
            LEFT JOIN private_subscriptions AS subscriptions
              ON subscriptions.user_id = links.user_id
            WHERE links.invite_link = ?
            """,
            (invite_link,),
        ).fetchone()
        if (
            row is None
            or row["invite_user_id"] != user_id
            or row["revoked_at"] is not None
            or row["age_confirmed_at"] is None
            or row["subscription_status"] != "active"
        ):
            return False

        subscription_expires_at = row["subscription_expires_at"]
        is_lifetime = bool(row["is_lifetime"]) or (
            subscription_expires_at is None
        )
        if is_lifetime:
            if subscription_expires_at is not None:
                return False
        else:
            if subscription_expires_at is None:
                return False
            try:
                if _parse_timestamp(subscription_expires_at) <= current_time:
                    return False
            except (TypeError, ValueError):
                return False

        invite_expires_at = row["invite_expires_at"]
        if invite_expires_at is not None:
            try:
                if _parse_timestamp(invite_expires_at) <= current_time:
                    return False
            except (TypeError, ValueError):
                return False
        return True

    return await asyncio.to_thread(_with_connection, operation)


async def mark_subscription_invite_link_revoked(
    user_id: int,
    invite_link: str,
) -> bool:
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_invite_links
            SET revoked_at = COALESCE(revoked_at, ?)
            WHERE invite_link = ? AND user_id = ?
              AND provider_revoked_at IS NULL
            """,
            (_timestamp(), invite_link, user_id),
        ).rowcount
        == 1,
    )


async def mark_subscription_invite_link_provider_revoked(
    user_id: int,
    invite_link: str,
) -> bool:
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_subscription_invite_links
            SET provider_revoked_at = COALESCE(provider_revoked_at, ?)
            WHERE invite_link = ? AND user_id = ?
            """,
            (_timestamp(), invite_link, user_id),
        ).rowcount
        == 1,
    )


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
                WHERE status = 'active' AND is_lifetime = 0
                  AND expires_at <= ?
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
            WHERE user_id = ? AND status = 'active' AND is_lifetime = 0
              AND expires_at = ?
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


async def update_tariff_term(
    tariff_id: int,
    duration_days: int | None,
    *,
    is_lifetime: bool,
) -> bool:
    _validate_subscription_term(duration_days, is_lifetime)
    now = _timestamp()
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE private_tariffs
            SET duration_days = ?, is_lifetime = ?, updated_at = ?
            WHERE tariff_id = ?
            """,
            (duration_days, int(is_lifetime), now, tariff_id),
        ).rowcount
        == 1,
    )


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
        result = [dict(row) for row in rows]
        for subscription in result:
            subscription["is_lifetime"] = bool(subscription["is_lifetime"]) or (
                subscription["expires_at"] is None
            )
        return result

    return await asyncio.to_thread(_with_connection, operation)


async def list_payment_history(
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        rows = connection.execute(
            """
            SELECT o.*, u.username, u.display_name,
                   n.status AS notification_status,
                   n.attempts AS notification_attempts,
                   n.last_error AS notification_error,
                   r.currency AS crypto_coin,
                   (
                       SELECT group_concat(
                           b.recipient || '=' || b.state,
                           '; '
                       )
                       FROM private_crypto_outbox b
                       WHERE b.order_id = o.order_id
                   ) AS crypto_notification_status,
                   (
                       SELECT group_concat(
                           b.recipient || ': ' || b.last_error,
                           char(10)
                       )
                       FROM private_crypto_outbox b
                       WHERE b.order_id = o.order_id
                         AND b.last_error IS NOT NULL
                   ) AS crypto_notification_error,
                   EXISTS(
                       SELECT 1 FROM private_crypto_outbox b
                       WHERE b.order_id = o.order_id
                         AND b.state = 'uncertain'
                   ) AS crypto_delivery_uncertain
            FROM private_orders o
            LEFT JOIN private_users u ON u.user_id = o.user_id
            LEFT JOIN private_payment_notifications n
                ON n.order_id = o.order_id
            LEFT JOIN private_crypto_receipts r ON r.order_id = o.order_id
            ORDER BY o.created_at DESC, o.order_id DESC
            LIMIT ?
            OFFSET ?
            """,
            (max(1, min(limit, 200)), max(0, offset)),
        ).fetchall()
        result = [dict(row) for row in rows]
        for order in result:
            order["is_lifetime"] = bool(order["is_lifetime"])
        return result

    return await asyncio.to_thread(_with_connection, operation)


async def due_admin_payment_notifications():
    now = _timestamp()
    return await asyncio.to_thread(_with_connection, lambda db: [
        dict(row) for row in db.execute(
            """SELECT * FROM private_admin_payment_notifications
            WHERE status='pending' AND next_attempt_at<=?
            ORDER BY next_attempt_at,order_id,admin_id LIMIT 100""", (now,))
    ])


async def claim_admin_payment_notification(order_id, admin_id):
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            changed = db.execute(
                """UPDATE private_admin_payment_notifications SET status='sending',attempts=attempts+1
                WHERE order_id=? AND admin_id=? AND status='pending' AND next_attempt_at<=?""",
                (order_id, admin_id, _timestamp())).rowcount
            row = db.execute(
                "SELECT * FROM private_admin_payment_notifications WHERE order_id=? AND admin_id=?",
                (order_id, admin_id)).fetchone() if changed else None
            db.commit()
            return _row_dict(row)
        except BaseException:
            db.rollback()
            raise
    return await asyncio.to_thread(_with_connection, operation)


async def finish_admin_payment_notification(order_id, admin_id, status, error=None, delay=0):
    if status not in {'sent','pending','failed','uncertain'}:
        raise ValueError("Invalid notification status")
    next_at = _timestamp(_now() + timedelta(seconds=delay))
    await asyncio.to_thread(_with_connection, lambda db: db.execute(
        """UPDATE private_admin_payment_notifications
        SET status=CASE WHEN ?='pending' AND attempts>=5 THEN 'failed' ELSE ? END,
            last_error=?,next_attempt_at=?
        WHERE order_id=? AND admin_id=? AND status='sending'""",
        (status, status, str(error)[:500] if error else None, next_at, order_id, admin_id)))


async def recover_admin_payment_notifications():
    await asyncio.to_thread(_with_connection, lambda db: db.execute(
        """UPDATE private_admin_payment_notifications SET status='uncertain',
        last_error='Delivery outcome unknown after restart' WHERE status='sending'"""))
