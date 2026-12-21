import os
from dotenv import load_dotenv

load_dotenv()

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(
    os.getenv("DATA_DIR", os.path.join(PROJECT_DIR, "data"))
)
LEGACY_STORAGE_FILE = os.path.join(PROJECT_DIR, "storage.json")
STORAGE_FILE = os.getenv(
    "STORAGE_FILE",
    os.path.join(DATA_DIR, "storage.json"),
)
PROTOCOL_DB_PATH = os.getenv(
    "PROTOCOL_DB_PATH",
    os.path.join(DATA_DIR, "protocols.sqlite3"),
)

BOT_TOKEN = os.getenv('BOT_TOKEN')

CHANNEL_USERNAME = "@test_fit"

admin_env = os.getenv("ADMIN", "")
ADMINS = [int(admin_id.strip()) for admin_id in admin_env.split(",") if admin_id.strip()]

CHANNEL_ID = -1003859908342

CHANNEL_LINK = "https://t.me/+EWQG05ykyCpjM2Iy"

GROUP_LINK = "https://t.me/test_fit_chat"

CHECK_GROUP = "@test_fit_chat"

PROTOCOL_PRICES = {
    "back": None,
    "shoulders": None,
    "arms": None,
    "all": None,
}
