import asyncio
import json
import os
import sqlite3
import uuid
from typing import Any, Optional

from config import PROTOCOL_DB_PATH
from service.protocol_materials import deduplicate_bundle_items
from service.protocol_storage import INDIVIDUAL_PROTOCOL_CODES, PROTOCOL_CODES


ACTIVE_ORDER_STATUSES = (
    "creating",
    "pending",
    "waiting_for_capture",
    "review",
)


class OverlappingActiveOrder(Exception):
    """An unpaid bundle or individual order overlaps the requested protocol."""


class OrderAlreadyPurchased(Exception):
    """Access was granted before the new order could be inserted."""


def _database_path() -> str:
    return os.path.abspath(os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH))


def _with_connection(operation):
    database_path = _database_path()
    os.makedirs(os.path.dirname(database_path), exist_ok=True)
    connection = sqlite3.connect(
        database_path,
        timeout=30,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        return operation(connection)
    finally:
        connection.close()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _order_from_row(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    result = dict(row)
    result["materials"] = json.loads(result.pop("materials_json"))
    result["request_payload"] = json.loads(
        result.pop("request_payload_json")
    )
    delivery_materials_json = result.pop("delivery_materials_json", None)
    result["delivery_materials"] = (
        json.loads(delivery_materials_json)
        if delivery_materials_json
        else None
    )
    return result


def _delivery_from_row(row: Optional[sqlite3.Row]) -> Optional[dict]:
    if row is None:
        return None
    result = dict(row)
    result["materials"] = json.loads(result.pop("materials_json"))
    result["notice_sent"] = bool(result["notice_sent"])
    return result


async def initialize_payment_storage() -> None:
    def operation(connection):
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS payment_orders (
                order_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                protocol_code TEXT NOT NULL
                    CHECK (protocol_code IN ('back', 'shoulders', 'arms', 'all')),
                amount_rub INTEGER NOT NULL CHECK (amount_rub > 0),
                currency TEXT NOT NULL DEFAULT 'RUB',
                payment_id TEXT UNIQUE,
                idempotency_key TEXT NOT NULL UNIQUE,
                confirmation_url TEXT,
                status TEXT NOT NULL,
                materials_json TEXT NOT NULL,
                delivery_materials_json TEXT,
                request_payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                paid_at TEXT,
                delivery_status TEXT NOT NULL DEFAULT 'not_started',
                initial_delivery_id TEXT,
                review_reason TEXT
            );

            CREATE UNIQUE INDEX IF NOT EXISTS
                uq_payment_orders_active_user_protocol
            ON payment_orders(user_id, protocol_code)
            WHERE status IN (
                'creating', 'pending', 'waiting_for_capture', 'review'
            );

            CREATE INDEX IF NOT EXISTS ix_payment_orders_status
            ON payment_orders(status, created_at);

            CREATE TABLE IF NOT EXISTS protocol_purchases (
                user_id INTEGER NOT NULL,
                protocol_code TEXT NOT NULL
                    CHECK (protocol_code IN ('back', 'shoulders', 'arms')),
                order_id TEXT NOT NULL,
                materials_json TEXT NOT NULL,
                purchased_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, protocol_code),
                FOREIGN KEY (order_id) REFERENCES payment_orders(order_id)
            );

            CREATE INDEX IF NOT EXISTS ix_protocol_purchases_order
            ON protocol_purchases(order_id);

            CREATE TABLE IF NOT EXISTS material_deliveries (
                delivery_id TEXT PRIMARY KEY,
                order_id TEXT,
                user_id INTEGER NOT NULL,
                protocol_code TEXT NOT NULL,
                materials_json TEXT NOT NULL,
                next_item INTEGER NOT NULL DEFAULT 0,
                notice_sent INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT,
                FOREIGN KEY (order_id) REFERENCES payment_orders(order_id)
            );

            CREATE INDEX IF NOT EXISTS ix_material_deliveries_pending
            ON material_deliveries(status, next_attempt_at);

            CREATE TABLE IF NOT EXISTS group_invite_links (
                chat_id INTEGER PRIMARY KEY,
                protocol_code TEXT NOT NULL
                    CHECK (protocol_code IN ('back', 'shoulders', 'arms')),
                invite_link TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(payment_orders)"
            ).fetchall()
        }
        if "delivery_materials_json" not in columns:
            connection.execute(
                "ALTER TABLE payment_orders "
                "ADD COLUMN delivery_materials_json TEXT"
            )

    await asyncio.to_thread(_with_connection, operation)


