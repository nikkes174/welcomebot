import logging
from datetime import datetime, timedelta, timezone
from html import escape

from aiogram import F, Router, types
from aiogram.types import LinkPreviewOptions

from config import (
    CHANNEL_LINK,
    MARKETING_CONSENT_URL,
    OFFER_URL,
    PERSONAL_DATA_CONSENT_URL,
    PRIVACY_POLICY_URL,
    PURCHASE_REMINDER_COOLDOWN_HOURS,
    PURCHASE_REMINDER_DELAY_MINUTES,
    PURCHASE_REMINDER_ENABLED,
)
from handlers.handlers_texts import (
    MARKETING_CONSENT_TEXT,
    PRODUCT_DESCRIPTION_TEMPLATES,
)
from keyboards import (
    start_keyboard,
    only_subscribed_keyboard,
    protocols_keyboard,
    format_protocol_price,
    protocol_detail_keyboard,
    payment_confirmation_keyboard,
)
from service.group_access import get_configured_group_titles
from service.payment import (
    PaymentAlreadyPurchased,
    PaymentNeedsReview,
    PaymentUnavailable,
    payment_service,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    PROTOCOL_NAMES,
    get_protocol,
    get_protocol_materials,
    list_protocols,
)
from service.file_storage import load_file
from service.scheduled_messages_storage import (
    get_marketing_consent_status,
    schedule_purchase_reminder,
    set_marketing_consent,
)
from service.subscription import is_subscribed

router = Router()


def _marketing_consent_is_configured() -> bool:
    return isinstance(MARKETING_CONSENT_URL, str) and bool(
        MARKETING_CONSENT_URL.strip()
    )


def _purchase_agreement_text(button_label: str) -> str:
    return (
        f'Нажимая кнопку «{escape(button_label, quote=True)}», вы принимаете условия '
        f'<a href="{escape(OFFER_URL, quote=True)}">публичной оферты</a>, '
        'даёте '
        f'<a href="{escape(PERSONAL_DATA_CONSENT_URL, quote=True)}">'
        'согласие на обработку персональных данных</a> '
        'и подтверждаете, что ознакомились с '
        f'<a href="{escape(PRIVACY_POLICY_URL, quote=True)}">'
        'политикой обработки персональных данных</a>.'
    )


def purchase_agreement_text() -> str:
    return _purchase_agreement_text("Оплатить")


def _product_description(
    protocol_code: str,
    price_rub: int | None,
    group_titles: dict[str, str],
    individual_prices: dict[str, int | None] | None = None,
) -> str:
    def format_amount(value: int | None) -> str:
        if type(value) is int and value > 0:
            return f"{value:,}".replace(",", " ") + " ₽"
        return "не установлена"

    if protocol_code == "all":
        configured_titles = [
            escape(group_titles[code], quote=True)
            for code in INDIVIDUAL_PROTOCOL_CODES
            if group_titles.get(code)
        ]
        if configured_titles:
            heading = (
                "🔒 Доступ ко всем трём закрытым группам:"
                if len(configured_titles) == len(INDIVIDUAL_PROTOCOL_CODES)
                else "🔒 Доступ к закрытым группам:"
            )
            group_section = (
                f"{heading}\n\n"
                + "\n".join(f"• {title}" for title in configured_titles)
                + "\n\n"
            )
        else:
            group_section = ""

        prices = individual_prices or {}
        individual_values = [prices.get(code) for code in INDIVIDUAL_PROTOCOL_CODES]
        all_individual_prices = all(
            type(value) is int and value > 0
            for value in individual_values
        )
        savings = (
            sum(individual_values) - price_rub
            if all_individual_prices
            and type(price_rub) is int
            and price_rub > 0
            else None
        )
        if savings is not None and savings > 0:
            ordinary_price = f"{sum(individual_values):,}".replace(",", " ")
            savings_text = f"{savings:,}".replace(",", " ")
            price_section = (
                f"Обычная стоимость: <s>{ordinary_price} ₽</s>\n\n"
                f"<b>💰 Стоимость комплекта: {format_amount(price_rub)}</b>\n\n"
                f"<b>🔥 Твоя экономия: {savings_text} ₽</b>"
            )
        else:
            price_section = (
                f"<b>💰 Стоимость комплекта: {format_amount(price_rub)}</b>"
            )
        return PRODUCT_DESCRIPTION_TEMPLATES[protocol_code].format(
            group_section=group_section,
            price_section=price_section,
        )

    group_section = ""
    if group_titles.get(protocol_code):
        group_section = (
            "🔒 Доступ к закрытой группе "
            f"«{escape(group_titles[protocol_code], quote=True)}».\n\n"
        )
    return PRODUCT_DESCRIPTION_TEMPLATES[protocol_code].format(
        group_section=group_section,
        price=format_amount(price_rub),
    )


