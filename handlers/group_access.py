import logging

from aiogram import Bot, F, Router, types

from keyboards import group_invite_keyboard
from service import payment_storage
from service.group_access import (
    configured_groups_for_purchases,
    create_user_invite_links,
    get_user_purchased_protocols,
    protocol_codes_for_chat,
)
from service.message_templates import render_template


router = Router()


@router.callback_query(F.data == "my_groups")
async def show_my_groups(callback: types.CallbackQuery):
    await callback.answer()
    user_id = callback.from_user.id

    try:
        purchased_codes = await get_user_purchased_protocols(user_id)
    except Exception:
        logging.exception(
            "Could not check group access for Telegram user %s",
            user_id,
        )
        await callback.message.answer(
            await render_template("group_access_check_error"),
            parse_mode="HTML",
        )
        return

    if not purchased_codes:
        await callback.message.answer(
            await render_template("group_access_no_entitlement"),
            parse_mode="HTML",
        )
        return

    configured = await configured_groups_for_purchases(purchased_codes)
    if not configured:
        await callback.message.answer(
            await render_template("group_access_not_configured"),
            parse_mode="HTML",
        )
        return

    groups = await create_user_invite_links(
        callback.bot,
        purchased_codes,
    )
    if not groups:
        await callback.message.answer(
            await render_template("group_access_invite_error"),
            parse_mode="HTML",
        )
        return

    await callback.message.answer(
        await render_template(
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


@router.chat_join_request()
async def handle_group_join_request(
    event: types.ChatJoinRequest,
    bot: Bot,
):
    chat_id = event.chat.id
    user_id = event.from_user.id
    protocol_codes = protocol_codes_for_chat(chat_id)
    if not protocol_codes:
        return

    try:
        has_access = False
        for protocol_code in protocol_codes:
            if await payment_storage.has_protocol_access(
                user_id,
                protocol_code,
            ):
                has_access = True
                break
    except Exception:
        logging.exception(
            "Could not verify group access for Telegram user %s in chat %s",
            user_id,
            chat_id,
        )
        try:
            await bot.decline_chat_join_request(
                chat_id=chat_id,
                user_id=user_id,
            )
        except Exception:
            logging.exception(
                "Could not safely decline a join request for user %s in chat %s",
                user_id,
                chat_id,
            )
        return

    try:
        if has_access:
            await bot.approve_chat_join_request(
                chat_id=chat_id,
                user_id=user_id,
            )
        else:
            await bot.decline_chat_join_request(
                chat_id=chat_id,
                user_id=user_id,
            )
    except Exception:
        logging.exception(
            "Could not process a group join request for user %s in chat %s",
            user_id,
            chat_id,
        )
