"""Russian-language administration for private-channel subscriptions."""

from html import escape

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from config import ADMINS
from keyboards_private import (
    confirm_tariff_delete_keyboard,
    format_rubles,
    private_admin_keyboard,
    private_admin_list_keyboard,
    private_photo_keyboard,
    private_tariff_editor_keyboard,
    private_tariffs_keyboard,
)
from service import private_storage
from service.states import PrivateAdminState


router = Router()
EDITABLE_FIELDS = {
    "name_ru": "Название на русском",
    "name_en": "Название на английском",
    "price_rub": "Стоимость в рублях",
    "price_crypto": "Стоимость в криптовалюте",
    "term": "Тип и длительность доступа",
    "sort_order": "Порядок отображения",
}
STATUS_NAMES = {
    "active": "Активна",
    "expired": "Истекла",
    "expiring": "Завершается",
}
PAYMENT_STATUS_NAMES = {
    "creating": "Создаётся",
    "pending": "Ожидает оплаты",
    "waiting_for_capture": "Ожидает подтверждения",
    "paid": "Оплачен",
    "canceled": "Отменён",
    "failed": "Не прошёл",
    "review": "Требует проверки",
    "receipt_ready": "Чек получен, активация ожидается",
}
PAYMENT_NOTIFICATION_STATUS_NAMES = {
    "pending": "Ожидает отправки",
    "sending": "Отправляется",
    "sent": "Отправлено",
    "failed": "Ошибка доставки",
    "uncertain": "Результат неизвестен",
}
CRYPTO_NOTIFICATION_STATUS_NAMES = {
    "pending": "ожидает отправки",
    "sending": "отправляется",
    "sent": "отправлено",
    "failed": "ошибка доставки",
    "uncertain": "результат неизвестен",
}
ADMIN_LIST_PAGE_SIZE = 20


class _MultipleCustomEmojiError(ValueError):
    pass


def _parse_tariff_term(value: str) -> tuple[int | None, bool] | None:
    normalized = value.strip().casefold()
    if normalized in {"бессрочно", "lifetime", "forever"}:
        return None, True
    for days in (30, 90):
        if normalized in {
            str(days),
            f"{days} дней",
            f"{days} days",
        }:
            return days, False
    return None


def _utf16_index(value: str, offset: int) -> int | None:
    if offset < 0:
        return None
    units = 0
    for index, character in enumerate(value):
        if units == offset:
            return index
        units += 2 if ord(character) > 0xFFFF else 1
        if units > offset:
            return None
    return len(value) if units == offset else None


def _message_lines_with_offsets(value: str) -> list[tuple[str, int]]:
    lines: list[tuple[str, int]] = []
    offset = 0
    for raw_line in value.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        lines.append((line, offset))
        offset += _utf16_length(raw_line)
    if not lines and not value:
        return [("", 0)]
    return lines


def _extract_custom_emoji(
    value: str,
    entities: list[types.MessageEntity] | None,
    *,
    text_offset: int = 0,
) -> tuple[str, str | None]:
    line_end = text_offset + _utf16_length(value)
    matches = []
    for entity in entities or []:
        if getattr(entity, "type", None) != "custom_emoji":
            continue
        offset = getattr(entity, "offset", None)
        length = getattr(entity, "length", None)
        if (
            not isinstance(offset, int)
            or not isinstance(length, int)
            or length <= 0
            or offset < text_offset
            or offset + length > line_end
        ):
            continue
        matches.append((entity, offset, length))

    if len(matches) > 1:
        raise _MultipleCustomEmojiError(
            "В названии можно оставить только один кастомный эмодзи."
        )
    if not matches:
        return value.strip(), None

    entity, offset, length = matches[0]
    custom_emoji_id = getattr(entity, "custom_emoji_id", None)
    if not custom_emoji_id:
        raise ValueError(
            "Не удалось определить кастомный эмодзи. Отправь название ещё раз."
        )
    start = _utf16_index(value, offset - text_offset)
    end = _utf16_index(value, offset + length - text_offset)
    if start is None or end is None or start >= end:
        raise ValueError(
            "Не удалось прочитать кастомный эмодзи. Отправь название ещё раз."
        )
    left = value[:start]
    right = value[end:]
    if left and right and left[-1] in " \t" and right[0] in " \t":
        left = left.rstrip(" \t")
        right = right.lstrip(" \t")
        cleaned = f"{left} {right}"
    else:
        cleaned = f"{left}{right}"
    return cleaned.strip(), str(custom_emoji_id)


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


