"""Manual crypto receipts and subscription settlement."""
import asyncio
import sqlite3
import time
import uuid
from decimal import Decimal, InvalidOperation

from service import private_storage as storage


MAX_CRYPTO_NOTIFICATION_ATTEMPTS = 5


def parse_amount(value: str) -> str:
    value = value.strip().replace(",", ".")
    if len(value) > 40 or not value or any(c not in "0123456789." for c in value):
        raise ValueError("Введите положительную сумму.")
    try:
        amount = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("Некорректная сумма.") from exc
    if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000000") or amount.as_tuple().exponent < -18:
        raise ValueError("Сумма должна быть положительной, до 18 знаков после точки.")
    return format(amount, "f")


def migrate(connection):
    columns = {r["name"] for r in connection.execute("PRAGMA table_info(private_tariffs)")}
    if "price_crypto" not in columns:
        connection.execute("ALTER TABLE private_tariffs ADD COLUMN price_crypto TEXT")
    order_columns = {r["name"] for r in connection.execute("PRAGMA table_info(private_orders)")}
    if "amount_crypto" not in order_columns:
        # Rebuild the currency CHECK while retaining all existing columns and indexes.
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='private_orders'").fetchone()[0]
        indexes = [r[0] for r in connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name='private_orders' AND sql IS NOT NULL"
        )]
        import re
        sql = re.sub(r'CREATE TABLE(?: IF NOT EXISTS)? ["\x60\[]?private_orders["\x60\]]?', 'CREATE TABLE private_orders_crypto_new', sql, count=1, flags=re.I)
        # Replace the currency constraint only, preserving the term constraint.
        pattern = r"CHECK\s*\(\s*\(currency\s*=\s*'XTR'.*?\)\s*\)"
        replacement = """CHECK ((currency = 'XTR' AND amount_stars IS NOT NULL AND amount_rub IS NULL AND amount_crypto IS NULL)
            OR (currency = 'RUB' AND amount_stars IS NULL AND amount_rub IS NOT NULL AND amount_crypto IS NULL)
            OR (currency = 'CRYPTO' AND amount_stars IS NULL AND amount_rub IS NULL AND amount_crypto IS NOT NULL))"""
        sql, count = re.subn(pattern, replacement, sql, count=1, flags=re.S | re.I)
        if count != 1:
            raise RuntimeError("Unrecognized private_orders currency constraint")
        # Insert the column before table-level constraints.
        pos = sql.upper().find("CHECK", sql.upper().find("PAID_AT"))
        if pos < 0:
            raise RuntimeError("Unrecognized private_orders schema")
        sql = sql[:pos] + "amount_crypto TEXT, " + sql[pos:]
        connection.execute(sql)
        names = ", ".join('"' + n + '"' for n in sorted(order_columns))
        connection.execute(f"INSERT INTO private_orders_crypto_new ({names}) SELECT {names} FROM private_orders")
        connection.execute("DROP TABLE private_orders")
        connection.execute("ALTER TABLE private_orders_crypto_new RENAME TO private_orders")
        for index in indexes:
            connection.execute(index)
    connection.execute("""CREATE TABLE IF NOT EXISTS private_crypto_receipts (
        order_id TEXT PRIMARY KEY, file_id TEXT NOT NULL,
        file_unique_id TEXT NOT NULL UNIQUE, currency TEXT NOT NULL,
        network TEXT NOT NULL, wallet TEXT NOT NULL,
        admin_sent INTEGER NOT NULL DEFAULT 0, user_sent INTEGER NOT NULL DEFAULT 0
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS private_crypto_admin_deliveries (
        order_id TEXT NOT NULL, admin_id INTEGER NOT NULL,
        PRIMARY KEY(order_id, admin_id)
    )""")

    receipt_columns = {r["name"] for r in connection.execute("PRAGMA table_info(private_crypto_receipts)")}
    for name, definition in {
        "content_sha256": "TEXT",
        "hash_checked": "INTEGER NOT NULL DEFAULT 0",
        "index_status": "TEXT NOT NULL DEFAULT 'pending'",
        "index_error": "TEXT",
        "index_next_at": "REAL NOT NULL DEFAULT 0",
        "index_attempts": "INTEGER NOT NULL DEFAULT 0",
        "invite_next_at": "REAL NOT NULL DEFAULT 0",
        "invite_attempts": "INTEGER NOT NULL DEFAULT 0",
        "invite_abandoned": "INTEGER NOT NULL DEFAULT 0",
        "media_type": "TEXT NOT NULL DEFAULT 'photo'",
        "invite_link": "TEXT",
        "lease_token": "TEXT",
        "lease_until": "REAL",
        "access_until": "TEXT",
        "access_snapshot_set": "INTEGER NOT NULL DEFAULT 0",
    }.items():
        if name not in receipt_columns:
            connection.execute(f"ALTER TABLE private_crypto_receipts ADD COLUMN {name} {definition}")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS ux_crypto_receipt_sha256
        ON private_crypto_receipts(content_sha256) WHERE content_sha256 IS NOT NULL""")
    connection.execute("""CREATE TABLE IF NOT EXISTS private_crypto_waiting (
        user_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL UNIQUE
    )""")
    connection.execute("""CREATE TABLE IF NOT EXISTS private_crypto_outbox (
        order_id TEXT NOT NULL, recipient TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
        next_at REAL NOT NULL DEFAULT 0, last_error TEXT,
        PRIMARY KEY(order_id, recipient)
    )""")
    outbox_columns = {
        row["name"]
        for row in connection.execute(
            "PRAGMA table_info(private_crypto_outbox)"
        )
    }
    if "last_error" not in outbox_columns:
        connection.execute(
            "ALTER TABLE private_crypto_outbox ADD COLUMN last_error TEXT"
        )
    connection.execute(
        """
        UPDATE private_crypto_outbox
        SET state = 'failed',
            last_error = COALESCE(last_error, 'Maximum attempts reached')
        WHERE state = 'pending' AND attempts >= ?
        """,
        (MAX_CRYPTO_NOTIFICATION_ATTEMPTS,),
    )


async def create_order(user_id, tariff_id, currency, network, wallet):
    if not currency or not network or not wallet:
        raise ValueError("Криптооплата не настроена.")
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            tariff = db.execute("SELECT * FROM private_tariffs WHERE tariff_id=? AND is_active=1", (tariff_id,)).fetchone()
            user = db.execute("SELECT age_confirmed_at FROM private_users WHERE user_id=?", (user_id,)).fetchone()
            if not tariff or not tariff["price_crypto"] or not user or not user[0]:
                raise ValueError("Тариф недоступен.")
            lifetime = db.execute("SELECT 1 FROM private_subscriptions WHERE user_id=? AND status='active' AND is_lifetime=1", (user_id,)).fetchone()
            if lifetime:
                raise ValueError("Бессрочный доступ уже активен.")
            amount = parse_amount(tariff["price_crypto"])
            oid = uuid.uuid4().hex
            db.execute("""INSERT INTO private_orders
                (order_id,user_id,tariff_id,tariff_name_ru,tariff_name_en,amount_crypto,
                 duration_days,is_lifetime,currency,status,created_at)
                VALUES (?,?,?,?,?,?,?,?,'CRYPTO','pending',?)""",
                (oid,user_id,tariff_id,tariff["name_ru"],tariff["name_en"],amount,
                 tariff["duration_days"],tariff["is_lifetime"],storage._timestamp()))
            db.execute("INSERT INTO private_crypto_receipts(order_id,file_id,file_unique_id,currency,network,wallet) VALUES (?,?,?,?,?,?)",
                (oid,"","pending:"+oid,currency,network,wallet))
            db.commit()
            return dict(db.execute("SELECT o.*, r.network,r.wallet,r.currency AS coin FROM private_orders o JOIN private_crypto_receipts r USING(order_id) WHERE order_id=?", (oid,)).fetchone())
        except BaseException:
            db.rollback()
            raise
    return await asyncio.to_thread(storage._with_connection, operation)


async def get_order(order_id, user_id):
    def operation(db):
        row = db.execute("""SELECT o.*,r.file_id,r.file_unique_id,r.network,r.wallet,r.currency AS coin,
            r.admin_sent,r.user_sent,r.media_type,r.invite_link,r.access_until,r.access_snapshot_set,
            r.invite_next_at,r.invite_attempts,r.invite_abandoned FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
            WHERE o.order_id=? AND o.user_id=? AND o.currency='CRYPTO'""", (order_id,user_id)).fetchone()
        return dict(row) if row else None
    return await asyncio.to_thread(storage._with_connection, operation)


async def accept_receipt(order_id, user_id, file_id, unique_id, content_sha256, media_type):
    if (not file_id or not unique_id or media_type not in {"photo", "document"}
            or len(content_sha256) != 64 or any(c not in "0123456789abcdef" for c in content_sha256)):
        raise ValueError("Нет изображения.")
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("""SELECT o.status FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
                WHERE o.order_id=? AND o.user_id=? AND o.currency='CRYPTO'""", (order_id,user_id)).fetchone()
            if not row or row["status"] != "pending":
                raise ValueError("Заказ уже обработан или недоступен.")
            db.execute("UPDATE private_crypto_receipts SET file_id=?,file_unique_id=?,content_sha256=?,media_type=?,hash_checked=1,index_status='indexed' WHERE order_id=?",
                       (file_id,unique_id,content_sha256,media_type,order_id))
            # The worker settles this persisted receipt after a restart as well.
            db.execute("DELETE FROM private_crypto_waiting WHERE user_id=? AND order_id=?", (user_id, order_id))
            db.execute("UPDATE private_orders SET status='receipt_ready' WHERE order_id=?", (order_id,))
            db.commit()
        except Exception:
            db.rollback()
            raise
    try:
        await asyncio.to_thread(storage._with_connection, operation)
    except sqlite3.IntegrityError as exc:
        raise ValueError("Этот скриншот уже использован.") from exc


async def settle(order_id, user_id):
    order = await get_order(order_id, user_id)
    if not order or not order["file_id"]:
        return {"accepted": False, "reason": "missing_receipt"}
    return await storage._settle_private_order(
        order_id, user_id=user_id, currency="CRYPTO", amount=order["amount_crypto"],
        payment_reference="crypto:" + order["file_unique_id"], amount_column="amount_crypto",
        payment_column="payment_charge_id", allowed_statuses=("receipt_ready",),
        paid_at=None, require_bound_payment=False,
    )


async def pending_orders():
    return await asyncio.to_thread(storage._with_connection, lambda db: [
        dict(r) for r in db.execute("""SELECT o.*,r.file_id,r.file_unique_id,r.currency AS coin,
            r.network,r.media_type,r.invite_link,r.access_until,r.access_snapshot_set,r.admin_sent,r.user_sent,r.invite_next_at,r.invite_attempts,r.invite_abandoned FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
            WHERE o.currency='CRYPTO' AND (o.status='receipt_ready' OR
            (o.status='paid' AND (r.admin_sent=0 OR (r.user_sent=0 AND r.invite_abandoned=0 AND NOT EXISTS (
                SELECT 1 FROM private_crypto_outbox b WHERE b.order_id=o.order_id
                AND b.recipient='user' AND b.state IN ('failed', 'uncertain'))))))""")
    ])


async def mark_sent(order_id, field):
    if field not in {"admin_sent", "user_sent"}:
        raise ValueError("Invalid notification field")
    await asyncio.to_thread(storage._with_connection, lambda db: db.execute(
        f"UPDATE private_crypto_receipts SET {field}=1 WHERE order_id=?", (order_id,)))


async def admin_received(order_id, admin_id):
    return await asyncio.to_thread(storage._with_connection, lambda db: bool(db.execute(
        "SELECT 1 FROM private_crypto_admin_deliveries WHERE order_id=? AND admin_id=?",
        (order_id, admin_id)).fetchone()))


async def mark_admin_received(order_id, admin_id):
    await asyncio.to_thread(storage._with_connection, lambda db: db.execute(
        "INSERT OR IGNORE INTO private_crypto_admin_deliveries(order_id, admin_id) VALUES (?,?)",
        (order_id, admin_id)))


async def wait_for_receipt(order_id, user_id):
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("""SELECT 1 FROM private_orders WHERE order_id=? AND user_id=?
                AND currency='CRYPTO' AND status='pending'""", (order_id, user_id)).fetchone()
            if not row:
                db.rollback()
                return False
            db.execute("""INSERT INTO private_crypto_waiting(user_id,order_id) VALUES (?,?)
                ON CONFLICT(user_id) DO UPDATE SET order_id=excluded.order_id""", (user_id, order_id))
            db.commit()
            return True
        except BaseException:
            db.rollback()
            raise
    return await asyncio.to_thread(storage._with_connection, operation)


async def waiting_order(user_id):
    def operation(db):
        row = db.execute("""SELECT w.order_id FROM private_crypto_waiting w
            JOIN private_orders o ON o.order_id=w.order_id AND o.user_id=w.user_id
            WHERE w.user_id=? AND o.currency='CRYPTO' AND o.status='pending'""", (user_id,)).fetchone()
        return row[0] if row else None
    return await asyncio.to_thread(storage._with_connection, operation)


async def claim_order(order_id):
    token = uuid.uuid4().hex
    def operation(db):
        now = time.time()
        db.execute("BEGIN IMMEDIATE")
        try:
            changed = db.execute("""UPDATE private_crypto_receipts SET lease_token=?,lease_until=?
                WHERE order_id=? AND (lease_until IS NULL OR lease_until<?)""",
                (token, now + 180, order_id, now)).rowcount
            if changed:
                # A send interrupted by a crash may already have reached Telegram.
                db.execute("""UPDATE private_crypto_outbox SET state='uncertain'
                    WHERE order_id=? AND state='sending'""", (order_id,))
            db.commit()
            return token if changed else None
        except BaseException:
            db.rollback()
            raise
    return await asyncio.to_thread(storage._with_connection, operation)


async def renew_claim(order_id, token):
    def operation(db):
        return db.execute("""UPDATE private_crypto_receipts SET lease_until=?
            WHERE order_id=? AND lease_token=? AND lease_until>?""",
            (time.time() + 180, order_id, token, time.time())).rowcount == 1
    return await asyncio.to_thread(storage._with_connection, operation)


async def release_claim(order_id, token):
    await asyncio.to_thread(storage._with_connection, lambda db: db.execute(
        "UPDATE private_crypto_receipts SET lease_token=NULL,lease_until=NULL WHERE order_id=? AND lease_token=?",
        (order_id, token)))


async def save_delivery_data(order_id, token, *, link=None, expiry=None, snapshot=False):
    def operation(db):
        if link is not None:
            return db.execute("""UPDATE private_crypto_receipts SET invite_link=?
                WHERE order_id=? AND lease_token=?""", (link, order_id, token)).rowcount == 1
        if snapshot:
            return db.execute("""UPDATE private_crypto_receipts SET access_until=?,access_snapshot_set=1
                WHERE order_id=? AND lease_token=? AND access_snapshot_set=0""",
                (expiry, order_id, token)).rowcount == 1
    return await asyncio.to_thread(storage._with_connection, operation)


async def begin_delivery(order_id, recipient, token):
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            lease = db.execute("""SELECT 1 FROM private_crypto_receipts WHERE order_id=?
                AND lease_token=? AND lease_until>?""", (order_id, token, time.time())).fetchone()
            if not lease:
                db.rollback()
                return False
            db.execute("""INSERT OR IGNORE INTO private_crypto_outbox(order_id,recipient)
                VALUES (?,?)""", (order_id, recipient))
            changed = db.execute(
                """
                UPDATE private_crypto_outbox
                SET state = 'sending', attempts = attempts + 1
                WHERE order_id = ? AND recipient = ? AND state = 'pending'
                  AND next_at <= ? AND attempts < ?
                """,
                (
                    order_id,
                    recipient,
                    time.time(),
                    MAX_CRYPTO_NOTIFICATION_ATTEMPTS,
                ),
            ).rowcount
            db.commit()
            return changed == 1
        except BaseException:
            db.rollback()
            raise
    return await asyncio.to_thread(storage._with_connection, operation)


async def finish_delivery(
    order_id,
    recipient,
    token,
    state,
    delay=0,
    error=None,
):
    if state not in {"sent", "pending", "uncertain", "failed"}:
        raise ValueError("Invalid delivery state")

    def operation(db):
        now = time.time()
        return db.execute(
            """
            UPDATE private_crypto_outbox
            SET state = CASE
                    WHEN ? = 'pending' AND attempts >= ? THEN 'failed'
                    ELSE ?
                END,
                next_at = CASE
                    WHEN ? = 'pending' AND attempts >= ? THEN next_at
                    ELSE ?
                END,
                last_error = CASE
                    WHEN ? = 'sent' THEN NULL
                    ELSE ?
                END
            WHERE order_id = ? AND recipient = ? AND state = 'sending'
              AND EXISTS (
                    SELECT 1 FROM private_crypto_receipts
                    WHERE order_id = ? AND lease_token = ?
              )
            """,
            (
                state,
                MAX_CRYPTO_NOTIFICATION_ATTEMPTS,
                state,
                state,
                MAX_CRYPTO_NOTIFICATION_ATTEMPTS,
                now + delay,
                state,
                str(error)[:500] if error is not None else None,
                order_id,
                recipient,
                order_id,
                token,
            ),
        ).rowcount == 1

    await asyncio.to_thread(storage._with_connection, operation)


async def delivery_state(order_id, recipient):
    def operation(db):
        row = db.execute("SELECT state FROM private_crypto_outbox WHERE order_id=? AND recipient=?",
                         (order_id, recipient)).fetchone()
        return row[0] if row else None
    return await asyncio.to_thread(storage._with_connection, operation)


async def legacy_receipts():
    return await asyncio.to_thread(storage._with_connection, lambda db: [
        dict(r) for r in db.execute("""SELECT order_id,file_id FROM private_crypto_receipts
            WHERE file_id<>'' AND hash_checked=0 AND index_next_at<=strftime('%s','now')
            ORDER BY index_next_at LIMIT 5""")
    ])


async def index_legacy_receipt(order_id, digest):
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            existing = db.execute("""SELECT order_id FROM private_crypto_receipts
                WHERE content_sha256=?""", (digest,)).fetchone()
            if existing and existing[0] != order_id:
                # Historical duplicates are retained without changing their orders.
                db.execute("UPDATE private_crypto_receipts SET hash_checked=1,index_status='indexed',index_error=NULL WHERE order_id=?", (order_id,))
            else:
                db.execute("""UPDATE private_crypto_receipts SET content_sha256=?,hash_checked=1,index_status='indexed',index_error=NULL
                    WHERE order_id=? AND hash_checked=0""", (digest, order_id))
            db.commit()
        except BaseException:
            db.rollback()
            raise
    await asyncio.to_thread(storage._with_connection, operation)


async def record_index_failure(order_id, error):
    def operation(db):
        db.execute("""UPDATE private_crypto_receipts SET index_status='retry',
            index_error=?,index_attempts=index_attempts+1,
            index_next_at=? + MIN(86400, 60 * (1 << MIN(index_attempts, 10)))
            WHERE order_id=? AND hash_checked=0""", (error, time.time(), order_id))
    await asyncio.to_thread(storage._with_connection, operation)

async def defer_invite(order_id, token, *, abandoned=False):
    def operation(db):
        db.execute("""UPDATE private_crypto_receipts SET invite_attempts=invite_attempts+1,
            invite_next_at=? + MIN(3600, 15 * (1 << MIN(invite_attempts, 8))),
            invite_abandoned=? WHERE order_id=? AND lease_token=?""",
            (time.time(), int(abandoned), order_id, token))
    await asyncio.to_thread(storage._with_connection, operation)
