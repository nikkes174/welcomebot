import asyncio
import logging
import re
import time
from collections import defaultdict
from contextlib import suppress
from html import escape
from typing import Any, Optional
from uuid import uuid4

from aiogram import F, Router, types
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from config import ADMINS
from keyboards import (
    admin_keyboard,
    format_protocol_price,
    group_access_templates_keyboard,
    guide_admin_keyboard,
    guide_upload_cancel_keyboard,
    message_template_editor_keyboard,
    message_template_restore_keyboard,
    message_template_review_keyboard,
    message_templates_keyboard,
    protocol_admin_keyboard,
    protocol_name_confirmation_keyboard,
    protocol_price_cancel_keyboard,
    protocol_upload_keyboard,
)
from service.file_storage import load_file, save_file
from service.group_access import get_configured_group_titles
from service.protocol_materials import (
    extract_material,
    resolve_bundle_materials,
    send_material,
)
from service.message_templates import (
    MAX_TEMPLATE_LENGTH,
    canonicalize_protocol_name_references,
    get_template,
    get_template_info,
    legal_notice_html,
    list_templates,
    message_to_html,
    render_editable_template_content,
    restore_default_template,
    save_template,
    validate_editable_template,
)
from service.product_descriptions import product_description
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    MAX_SQLITE_INTEGER,
    PROTOCOL_CODES,
    get_protocol,
    get_protocol_name,
    get_protocol_names,
    get_protocol_materials,
    get_bundle_materials,
    list_protocols,
    persist_material_file_identities,
    replace_protocol_materials,
    set_protocol_name,
    set_protocol_price,
    validate_protocol_name,
)
from service.states import (
    AdminMessageTemplateState,
    AdminProtocolState,
    AdminUploadState,
)


