import json
from config import STORAGE_FILE


def save_file(file_id: str, file_type: str):
    data = {
        "file_id": file_id,
        "file_type": file_type
    }
    with open(STORAGE_FILE, "w") as f:
        json.dump(data, f)


def load_file():
    try:
        with open(STORAGE_FILE, "r") as f:
            return json.load(f)
    except:
        return None
