"""Bilingual user flow for paid access to the private channel."""

import logging
from datetime import datetime

from aiogram import F, Router, types
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart

from config import PAYMENT_SUPPORT_CONTACT
from keyboards_private import (
    access_link_keyboard,
    age_confirmation_keyboard,
    language_keyboard,
    retry_access_keyboard,
    subscription_payment_keyboard,
    tariff_keyboard,
)
from service import private_storage
from service.payment import PaymentNeedsReview
from service.private_subscriptions import (
    PrivateChannelNotConfigured,
    PrivateChannelUnavailable,
    private_subscription_service,
)


router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


COPY = {
    "ru": {
        "choose_language": "Выберите язык:",
        "age_title": "Только для совершеннолетних",
        "age_body": (
            "Этот бот содержит материалы 18+.\n\n"
            "Нажимая кнопку ниже, ты подтверждаешь, что тебе исполнилось "
            "18 лет и ты согласен с правилами использования бота."
        ),
        "format": "Выбери интересующий формат",
        "no_tariffs": "Пока нет доступных тарифов. Попробуй позже.",
        "unavailable": "Этот тариф сейчас недоступен. Обнови список тарифов.",
        "payment_error": "Не удалось открыть оплату. Попробуй позже.",
        "payment_instruction": (
            "Оплати тариф на странице ЮKassa. Доступ активируется после "
            "подтверждения платежа."
        ),
        "payment_pending": (
            "Платёж пока не подтверждён. Если ты уже оплатил, попробуй "
            "проверить ещё раз чуть позже."
        ),
        "payment_canceled": (
            "Платёж отменён. Можно выбрать тариф и попробовать снова."
        ),
        "payment_review": (
            "Платёж проверяется. Не оплачивай повторно; если статус не "
            "изменится, обратись в поддержку."
        ),
        "payment_support": (
            "По вопросам оплаты обратись в поддержку: {contact}"
        ),
        "payment_support_unconfigured": (
            "По вопросам оплаты обратись к администратору бота."
        ),
        "checkout_error": "Счёт недействителен или уже неактуален.",
        "paid": "Оплата подтверждена. Доступ активирован до {date}.",
        "paid_lifetime": "Оплата подтверждена. Бессрочный доступ активирован.",
        "paid_link_error": (
            "Оплата подтверждена, но ссылку не удалось подготовить. "
            "Нажми кнопку ниже, чтобы запросить её ещё раз."
        ),
        "payment_unverified": (
            "Не удалось подтвердить этот платёж. Доступ не выдан. "
            "Если списание произошло, свяжись с администратором."
        ),
        "paid_processing_error": (
            "Оплата получена, но не удалось активировать доступ. "
            "Свяжись с администратором."
        ),
        "no_active_access": "Активная подписка не найдена.",
        "link_error": (
            "Не удалось создать ссылку сейчас. Попробуй ещё раз позже."
        ),
        "link_ready": "Твоя ссылка для вступления в закрытый канал:",
    },
    "en": {
        "choose_language": "Choose a language:",
        "age_title": "Adults only",
        "age_body": (
            "This bot contains 18+ content.\n\n"
            "By pressing the button below, you confirm that you are at "
            "least 18 years old and agree to the bot's terms of use."
        ),
        "format": "Choose the format you're interested in",
        "no_tariffs": "There are no available plans right now. Please try later.",
        "unavailable": "This plan is no longer available. Refresh the plan list.",
        "payment_error": (
            "Could not open the payment page. Please try again later."
        ),
        "payment_instruction": (
            "Pay on the YooKassa page. Access will activate after the payment "
            "is confirmed."
        ),
        "payment_pending": (
            "The payment has not been confirmed yet. If you have already paid, "
            "check again in a little while."
        ),
        "payment_canceled": (
            "The payment was canceled. Choose a plan to try again."
        ),
        "payment_review": (
            "The payment is being reviewed. Do not pay again; contact support "
            "if the status does not change."
        ),
        "payment_support": "For payment assistance, contact support: {contact}",
        "payment_support_unconfigured": (
            "For payment assistance, contact the bot administrator."
        ),
        "checkout_error": "This invoice is invalid or no longer available.",
        "paid": "Payment confirmed. Your access is active until {date}.",
        "paid_lifetime": "Payment confirmed. Lifetime access activated.",
        "paid_link_error": (
            "Payment confirmed, but the invite link could not be prepared. "
            "Press the button below to request it again."
        ),
        "payment_unverified": (
            "This payment could not be verified. Access was not granted. "
            "If you were charged, contact the administrator."
        ),
        "paid_processing_error": (
            "Payment was received, but access could not be activated. "
            "Please contact the administrator."
        ),
        "no_active_access": "No active subscription was found.",
        "link_error": "Could not create an invite link. Please try again later.",
        "link_ready": "Your private channel invite link:",
    },
}