async def create_order(
    *,
    order_id: str,
    user_id: int,
    protocol_code: str,
    amount_rub: int,
    materials: dict[str, list[dict]],
    idempotency_key: str,
    request_payload: dict,
    delivery_materials: Optional[list[dict]] = None,
) -> dict:
    if protocol_code not in PROTOCOL_CODES:
        raise ValueError("Unknown protocol")
    if type(amount_rub) is not int or amount_rub <= 0:
        raise ValueError("Payment amount must be a positive integer")
    if any(code not in INDIVIDUAL_PROTOCOL_CODES for code in materials):
        raise ValueError("Invalid material snapshot")
    if delivery_materials is not None and (
        protocol_code != "all" or not isinstance(delivery_materials, list)
    ):
        raise ValueError("Invalid bundle delivery snapshot")

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            placeholders = ",".join("?" for _ in ACTIVE_ORDER_STATUSES)
            existing = connection.execute(
                f"""
                SELECT * FROM payment_orders
                WHERE user_id = ? AND protocol_code = ?
                  AND status IN ({placeholders})
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (user_id, protocol_code, *ACTIVE_ORDER_STATUSES),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return _order_from_row(existing)

            # BEGIN IMMEDIATE serializes this check and the INSERT even
            # when requests come from different service instances.
            conflict = connection.execute(
                f"""
                SELECT 1 FROM payment_orders
                WHERE user_id = ? AND status IN ({placeholders})
                  AND (protocol_code = 'all' OR ? = 'all')
                LIMIT 1
                """,
                (user_id, *ACTIVE_ORDER_STATUSES, protocol_code),
            ).fetchone()
            if conflict is not None:
                raise OverlappingActiveOrder

            # Access can be granted by the payment monitor after the
            # service-level check but before this transaction begins.
            if _has_access(connection, user_id, protocol_code):
                raise OrderAlreadyPurchased

            connection.execute(
                """
                INSERT INTO payment_orders (
                    order_id, user_id, protocol_code, amount_rub, currency,
                    idempotency_key, status, materials_json,
                    delivery_materials_json, request_payload_json
                )
                VALUES (?, ?, ?, ?, 'RUB', ?, 'creating', ?, ?, ?)
                """,
                (
                    order_id,
                    user_id,
                    protocol_code,
                    amount_rub,
                    idempotency_key,
                    _dump(materials),
                    (
                        _dump(delivery_materials)
                        if delivery_materials is not None
                        else None
                    ),
                    _dump(request_payload),
                ),
            )
            row = connection.execute(
                "SELECT * FROM payment_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            connection.commit()
            return _order_from_row(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def update_order_materials_snapshot(
    order_id: str,
    materials: dict[str, list[dict]],
    delivery_materials: Optional[list[dict]] = None,
) -> None:
    if any(code not in INDIVIDUAL_PROTOCOL_CODES for code in materials):
        raise ValueError("Invalid material snapshot")

    def operation(connection):
        connection.execute(
            """
            UPDATE payment_orders
            SET materials_json = ?,
                delivery_materials_json = COALESCE(
                    ?, delivery_materials_json
                )
            WHERE order_id = ?
            """,
            (
                _dump(materials),
                (
                    _dump(delivery_materials)
                    if delivery_materials is not None
                    else None
                ),
                order_id,
            ),
        )

    await asyncio.to_thread(_with_connection, operation)


async def get_order(order_id: str) -> Optional[dict]:
    def operation(connection):
        row = connection.execute(
            "SELECT * FROM payment_orders WHERE order_id = ?",
            (order_id,),
        ).fetchone()
        return _order_from_row(row)

    return await asyncio.to_thread(_with_connection, operation)


async def get_active_order(
    user_id: int,
    protocol_code: str,
) -> Optional[dict]:
    if protocol_code not in PROTOCOL_CODES:
        raise ValueError("Unknown protocol")
    placeholders = ",".join("?" for _ in ACTIVE_ORDER_STATUSES)

    def operation(connection):
        row = connection.execute(
            f"""
            SELECT * FROM payment_orders
            WHERE user_id = ? AND protocol_code = ?
              AND status IN ({placeholders})
            ORDER BY created_at DESC
            LIMIT 1
            """,
            (user_id, protocol_code, *ACTIVE_ORDER_STATUSES),
        ).fetchone()
        return _order_from_row(row)

    return await asyncio.to_thread(_with_connection, operation)


async def get_related_orders(
    user_id: int,
    protocol_code: str,
) -> list[dict]:
    """Return orders which can overlap the requested protocol purchase."""
    if protocol_code not in PROTOCOL_CODES:
        raise ValueError("Unknown protocol")
    related_codes = (
        (*INDIVIDUAL_PROTOCOL_CODES, "all")
        if protocol_code == "all"
        else (protocol_code, "all")
    )
    placeholders = ",".join("?" for _ in related_codes)

    def operation(connection):
        rows = connection.execute(
            f"""
            SELECT * FROM payment_orders
            WHERE user_id = ? AND protocol_code IN ({placeholders})
            ORDER BY created_at DESC, order_id DESC
            """,
            (user_id, *related_codes),
        ).fetchall()
        return [_order_from_row(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def get_order_by_payment(payment_id: str) -> Optional[dict]:
    def operation(connection):
        row = connection.execute(
            "SELECT * FROM payment_orders WHERE payment_id = ?",
            (payment_id,),
        ).fetchone()
        return _order_from_row(row)

    return await asyncio.to_thread(_with_connection, operation)


async def bind_provider_payment(
    order_id: str,
    payment_id: str,
    confirmation_url: Optional[str],
    status: str,
) -> dict:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            result = connection.execute(
                """
                UPDATE payment_orders
                SET payment_id = ?, confirmation_url = ?, status = ?,
                    review_reason = NULL
                WHERE order_id = ?
                  AND status NOT IN ('succeeded', 'canceled')
                  AND (payment_id IS NULL OR payment_id = ?)
                """,
                (
                    payment_id,
                    confirmation_url,
                    status,
                    order_id,
                    payment_id,
                ),
            )
            if result.rowcount != 1:
                raise ValueError("Order cannot be bound to this payment")
            row = connection.execute(
                "SELECT * FROM payment_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            connection.commit()
            return _order_from_row(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def update_order_status(
    order_id: str,
    status: str,
    review_reason: Optional[str] = None,
) -> Optional[dict]:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                UPDATE payment_orders
                SET status = ?, review_reason = ?
                WHERE order_id = ? AND status NOT IN ('succeeded', 'canceled')
                """,
                (status, review_reason, order_id),
            )
            row = connection.execute(
                "SELECT * FROM payment_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            connection.commit()
            return _order_from_row(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def mark_order_paid(
    order_id: str,
    payment_id: str,
    delivery_materials_snapshot: Optional[list[dict]] = None,
) -> Optional[dict]:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT * FROM payment_orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if row is None or row["payment_id"] != payment_id:
                connection.commit()
                return None
            if row["status"] == "canceled":
                connection.commit()
                return None

            materials_by_protocol = json.loads(row["materials_json"])
            if row["protocol_code"] == "all":
                granted_codes = INDIVIDUAL_PROTOCOL_CODES
            else:
                granted_codes = (row["protocol_code"],)

            for code in granted_codes:
                connection.execute(
                    """
                    INSERT INTO protocol_purchases (
                        user_id, protocol_code, order_id, materials_json
                    )
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, protocol_code) DO UPDATE SET
                        order_id = excluded.order_id,
                        materials_json = excluded.materials_json,
                        purchased_at = CURRENT_TIMESTAMP
                    """,
                    (
                        row["user_id"],
                        code,
                        order_id,
                        _dump(materials_by_protocol[code]),
                    ),
                )

            if row["status"] != "succeeded":
                delivery_id = uuid.uuid4().hex
                if (
                    row["protocol_code"] == "all"
                    and delivery_materials_snapshot is not None
                ):
                    delivery_materials = delivery_materials_snapshot
                elif (
                    row["protocol_code"] == "all"
                    and row["delivery_materials_json"]
                ):
                    delivery_materials = json.loads(
                        row["delivery_materials_json"]
                    )
                else:
                    delivery_materials = [
                        {
                            "protocol_code": code,
                            "material": material,
                        }
                        for code in granted_codes
                        for material in materials_by_protocol[code]
                    ]
                    if row["protocol_code"] == "all":
                        delivery_materials = deduplicate_bundle_items(
                            delivery_materials
                        )
                connection.execute(
                    """
                    INSERT INTO material_deliveries (
                        delivery_id, order_id, user_id, protocol_code,
                        materials_json, status
                    )
                    VALUES (?, ?, ?, ?, ?, 'pending')
                    """,
                    (
                        delivery_id,
                        order_id,
                        row["user_id"],
                        row["protocol_code"],
                        _dump(delivery_materials),
                    ),
                )
                connection.execute(
                    """
                    UPDATE payment_orders
                    SET status = 'succeeded',
                        paid_at = COALESCE(paid_at, CURRENT_TIMESTAMP),
                        delivery_status = 'pending',
                        initial_delivery_id = ?,
                        review_reason = NULL
                    WHERE order_id = ?
                    """,
                    (delivery_id, order_id),
                )
            else:
                delivery_id = row["initial_delivery_id"]

            result = connection.execute(
                """
                SELECT * FROM material_deliveries WHERE delivery_id = ?
                """,
                (delivery_id,),
            ).fetchone()
            connection.commit()
            return _delivery_from_row(result)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


def _has_access(connection, user_id: int, protocol_code: str) -> bool:
    if protocol_code == "all":
        rows = connection.execute(
            "SELECT protocol_code FROM protocol_purchases WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        owned = {row["protocol_code"] for row in rows}
        return all(code in owned for code in INDIVIDUAL_PROTOCOL_CODES)
    row = connection.execute(
        """
        SELECT 1 FROM protocol_purchases
        WHERE user_id = ? AND protocol_code = ?
        """,
        (user_id, protocol_code),
    ).fetchone()
    return row is not None


async def has_protocol_access(user_id: int, protocol_code: str) -> bool:
    if protocol_code not in PROTOCOL_CODES:
        return False
    return await asyncio.to_thread(
        _with_connection,
        lambda connection: _has_access(connection, user_id, protocol_code),
    )


async def create_redelivery(
    user_id: int,
    protocol_code: str,
) -> Optional[dict]:
    if protocol_code not in PROTOCOL_CODES:
        raise ValueError("Unknown protocol")

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            rows = connection.execute(
                """
                SELECT protocol_code, materials_json, order_id
                FROM protocol_purchases
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchall()
            purchases = {row["protocol_code"]: row for row in rows}
            requested_codes = (
                INDIVIDUAL_PROTOCOL_CODES
                if protocol_code == "all"
                else (protocol_code,)
            )
            if any(code not in purchases for code in requested_codes):
                connection.commit()
                return None

            # Reuse an unfinished delivery (including the original
            # paid delivery) instead of enqueuing another copy.
            existing = connection.execute(
                """
                SELECT * FROM material_deliveries
                WHERE user_id = ? AND protocol_code = ?
                  AND status IN ('pending', 'sending')
                ORDER BY created_at, rowid
                LIMIT 1
                """,
                (user_id, protocol_code),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return _delivery_from_row(existing)

            order_id = purchases[requested_codes[0]]["order_id"]
            materials = [
                {
                    "protocol_code": code,
                    "material": material,
                }
                for code in requested_codes
                for material in json.loads(
                    purchases[code]["materials_json"]
                )
            ]
            if protocol_code == "all":
                materials = deduplicate_bundle_items(materials)
            delivery_id = uuid.uuid4().hex
            connection.execute(
                """
                INSERT INTO material_deliveries (
                    delivery_id, order_id, user_id, protocol_code,
                    materials_json, notice_sent, status
                )
                VALUES (?, ?, ?, ?, ?, 1, 'pending')
                """,
                (
                    delivery_id,
                    order_id,
                    user_id,
                    protocol_code,
                    _dump(materials),
                ),
            )
            row = connection.execute(
                "SELECT * FROM material_deliveries WHERE delivery_id = ?",
                (delivery_id,),
            ).fetchone()
            connection.commit()
            return _delivery_from_row(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def get_protocol_purchase_materials(
    user_id: int,
    protocol_codes: tuple[str, ...],
) -> dict[str, list[dict]]:
    if any(code not in INDIVIDUAL_PROTOCOL_CODES for code in protocol_codes):
        raise ValueError("Unknown protocol")

    def operation(connection):
        if not protocol_codes:
            return {}
        placeholders = ",".join("?" for _ in protocol_codes)
        rows = connection.execute(
            f"""
            SELECT protocol_code, materials_json
            FROM protocol_purchases
            WHERE user_id = ? AND protocol_code IN ({placeholders})
            """,
            (user_id, *protocol_codes),
        ).fetchall()
        return {
            row["protocol_code"]: json.loads(row["materials_json"])
            for row in rows
        }

    return await asyncio.to_thread(_with_connection, operation)


async def update_protocol_purchase_materials(
    user_id: int,
    protocol_code: str,
    materials: list[dict],
) -> None:
    if protocol_code not in INDIVIDUAL_PROTOCOL_CODES:
        raise ValueError("Unknown protocol")

    def operation(connection):
        connection.execute(
            """
            UPDATE protocol_purchases
            SET materials_json = ?
            WHERE user_id = ? AND protocol_code = ?
            """,
            (_dump(materials), user_id, protocol_code),
        )

    await asyncio.to_thread(_with_connection, operation)


async def update_protocol_purchase_material_identities(
    user_id: int,
    protocol_code: str,
    materials: list[dict],
) -> None:
    """Merge newly resolved identities into a purchase without stale writes."""

    if protocol_code not in INDIVIDUAL_PROTOCOL_CODES:
        raise ValueError("Unknown protocol")

    identities_by_file_id = {}
    for material in materials:
        if not isinstance(material, dict):
            continue
        file_id = material.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            continue
        identity = {}
        file_unique_id = material.get("file_unique_id")
        if isinstance(file_unique_id, str) and file_unique_id:
            identity["file_unique_id"] = file_unique_id
        file_sha256 = material.get("file_sha256")
        if isinstance(file_sha256, str) and file_sha256:
            identity["file_sha256"] = file_sha256.lower()
        if identity:
            identities_by_file_id[file_id] = identity

    if not identities_by_file_id:
        return

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                """
                SELECT materials_json
                FROM protocol_purchases
                WHERE user_id = ? AND protocol_code = ?
                """,
                (user_id, protocol_code),
            ).fetchone()
            if row is None:
                connection.commit()
                return

            stored_materials = json.loads(row["materials_json"])
            changed = False
            for stored in stored_materials:
                if not isinstance(stored, dict):
                    continue
                identity = identities_by_file_id.get(stored.get("file_id"))
                if identity is None:
                    continue
                for key, value in identity.items():
                    if not stored.get(key):
                        stored[key] = value
                        changed = True

            if changed:
                connection.execute(
                    """
                    UPDATE protocol_purchases
                    SET materials_json = ?
                    WHERE user_id = ? AND protocol_code = ?
                    """,
                    (
                        _dump(stored_materials),
                        user_id,
                        protocol_code,
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def get_delivery(delivery_id: str) -> Optional[dict]:
    def operation(connection):
        row = connection.execute(
            "SELECT * FROM material_deliveries WHERE delivery_id = ?",
            (delivery_id,),
        ).fetchone()
        return _delivery_from_row(row)

    return await asyncio.to_thread(_with_connection, operation)


async def update_delivery_materials(
    delivery_id: str,
    materials: list[dict],
) -> None:
    def operation(connection):
        connection.execute(
            """
            UPDATE material_deliveries
            SET materials_json = ?
            WHERE delivery_id = ? AND status IN ('pending', 'sending')
            """,
            (_dump(materials), delivery_id),
        )

    await asyncio.to_thread(_with_connection, operation)


async def mark_delivery_started(delivery_id: str) -> Optional[dict]:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                UPDATE material_deliveries
                SET status = 'sending', attempts = attempts + 1,
                    last_error = NULL
                WHERE delivery_id = ? AND status != 'completed'
                """,
                (delivery_id,),
            )
            row = connection.execute(
                "SELECT * FROM material_deliveries WHERE delivery_id = ?",
                (delivery_id,),
            ).fetchone()
            if (
                row is not None
                and row["order_id"] is not None
            ):
                connection.execute(
                    """
                    UPDATE payment_orders
                    SET delivery_status = 'sending'
                    WHERE order_id = ? AND initial_delivery_id = ?
                    """,
                    (row["order_id"], delivery_id),
                )
            connection.commit()
            return _delivery_from_row(row)
        except Exception:
            connection.rollback()
            raise

    return await asyncio.to_thread(_with_connection, operation)


async def mark_delivery_notice_sent(delivery_id: str) -> None:
    await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE material_deliveries
            SET notice_sent = 1
            WHERE delivery_id = ? AND status != 'completed'
            """,
            (delivery_id,),
        ),
    )


async def advance_delivery(
    delivery_id: str,
    next_item: int,
) -> None:
    await asyncio.to_thread(
        _with_connection,
        lambda connection: connection.execute(
            """
            UPDATE material_deliveries
            SET next_item = ?, status = 'sending', last_error = NULL
            WHERE delivery_id = ? AND status != 'completed'
            """,
            (next_item, delivery_id),
        ),
    )


async def fail_delivery(
    delivery_id: str,
    error: str,
    retry_after_seconds: int = 30,
) -> None:
    retry_after_seconds = max(0, int(retry_after_seconds))
    modifier = f"+{retry_after_seconds} seconds"

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                """
                SELECT order_id FROM material_deliveries
                WHERE delivery_id = ?
                """,
                (delivery_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE material_deliveries
                SET status = 'pending', last_error = ?,
                    next_attempt_at = datetime('now', ?)
                WHERE delivery_id = ? AND status != 'completed'
                """,
                (error[:500], modifier, delivery_id),
            )
            if row is not None and row["order_id"] is not None:
                connection.execute(
                    """
                    UPDATE payment_orders
                    SET delivery_status = 'pending'
                    WHERE order_id = ? AND initial_delivery_id = ?
                    """,
                    (row["order_id"], delivery_id),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def complete_delivery(delivery_id: str) -> None:
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                """
                SELECT order_id FROM material_deliveries
                WHERE delivery_id = ?
                """,
                (delivery_id,),
            ).fetchone()
            connection.execute(
                """
                UPDATE material_deliveries
                SET status = 'completed', completed_at = CURRENT_TIMESTAMP,
                    last_error = NULL
                WHERE delivery_id = ?
                """,
                (delivery_id,),
            )
            if row is not None and row["order_id"] is not None:
                connection.execute(
                    """
                    UPDATE payment_orders
                    SET delivery_status = 'completed'
                    WHERE order_id = ? AND initial_delivery_id = ?
                    """,
                    (row["order_id"], delivery_id),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def get_open_orders() -> list[dict]:
    placeholders = ",".join("?" for _ in ACTIVE_ORDER_STATUSES)

    def operation(connection):
        rows = connection.execute(
            f"""
            SELECT * FROM payment_orders
            WHERE status IN ({placeholders})
            ORDER BY created_at
            """,
            ACTIVE_ORDER_STATUSES,
        ).fetchall()
        return [_order_from_row(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def get_pending_deliveries() -> list[dict]:
    def operation(connection):
        rows = connection.execute(
            """
            SELECT * FROM material_deliveries
            WHERE status != 'completed'
              AND next_attempt_at <= CURRENT_TIMESTAMP
            ORDER BY created_at
            """
        ).fetchall()
        return [_delivery_from_row(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def get_group_invite_link(chat_id: int) -> Optional[str]:
    def operation(connection):
        row = connection.execute(
            """
            SELECT invite_link FROM group_invite_links
            WHERE chat_id = ?
            """,
            (chat_id,),
        ).fetchone()
        return row["invite_link"] if row else None

    return await asyncio.to_thread(_with_connection, operation)


async def save_group_invite_link(
    chat_id: int,
    protocol_code: str,
    invite_link: str,
) -> None:
    if protocol_code not in INDIVIDUAL_PROTOCOL_CODES:
        raise ValueError("Unknown group protocol")

    def operation(connection):
        connection.execute(
            """
            INSERT INTO group_invite_links (
                chat_id, protocol_code, invite_link, updated_at
            )
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id) DO UPDATE SET
                protocol_code = excluded.protocol_code,
                invite_link = excluded.invite_link,
                updated_at = CURRENT_TIMESTAMP
            """,
            (chat_id, protocol_code, invite_link),
        )

    await asyncio.to_thread(_with_connection, operation)
