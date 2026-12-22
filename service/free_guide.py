"""Delivery of the public guide stored in the legacy JSON repository."""

import asyncio
import logging
from enum import Enum
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from config import ADMINS
from service.file_storage import is_valid_file_data, load_file


logger = logging.getLogger(__name__)
GUIDE_UNAVAILABLE_TEXT = "Гайд временно недоступен. Попробуй немного позже."
INVALID_GUIDE_ADMIN_TEXT = (
    "⚠️ Бесплатный гайд не удалось отправить этим ботом. "
    "Загрузите файл заново через /admin → Управление гайдом."
)


class GuideDeliveryResult(Enum):
    SENT = "sent"
    UNAVAILABLE = "unavailable"
    INVALID_FILE = "invalid_file"


_alert_lock = asyncio.Lock()
_alerted_invalid_guides: set[tuple[Optional[int], str]] = set()


async def _notify_invalid_guide_once(
    bot: Bot,
    bot_id: Optional[int],
    file_id: str,
) -> None:
    alert_key = (bot_id, file_id)
    async with _alert_lock:
        if alert_key in _alerted_invalid_guides:
            return
        _alerted_invalid_guides.add(alert_key)

    for admin_id in ADMINS:
        try:
            await bot.send_message(
                chat_id=admin_id,
                text=INVALID_GUIDE_ADMIN_TEXT,
            )
        except Exception:
            logger.exception(
                "Could not notify administrator %s about an invalid guide",
                admin_id,
            )


async def send_free_guide(
    bot: Bot,
    user_id: int,
) -> GuideDeliveryResult:
    """Send the saved guide using the current bot's file identifier."""
    file_data = await asyncio.to_thread(load_file)
    if not is_valid_file_data(file_data):
        logger.warning("The saved free guide is missing or malformed")
        return GuideDeliveryResult.UNAVAILABLE

    file_id = file_data["file_id"]
    stored_bot_id = file_data.get("bot_id")
    current_bot_id = getattr(bot, "id", None)
    if stored_bot_id is not None and stored_bot_id != current_bot_id:
        logger.warning("The saved free guide belongs to a different bot")
        await _notify_invalid_guide_once(bot, current_bot_id, file_id)
        return GuideDeliveryResult.INVALID_FILE

    file_type = file_data["file_type"]
    try:
        sender = getattr(bot, f"send_{file_type}")
        await sender(
            chat_id=user_id,
            **{file_type: file_id},
        )
    except TelegramBadRequest:
        logger.warning(
            "Telegram rejected the saved free-guide file identifier",
            exc_info=True,
        )
        await _notify_invalid_guide_once(bot, current_bot_id, file_id)
        return GuideDeliveryResult.INVALID_FILE
    except Exception:
        logger.exception("Could not deliver the saved free guide")
        return GuideDeliveryResult.UNAVAILABLE

    return GuideDeliveryResult.SENT