def _text(language: str, key: str, **values: object) -> str:
    selected = language if language in COPY else "ru"
    return COPY[selected][key].format(**values)


def _display_name(user: types.User) -> str:
    name = " ".join(
        part for part in (user.first_name, user.last_name) if part
    ).strip()
    return name or str(user.id)


async def _register_user(user: types.User) -> dict:
    return await private_storage.register_user(
        user.id,
        username=user.username,
        display_name=_display_name(user),
    )


async def _show_age_confirmation(message: types.Message, language: str) -> None:
    text = (
        f'<tg-emoji emoji-id="5980853929477410389">🔞</tg-emoji> '
        f"<b>{_text(language, 'age_title')}</b>\n\n"
        f"{_text(language, 'age_body')}"
    )
    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=age_confirmation_keyboard(language),
    )


async def _show_format(
    message: types.Message,
    language: str,
    user_id: int,
) -> None:
    tariffs = await private_storage.list_tariffs(
        active_only=True,
        purchasable_only=True,
    )
    has_active_subscription = await private_storage.has_valid_subscription(
        user_id
    )
    has_lifetime_subscription = await private_storage.has_lifetime_subscription(
        user_id
    )
    keyboard = tariff_keyboard(
        tariffs,
        language,
        has_active_subscription=has_active_subscription,
        has_lifetime_subscription=has_lifetime_subscription,
    )
    photo_id = await private_storage.get_setting("welcome_photo_file_id")
    caption = _text(language, "format")
    if not tariffs:
        if photo_id:
            try:
                await message.answer_photo(
                    photo=photo_id,
                    caption=caption,
                    reply_markup=keyboard if has_active_subscription else None,
                )
            except TelegramAPIError:
                logging.exception("Could not send the configured welcome photo")
        else:
            await message.answer(
                caption,
                reply_markup=keyboard if has_active_subscription else None,
            )
        await message.answer(_text(language, "no_tariffs"))
        return
    if photo_id:
        try:
            await message.answer_photo(
                photo=photo_id,
                caption=caption,
                reply_markup=keyboard,
            )
            return
        except TelegramAPIError:
            logging.exception("Could not send the configured welcome photo")
    await message.answer(caption, reply_markup=keyboard)


async def _continue_after_language(
    message: types.Message,
    user_id: int,
    language: str,
) -> None:
    user = await private_storage.get_user(user_id)
    if user is None or not user.get("age_confirmed_at"):
        await _show_age_confirmation(message, language)
        return
    await _show_format(message, language, user_id)


@router.message(CommandStart())
async def start(message: types.Message) -> None:
    if message.from_user is None:
        return
    await _register_user(message.from_user)
    await message.answer(
        "Выберите язык:",
        reply_markup=language_keyboard(),
    )


@router.callback_query(F.data.in_({"language:ru", "language:en"}))
async def choose_language(callback: types.CallbackQuery) -> None:
    language = (callback.data or "").split(":", 1)[1]
    await _register_user(callback.from_user)
    await private_storage.set_user_language(callback.from_user.id, language)
    await callback.answer()
    await _continue_after_language(
        callback.message,
        callback.from_user.id,
        language,
    )


@router.callback_query(F.data == "age:confirm")
async def confirm_age(callback: types.CallbackQuery) -> None:
    user = await private_storage.get_user(callback.from_user.id)
    if user is None or not user.get("language_selected_at"):
        await callback.answer("Сначала выберите язык.", show_alert=True)
        return
    language = user["language"]
    await private_storage.confirm_user_age(callback.from_user.id)
    await callback.answer()
    await _show_format(
        callback.message,
        language,
        callback.from_user.id,
    )


@router.callback_query(F.data == "age:secondary")
async def age_secondary_action(callback: types.CallbackQuery) -> None:
    await callback.answer()


async def _require_age(callback: types.CallbackQuery) -> tuple[bool, str]:
    user = await private_storage.get_user(callback.from_user.id)
    language = user["language"] if user else "ru"
    if user is None or not user.get("age_confirmed_at"):
        await callback.answer(
            _text(language, "checkout_error"),
            show_alert=True,
        )
        return False, language
    return True, language


@router.message(Command("paysupport"))
async def payment_support(message: types.Message) -> None:
    if message.from_user is None:
        return
    try:
        language = await private_storage.get_user_language(message.from_user.id)
    except Exception:
        logging.exception(
            "Could not load language for payment support user %s",
            message.from_user.id,
        )
        language = "ru"
    key = (
        "payment_support"
        if PAYMENT_SUPPORT_CONTACT
        else "payment_support_unconfigured"
    )
    values = (
        {"contact": PAYMENT_SUPPORT_CONTACT}
        if PAYMENT_SUPPORT_CONTACT
        else {}
    )
    await message.answer(_text(language, key, **values))


