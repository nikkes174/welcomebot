import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv('BOT_TOKEN')

CHANNEL_USERNAME = "@test_fit"


ADMINS = [int(os.getenv("ADMIN"))]

CHANNEL_ID = -1003859908342
STORAGE_FILE = "storage.json"

CHANNEL_LINK = "https://t.me/+EWQG05ykyCpjM2Iy"

GROUP_LINK = "https://t.me/test_fit_chat"

CHECK_GROUP = "@test_fit_chat"