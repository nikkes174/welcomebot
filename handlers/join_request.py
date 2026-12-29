"""Enforce personalized paid access to the private subscription channel."""

import logging

from aiogram import Bot, Router, types

from config import PRIVATE_CHANNEL_ID
from service import private_storage
from service.private_subscriptions import private_subscription_service


router = Router()


@router.chat_join_request()
async def on_join_request(event: types.ChatJoinRequest, bot: Bot) -> None:
    if PRIVATE_CHANNEL_ID is None or event.chat.id != PRIVATE_CHANNEL_ID:
        return

    user_id = event.from_user.id
    event_invite = getattr(event, "invite_link", None)
    invite_link = getattr(event_invite, "invite_link", None)
    try:
        allowed = await private_storage.can_use_subscription_invite_link(
            user_id,
            invite_link,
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
            await private_subscription_service.revoke_subscription_invite_link(
                bot,
                user_id,
                invite_link,
            )
            logging.info("Approved paid channel join request for user %s", user_id)
        else:
            await event.decline()
            logging.info(
                "Declined unverified private channel join request for user %s",
                user_id,
            )
    except Exception:
        logging.exception(
            "Could not complete private channel join-request processing for "
            "user %s",
            user_id,
        )


@router.chat_member()
async def on_chat_member(event: types.ChatMemberUpdated, bot: Bot) -> None:
    if PRIVATE_CHANNEL_ID is None or event.chat.id != PRIVATE_CHANNEL_ID:
        return

    member = event.new_chat_member
    if member.status in {"creator", "administrator"}:
        return
    if member.status not in {"member", "restricted"}:
        return
    if member.status == "restricted" and not getattr(member, "is_member", True):
        return

    user_id = member.user.id
    try:
        allowed = await private_storage.has_valid_subscription(user_id)
    except Exception:
        logging.exception(
            "Could not verify private channel access for joined user %s",
            user_id,
        )
        allowed = False
    if allowed:
        event_invite = getattr(event, "invite_link", None)
        invite_link = getattr(event_invite, "invite_link", None)
        if invite_link:
            try:
                await private_subscription_service.revoke_subscription_invite_link(
                    bot,
                    user_id,
                    invite_link,
                )
            except Exception:
                logging.exception(
                    "Could not revoke the consumed private invite for user %s",
                    user_id,
                )
        return

    try:
        await bot.ban_chat_member(
            chat_id=PRIVATE_CHANNEL_ID,
            user_id=user_id,
        )
        logging.info(
            "Removed private channel member without an active subscription: %s",
            user_id,
        )
    except Exception:
        logging.exception(
            "Could not remove unauthorized private channel member %s",
            user_id,
        )