async def _send_yookassa_payment_result(
    message: types.Message,
    language: str,
    result: dict,
) -> None:
    if not result.get("accepted"):
        await message.answer(_text(language, "payment_unverified"))
        return
    if not result.get("access_active"):
        await message.answer(_text(language, "no_active_access"))
        return
    subscription = result["subscription"]
    paid_text = (
        _text(language, "paid_lifetime")
        if subscription["is_lifetime"]
        else _text(
            language,
            "paid",
            date=private_storage.format_moscow_datetime(
                subscription["expires_at"],
                language=language,
            ),
        )
    )
    invite_link = result.get("invite_link")
    if invite_link:
        await message.answer(
            paid_text,
            reply_markup=access_link_keyboard(invite_link, language),
        )
    else:
        await message.answer(
            _text(language, "paid_link_error"),
            reply_markup=retry_access_keyboard(language),
        )


@router.callback_query(F.data.startswith("tariff:buy:"))
async def buy_tariff(callback: types.CallbackQuery) -> None:
    allowed, language = await _require_age(callback)
    if not allowed:
        return
    if await private_storage.has_lifetime_subscription(callback.from_user.id):
        await callback.answer()
        await _show_format(
            callback.message,
            language,
            callback.from_user.id,
        )
        return
    try:
        tariff_id = int((callback.data or "").rsplit(":", 1)[1])
        tariff = await private_storage.get_tariff(tariff_id)
    except (ValueError, IndexError):
        tariff = None
    if tariff is None or not tariff["is_active"]:
        await callback.answer(_text(language, "unavailable"), show_alert=True)
        return

    await callback.answer()
    try:
        await private_subscription_service.check_channel_access(callback.bot)
        result = await private_subscription_service.create_yookassa_order(
            callback.bot,
            callback.from_user.id,
            tariff_id,
        )
        status = result.get("status")
        if status == "paid":
            await _send_yookassa_payment_result(
                callback.message,
                language,
                result.get("settlement", {}),
            )
        elif (
            status in {"pending", "waiting_for_capture"}
            and result.get("order", {}).get("confirmation_url")
        ):
            order = result["order"]
            await callback.message.answer(
                _text(language, "payment_instruction"),
                reply_markup=subscription_payment_keyboard(
                    order["confirmation_url"],
                    order["order_id"],
                    language,
                ),
            )
        elif status == "canceled":
            await callback.message.answer(_text(language, "payment_canceled"))
        else:
            await callback.message.answer(_text(language, "payment_review"))
    except PrivateChannelUnavailable:
        await callback.message.answer(_text(language, "payment_error"))
    except (PermissionError, LookupError):
        await callback.message.answer(_text(language, "unavailable"))
    except PaymentNeedsReview:
        await callback.message.answer(_text(language, "payment_review"))
    except Exception:
        logging.exception(
            "Could not create YooKassa payment for user %s",
            callback.from_user.id,
        )
        await callback.message.answer(_text(language, "payment_error"))


@router.callback_query(F.data.startswith("private_payment:check:"))
async def check_private_payment(callback: types.CallbackQuery) -> None:
    allowed, language = await _require_age(callback)
    if not allowed:
        return
    try:
        order_id = (callback.data or "").rsplit(":", 1)[1]
    except IndexError:
        await callback.answer(
            _text(language, "payment_unverified"),
            show_alert=True,
        )
        return
    try:
        result = await private_subscription_service.check_yookassa_payment(
            callback.bot,
            order_id,
            user_id=callback.from_user.id,
        )
    except Exception:
        logging.exception(
            "Could not check YooKassa payment for user %s",
            callback.from_user.id,
        )
        await callback.answer(_text(language, "payment_error"), show_alert=True)
        return

    status = result.get("status")
    if status == "paid":
        await callback.answer()
        await _send_yookassa_payment_result(
            callback.message,
            language,
            result.get("settlement", {}),
        )
    elif status == "canceled":
        await callback.answer(
            _text(language, "payment_canceled"),
            show_alert=True,
        )
    elif status in {"pending", "waiting_for_capture", "creating"}:
        await callback.answer(
            _text(language, "payment_pending"),
            show_alert=True,
        )
    elif status == "review":
        await callback.answer(
            _text(language, "payment_review"),
            show_alert=True,
        )
    else:
        await callback.answer(
            _text(language, "payment_unverified"),
            show_alert=True,
        )