router = Router()
router.message.filter(F.from_user.id.in_(ADMINS), F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")

upload_locks = defaultdict(asyncio.Lock)
upload_save_tasks: dict[str, asyncio.Task] = {}
ALBUM_QUIET_SECONDS = 1.2
ALBUM_MAX_WAIT_SECONDS = 8
MESSAGE_TEMPLATE_SESSION_STATES = frozenset(
    {
        AdminMessageTemplateState.waiting_for_text.state,
        AdminMessageTemplateState.reviewing_text.state,
        AdminMessageTemplateState.confirming_restore.state,
    }
)
MESSAGE_TEMPLATE_SESSION_CONFLICT = (
    "Сначала заверши редактирование сообщения или используй /cancel."
)


def is_admin_private(event) -> bool:
    user = getattr(event, "from_user", None)
    chat = getattr(event, "chat", None)
    if chat is None:
        chat = getattr(getattr(event, "message", None), "chat", None)
    return bool(
        user
        and user.id in ADMINS
        and chat
        and chat.type == "private"
    )


async def _reject_active_message_template_session(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> bool:
    if await state.get_state() not in MESSAGE_TEMPLATE_SESSION_STATES:
        return False
    await callback.answer(
        MESSAGE_TEMPLATE_SESSION_CONFLICT,
        show_alert=True,
    )
    return True


async def _is_not_service_command(message: types.Message) -> bool:
    return not bool(
        message.text and message.text.startswith("/")
    )


def _admin_price(price: Optional[int]) -> str:
    if price is None:
        return "Не установлена"
    return format_protocol_price(price)


def _parse_protocol_code(
    data: Optional[str],
    prefix: str,
) -> Optional[str]:
    if not data or not data.startswith(prefix):
        return None
    code = data[len(prefix):]
    return code if code in PROTOCOL_CODES else None


def _parse_upload_callback(
    data: Optional[str],
    action: str,
) -> Optional[tuple[str, str]]:
    if not data:
        return None
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != action:
        return None
    _, code, upload_id = parts
    if code not in INDIVIDUAL_PROTOCOL_CODES or not upload_id:
        return None
    return code, upload_id


def ordered_upload_materials(materials: list[dict]) -> list[dict]:
    ordered = sorted(
        materials,
        key=lambda item: item.get("_source_message_id", 0),
    )
    return [
        {
            key: value
            for key, value in item.items()
            if key != "_source_message_id"
        }
        for item in ordered
    ]


async def _show_protocol_menu(message: types.Message):
    protocols = await list_protocols()
    by_code = {protocol["code"]: protocol for protocol in protocols}
    bundle_count = len(await get_bundle_materials())

    lines = ["⚙️ Управление протоколами", ""]
    for code in PROTOCOL_CODES:
        protocol = by_code[code]
        count = bundle_count if code == "all" else len(protocol["materials"])
        if code == "all":
            is_ready = all(
                bool(by_code[item]["materials"])
                for item in INDIVIDUAL_PROTOCOL_CODES
            )
        else:
            is_ready = bool(protocol["materials"])
        status = "заполнен" if is_ready else "не заполнен"
        lines.extend(
            (
                protocol["name"],
                f"Цена: {_admin_price(protocol['price_rub'])}",
                f"Материалов: {count}",
                f"Статус: {status}",
                "",
            )
        )
    await message.answer(
        "\n".join(lines).rstrip(),
        reply_markup=await admin_keyboard(),
    )


async def _show_protocol(message: types.Message, code: str):
    protocol = await get_protocol(code)
    if protocol is None:
        await message.answer("Неизвестный протокол.")
        return

    materials = await get_protocol_materials(code)
    await message.answer(
        f"Протоколы: {protocol['name']}\n\n"
        f"Цена: {_admin_price(protocol['price_rub'])}\n"
        f"Материалов: {len(materials)}",
        reply_markup=protocol_admin_keyboard(code),
    )


async def _show_guide_menu(message: types.Message):
    file_data = load_file()
    status = (
        f"Загружен ({file_data['file_type']})"
        if file_data
        else "Не загружен"
    )
    await message.answer(
        f"Управление гайдом\n\nСтатус: {status}",
        reply_markup=guide_admin_keyboard(),
    )


async def _matches_upload_session(
    callback: types.CallbackQuery,
    state: FSMContext,
    data: dict,
    action: str,
) -> Optional[tuple[str, str]]:
    parsed = _parse_upload_callback(callback.data, action)
    if parsed is None:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return None
    code, upload_id = parsed
    if (
        code != data.get("protocol_code")
        or upload_id != data.get("upload_id")
        or await state.get_state()
        != AdminProtocolState.waiting_for_materials.state
    ):
        await callback.answer("Эта кнопка устарела.", show_alert=True)
        return None
    return code, upload_id


async def _message_template_definition(
    template_key: str,
) -> Optional[dict]:
    for template in await list_templates():
        if template["template_key"] == template_key:
            return template
    return None


async def _render_message_template_preview(
    template_key: str,
    content_html: str,
    bot: Any | None,
) -> str:
    product_codes = {
        "product_back": "back",
        "product_delts": "shoulders",
        "product_arms": "arms",
        "product_bundle": "all",
    }
    protocol_code = product_codes.get(template_key)
    if protocol_code is not None:
        protocol = await get_protocol(protocol_code)
        if protocol is None:
            price_rub = None
        else:
            price_rub = protocol["price_rub"]
        group_codes = (
            INDIVIDUAL_PROTOCOL_CODES
            if protocol_code == "all"
            else (protocol_code,)
        )
        group_titles = (
            await get_configured_group_titles(bot, group_codes)
            if bot is not None
            else {}
        )
        individual_prices = None
        if protocol_code == "all":
            individual_prices = {
                item["code"]: item["price_rub"]
                for item in await list_protocols()
                if item["code"] in INDIVIDUAL_PROTOCOL_CODES
            }
        return await product_description(
            protocol_code,
            price_rub,
            group_titles,
            individual_prices,
            content_html=content_html,
        )

    values: dict[str, str] = {}
    if template_key == "payment_prompt":
        protocol = await get_protocol("back")
        price_rub = protocol["price_rub"] if protocol else None
        amount = (
            f"{price_rub:,}".replace(",", " ") + " ₽"
            if type(price_rub) is int and price_rub > 0
            else "не установлена"
        )
        values = {
            "product_name": await get_protocol_name("back"),
            "amount": amount,
            "legal_block": legal_notice_html(),
        }
    elif template_key == "purchase_reminder":
        values = {"product_name": await get_protocol_name("back")}
    elif template_key == "payment_success":
        values = {
            "product_name": (
                f"материалы Протоколыа «{await get_protocol_name('back')}»"
            )
        }
    elif template_key == "group_access_success" and bot is not None:
        titles = await get_configured_group_titles(bot)
        group_names = [
            titles[code]
            for code in INDIVIDUAL_PROTOCOL_CODES
            if titles.get(code)
        ]
        if group_names:
            values = {"group_name": ", ".join(group_names)}
    return render_editable_template_content(
        template_key,
        content_html,
        values,
        protocol_names=await get_protocol_names(),
    )


async def _show_message_template_menu(
    message: types.Message,
    *,
    group_access: bool = False,
) -> None:
    templates = await list_templates()
    if group_access:
        await message.answer(
            "Сообщения о доступе к группам.\nВыбери текст для редактирования.",
            reply_markup=group_access_templates_keyboard(templates),
        )
        return
    await message.answer(
        "Редактирование текстов.\nВыбери сообщение для редактирования.",
        reply_markup=message_templates_keyboard(templates),
    )


async def _show_message_template_editor(
    message: types.Message,
    template_key: str,
) -> None:
    template = await _message_template_definition(template_key)
    if template is None:
        await message.answer("Не удалось открыть этот текст.")
        return

    info = await get_template_info(template_key)
    try:
        await message.answer(info["content_html"], parse_mode="HTML")
    except TelegramAPIError:
        await message.answer(
            "Не удалось показать текущий текст. Попробуй открыть его ещё раз."
        )

    status_text = (
        "Пользовательская версия"
        if info["is_custom"]
        else "Стандартная версия"
    )
    details = (
        f"<b>{escape(template['label'], quote=False)}</b>\n"
        f"Редактируемая часть · {status_text}."
    )
    await message.answer(
        details,
        parse_mode="HTML",
        reply_markup=message_template_editor_keyboard(
            template_key,
            template["section"],
        ),
    )


async def _require_idle_template_session(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> bool:
    if await state.get_state() is not None:
        await callback.answer(
            "Сначала заверши текущую операцию через /cancel.",
            show_alert=True,
        )
        return False
    return True


async def _matches_template_session(
    callback: types.CallbackQuery,
    state: FSMContext,
    expected_state: str,
    template_key: str,
    token: str,
) -> bool:
    data = await state.get_data()
    if (
        await state.get_state() != expected_state
        or data.get("template_key") != template_key
        or data.get("session_token") != token
    ):
        await callback.answer("Эта кнопка устарела.", show_alert=True)
        return False
    return True


def _message_template_edit_prompt(template: dict) -> str:
    return (
        f"Отправь новый текст для сообщения «{template['label']}» одним "
        "сообщением. Сохрани нужные выделения, ссылки и эмодзи.\n\n"
        f"Максимальная длина — {MAX_TEMPLATE_LENGTH} символов. "
        "Чтобы выйти без сохранения, отправь /cancel."
    )


@router.message(Command("admin"))
async def admin_panel(message: types.Message, state: FSMContext):
    if not is_admin_private(message):
        return
    async with upload_locks[message.from_user.id]:
        if await state.get_state() in MESSAGE_TEMPLATE_SESSION_STATES:
            await message.answer(MESSAGE_TEMPLATE_SESSION_CONFLICT)
            return
        await state.clear()
    await _show_protocol_menu(message)


@router.callback_query(F.data == "mt:open")
async def open_message_template_menu(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    await callback.answer()
    await _show_message_template_menu(callback.message)


@router.callback_query(F.data == "mt:group")
async def open_group_access_template_menu(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    await callback.answer()
    await _show_message_template_menu(
        callback.message,
        group_access=True,
    )


@router.callback_query(F.data == "mt:main")
async def back_to_message_template_menu(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    await callback.answer()
    await _show_message_template_menu(callback.message)


@router.callback_query(F.data.startswith("mt:back:"))
async def back_from_message_template_editor(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    section = (callback.data or "").rsplit(":", 1)[-1]
    if section not in {"main", "group_access"}:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    await callback.answer()
    await _show_message_template_menu(
        callback.message,
        group_access=section == "group_access",
    )


@router.callback_query(F.data.startswith("mt:select:"))
async def select_message_template(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    template_key = (callback.data or "").removeprefix("mt:select:")
    if await _message_template_definition(template_key) is None:
        await callback.answer("Этот текст больше недоступен.", show_alert=True)
        return
    await callback.answer()
    await _show_message_template_editor(callback.message, template_key)


@router.callback_query(F.data.startswith("mt:preview:"))
async def preview_message_template(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    template_key = (callback.data or "").removeprefix("mt:preview:")
    if await _message_template_definition(template_key) is None:
        await callback.answer("Этот текст больше недоступен.", show_alert=True)
        return
    await callback.answer()
    try:
        preview = await _render_message_template_preview(
            template_key,
            await get_template(template_key),
            getattr(callback, "bot", None),
        )
        await callback.message.answer(preview, parse_mode="HTML")
    except (TelegramAPIError, ValueError) as error:
        logging.warning(
            "Could not preview message template %s (%s)",
            template_key,
            type(error).__name__,
        )
        await callback.message.answer(
            "Не удалось показать сообщение сейчас. Попробуй ещё раз."
        )


@router.callback_query(F.data.startswith("mt:copy:"))
async def copy_message_template(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if not await _require_idle_template_session(callback, state):
        return
    template_key = (callback.data or "").removeprefix("mt:copy:")
    if await _message_template_definition(template_key) is None:
        await callback.answer("Этот текст больше недоступен.", show_alert=True)
        return

    await callback.answer()
    info = await get_template_info(template_key)
    try:
        await callback.message.answer(
            info["content_html"],
            parse_mode="HTML",
        )
    except TelegramAPIError:
        await callback.message.answer(
            "Не удалось показать текст сейчас. Попробуй ещё раз."
        )


@router.callback_query(F.data.startswith("mt:edit:"))
async def edit_message_template(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    template_key = (callback.data or "").removeprefix("mt:edit:")
    template = await _message_template_definition(template_key)
    if template is None:
        await callback.answer("Этот текст больше недоступен.", show_alert=True)
        return

    token = uuid4().hex[:8]
    info = await get_template_info(template_key)
    async with upload_locks[callback.from_user.id]:
        if await state.get_state() is not None:
            await callback.answer(
                "Сначала заверши текущую операцию через /cancel.",
                show_alert=True,
            )
            return
        await state.set_state(AdminMessageTemplateState.waiting_for_text)
        await state.update_data(
            template_key=template_key,
            session_token=token,
        )
    await callback.answer()
    try:
        await callback.message.answer(
            info["content_html"],
            parse_mode="HTML",
        )
    except TelegramAPIError:
        async with upload_locks[callback.from_user.id]:
            data = await state.get_data()
            if data.get("session_token") == token:
                await state.clear()
        await callback.message.answer(
            "Не удалось показать текущий текст. Попробуй начать изменение "
            "ещё раз."
        )
        return
    await callback.message.answer(_message_template_edit_prompt(template))


@router.callback_query(F.data.startswith("mt:restore:"))
async def preview_message_template_restore(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    template_key = (callback.data or "").removeprefix("mt:restore:")
    template = await _message_template_definition(template_key)
    if template is None:
        await callback.answer("Этот текст больше недоступен.", show_alert=True)
        return

    token = uuid4().hex[:8]
    async with upload_locks[callback.from_user.id]:
        if await state.get_state() is not None:
            await callback.answer(
                "Сначала заверши текущую операцию через /cancel.",
                show_alert=True,
            )
            return
        await state.set_state(
            AdminMessageTemplateState.confirming_restore
        )
        await state.update_data(
            template_key=template_key,
            session_token=token,
        )

    await callback.answer()
    try:
        preview = await _render_message_template_preview(
            template_key,
            template["default"],
            getattr(callback, "bot", None),
        )
        await callback.message.answer(
            preview,
            parse_mode="HTML",
            reply_markup=message_template_restore_keyboard(
                template_key,
                token,
            ),
        )
    except (TelegramAPIError, ValueError) as error:
        async with upload_locks[callback.from_user.id]:
            data = await state.get_data()
            if data.get("session_token") == token:
                await state.clear()
        await callback.message.answer(
            "Не удалось показать стандартный текст. Сохранённая версия "
            "не изменена."
        )


@router.message(
    AdminMessageTemplateState.waiting_for_text,
    _is_not_service_command,
)
async def receive_message_template_text(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        await state.clear()
        return

    async with upload_locks[message.from_user.id]:
        if (
            await state.get_state()
            != AdminMessageTemplateState.waiting_for_text.state
        ):
            return
        initial_data = await state.get_data()
        template_key = initial_data.get("template_key")
        session_token = initial_data.get("session_token")

    if isinstance(message.text, str) and message.text.startswith("/"):
        await message.answer(
            "Отправь текст сообщения, а для выхода используй /cancel."
        )
        return
    if isinstance(message.text, str) and len(message.text) > MAX_TEMPLATE_LENGTH:
        await message.answer(
            f"Текст слишком длинный. Максимум — {MAX_TEMPLATE_LENGTH} символов."
        )
        return

    template = await _message_template_definition(template_key)
    if template is None:
        async with upload_locks[message.from_user.id]:
            current_data = await state.get_data()
            if (
                await state.get_state()
                == AdminMessageTemplateState.waiting_for_text.state
                and current_data.get("template_key") == template_key
                and current_data.get("session_token") == session_token
            ):
                await state.clear()
                await message.answer(
                    "Текст не найден. Начни изменение заново."
                )
        return
    try:
        content_html = message_to_html(message)
        protocol_names = await get_protocol_names()
        content_html = canonicalize_protocol_name_references(
            content_html,
            protocol_names,
        )
        validate_editable_template(
            template_key,
            content_html,
            protocol_names=protocol_names,
        )
        preview = await _render_message_template_preview(
            template_key,
            content_html,
            getattr(message, "bot", None),
        )
    except ValueError as error:
        error_text = str(error)
        if "пустым" in error_text:
            await message.answer("Текст не должен быть пустым.")
        elif "длинный" in error_text or "лимит" in error_text:
            await message.answer(
                "Итоговое сообщение слишком длинное. Сократи текст и "
                "отправь его ещё раз."
            )
        elif "редактируемую часть" in error_text:
            await message.answer(error_text)
        else:
            await message.answer(
                "Не удалось принять текст. Проверь оформление и ссылки, "
                "затем отправь сообщение ещё раз."
            )
        return

    token = uuid4().hex[:8]
    async with upload_locks[message.from_user.id]:
        current_data = await state.get_data()
        if (
            await state.get_state()
            != AdminMessageTemplateState.waiting_for_text.state
            or current_data.get("template_key") != template_key
            or current_data.get("session_token") != session_token
        ):
            return
        await state.update_data(
            template_key=template_key,
            candidate_html=content_html,
            session_token=token,
        )
        await state.set_state(AdminMessageTemplateState.reviewing_text)

    try:
        await message.answer(
            preview,
            parse_mode="HTML",
            reply_markup=message_template_review_keyboard(
                template_key,
                token,
            ),
        )
    except TelegramAPIError:
        async with upload_locks[message.from_user.id]:
            data = await state.get_data()
            if (
                await state.get_state()
                == AdminMessageTemplateState.reviewing_text.state
                and data.get("template_key") == template_key
                and data.get("session_token") == token
            ):
                await state.set_state(
                    AdminMessageTemplateState.waiting_for_text
                )
                await state.update_data(
                    candidate_html=None,
                    session_token=uuid4().hex[:8],
                )
        await message.answer(
            "Не удалось показать сообщение в таком оформлении. Текст не "
            "сохранён. Проверь выделения и ссылки, затем попробуй ещё раз."
        )


@router.callback_query(F.data.startswith("mt:save:"))
async def save_message_template(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, _, template_key, token = parts

    async with upload_locks[callback.from_user.id]:
        if not await _matches_template_session(
            callback,
            state,
            AdminMessageTemplateState.reviewing_text.state,
            template_key,
            token,
        ):
            return
        data = await state.get_data()
        content_html = data.get("candidate_html")
        try:
            validate_editable_template(template_key, content_html)
            await save_template(
                template_key,
                content_html,
                callback.from_user.id,
            )
        except ValueError as error:
            await callback.answer(str(error), show_alert=True)
            return
        except Exception:
            logging.exception(
                "Could not save message template %s for admin %s",
                template_key,
                callback.from_user.id,
            )
            await callback.answer(
                "Не удалось сохранить текст. Предыдущая версия не изменена.",
                show_alert=True,
            )
            return
        await state.clear()

    await callback.answer("Текст сохранён.")
    await _show_message_template_editor(callback.message, template_key)


@router.callback_query(F.data.startswith("mt:again:"))
async def edit_message_template_again(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, _, template_key, token = parts
    async with upload_locks[callback.from_user.id]:
        if not await _matches_template_session(
            callback,
            state,
            AdminMessageTemplateState.reviewing_text.state,
            template_key,
            token,
        ):
            return
        template = await _message_template_definition(template_key)
        if template is None:
            await callback.answer("Этот текст больше недоступен.", show_alert=True)
            await state.clear()
            return
        next_token = uuid4().hex[:8]
        await state.set_state(AdminMessageTemplateState.waiting_for_text)
        await state.update_data(
            candidate_html=None,
            session_token=next_token,
        )
    await callback.answer()
    await callback.message.answer(_message_template_edit_prompt(template))


@router.callback_query(F.data.startswith("mt:cancel:"))
async def cancel_message_template_edit(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, _, template_key, token = parts
    async with upload_locks[callback.from_user.id]:
        if not await _matches_template_session(
            callback,
            state,
            AdminMessageTemplateState.reviewing_text.state,
            template_key,
            token,
        ):
            return
        await state.clear()
    await callback.answer("Изменение отменено.")
    await callback.message.answer(
        "Изменение отменено. Сохранённая версия не изменена."
    )
    await _show_message_template_editor(callback.message, template_key)


@router.callback_query(F.data.startswith("mt:restore_confirm:"))
async def confirm_message_template_restore(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, _, template_key, token = parts
    async with upload_locks[callback.from_user.id]:
        if not await _matches_template_session(
            callback,
            state,
            AdminMessageTemplateState.confirming_restore.state,
            template_key,
            token,
        ):
            return
        try:
            await restore_default_template(
                template_key,
                callback.from_user.id,
            )
        except ValueError as error:
            await callback.answer(str(error), show_alert=True)
            return
        except Exception:
            logging.exception(
                "Could not restore message template %s for admin %s",
                template_key,
                callback.from_user.id,
            )
            await callback.answer(
                "Не удалось восстановить текст. Предыдущая версия не изменена.",
                show_alert=True,
            )
            return
        await state.clear()
    await callback.answer("Стандартный текст восстановлен.")
    await _show_message_template_editor(callback.message, template_key)


@router.callback_query(F.data.startswith("mt:restore_cancel:"))
async def cancel_message_template_restore(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, _, template_key, token = parts
    async with upload_locks[callback.from_user.id]:
        if not await _matches_template_session(
            callback,
            state,
            AdminMessageTemplateState.confirming_restore.state,
            template_key,
            token,
        ):
            return
        await state.clear()
    await callback.answer("Сброс отменён.")
    await callback.message.answer(
        "Сброс отменён. Сохранённая версия не изменена."
    )
    await _show_message_template_editor(callback.message, template_key)


@router.message(Command("status"))
async def status(message: types.Message):
    if not is_admin_private(message):
        return

    file_data = load_file()
    if file_data:
        await message.answer(
            f"✅ Файл загружен\nТип: {file_data['file_type']}"
        )
    else:
        await message.answer("❌ Файл не загружен")


@router.message(Command("cancel"))
async def cancel_admin_operation(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        return

    async with upload_locks[message.from_user.id]:
        current_state = await state.get_state()
        data = await state.get_data()
        active_states = {
            AdminProtocolState.waiting_for_materials.state,
            AdminProtocolState.waiting_for_price.state,
            AdminProtocolState.waiting_for_name.state,
            AdminProtocolState.confirming_name.state,
            AdminUploadState.waiting_for_file.state,
            AdminMessageTemplateState.waiting_for_text.state,
            AdminMessageTemplateState.reviewing_text.state,
            AdminMessageTemplateState.confirming_restore.state,
        }
        if current_state not in active_states:
            await message.answer("Сейчас нет активной операции.")
            return
        await state.clear()

    await message.answer(
        "Операция отменена. Сохранённые данные не изменены."
    )
    code = data.get("protocol_code")
    if (
        current_state in {
            AdminProtocolState.waiting_for_materials.state,
            AdminProtocolState.waiting_for_price.state,
            AdminProtocolState.waiting_for_name.state,
            AdminProtocolState.confirming_name.state,
        }
        and code in PROTOCOL_CODES
    ):
        await _show_protocol(message, code)
    elif current_state == AdminUploadState.waiting_for_file.state:
        await _show_guide_menu(message)
    elif current_state in {
        AdminMessageTemplateState.waiting_for_text.state,
        AdminMessageTemplateState.reviewing_text.state,
        AdminMessageTemplateState.confirming_restore.state,
    }:
        template_key = data.get("template_key")
        if await _message_template_definition(template_key) is not None:
            await _show_message_template_editor(message, template_key)


@router.callback_query(F.data == "admin_back")
async def admin_back(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
    await callback.answer()
    await _show_protocol_menu(callback.message)


@router.callback_query(F.data == "admin_guide")
async def admin_guide(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
    await callback.answer()
    await _show_guide_menu(callback.message)


@router.callback_query(F.data.startswith("admin_protocol:"))
async def admin_protocol(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    code = _parse_protocol_code(callback.data, "admin_protocol:")
    if code is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
    await callback.answer()
    await _show_protocol(callback.message, code)


@router.callback_query(F.data.startswith("admin_protocol_name:"))
async def start_protocol_name(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    code = _parse_protocol_code(
        callback.data,
        "admin_protocol_name:",
    )
    if code is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return
    protocol = await get_protocol(code)
    if protocol is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return

    session_id = uuid4().hex[:12]
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        if await state.get_state() is not None:
            await callback.answer(
                "Сначала заверши текущую операцию через /cancel.",
                show_alert=True,
            )
            return
        await state.set_state(AdminProtocolState.waiting_for_name)
        await state.update_data(
            protocol_code=code,
            name_session_id=session_id,
        )

    await callback.answer()
    await callback.message.answer(
        f"Текущее название: {protocol['name']}\n\n"
        "Отправь новое название одним сообщением (от 1 до 50 символов). "
        "Переносы строк и управляющие символы не допускаются. "
        "Для отмены используй /cancel."
    )


@router.message(
    AdminProtocolState.waiting_for_name,
    _is_not_service_command,
)
async def receive_protocol_name(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        await state.clear()
        return
    async with upload_locks[message.from_user.id]:
        if (
            await state.get_state()
            != AdminProtocolState.waiting_for_name.state
        ):
            return
        data = await state.get_data()
        code = data.get("protocol_code")
        session_id = data.get("name_session_id")
    if code not in PROTOCOL_CODES or not session_id:
        async with upload_locks[message.from_user.id]:
            await state.clear()
        await message.answer("Не удалось открыть изменение названия.")
        return

    try:
        name = validate_protocol_name(message.text or "")
    except ValueError as error:
        await message.answer(str(error))
        return

    names = await get_protocol_names()
    if any(
        existing_code != code
        and existing_name.casefold() == name.casefold()
        for existing_code, existing_name in names.items()
    ):
        await message.answer("У товаров должны быть разные названия.")
        return

    async with upload_locks[message.from_user.id]:
        current_data = await state.get_data()
        if (
            await state.get_state()
            != AdminProtocolState.waiting_for_name.state
            or current_data.get("protocol_code") != code
            or current_data.get("name_session_id") != session_id
        ):
            return
        await state.set_state(AdminProtocolState.confirming_name)
        await state.update_data(candidate_protocol_name=name)

    await message.answer(
        f"Новое название:\n{name}\n\nСохранить?",
        reply_markup=protocol_name_confirmation_keyboard(code, session_id),
    )


@router.callback_query(F.data.startswith("admin_protocol_name_save:"))
async def save_protocol_name(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, code, session_id = parts
    if code not in PROTOCOL_CODES:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return

    async with upload_locks[callback.from_user.id]:
        data = await state.get_data()
        if (
            await state.get_state()
            != AdminProtocolState.confirming_name.state
            or data.get("protocol_code") != code
            or data.get("name_session_id") != session_id
        ):
            await callback.answer("Эта кнопка устарела.", show_alert=True)
            return
        name = data.get("candidate_protocol_name")
        try:
            await set_protocol_name(code, name)
        except ValueError as error:
            await callback.answer(str(error), show_alert=True)
            return
        except Exception:
            logging.exception(
                "Could not save protocol name for admin %s / %s",
                callback.from_user.id,
                code,
            )
            await callback.answer(
                "Не удалось сохранить название. Предыдущее название не изменено.",
                show_alert=True,
            )
            return
        await state.clear()

    await callback.answer("Название сохранено.")
    await _show_protocol(callback.message, code)


@router.callback_query(F.data.startswith("admin_protocol_name_cancel:"))
async def cancel_protocol_name(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 3:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    _, code, session_id = parts
    if code not in PROTOCOL_CODES:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return

    async with upload_locks[callback.from_user.id]:
        data = await state.get_data()
        if (
            await state.get_state()
            != AdminProtocolState.confirming_name.state
            or data.get("protocol_code") != code
            or data.get("name_session_id") != session_id
        ):
            await callback.answer("Эта кнопка устарела.", show_alert=True)
            return
        await state.clear()
    await callback.answer("Изменение отменено.")
    await _show_protocol(callback.message, code)


@router.callback_query(F.data.startswith("admin_protocol_upload:"))
async def start_protocol_upload(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    code = _parse_protocol_code(
        callback.data,
        "admin_protocol_upload:",
    )
    if code is None or code == "all":
        await callback.answer("Для комплекта загрузка отдельно недоступна.", show_alert=True)
        return

    upload_id = uuid4().hex[:12]
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
        await state.set_state(AdminProtocolState.waiting_for_materials)
        await state.update_data(
            protocol_code=code,
            upload_id=upload_id,
            materials=[],
            media_group_last_seen={},
        )
    await callback.answer()
    protocol_name = await get_protocol_name(code)
    await callback.message.answer(
        f"Отправь материалы протокола «{protocol_name}».\n"
        "Можно загрузить несколько файлов или сообщений.\n"
        "После загрузки нажми «Сохранить материалы».",
        reply_markup=protocol_upload_keyboard(code, upload_id),
    )


@router.message(
    AdminProtocolState.waiting_for_materials,
    _is_not_service_command,
)
async def upload_protocol_material(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        await state.clear()
        return

    if not await _is_not_service_command(message):
        return

    material = extract_material(message)
    if material is None:
        await message.answer("Этот тип материала не поддерживается.")
        return

    async with upload_locks[message.from_user.id]:
        if (
            await state.get_state()
            != AdminProtocolState.waiting_for_materials.state
        ):
            return
        data = await state.get_data()
        upload_id = data.get("upload_id")
        code = data.get("protocol_code")
        if not upload_id or code not in INDIVIDUAL_PROTOCOL_CODES:
            await state.clear()
            return

        materials = list(data.get("materials", []))
        if any(
            item.get("_source_message_id") == message.message_id
            for item in materials
        ):
            return
        material["_source_message_id"] = message.message_id
        materials.append(material)

        group_times = dict(data.get("media_group_last_seen", {}))
        if message.media_group_id:
            group_times[str(message.media_group_id)] = time.monotonic()
        await state.update_data(
            materials=materials,
            media_group_last_seen=group_times,
        )

    await message.answer(f"✅ Материал добавлен. Всего: {len(materials)}.")


async def _save_upload_after_album_settles(
    callback: types.CallbackQuery,
    state: FSMContext,
    code: str,
    upload_id: str,
) -> None:
    user_id = callback.from_user.id
    deadline = time.monotonic() + ALBUM_MAX_WAIT_SECONDS

    while True:
        await asyncio.sleep(0.2)
        save_error = False
        materials = []
        async with upload_locks[user_id]:
            data = await state.get_data()
            if (
                data.get("protocol_code") != code
                or data.get("upload_id") != upload_id
                or await state.get_state()
                != AdminProtocolState.waiting_for_materials.state
            ):
                return

            most_recent_group = max(
                data.get("media_group_last_seen", {}).values(),
                default=0,
            )
            group_is_settling = (
                time.monotonic() - most_recent_group < ALBUM_QUIET_SECONDS
            )
            if group_is_settling:
                if time.monotonic() < deadline:
                    continue
                await callback.message.answer(
                    "Обработка материалов ещё не завершена. "
                    "Дождись окончания альбома и нажми "
                    "«Сохранить материалы» ещё раз."
                )
                return

            materials = ordered_upload_materials(
                data.get("materials", [])
            )
            if not materials:
                await callback.message.answer(
                    "Сначала загрузи материалы протокола."
                )
                return

            try:
                await replace_protocol_materials(code, materials)
            except Exception:
                logging.exception(
                    "Could not replace materials for protocol %s",
                    code,
                )
                save_error = True
            else:
                await state.clear()

        if save_error:
            await callback.message.answer(
                "Не удалось сохранить материалы. "
                "Предыдущий набор оставлен без изменений. "
                "Можно попробовать ещё раз."
            )
            return
        break

    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    protocol_name = await get_protocol_name(code)
    await callback.message.answer(
        f"✅ Материалы протокола «{protocol_name}» сохранены.\n"
        f"Количество материалов: {len(materials)}"
    )
    await _show_protocol(callback.message, code)


@router.callback_query(
    AdminProtocolState.waiting_for_materials,
    F.data.startswith("admin_protocol_save:"),
)
async def save_protocol_materials(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    data = await state.get_data()
    parsed = await _matches_upload_session(
        callback,
        state,
        data,
        "admin_protocol_save",
    )
    if parsed is None:
        return
    code, upload_id = parsed

    async with upload_locks[callback.from_user.id]:
        existing_task = upload_save_tasks.get(upload_id)
        if existing_task is not None and not existing_task.done():
            await callback.answer("Сохранение уже выполняется.", show_alert=True)
            return
        task = asyncio.create_task(
            _save_upload_after_album_settles(
                callback,
                state,
                code,
                upload_id,
            )
        )
        upload_save_tasks[upload_id] = task

    def finish_save(finished_task: asyncio.Task):
        if upload_save_tasks.get(upload_id) is finished_task:
            upload_save_tasks.pop(upload_id, None)
        if finished_task.cancelled():
            return
        error = finished_task.exception()
        if error is not None:
            logging.error(
                "Protocol material save task failed: %s",
                type(error).__name__,
            )

    task.add_done_callback(finish_save)
    await callback.answer("Сохраняю материалы…")


@router.callback_query(
    AdminProtocolState.waiting_for_materials,
    F.data.startswith("admin_protocol_cancel_upload:"),
)
async def cancel_protocol_upload(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    data = await state.get_data()
    parsed = await _matches_upload_session(
        callback,
        state,
        data,
        "admin_protocol_cancel_upload",
    )
    if parsed is None:
        return
    code, upload_id = parsed

    async with upload_locks[callback.from_user.id]:
        latest_data = await state.get_data()
        if latest_data.get("upload_id") != upload_id:
            await callback.answer("Эта кнопка устарела.", show_alert=True)
            return
        await state.clear()

    await callback.answer("Загрузка отменена.")
    with suppress(TelegramBadRequest):
        await callback.message.edit_reply_markup(reply_markup=None)
    await _show_protocol(callback.message, code)


@router.callback_query(F.data.startswith("admin_protocol_price:"))
async def start_protocol_price(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    code = _parse_protocol_code(
        callback.data,
        "admin_protocol_price:",
    )
    if code is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return

    protocol = await get_protocol(code)
    if protocol is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return
    price_id = uuid4().hex[:12]
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
        await state.set_state(AdminProtocolState.waiting_for_price)
        await state.update_data(
            protocol_code=code,
            price_id=price_id,
        )
    await callback.answer()
    await callback.message.answer(
        f"Введите стоимость Протоколыа «{protocol['name']}» в рублях.\n"
        f"Текущая цена: {_admin_price(protocol['price_rub'])}",
        reply_markup=protocol_price_cancel_keyboard(price_id),
    )


@router.message(AdminProtocolState.waiting_for_price)
async def save_protocol_price(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        await state.clear()
        return

    async with upload_locks[message.from_user.id]:
        if (
            await state.get_state()
            != AdminProtocolState.waiting_for_price.state
        ):
            return
        data = await state.get_data()
        code = data.get("protocol_code")
        if code not in PROTOCOL_CODES:
            await state.clear()
            return

        raw_price = (message.text or "").strip()
        if (
            not raw_price.isascii()
            or not re.fullmatch(r"[0-9]+", raw_price)
        ):
            await message.answer(
                "Введите целое положительное число рублей, например: 1590"
            )
            return
        price = int(raw_price)
        if price <= 0 or price > MAX_SQLITE_INTEGER:
            await message.answer(
                "Цена должна быть положительным целым числом рублей."
            )
            return

        try:
            await set_protocol_price(code, price)
        except (ValueError, OverflowError):
            await message.answer(
                "Не удалось сохранить эту цену. "
                "Проверь значение и попробуй снова."
            )
            return
        except Exception:
            logging.exception("Could not save price for protocol %s", code)
            await message.answer(
                "Не удалось сохранить цену. Предыдущая цена не изменена."
            )
            return

        await state.clear()

    protocol = await get_protocol(code)
    await message.answer(
        f"✅ Цена протокола «{protocol['name']}» обновлена: "
        f"{format_protocol_price(price)}"
    )
    await _show_protocol(message, code)


@router.callback_query(F.data.startswith("admin_protocol_cancel_price:"))
async def cancel_protocol_price(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        data = await state.get_data()
        parts = (callback.data or "").split(":", 1)
        if (
            len(parts) != 2
            or parts[0] != "admin_protocol_cancel_price"
            or await state.get_state()
            != AdminProtocolState.waiting_for_price.state
            or parts[1] != data.get("price_id")
        ):
            await callback.answer("Эта кнопка устарела.", show_alert=True)
            return

        await callback.answer("Изменение цены отменено.")
        await state.clear()
        code = data.get("protocol_code")
    if code in PROTOCOL_CODES:
        await _show_protocol(callback.message, code)


@router.callback_query(F.data.startswith("admin_protocol_preview:"))
async def preview_protocol(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    code = _parse_protocol_code(
        callback.data,
        "admin_protocol_preview:",
    )
    if code is None:
        await callback.answer("Неизвестный протокол.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
    await callback.answer()

    if code == "all":
        materials_by_protocol = {
            protocol_code: await get_protocol_materials(protocol_code)
            for protocol_code in INDIVIDUAL_PROTOCOL_CODES
        }
        if any(not items for items in materials_by_protocol.values()):
            await callback.message.answer(
                "Для предпросмотра комплекта нужны материалы всех трёх "
                "протоколов.",
                reply_markup=protocol_admin_keyboard(code),
            )
            return
        materials_by_protocol, delivery_items = await resolve_bundle_materials(
            callback.bot,
            materials_by_protocol,
            INDIVIDUAL_PROTOCOL_CODES,
        )
        for protocol_code, protocol_materials in materials_by_protocol.items():
            try:
                await persist_material_file_identities(
                    protocol_code,
                    protocol_materials,
                )
            except Exception:
                logging.exception(
                    "Could not persist file identities for protocol %s "
                    "during bundle preview",
                    protocol_code,
                )
        materials = [
            item["material"]
            for item in delivery_items
            if isinstance(item, dict)
            and isinstance(item.get("material"), dict)
        ]
    else:
        materials = await get_protocol_materials(code)

    if not materials:
        protocol_name = await get_protocol_name(code)
        await callback.message.answer(
            f"В протоколе «{protocol_name}» пока нет материалов.",
            reply_markup=protocol_admin_keyboard(code),
        )
        return

    protocol_name = await get_protocol_name(code)
    await callback.message.answer(f"👁 Предпросмотр: {protocol_name}")
    failed_count = 0
    for index, material in enumerate(materials, start=1):
        try:
            await send_material(
                callback.bot,
                callback.from_user.id,
                material,
            )
        except Exception as error:
            failed_count += 1
            logging.warning(
                "Protocol preview item %s failed for %s (%s)",
                index,
                code,
                type(error).__name__,
            )

    ending = "Предпросмотр завершён."
    if failed_count:
        ending += f" Не удалось отправить материалов: {failed_count}."
    await callback.message.answer(
        ending,
        reply_markup=protocol_admin_keyboard(code),
    )


@router.callback_query(
    F.data.startswith("admin_protocol_save:")
    | F.data.startswith("admin_protocol_cancel_upload:")
    | F.data.startswith("admin_protocol_cancel_price:")
)
async def stale_protocol_button(callback: types.CallbackQuery):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    await callback.answer("Эта кнопка устарела.", show_alert=True)


@router.callback_query(F.data == "admin_upload")
async def admin_upload(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if await _reject_active_message_template_session(callback, state):
            return
        await state.clear()
        await state.set_state(AdminUploadState.waiting_for_file)
    await callback.answer()
    await callback.message.answer(
        "📤 Отправь файл гайда.",
        reply_markup=guide_upload_cancel_keyboard(),
    )


@router.callback_query(F.data == "admin_upload_cancel")
async def cancel_guide_upload(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    async with upload_locks[callback.from_user.id]:
        if (
            await state.get_state()
            != AdminUploadState.waiting_for_file.state
        ):
            await callback.answer("Эта кнопка устарела.", show_alert=True)
            return
        await callback.answer("Загрузка отменена.")
        await state.clear()
    await _show_guide_menu(callback.message)


@router.message(AdminUploadState.waiting_for_file)
async def handle_admin_file(
    message: types.Message,
    state: FSMContext,
):
    if not is_admin_private(message):
        await state.clear()
        return

    async with upload_locks[message.from_user.id]:
        if (
            await state.get_state()
            != AdminUploadState.waiting_for_file.state
        ):
            return
        if message.document:
            file_id, file_type = message.document.file_id, "document"
        elif message.video:
            file_id, file_type = message.video.file_id, "video"
        elif message.audio:
            file_id, file_type = message.audio.file_id, "audio"
        elif message.photo:
            file_id, file_type = message.photo[-1].file_id, "photo"
        else:
            await message.answer("Отправь документ, видео, фото или аудио.")
            return

        bot_id = getattr(message.bot, "id", None)
        if type(bot_id) is not int or bot_id <= 0:
            await message.answer(
                "Не удалось определить бота. Предыдущий файл не изменён."
            )
            return
        try:
            await asyncio.to_thread(
                save_file,
                file_id,
                file_type,
                bot_id,
            )
        except Exception:
            logging.exception("Could not save the newly uploaded free guide")
            await message.answer(
                "Не удалось сохранить гайд. Предыдущий файл не изменён."
            )
            return

        await state.clear()

    await message.answer("✅ Файл гайда обновлён.")
    await _show_guide_menu(message)


async def cancel_admin_background_tasks() -> None:
    tasks = list(upload_save_tasks.values())
    upload_save_tasks.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
