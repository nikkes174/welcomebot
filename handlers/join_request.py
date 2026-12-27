"""Approve private-channel join requests only for paid, age-confirmed users."""

import logging

from aiogram import Router, types
from aiogram.exceptions import TelegramAPIError

from config import PRIVATE_CHANNEL_ID
from service.private_storage import has_confirmed_age, has_valid_subscription


router = Router()


@router.chat_join_request()
async def on_join_request(event: types.ChatJoinRequest) -> None:
    if PRIVATE_CHANNEL_ID is None or event.chat.id != PRIVATE_CHANNEL_ID:
        return

    user_id = event.from_user.id
    try:
        allowed = (
            await has_confirmed_age(user_id)
            and await has_valid_subscription(user_id)
        )
    except Exception:
        logging.exception(
            "Could not verify private channel access for user %s",
            user_id,
        )
        allowed = False

    try:
        if allowed:
            await event.approve()
            logging.info("Approved paid channel join request for user %s", user_id)
        else:
            await event.decline()
            logging.info("Declined unpaid channel join request for user %s", user_id)
    except TelegramAPIError:
        logging.exception(
            "Telegram rejected processing a private channel join request "
            "for user %s",
            user_id,
        )
