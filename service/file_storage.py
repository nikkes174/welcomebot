import json
import os
import shutil
import tempfile

from config import LEGACY_STORAGE_FILE, STORAGE_FILE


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


def save_file(file_id: str, file_type: str):
    data = {
        "file_id": file_id,
        "file_type": file_type
    }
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
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
