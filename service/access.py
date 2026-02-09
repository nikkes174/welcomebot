import json
import os

ACCESS_FILE = "access.json"


def _load() -> set[int]:
    if not os.path.exists(ACCESS_FILE):
        return set()
    with open(ACCESS_FILE, "r") as f:
        return set(json.load(f))


def _save(data: set[int]):
    with open(ACCESS_FILE, "w") as f:
        json.dump(list(data), f)


def allow_user(user_id: int):
    data = _load()
    data.add(user_id)
    _save(data)


def is_allowed(user_id: int) -> bool:
    return user_id in _load()
