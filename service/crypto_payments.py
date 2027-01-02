"""Manual crypto receipts and subscription settlement."""
import asyncio
import uuid
from decimal import Decimal, InvalidOperation

from service import private_storage as storage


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
            r.admin_sent,r.user_sent FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
            WHERE o.order_id=? AND o.user_id=? AND o.currency='CRYPTO'""", (order_id,user_id)).fetchone()
        return dict(row) if row else None
    return await asyncio.to_thread(storage._with_connection, operation)


async def accept_receipt(order_id, user_id, file_id, unique_id):
    if not file_id or not unique_id:
        raise ValueError("Нет изображения.")
    def operation(db):
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("""SELECT o.status FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
                WHERE o.order_id=? AND o.user_id=? AND o.currency='CRYPTO'""", (order_id,user_id)).fetchone()
            if not row or row["status"] != "pending":
                raise ValueError("Заказ уже обработан или недоступен.")
            db.execute("UPDATE private_crypto_receipts SET file_id=?,file_unique_id=? WHERE order_id=?",
                       (file_id,unique_id,order_id))
            # Receipt and activation are committed together by the shared settlement transaction.
            db.execute("UPDATE private_orders SET status='receipt_ready' WHERE order_id=?", (order_id,))
            db.commit()
        except Exception:
            db.rollback()
            raise
    try:
        await asyncio.to_thread(storage._with_connection, operation)
    except __import__('sqlite3').IntegrityError as exc:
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
            r.network,r.admin_sent,r.user_sent FROM private_orders o JOIN private_crypto_receipts r USING(order_id)
            WHERE o.currency='CRYPTO' AND (o.status='receipt_ready' OR
            (o.status='paid' AND (r.admin_sent=0 OR r.user_sent=0)))""")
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
