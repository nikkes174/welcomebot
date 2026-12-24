import asyncio
import logging
import time
from collections import defaultdict
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest

from config import (
    GROUP_ARMS_ID,
    GROUP_BACK_ID,
    GROUP_SHOULDERS_ID,
)
from handlers.handlers_texts import GROUP_ACCESS_MESSAGE
from keyboards import group_invite_keyboard
from service import payment_storage
from service.message_templates import render_template
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    get_protocol_name,
    get_protocol_names,
)


GROUP_CHAT_IDS = {
    "back": GROUP_BACK_ID,
    "shoulders": GROUP_SHOULDERS_ID,
    "arms": GROUP_ARMS_ID,
}
INVITE_LINK_INVALID_MARKERS = (
    "invite_hash_invalid",
    "invite_hash_expired",
    "invite link is invalid",
    "invite link is revoked",
    "invite link has expired",
    "invite link expired",
)
GROUP_TITLE_CACHE_TTL_SECONDS = 15 * 60
TELEGRAM_INVITE_LINK_NAME_LIMIT = 32

invite_link_locks = defaultdict(asyncio.Lock)
group_title_locks = defaultdict(asyncio.Lock)
group_title_cache: dict[int, tuple[str, float]] = {}


def _invite_link_name(protocol_name: str) -> str:
    return (
        f"Протокол: {protocol_name}"
    )[:TELEGRAM_INVITE_LINK_NAME_LIMIT]


async def configured_groups() -> list[dict]:
    names = await get_protocol_names()
    return [
        {
            "protocol_code": code,
            "name": names[code],
            "chat_id": GROUP_CHAT_IDS[code],
        }
        for code in INDIVIDUAL_PROTOCOL_CODES
        if GROUP_CHAT_IDS.get(code) is not None
    ]


def protocol_codes_for_chat(chat_id: int) -> tuple[str, ...]:
    return tuple(
        code
        for code in INDIVIDUAL_PROTOCOL_CODES
        if GROUP_CHAT_IDS.get(code) == chat_id
    )


async def get_group_title(bot: Bot, protocol_code: str) -> Optional[str]:
    if protocol_code not in GROUP_CHAT_IDS:
        raise ValueError("Unknown group protocol")
    chat_id = GROUP_CHAT_IDS[protocol_code]
    if chat_id is None:
        return None

    fallback_title = await get_protocol_name(protocol_code)
    if fallback_title is None:
        fallback_title = protocol_code
    cached = group_title_cache.get(chat_id)
    now = time.monotonic()
    if (
        cached is not None
        and now - cached[1] < GROUP_TITLE_CACHE_TTL_SECONDS
    ):
        return cached[0]

    async with group_title_locks[chat_id]:
        cached = group_title_cache.get(chat_id)
        now = time.monotonic()
        if (
            cached is not None
            and now - cached[1] < GROUP_TITLE_CACHE_TTL_SECONDS
        ):
            return cached[0]

        try:
            chat = await bot.get_chat(chat_id)
            group_title = getattr(chat, "title", None)
            if isinstance(group_title, str) and group_title.strip():
                title = group_title.strip()
                group_title_cache[chat_id] = (title, time.monotonic())
                return title
        except Exception:
            logging.warning(
                "Could not refresh group title for protocol %s; using the "
                "last known title or its fallback.",
                protocol_code,
                exc_info=True,
            )

        title = cached[0] if cached is not None else fallback_title
        group_title_cache[chat_id] = (title, time.monotonic())
        return title


async def get_configured_group_titles(
    bot: Bot,
    protocol_codes: Optional[tuple[str, ...]] = None,
) -> dict[str, str]:
    codes = (
        INDIVIDUAL_PROTOCOL_CODES
        if protocol_codes is None
        else protocol_codes
    )
    configured_codes = tuple(
        code for code in codes if GROUP_CHAT_IDS.get(code) is not None
    )
    titles = await asyncio.gather(
        *(get_group_title(bot, code) for code in configured_codes)
    )
    return {
        code: title
        for code, title in zip(configured_codes, titles)
        if title is not None
    }


async def get_user_purchased_protocols(user_id: int) -> tuple[str, ...]:
    purchased = []
    for code in INDIVIDUAL_PROTOCOL_CODES:
        if await payment_storage.has_protocol_access(user_id, code):
            purchased.append(code)
    return tuple(purchased)


async def configured_groups_for_purchases(
    purchased_codes: tuple[str, ...],
) -> list[dict]:
    purchased = set(purchased_codes)
    groups = []
    seen_chat_ids = set()
    for group in await configured_groups():
        if (
            group["protocol_code"] in purchased
            and group["chat_id"] not in seen_chat_ids
        ):
            seen_chat_ids.add(group["chat_id"])
            groups.append(group)
    return groups


def _invite_link_from_response(response) -> Optional[str]:
    if isinstance(response, dict):
        return response.get("invite_link")
    return getattr(response, "invite_link", None)