@router.message(F.text == "/start")
async def start(message: types.Message):
    text = (
        "Добро пожаловать в <b>SHURA.FITS</b> 🔥\n\n"
        "Здесь ты можешь приобрести авторские тренировочные протоколы "
        "для развития:\n\n"
        "<b>• СПИНЫ (BACK)</b>\n"
        "<b>• ПЛЕЧ (DELTS)</b>\n"
        "<b>• РУК (ARMS)</b>\n\n"
        "Это полноценные системы тренировок с продуманной методикой, "
        "биомеханикой, техникой упражнений и прогрессией нагрузок.\n\n"
        "А ещё я подготовил для тебя подарок 🎁 — бесплатный гайд лично "
        "от меня!\n\n"
        "Чтобы его получить, подпишись на мой <b>ТГ - канал.</b>\n\n"
        "Рад видеть тебя здесь! Поехали строить тело, которым будешь "
        "гордиться 🫱🏾‍🫲🏻"
    )

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=start_keyboard()
    )


@router.callback_query(F.data == "buy_protocol")
async def buy_protocol(callback: types.CallbackQuery):
    await callback.answer()

    await callback.message.answer(
        "Выбери интересующий интенсив.",
        reply_markup=await protocols_keyboard()
    )


@router.callback_query(
    F.data.in_({
        "protocol_back",
        "protocol_shoulders",
        "protocol_arms",
        "protocol_all",
    })
)
async def select_protocol(callback: types.CallbackQuery):
    await callback.answer()
    protocol_code = callback.data.removeprefix("protocol_")
    protocol = await get_protocol(protocol_code)
    if protocol is None:
        await callback.message.answer(
            f"Интенсив «{PROTOCOL_NAMES[protocol_code]}» сейчас недоступен."
        )
        return

    group_codes = (
        INDIVIDUAL_PROTOCOL_CODES
        if protocol_code == "all"
        else (protocol_code,)
    )
    group_titles = await get_configured_group_titles(
        callback.bot,
        group_codes,
    )
    owned = await payment_service.has_access(
        callback.from_user.id,
        protocol_code,
    )
    if protocol_code == "all":
        material_codes = INDIVIDUAL_PROTOCOL_CODES
    else:
        material_codes = (protocol_code,)
    materials_available = True
    for code in material_codes:
        if not await get_protocol_materials(code):
            materials_available = False
            break
    price_available = (
        type(protocol["price_rub"]) is int
        and protocol["price_rub"] > 0
    )
    can_pay = price_available and materials_available and not owned
    individual_prices = None
    if protocol_code == "all":
        individual_prices = {
            item["code"]: item["price_rub"]
            for item in await list_protocols()
            if item["code"] in INDIVIDUAL_PROTOCOL_CODES
        }
    description = _product_description(
        protocol_code,
        protocol["price_rub"],
        group_titles,
        individual_prices,
    )
    if owned:
        description += (
            "\n\nТы уже приобрёл этот интенсив. "
            "Можно получить материалы ещё раз без оплаты."
        )
    elif not price_available:
        description += (
            "\n\nПокупка пока недоступна: цена ещё не установлена."
        )
    elif not materials_available:
        description += (
            "\n\nПокупка пока недоступна: необходимые материалы ещё не "
            "загружены."
        )
    marketing_consent = None
    consent_document_available = (
        PURCHASE_REMINDER_ENABLED and _marketing_consent_is_configured()
    )
    if can_pay and consent_document_available:
        try:
            marketing_consent = await get_marketing_consent_status(
                callback.from_user.id,
            )
        except Exception:
            logging.exception(
                "Could not read marketing consent for user %s",
                callback.from_user.id,
            )
            marketing_consent = False
    if can_pay:
        if marketing_consent is None and consent_document_available:
            description += "\n\n" + MARKETING_CONSENT_TEXT.format(
                marketing_consent_url=escape(
                    MARKETING_CONSENT_URL,
                    quote=True,
                ),
            )
        description += "\n\n" + purchase_agreement_text()

    if can_pay and consent_document_available and marketing_consent is True:
        try:
            await schedule_purchase_reminder(
                callback.from_user.id,
                protocol_code,
                scheduled_at=(
                    datetime.now(timezone.utc)
                    + timedelta(minutes=PURCHASE_REMINDER_DELAY_MINUTES)
                ),
                cooldown_hours=PURCHASE_REMINDER_COOLDOWN_HOURS,
            )
        except Exception:
            logging.exception(
                "Could not schedule purchase reminder for user %s / %s",
                callback.from_user.id,
                protocol_code,
            )

    await callback.message.answer(
        description,
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        reply_markup=protocol_detail_keyboard(
            protocol_code,
            can_pay=can_pay,
            already_purchased=owned,
            show_marketing_consent=(
                can_pay
                and consent_document_available
                and marketing_consent is None
            ),
        ),
    )


