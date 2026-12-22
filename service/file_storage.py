import json
import os
import shutil
import tempfile
from typing import Any

from config import LEGACY_STORAGE_FILE, STORAGE_FILE

SUPPORTED_GUIDE_TYPES = frozenset({"document", "photo", "video", "audio"})


def is_valid_file_data(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    file_id = data.get("file_id")
    file_type = data.get("file_type")
    bot_id = data.get("bot_id")
    return bool(
        isinstance(file_id, str)
        and file_id
        and file_id == file_id.strip()
        and isinstance(file_type, str)
        and file_type in SUPPORTED_GUIDE_TYPES
        and (
            bot_id is None
            or (type(bot_id) is int and bot_id > 0)
        )
    )


def migrate_legacy_storage():
    """Copy the legacy root-level guide into the persistent data directory."""
    source = os.path.abspath(LEGACY_STORAGE_FILE)
    destination = os.path.abspath(STORAGE_FILE)
    if source == destination or os.path.exists(destination):
        return
    if not os.path.isfile(source):
        return

    os.makedirs(os.path.dirname(destination), exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=os.path.dirname(destination),
            prefix=".storage-",
            delete=False,
        ) as temporary_file:
            temporary_path = temporary_file.name
            with open(source, "rb") as legacy_file:
                shutil.copyfileobj(legacy_file, temporary_file)
        try:
            os.link(temporary_path, destination)
            os.unlink(temporary_path)
            temporary_path = None
        except FileExistsError:
            pass
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def save_file(
    file_id: str,
    file_type: str,
    bot_id: int | None = None,
):
    data = {
        "file_id": file_id,
        "file_type": file_type,
    }
    if bot_id is not None:
        data["bot_id"] = bot_id
    if not is_valid_file_data(data):
        raise ValueError("Invalid guide file data")

    destination = os.path.abspath(STORAGE_FILE)
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    migrate_legacy_storage()

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=os.path.dirname(destination),
            prefix=".storage-",
            delete=False,
        ) as temporary_file:
            temporary_path = temporary_file.name
            json.dump(data, temporary_file)
        os.replace(temporary_path, destination)
        temporary_path = None
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.unlink(temporary_path)


def load_file():
    try:
        migrate_legacy_storage()
        with open(STORAGE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if is_valid_file_data(data) else None