async def _show_home(message: types.Message) -> None:
    await message.answer(
        "Панель администратора",
        reply_markup=private_admin_keyboard(),
    )


async def _show_tariffs(message: types.Message) -> None:
    tariffs = await private_storage.list_tariffs()
    if not tariffs:
        text = "Тарифов пока нет."
    else:
        text = "Тарифы (✅ включён, ⏸ отключён):"
    await message.answer(text, reply_markup=private_tariffs_keyboard(tariffs))


async def _show_tariff(message: types.Message, tariff_id: int) -> None:
    tariff = await private_storage.get_tariff(tariff_id)
    if tariff is None:
        await message.answer("Тариф не найден.")
        return
    status = "Включён" if tariff["is_active"] else "Отключён"
    duration = (
        "Бессрочно"
        if tariff["is_lifetime"]
        else f"{tariff['duration_days']} дн."
    )
    price = (
        format_rubles(tariff["price_rub"])
        if tariff["price_rub"] is not None
        else "Не задана"
    )
    await message.answer(
        f"<b>{escape(tariff['name_ru'])}</b>\n"
        f"Название EN: {escape(tariff['name_en'])}\n"
        f"Стоимость: {price}\n"
        f"Криптовалюта: {escape(tariff.get('price_crypto') or 'Не задана')}\n"
        f"Доступ: {duration}\n"
        f"Порядок: {tariff['sort_order']}\n"
        f"Статус: {status}",
        parse_mode="HTML",
        reply_markup=private_tariff_editor_keyboard(tariff),
    )


@router.message(Command("admin"))
async def admin_panel(message: types.Message, state: FSMContext) -> None:
    if not is_admin_private(message):
        return
    await state.clear()
    await _show_home(message)


@router.message(Command("cancel"))
async def cancel_operation(message: types.Message, state: FSMContext) -> None:
    if not is_admin_private(message):
        return
    if await state.get_state() is None:
        await message.answer("Сейчас нет активной операции.")
        return
    await state.clear()
    await message.answer("Операция отменена. Данные не изменены.")
    await _show_home(message)


@router.callback_query(F.data == "private_admin:home")
async def admin_home(callback: types.CallbackQuery, state: FSMContext) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await _show_home(callback.message)