@router.callback_query(F.data.startswith("marketing_consent:allow:"))
async def allow_marketing_reminders(callback: types.CallbackQuery):
    protocol_code = callback.data.rsplit(":", 1)[-1]
    if protocol_code not in (*INDIVIDUAL_PROTOCOL_CODES, "all"):
        await callback.answer("Не удалось определить протокол.")
        return

    if not PURCHASE_REMINDER_ENABLED or not _marketing_consent_is_configured():
        await callback.answer("Напоминания сейчас недоступны.")
        return

    await set_marketing_consent(callback.from_user.id, True)
    try:
        await schedule_purchase_reminder(
            callback.from_user.id,
            protocol_code,
            scheduled_at=(
                datetime.now(timezone.utc)
                + timedelta(minutes=PURCHASE_REMINDER_DELAY_MINUTES)
            ),
            cooldown_hours=PURCHASE_REMINDER_COOLDOWN_HOURS,
        )
    except Exception:
        logging.exception(
            "Could not schedule opted-in purchase reminder for user %s / %s",
            callback.from_user.id,
            protocol_code,
        )
    await callback.answer("Напоминания включены.")


@router.callback_query(F.data == "purchase_reminder:opt_out")
async def opt_out_purchase_reminders(callback: types.CallbackQuery):
    await set_marketing_consent(callback.from_user.id, False)
    await callback.answer("Напоминания отключены.")
    try:
        await callback.message.edit_reply_markup(reply_markup=None)
    except Exception:
        logging.debug(
            "Could not remove reminder keyboard for user %s",
            callback.from_user.id,
            exc_info=True,
        )


@router.callback_query(F.data == "protocol_menu")
async def show_protocol_menu(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "Выбери интересующий интенсив.",
        reply_markup=await protocols_keyboard(),
    )


