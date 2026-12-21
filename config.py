import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv('BOT_TOKEN')

CHANNEL_USERNAME = "@test_fit"

admin_env = os.getenv("ADMIN", "")
ADMINS = [int(admin_id.strip()) for admin_id in admin_env.split(",") if admin_id.strip()]

CHANNEL_ID = -1003859908342
STORAGE_FILE = "storage.json"

CHANNEL_LINK = "https://t.me/+EWQG05ykyCpjM2Iy"

GROUP_LINK = "https://t.me/test_fit_chat"

CHECK_GROUP = "@test_fit_chat"

PROTOCOL_PRICES = {
    "back": None,
    "shoulders": None,
    "arms": None,
    "all": None,
}