@router.callback_query(F.data == "private_admin:tariffs")
async def tariffs_menu(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    await state.clear()
    await callback.answer()
    await _show_tariffs(callback.message)


@router.callback_query(F.data == "private_admin:tariff_add")
async def add_tariff_start(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if await state.get_state() is not None:
        await callback.answer("Сначала заверши текущую операцию.", show_alert=True)
        return
    await state.set_state(PrivateAdminState.waiting_for_tariff)
    await callback.answer()
    await callback.message.answer(
        "Отправь четыре строки:\n"
        "1. Название на русском\n"
        "2. Название на английском\n"
        "3. Стоимость в рублях (целое число)\n"
        "4. 30 дней, 90 дней или «Бессрочно»\n\n"
        "Новый тариф будет включён и добавлен в конец списка. "
        "Для отмены отправь /cancel."
    )


@router.message(PrivateAdminState.waiting_for_tariff)
async def add_tariff_receive(
    message: types.Message,
    state: FSMContext,
) -> None:
    if not is_admin_private(message):
        await state.clear()
        return
    line_values = _message_lines_with_offsets(message.text or "")
    values = [line for line, _ in line_values]
    if len(values) != 4:
        await message.answer(
            "Нужно отправить ровно четыре строки: RU, EN, цена в рублях, "
            "срок (30, 90 или «Бессрочно»)."
        )
        return
    try:
        name_ru, custom_emoji_id_ru = _extract_custom_emoji(
            values[0],
            message.entities,
            text_offset=line_values[0][1],
        )
        name_en, custom_emoji_id_en = _extract_custom_emoji(
            values[1],
            message.entities,
            text_offset=line_values[1][1],
        )
    except _MultipleCustomEmojiError:
        await message.answer(
            "В каждом названии можно оставить только один кастомный эмодзи. "
            "Отправь данные ещё раз."
        )
        return
    except ValueError as error:
        await message.answer(f"Некорректное название: {escape(str(error))}")
        return
    try:
        price = int(values[2].strip())
    except ValueError:
        await message.answer("Стоимость должна быть целым числом.")
        return
    term = _parse_tariff_term(values[3])
    if term is None:
        await message.answer(
            "Срок должен быть 30, 90 дней или «Бессрочно»."
        )
        return
    days, is_lifetime = term
    try:
        tariff = await private_storage.create_tariff(
            name_ru,
            name_en,
            price,
            days,
            is_lifetime=is_lifetime,
            custom_emoji_id_ru=custom_emoji_id_ru,
            custom_emoji_id_en=custom_emoji_id_en,
        )
    except (ValueError, OverflowError) as error:
        await message.answer(
            f"Не удалось создать тариф: {escape(str(error))}\n"
            "Проверь названия и стоимость."
        )
        return
    await state.clear()
    await message.answer("Тариф создан.")
    await _show_tariff(message, tariff["tariff_id"])


@router.callback_query(F.data.startswith("private_admin:tariff:"))
async def open_tariff(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    try:
        tariff_id = int((callback.data or "").rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный тариф.", show_alert=True)
        return
    await callback.answer()
    await _show_tariff(callback.message, tariff_id)


@router.callback_query(F.data.startswith("private_admin:edit:"))
async def edit_tariff_start(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    if len(parts) != 4:
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    try:
        tariff_id = int(parts[2])
    except ValueError:
        await callback.answer("Некорректный тариф.", show_alert=True)
        return
    field = parts[3]
    tariff = await private_storage.get_tariff(tariff_id)
    if tariff is None or field not in EDITABLE_FIELDS:
        await callback.answer("Тариф или поле не найдены.", show_alert=True)
        return
    if await state.get_state() is not None:
        await callback.answer("Сначала заверши текущую операцию.", show_alert=True)
        return
    await state.set_state(PrivateAdminState.waiting_for_tariff_field)
    await state.update_data(tariff_id=tariff_id, field=field)
    await callback.answer()
    prompt = (
        "Отправь 30, 90 или «Бессрочно»."
        if field == "term"
        else f"Отправь новое значение для поля «{EDITABLE_FIELDS[field]}»."
    )
    await callback.message.answer(
        f"{prompt}\nДля отмены отправь /cancel."
    )


@router.message(PrivateAdminState.waiting_for_tariff_field)
async def edit_tariff_receive(
    message: types.Message,
    state: FSMContext,
) -> None:
    if not is_admin_private(message):
        await state.clear()
        return
    data = await state.get_data()
    field = data.get("field")
    tariff_id = data.get("tariff_id")
    if field not in EDITABLE_FIELDS or not isinstance(tariff_id, int):
        await state.clear()
        await message.answer("Сессия изменения устарела. Открой тариф заново.")
        return
    raw_text = message.text or ""
    try:
        if field == "term":
            term = _parse_tariff_term(raw_text.strip())
            if term is None:
                await message.answer(
                    "Срок должен быть 30, 90 дней или «Бессрочно»."
                )
                return
            days, is_lifetime = term
            if is_lifetime:
                changed = await private_storage.update_tariff_term(
                    tariff_id,
                    None,
                    is_lifetime=True,
                )
            else:
                changed = await private_storage.update_tariff_term(
                    tariff_id,
                    days,
                    is_lifetime=False,
                )
        else:
            if field in {"price_rub", "sort_order"}:
                try:
                    value = int(raw_text.strip())
                except ValueError:
                    await message.answer(
                        "Для этого поля нужно отправить целое число."
                    )
                    return
                custom_emoji_id = None
            elif field in {"name_ru", "name_en"}:
                value, custom_emoji_id = _extract_custom_emoji(
                    raw_text,
                    message.entities,
                )
            else:
                value = raw_text.strip()
                custom_emoji_id = None
            if field in {"name_ru", "name_en"}:
                changed = await private_storage.update_tariff(
                    tariff_id,
                    field,
                    value,
                    custom_emoji_id=custom_emoji_id,
                )
            else:
                changed = await private_storage.update_tariff(
                    tariff_id,
                    field,
                    value,
                )
    except _MultipleCustomEmojiError:
        await message.answer(
            "В названии можно оставить только один кастомный эмодзи. "
            "Отправь значение ещё раз."
        )
        return
    except (ValueError, OverflowError) as error:
        await message.answer(
            f"Некорректное значение: {escape(str(error))}. Отправь другое."
        )
        return
    await state.clear()
    if not changed:
        await message.answer("Тариф не найден.")
        return
    await message.answer("Изменение сохранено.")
    await _show_tariff(message, tariff_id)


@router.callback_query(F.data.startswith("private_admin:toggle:"))
async def toggle_tariff(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    try:
        tariff_id = int((callback.data or "").rsplit(":", 1)[1])
        tariff = await private_storage.get_tariff(tariff_id)
    except ValueError:
        tariff = None
    if tariff is None:
        await callback.answer("Тариф не найден.", show_alert=True)
        return
    await private_storage.set_tariff_active(
        tariff_id,
        not tariff["is_active"],
    )
    await callback.answer("Статус тарифа изменён.")
    await _show_tariff(callback.message, tariff_id)


@router.callback_query(F.data.startswith("private_admin:move:"))
async def move_tariff(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    parts = (callback.data or "").split(":")
    try:
        tariff_id = int(parts[2])
        direction = int(parts[3])
        changed = await private_storage.move_tariff(tariff_id, direction)
    except (IndexError, ValueError):
        await callback.answer("Некорректная кнопка.", show_alert=True)
        return
    await callback.answer(
        "Порядок изменён." if changed else "Дальше переместить нельзя."
    )
    await _show_tariff(callback.message, tariff_id)


@router.callback_query(F.data.startswith("private_admin:delete:"))
async def delete_tariff_prompt(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    try:
        tariff_id = int((callback.data or "").rsplit(":", 1)[1])
        tariff = await private_storage.get_tariff(tariff_id)
    except ValueError:
        tariff = None
    if tariff is None:
        await callback.answer("Тариф не найден.", show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(
        "Удалить тариф «"
        f"{escape(tariff['name_ru'])}»? История заказов и платежей "
        "сохранится.",
        parse_mode="HTML",
        reply_markup=confirm_tariff_delete_keyboard(tariff_id),
    )


@router.callback_query(F.data.startswith("private_admin:delete_confirm:"))
async def delete_tariff_confirm(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    try:
        tariff_id = int((callback.data or "").rsplit(":", 1)[1])
    except ValueError:
        await callback.answer("Некорректный тариф.", show_alert=True)
        return
    deleted = await private_storage.delete_tariff(tariff_id)
    await callback.answer("Тариф удалён." if deleted else "Тариф не найден.")
    await _show_tariffs(callback.message)


@router.callback_query(F.data == "private_admin:photo")
async def photo_menu(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    photo_id = await private_storage.get_setting("welcome_photo_file_id")
    await callback.answer()
    await callback.message.answer(
        "Фото приветственного экрана: "
        + ("загружено." if photo_id else "не загружено."),
        reply_markup=private_photo_keyboard(bool(photo_id)),
    )


@router.callback_query(F.data == "private_admin:photo_upload")
async def photo_upload_start(
    callback: types.CallbackQuery,
    state: FSMContext,
) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    if await state.get_state() is not None:
        await callback.answer(
            "Сначала заверши текущую операцию через /cancel.",
            show_alert=True,
        )
        return
    await state.set_state(PrivateAdminState.waiting_for_photo)
    await callback.answer()
    await callback.message.answer(
        "Отправь фотографию. Она заменит текущую. Для отмены — /cancel."
    )


@router.message(PrivateAdminState.waiting_for_photo)
async def photo_upload_receive(
    message: types.Message,
    state: FSMContext,
) -> None:
    if not is_admin_private(message):
        await state.clear()
        return
    if not message.photo:
        await message.answer("Нужно отправить фотографию.")
        return
    await private_storage.set_setting(
        "welcome_photo_file_id",
        message.photo[-1].file_id,
    )
    await state.clear()
    await message.answer("Фото приветственного экрана сохранено.")
    photo_id = await private_storage.get_setting("welcome_photo_file_id")
    await message.answer(
        "Фото приветственного экрана: загружено.",
        reply_markup=private_photo_keyboard(bool(photo_id)),
    )


@router.callback_query(F.data == "private_admin:photo_clear")
async def photo_clear(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    await private_storage.set_setting("welcome_photo_file_id", "")
    await callback.answer("Фото удалено.")
    await callback.message.answer(
        "Фото приветственного экрана удалено.",
        reply_markup=private_photo_keyboard(False),
    )


def _person_label(row: dict) -> str:
    username = row.get("username")
    name = row.get("display_name") or "Без имени"
    return f"@{username} ({row['user_id']})" if username else (
        f"{name} ({row['user_id']})"
    )


def _utf16_length(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


async def _send_blocks(
    message: types.Message,
    title: str,
    blocks: list[str],
) -> None:
    current = title
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if current and _utf16_length(candidate) > 3600:
            await message.answer(current)
            current = block
        else:
            current = candidate
    if current:
        await message.answer(current)


@router.callback_query(F.data.startswith("private_admin:subscriptions:"))
@router.callback_query(F.data == "private_admin:subscriptions")
async def subscriptions_list(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    page = _list_page(callback.data, "subscriptions")
    rows = await private_storage.list_subscriptions(
        ADMIN_LIST_PAGE_SIZE + 1,
        page * ADMIN_LIST_PAGE_SIZE,
    )
    await callback.answer()
    if not rows:
        await callback.message.answer(
            "Подписок пока нет.",
            reply_markup=private_admin_list_keyboard(
                "subscriptions",
                page,
                False,
            ),
        )
        return
    has_next = len(rows) > ADMIN_LIST_PAGE_SIZE
    rows = rows[:ADMIN_LIST_PAGE_SIZE]
    blocks = []
    for row in rows:
        paid_at = (
            private_storage.format_moscow_datetime(row["paid_at"])
            if row["paid_at"]
            else "неизвестно"
        )
        access = (
            "Доступ: Бессрочно"
            if row["is_lifetime"]
            else (
                "Доступ до: "
                f"{private_storage.format_moscow_datetime(row['expires_at'])}"
            )
        )
        blocks.append(
            "\n".join(
                (
                    _person_label(row),
                    f"Тариф: {row['tariff_name_ru']}",
                    f"Оплачен: {paid_at}",
                    access,
                    f"Статус: {STATUS_NAMES.get(row['status'], row['status'])}",
                )
            )
        )
    await _send_blocks(
        callback.message,
        f"Подписки (страница {page + 1}):",
        blocks,
    )
    await callback.message.answer(
        "Навигация:",
        reply_markup=private_admin_list_keyboard(
            "subscriptions",
            page,
            has_next,
        ),
    )


@router.callback_query(F.data.startswith("private_admin:payments:"))
@router.callback_query(F.data == "private_admin:payments")
async def payment_history(callback: types.CallbackQuery) -> None:
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    page = _list_page(callback.data, "payments")
    rows = await private_storage.list_payment_history(
        ADMIN_LIST_PAGE_SIZE + 1,
        page * ADMIN_LIST_PAGE_SIZE,
    )
    await callback.answer()
    if not rows:
        await callback.message.answer(
            "История платежей пока пуста.",
            reply_markup=private_admin_list_keyboard(
                "payments",
                page,
                False,
            ),
        )
        return
    has_next = len(rows) > ADMIN_LIST_PAGE_SIZE
    rows = rows[:ADMIN_LIST_PAGE_SIZE]
    blocks = []
    for row in rows:
        paid_at = (
            private_storage.format_moscow_datetime(row["paid_at"])
            if row["paid_at"]
            else "не оплачен"
        )
        duration = (
            "Бессрочно"
            if row["is_lifetime"]
            else f"{row['duration_days']} дн."
        )
        if row["currency"] == "CRYPTO":
            amount = f"{row['amount_crypto']} {row['crypto_coin'] or '—'}"
            method = "Криптовалюта"
            status = (
                "Доступ активирован, чек получен; поступление средств не проверено"
                if row["status"] == "paid"
                else PAYMENT_STATUS_NAMES.get(row["status"], row["status"])
            )
        elif row["currency"] == "RUB":
            amount = format_rubles(row["amount_rub"])
            method = "СБП / ЮКасса"
            status = PAYMENT_STATUS_NAMES.get(row["status"], row["status"])
        else:
            amount = f"{row['amount_stars']} XTR"
            method = "Telegram Stars (архив)"
            status = PAYMENT_STATUS_NAMES.get(row["status"], row["status"])
        details = [
            _person_label(row),
            f"Тариф: {row['tariff_name_ru']}",
            f"Стоимость: {amount}",
            f"Способ оплаты: {method}",
            f"Длительность: {duration}",
            f"Статус: {status}",
        ]
        if row.get("crypto_delivery_uncertain"):
            details.append(
                "Доставка в Telegram не подтверждена. "
                "Проверь вручную перед повторной отправкой."
            )
        crypto_notification_status = row.get("crypto_notification_status")
        if row["currency"] == "CRYPTO" and crypto_notification_status:
            statuses = []
            for item in crypto_notification_status.split("; "):
                recipient, separator, state = item.rpartition("=")
                if not separator:
                    continue
                if recipient == "user":
                    recipient_name = "пользователю"
                elif recipient.startswith("admin:"):
                    recipient_name = f"админу {recipient.removeprefix('admin:')}"
                else:
                    recipient_name = recipient
                status_name = CRYPTO_NOTIFICATION_STATUS_NAMES.get(state, state)
                statuses.append(f"{recipient_name} — {status_name}")
            if statuses:
                details.append("Криптоуведомления: " + "; ".join(statuses))
        crypto_notification_error = row.get("crypto_notification_error")
        if row["currency"] == "CRYPTO" and crypto_notification_error:
            details.append(
                "Ошибка криптоуведомления: "
                f"{crypto_notification_error[:1500].replace(chr(10), '; ')}"
            )
        details.append(f"Дата оплаты: {paid_at}")
        notification_status = row.get("notification_status")
        if notification_status:
            notification_status_name = PAYMENT_NOTIFICATION_STATUS_NAMES.get(
                notification_status,
                notification_status,
            )
            details.append(
                "Уведомление: "
                f"{notification_status_name}"
            )
        if row.get("notification_error"):
            details.append(
                f"Ошибка доставки уведомления: {row['notification_error']}"
            )
        blocks.append("\n".join(details))
    await _send_blocks(
        callback.message,
        f"История платежей (страница {page + 1}):",
        blocks,
    )
    await callback.message.answer(
        "Навигация:",
        reply_markup=private_admin_list_keyboard(
            "payments",
            page,
            has_next,
        ),
    )


def _list_page(callback_data: str | None, section: str) -> int:
    prefix = f"private_admin:{section}:"
    if not callback_data or not callback_data.startswith(prefix):
        return 0
    try:
        return max(0, int(callback_data[len(prefix) :]))
    except ValueError:
        return 0