@router.callback_query(
    F.data.in_(
        {
            "protocol_pay:back",
            "protocol_pay:shoulders",
            "protocol_pay:arms",
            "protocol_pay:all",
        }
    )
)
async def start_protocol_payment(callback: types.CallbackQuery):
    await callback.answer()
    protocol_code = callback.data.split(":", 1)[1]
    try:
        order = await payment_service.create_payment(
            callback.from_user.id,
            protocol_code,
            callback.bot,
        )
    except PaymentAlreadyPurchased:
        await callback.message.answer(
            f"Интенсив «{PROTOCOL_NAMES[protocol_code]}» уже приобретён. "
            "Можно получить материалы ещё раз.",
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
                already_purchased=True,
            ),
        )
        return
    except PaymentUnavailable as error:
        await callback.message.answer(
            str(error),
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return
    except PaymentNeedsReview as error:
        await callback.message.answer(
            str(error),
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return
    except Exception:
        logging.exception(
            "Could not create payment for user %s / %s",
            callback.from_user.id,
            protocol_code,
        )
        await callback.message.answer(
            "Не удалось создать платёж. Попробуй позже.",
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return

    reminder_consent = False
    if PURCHASE_REMINDER_ENABLED and _marketing_consent_is_configured():
        try:
            reminder_consent = await get_marketing_consent_status(
                callback.from_user.id,
            ) is True
        except Exception:
            logging.exception(
                "Could not read marketing consent before payment reminder "
                "rescheduling for user %s",
                callback.from_user.id,
            )
    if reminder_consent:
        try:
            await schedule_purchase_reminder(
                callback.from_user.id,
                protocol_code,
                order_id=order.get("order_id"),
                scheduled_at=(
                    datetime.now(timezone.utc)
                    + timedelta(minutes=PURCHASE_REMINDER_DELAY_MINUTES)
                ),
                cooldown_hours=PURCHASE_REMINDER_COOLDOWN_HOURS,
                force_reschedule=True,
            )
        except Exception:
            logging.exception(
                "Could not reschedule purchase reminder for user %s / %s",
                callback.from_user.id,
                protocol_code,
            )

    confirmation_url = order.get("confirmation_url")
    if not confirmation_url:
        await callback.message.answer(
            f"Платёж для интенсива «{PROTOCOL_NAMES[protocol_code]}» "
            "создан и проверяется. Ссылка появится после ответа "
            "платёжной системы; повторное списание не создавалось."
        )
        return

    await callback.message.answer(
        f"Интенсив: {PROTOCOL_NAMES[protocol_code]}\n"
        f"Стоимость заказа: {format_protocol_price(order['amount_rub'])}\n\n"
        f"{_purchase_agreement_text('Перейти к оплате')}\n\n"
        "Нажми кнопку ниже, чтобы перейти к оплате. Материалы будут выданы "
        "после серверного подтверждения платежа.",
        parse_mode="HTML",
        link_preview_options=LinkPreviewOptions(is_disabled=True),
        reply_markup=payment_confirmation_keyboard(confirmation_url),
    )


@router.callback_query(
    F.data.in_(
        {
            "protocol_redeliver:back",
            "protocol_redeliver:shoulders",
            "protocol_redeliver:arms",
            "protocol_redeliver:all",
        }
    )
)
async def redeliver_protocol(callback: types.CallbackQuery):
    await callback.answer()
    protocol_code = callback.data.split(":", 1)[1]
    delivery = await payment_service.request_redelivery(
        callback.from_user.id,
        protocol_code,
        callback.bot,
    )
    if delivery is None:
        await callback.message.answer(
            f"Покупка интенсива «{PROTOCOL_NAMES[protocol_code]}» не найдена.",
            reply_markup=await protocols_keyboard(),
        )
        return
    await callback.message.answer(
        f"Повторно отправляю материалы интенсива "
        f"«{PROTOCOL_NAMES[protocol_code]}»."
    )


@router.callback_query(F.data == "get_file")
async def get_file(callback: types.CallbackQuery):
    user_id = callback.from_user.id

    # ❌ не подписан
    if not await is_subscribed(callback.bot, user_id):
        await callback.message.answer(
            "❌ Я не вижу твою подписку.\n"
            "Подпишись на канал и нажми «Подписался».\n"
            f"{CHANNEL_LINK}",
            reply_markup=only_subscribed_keyboard()
        )
        await callback.answer()
        return

    # ✅ подписан — отправляем файл
    file_data = load_file()
    if not file_data:
        await callback.message.answer("⚠️ Файл пока не загружен")
        await callback.answer()
        return

    file_id = file_data["file_id"]
    file_type = file_data["file_type"]

    if file_type == "document":
        await callback.bot.send_document(user_id, file_id)
    elif file_type == "video":
        await callback.bot.send_video(user_id, file_id)
    elif file_type == "audio":
        await callback.bot.send_audio(user_id, file_id)
    elif file_type == "photo":
        await callback.bot.send_photo(user_id, file_id)

    await callback.answer("✅")


@router.callback_query(F.data == "check_sub")
async def check_sub(callback: types.CallbackQuery):
    user_id = callback.from_user.id

    if not await is_subscribed(callback.bot, user_id):
        await callback.message.answer(
            "❌ Я всё ещё не вижу твою подписку.\n"
            "Подпишись на канал и дождись принятия заявки."
        )
        await callback.answer()
        return

    # если подписка уже есть — сразу файл
    file_data = load_file()
    if not file_data:
        await callback.message.answer("⚠️ Файл пока не загружен")
        await callback.answer()
        return

    file_id = file_data["file_id"]
    file_type = file_data["file_type"]

    if file_type == "document":
        await callback.bot.send_document(user_id, file_id)
    elif file_type == "video":
        await callback.bot.send_video(user_id, file_id)
    elif file_type == "audio":
        await callback.bot.send_audio(user_id, file_id)
    elif file_type == "photo":
        await callback.bot.send_photo(user_id, file_id)

    await callback.answer("✅")
