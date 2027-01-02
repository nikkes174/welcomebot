import logging
import os
from typing import Optional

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


def _private_channel_id() -> Optional[int]:
    value = os.getenv("PRIVATE_CHANNEL_ID", "").strip()
    if not value:
        return None
    try:
        channel_id = int(value)
    except ValueError:
        logging.warning(
            "PRIVATE_CHANNEL_ID is not a valid Telegram chat ID; "
            "paid channel access is disabled."
        )
        return None
    if channel_id >= 0:
        logging.warning(
            "PRIVATE_CHANNEL_ID must be a negative Telegram channel ID; "
            "paid channel access is disabled."
        )
        return None
    return channel_id


PRIVATE_CHANNEL_ID = _private_channel_id()
try:
    SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS = max(
        5,
        int(os.getenv("SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS", "60")),
    )
except ValueError:
    logging.warning(
        "SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS is invalid; using 60 seconds."
    )
    SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS = 60

CHANNEL_LINK = "https://t.me/+EWQG05ykyCpjM2Iy"

GROUP_LINK = "https://t.me/test_fit_chat"

CHECK_GROUP = "@test_fit_chat"

# Публичная оферта
OFFER_URL = "https://drive.google.com/file/d/1x740YqTX6gKDwiHlhqYLrufgGhWU6bd9/view"
# Согласие на обработку персональных данных
PERSONAL_DATA_CONSENT_URL = "https://drive.google.com/file/d/1do5ZEkyLuNjqYUpxb8eiRmvkCMwg_Jp0/view"
# Политика обработки персональных данных
PRIVACY_POLICY_URL = "https://drive.google.com/file/d/1ZJHpquajfShJxjrWX3dq4F1Uds5z8HhT/view"

PURCHASE_REMINDER_ENABLED = True
PURCHASE_REMINDER_DELAY_MINUTES = 10
PURCHASE_REMINDER_COOLDOWN_HOURS = 24
PURCHASE_REMINDER_CHECK_INTERVAL_SECONDS = 15

CONTACT_URL = "https://t.me/pavlovfits"
PAYMENT_SUPPORT_CONTACT = os.getenv(
    "PAYMENT_SUPPORT_CONTACT",
    "",
).strip()


def _optional_group_id(variable_name: str) -> Optional[int]:
    value = os.getenv(variable_name, "").strip()
    if not value:
        return None
    try:
        chat_id = int(value)
    except ValueError:
        logging.warning(
            "%s is not a valid Telegram chat ID; this group integration is disabled.",
            variable_name,
        )
        return None
    if chat_id >= 0:
        logging.warning(
            "%s must be a negative Telegram group ID; this group integration is disabled.",
            variable_name,
        )
        return None
    return chat_id


GROUP_BACK_ID = _optional_group_id("GROUP_BACK_ID")
GROUP_SHOULDERS_ID = _optional_group_id("GROUP_SHOULDERS_ID")
GROUP_ARMS_ID = _optional_group_id("GROUP_ARMS_ID")

WALLET_NUMBER = os.getenv("WALLET_NUMBER", "").strip()
