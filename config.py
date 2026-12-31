import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()
BOT_TOKEN = os.getenv("BOT_TOKEN", "")
_ids = os.getenv("ADMIN_ID") or os.getenv("ADMIN", "")
ADMINS = [int(value.strip()) for value in _ids.split(",") if value.strip()]
DB_PATH = os.getenv("REMINDERS_DB_PATH", str(Path(os.getenv("DATA_DIR", "data")) / "reminders.sqlite3"))
