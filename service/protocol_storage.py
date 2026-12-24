import asyncio
import json
import os
import sqlite3
import unicodedata
from typing import Any, Optional

from config import PROTOCOL_DB_PATH
from service.protocol_materials import deduplicate_bundle_items


PROTOCOL_NAMES = {
    "back": "BACK PROTOCOL",
    "shoulders": "DELTS PROTOCOL",
    "arms": "ARMS PROTOCOL",
    "all": "Купить всё",
}
INDIVIDUAL_PROTOCOL_CODES = ("back", "shoulders", "arms")
PROTOCOL_CODES = (*INDIVIDUAL_PROTOCOL_CODES, "all")
PROTOCOL_NAME_MAX_LENGTH = 50
MAX_SQLITE_INTEGER = 9_223_372_036_854_775_807


def _database_path() -> str:
    return os.path.abspath(
        os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH)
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
        with connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS protocols (
                    code TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    price_rub INTEGER,
                    materials_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    CHECK (price_rub IS NULL OR price_rub > 0)
                )
                """
            )
            connection.executemany(
                """
                INSERT OR IGNORE INTO protocols (code, name)
                VALUES (?, ?)
                """,
                [(code, PROTOCOL_NAMES[code]) for code in PROTOCOL_CODES],
            )
            return operation(connection)
    finally:
        connection.close()


def _validate_code(code: str) -> None:
    if code not in PROTOCOL_CODES:
        raise ValueError("Unknown protocol")


def validate_protocol_name(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Название должно содержать от 1 до 50 символов.")
    if any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        for character in name
    ):
        raise ValueError(
            "Название не должно содержать переносы строк "
            "или управляющие символы."
        )
    normalized = unicodedata.normalize("NFC", name.strip())
    if not 1 <= len(normalized) <= PROTOCOL_NAME_MAX_LENGTH:
        raise ValueError("Название должно содержать от 1 до 50 символов.")
    return normalized


def _row_to_protocol(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "code": row["code"],
        "name": row["name"],
        "price_rub": row["price_rub"],
        "materials": json.loads(row["materials_json"]),
        "updated_at": row["updated_at"],
    }


def _bundle_materials(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(
        """
        SELECT code, materials_json
        FROM protocols
        WHERE code IN (?, ?, ?)
        """,
        INDIVIDUAL_PROTOCOL_CODES,
    ).fetchall()
    materials_by_code = {
        row["code"]: json.loads(row["materials_json"])
        for row in rows
    }
    bundle = []
    for code in INDIVIDUAL_PROTOCOL_CODES:
        for material in materials_by_code.get(code, []):
            bundle.append(material)
    return deduplicate_bundle_items(bundle)


async def initialize_protocol_storage() -> None:
    await asyncio.to_thread(_with_connection, lambda connection: None)


async def get_protocol(code: str) -> Optional[dict[str, Any]]:
    _validate_code(code)

    def operation(connection):
        row = connection.execute(
            "SELECT * FROM protocols WHERE code = ?",
            (code,),
        ).fetchone()
        return _row_to_protocol(row) if row else None

    return await asyncio.to_thread(_with_connection, operation)


async def get_protocol_name(code: str) -> Optional[str]:
    protocol = await get_protocol(code)
    return protocol["name"] if protocol is not None else None


async def get_protocol_names() -> dict[str, str]:
    def operation(connection):
        rows = connection.execute(
            "SELECT code, name FROM protocols"
        ).fetchall()
        return {row["code"]: row["name"] for row in rows}

    return await asyncio.to_thread(_with_connection, operation)


async def set_protocol_name(code: str, name: str) -> None:
    _validate_code(code)
    normalized_name = validate_protocol_name(name)

    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT code, name FROM protocols"
            ).fetchall()
            if not any(row["code"] == code for row in existing):
                raise ValueError("Unknown protocol")
            if any(
                row["code"] != code
                and row["name"].casefold() == normalized_name.casefold()
                for row in existing
            ):
                raise ValueError("У товаров должны быть разные названия.")

            cursor = connection.execute(
                """
                UPDATE protocols
                SET name = ?, updated_at = CURRENT_TIMESTAMP
                WHERE code = ?
                """,
                (normalized_name, code),
            )
            if cursor.rowcount != 1:
                raise ValueError("Unknown protocol")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def list_protocols() -> list[dict[str, Any]]:
    def operation(connection):
        rows = connection.execute(
            """
            SELECT * FROM protocols
            ORDER BY CASE code
                WHEN 'back' THEN 1
                WHEN 'shoulders' THEN 2
                WHEN 'arms' THEN 3
                WHEN 'all' THEN 4
            END
            """
        ).fetchall()
        return [_row_to_protocol(row) for row in rows]

    return await asyncio.to_thread(_with_connection, operation)


async def set_protocol_price(code: str, price: Optional[int]) -> None:
    _validate_code(code)
    if price is not None and (
        type(price) is not int
        or price <= 0
        or price > MAX_SQLITE_INTEGER
    ):
        raise ValueError("Price must be a positive integer")

    def operation(connection):
        cursor = connection.execute(
            """
            UPDATE protocols
            SET price_rub = ?, updated_at = CURRENT_TIMESTAMP
            WHERE code = ?
            """,
            (price, code),
        )
        if cursor.rowcount != 1:
            raise ValueError("Unknown protocol")

    await asyncio.to_thread(_with_connection, operation)


async def replace_protocol_materials(
    code: str,
    materials: list[dict],
) -> None:
    _validate_code(code)
    if code == "all":
        raise ValueError("Bundle materials are composed from protocols")
    if not isinstance(materials, list) or not materials:
        raise ValueError("Materials cannot be empty")
    if not all(isinstance(material, dict) for material in materials):
        raise ValueError("Each material must be an object")
    def operation(connection):
        connection.execute("BEGIN IMMEDIATE")
        try:
            row = connection.execute(
                "SELECT materials_json FROM protocols WHERE code = ?",
                (code,),
            ).fetchone()
            if row is None:
                raise ValueError("Unknown protocol")

            existing_materials = json.loads(row["materials_json"])
            identities_by_file_id = {
                material.get("file_id"): material
                for material in existing_materials
                if isinstance(material, dict)
                and isinstance(material.get("file_id"), str)
                and material.get("file_id")
            }
            replacement = []
            for material in materials:
                material = dict(material)
                existing = identities_by_file_id.get(material.get("file_id"))
                if existing is not None:
                    for key in ("file_unique_id", "file_sha256"):
                        if not material.get(key) and existing.get(key):
                            material[key] = existing[key]
                replacement.append(material)

            cursor = connection.execute(
                """
                UPDATE protocols
                SET materials_json = ?, updated_at = CURRENT_TIMESTAMP
                WHERE code = ?
                """,
                (
                    json.dumps(
                        replacement,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    code,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("Unknown protocol")
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def persist_material_file_identities(
    code: str,
    materials: list[dict],
) -> None:
    _validate_code(code)
    if code == "all":
        raise ValueError("Bundle materials are composed from protocols")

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
                "SELECT materials_json FROM protocols WHERE code = ?",
                (code,),
            ).fetchone()
            if row is None:
                connection.commit()
                return
            stored_materials = json.loads(row["materials_json"])
            changed = False
            for material in stored_materials:
                if not isinstance(material, dict):
                    continue
                identity = identities_by_file_id.get(material.get("file_id"))
                if identity is None:
                    continue
                for key, value in identity.items():
                    if not material.get(key):
                        material[key] = value
                        changed = True
            if changed:
                connection.execute(
                    """
                    UPDATE protocols
                    SET materials_json = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE code = ?
                    """,
                    (
                        json.dumps(
                            stored_materials,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        code,
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


async def get_protocol_materials(code: str) -> list[dict]:
    _validate_code(code)

    def operation(connection):
        if code == "all":
            return _bundle_materials(connection)
        row = connection.execute(
            "SELECT materials_json FROM protocols WHERE code = ?",
            (code,),
        ).fetchone()
        return json.loads(row["materials_json"]) if row else []

    return await asyncio.to_thread(_with_connection, operation)


async def get_bundle_materials() -> list[dict]:
    return await asyncio.to_thread(
        _with_connection,
        _bundle_materials,
    )