def _is_invalid_invite_link(error: TelegramBadRequest) -> bool:
    message = str(error).lower()
    return any(marker in message for marker in INVITE_LINK_INVALID_MARKERS)


async def get_or_create_invite_link(
    bot: Bot,
    protocol_code: str,
) -> Optional[str]:
    if protocol_code not in GROUP_CHAT_IDS:
        raise ValueError("Unknown group protocol")
    chat_id = GROUP_CHAT_IDS[protocol_code]
    if chat_id is None:
        return None
    protocol_name = await get_protocol_name(protocol_code) or protocol_code

    async with invite_link_locks[chat_id]:
        cached_link = await payment_storage.get_group_invite_link(chat_id)
        if cached_link:
            try:
                refreshed = await bot.edit_chat_invite_link(
                    chat_id=chat_id,
                    invite_link=cached_link,
                    name=_invite_link_name(protocol_name),
                    creates_join_request=True,
                )
            except TelegramBadRequest as error:
                if not _is_invalid_invite_link(error):
                    raise
                logging.info(
                    "Cached invite link for protocol %s was revoked or expired; "
                    "creating a replacement",
                    protocol_code,
                )
            else:
                invite_link = _invite_link_from_response(refreshed)
                if invite_link:
                    await payment_storage.save_group_invite_link(
                        chat_id,
                        protocol_code,
                        invite_link,
                    )
                    return invite_link

        created = await bot.create_chat_invite_link(
            chat_id=chat_id,
            name=_invite_link_name(protocol_name),
            creates_join_request=True,
        )
        invite_link = _invite_link_from_response(created)
        if not invite_link:
            raise RuntimeError(
                f"Telegram did not return an invite link for {protocol_code}"
            )
        await payment_storage.save_group_invite_link(
            chat_id,
            protocol_code,
            invite_link,
        )
        return invite_link


async def create_user_invite_links(
    bot: Bot,
    purchased_codes: tuple[str, ...],
) -> list[dict]:
    result = []
    groups = await configured_groups_for_purchases(purchased_codes)
    titles = await get_configured_group_titles(
        bot,
        tuple(group["protocol_code"] for group in groups),
    )
    for group in groups:
        try:
            invite_link = await get_or_create_invite_link(
                bot,
                group["protocol_code"],
            )
        except Exception:
            logging.exception(
                "Could not prepare a group invite for protocol %s",
                group["protocol_code"],
            )
            continue
        if invite_link:
            result.append(
                {
                    **group,
                    "name": titles.get(
                        group["protocol_code"],
                        group["name"],
                    ),
                    "invite_link": invite_link,
                }
            )
    return result


async def send_group_access_message(bot: Bot, user_id: int) -> bool:
    try:
        purchased_codes = await get_user_purchased_protocols(user_id)
        groups = await create_user_invite_links(bot, purchased_codes)
        if not groups:
            return False
        await bot.send_message(
            chat_id=user_id,
            text=await render_template(
                "group_access_success",
                {
                    "group_name": ", ".join(
                        group["name"] for group in groups
                    )
                },
            ),
            parse_mode="HTML",
            reply_markup=group_invite_keyboard(groups),
        )
        return True
    except Exception:
        logging.exception(
            "Could not send group access links to Telegram user %s",
            user_id,
        )
        return False


async def check_group_permissions(
    bot: Bot,
    bot_id: Optional[int] = None,
) -> None:
    groups = await configured_groups()
    if not groups:
        logging.info("No private group IDs configured; group access is disabled.")
        return

    try:
        if bot_id is None:
            bot_id = (await bot.get_me()).id
    except Exception:
        logging.exception(
            "Could not identify the bot to validate private group permissions."
        )
        return

    chat_ids = {}
    for group in groups:
        previous = chat_ids.get(group["chat_id"])
        if previous is not None:
            logging.warning(
                "The configured groups for protocols %s and %s use the same "
                "Telegram chat ID.",
                previous,
                group["protocol_code"],
            )
        chat_ids[group["chat_id"]] = group["protocol_code"]

        try:
            chat = await bot.get_chat(group["chat_id"])
            if getattr(chat, "type", None) not in ("group", "supergroup"):
                logging.warning(
                    "Configured chat for protocol %s is not a group or "
                    "supergroup.",
                    group["protocol_code"],
                )
                continue
            member = await bot.get_chat_member(group["chat_id"], bot_id)
        except Exception:
            logging.exception(
                "Could not access the configured group for protocol %s.",
                group["protocol_code"],
            )
            continue

        status = getattr(member, "status", None)
        if status == "creator":
            can_invite_users = True
        elif status == "administrator":
            can_invite_users = bool(
                getattr(member, "can_invite_users", False)
            )
        else:
            logging.warning(
                "Bot is not an administrator in the group for protocol %s.",
                group["protocol_code"],
            )
            continue

        if not can_invite_users:
            logging.warning(
                "Bot is missing the can_invite_users right in the group "
                "for protocol %s.",
                group["protocol_code"],
            )
            continue

        logging.info(
            "Group access is configured for protocol %s.",
            group["protocol_code"],
        )