def _truncate(value: str, max_length: int) -> str:
    result = ""
    used_units = 0
    for char in value:
        char_units = len(char.encode("utf-16-le")) // 2
        if used_units + char_units > max_length:
            break
        result += char
        used_units += char_units
    if result == value:
        return result
    while result and used_units + 1 > max_length:
        last = result[-1]
        result = result[:-1]
        used_units -= len(last.encode("utf-16-le")) // 2
    return result + "…"


@router.pre_checkout_query()
async def pre_checkout(query: types.PreCheckoutQuery) -> None:
    try:
        language = await private_storage.get_user_language(query.from_user.id)
    except Exception:
        logging.exception(
            "Could not load language for Telegram Stars pre-checkout user %s",
            query.from_user.id,
        )
        language = "ru"
    try:
        await private_subscription_service.check_channel_access(query.bot)
    except PrivateChannelUnavailable:
        await query.answer(
            ok=False,
            error_message=_text(language, "checkout_error"),
        )
        return
    try:
        valid = await private_storage.validate_pre_checkout(
            query.invoice_payload,
            query.from_user.id,
            query.currency,
            query.total_amount,
        )
        if not valid:
            await private_storage.fail_pre_checkout(
                query.invoice_payload,
                query.from_user.id,
            )
    except Exception:
        logging.exception(
            "Could not validate Telegram Stars pre-checkout for user %s",
            query.from_user.id,
        )
        valid = False
    if valid:
        await query.answer(ok=True)
        return
    await query.answer(
        ok=False,
        error_message=_text(language, "checkout_error"),
    )


@router.message(F.successful_payment)
async def successful_payment(message: types.Message) -> None:
    if message.from_user is None or message.successful_payment is None:
        return
    payment = message.successful_payment
    try:
        result = await private_subscription_service.process_successful_payment(
            message.bot,
            payment.invoice_payload,
            user_id=message.from_user.id,
            currency=payment.currency,
            total_amount=payment.total_amount,
            payment_charge_id=payment.telegram_payment_charge_id,
            paid_at=message.date,
        )
    except Exception:
        logging.exception(
            "Could not record Telegram Stars payment for user %s",
            message.from_user.id,
        )
        try:
            language = await private_storage.get_user_language(
                message.from_user.id
            )
        except Exception:
            language = "ru"
        await message.answer(_text(language, "paid_processing_error"))
        return
    try:
        language = await private_storage.get_user_language(message.from_user.id)
    except Exception:
        logging.exception(
            "Could not load language after Telegram Stars payment for user %s",
            message.from_user.id,
        )
        language = "ru"
    if not result["accepted"]:
        logging.warning(
            "Rejected a Telegram Stars payment update for user %s: %s",
            message.from_user.id,
            result.get("reason"),
        )
        await message.answer(_text(language, "payment_unverified"))
        return
    if result.get("duplicate") and not result.get("access_active"):
        await message.answer(_text(language, "no_active_access"))
        return

    subscription = result["subscription"]
    paid_text = (
        _text(language, "paid_lifetime")
        if subscription["is_lifetime"]
        else _text(
            language,
            "paid",
            date=private_storage.format_moscow_datetime(
                subscription["expires_at"],
                language=language,
            ),
        )
    )
    if result.get("invite_link"):
        await message.answer(
            paid_text,
            reply_markup=access_link_keyboard(
                result["invite_link"],
                language,
            ),
        )
        return
    await message.answer(
        _text(language, "paid_link_error"),
        reply_markup=retry_access_keyboard(language),
    )


@router.callback_query(F.data == "subscription:get_link")
async def get_subscription_link(callback: types.CallbackQuery) -> None:
    allowed, language = await _require_age(callback)
    if not allowed:
        return
    try:
        link = await private_subscription_service.create_invite_link(
            callback.bot,
            callback.from_user.id,
        )
    except PrivateChannelNotConfigured:
        logging.error("Cannot create channel invite: PRIVATE_CHANNEL_ID unset")
        link = None
    except Exception:
        logging.exception(
            "Could not create a subscription invite for user %s",
            callback.from_user.id,
        )
        link = None
    await callback.answer()
    if link is None:
        if not await private_storage.has_valid_subscription(
            callback.from_user.id
        ):
            await callback.message.answer(
                _text(language, "no_active_access")
            )
        else:
            await callback.message.answer(_text(language, "link_error"))
        return
    await callback.message.answer(
        _text(language, "link_ready"),
        reply_markup=access_link_keyboard(link, language),
    )


@router.callback_query(F.data == "subscription:renew")
async def renew_subscription(callback: types.CallbackQuery) -> None:
    allowed, language = await _require_age(callback)
    if not allowed:
        return
    await callback.answer()
    await _show_format(
        callback.message,
        language,
        callback.from_user.id,
    )
