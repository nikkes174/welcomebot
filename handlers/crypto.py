"""Crypto payment selection, receipt upload and administration."""
import asyncio
import hashlib
import io
import logging
import re
from html import escape

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.filters import Filter

from config import ADMINS, WALLET_NUMBER
from keyboards_private import (payment_method_keyboard, crypto_tariff_keyboard,
                               crypto_paid_keyboard)
from service import private_storage as storage, crypto_payments as crypto
from service.private_subscriptions import private_subscription_service as subscriptions
from service.states import CryptoAdminState

router = Router()
router.message.filter(F.chat.type == "private")
router.callback_query.filter(F.message.chat.type == "private")


def tr(lang, ru, en):
    return ru if lang == "ru" else en


async def show_methods(message, language):
    await message.answer(tr(language, "Выберите способ оплаты", "Choose a payment method"),
                         reply_markup=payment_method_keyboard(language))


async def crypto_settings():
    return (await storage.get_setting("crypto_currency") or "",
            await storage.get_setting("crypto_network") or "")


@router.callback_query(F.data.in_({"method:rub", "method:crypto"}))
async def select_method(callback: types.CallbackQuery):
    from handlers.private_user import _answer_callback, _require_age, _show_format
    allowed, lang = await _require_age(callback)
    if not allowed:
        return
    await _answer_callback(callback)
    if callback.data == "method:rub":
        await _show_format(callback.message, lang, callback.from_user.id)
        return
    coin, network = await crypto_settings()
    if not coin or not network or not WALLET_NUMBER:
        await callback.message.answer(tr(lang, "Криптооплата временно недоступна.", "Crypto payments are temporarily unavailable."))
        return
    if await storage.has_lifetime_subscription(callback.from_user.id):
        await callback.message.answer(tr(lang, "Бессрочный доступ уже активен.", "Lifetime access is already active."))
        return
    tariffs = await storage.list_tariffs(active_only=True)
    keyboard = crypto_tariff_keyboard(tariffs, lang, coin)
    await callback.message.answer(tr(lang, "Выберите тариф", "Choose a tariff"),
                                  reply_markup=keyboard if keyboard.inline_keyboard else None)
    if not keyboard.inline_keyboard:
        await callback.message.answer(tr(lang, "Нет доступных тарифов.", "No tariffs available."))


@router.callback_query(F.data.startswith("crypto:buy:"))
async def buy_crypto(callback: types.CallbackQuery):
    from handlers.private_user import _answer_callback, _require_age
    allowed, lang = await _require_age(callback)
    if not allowed:
        return
    await _answer_callback(callback)
    try:
        tariff_id = int(callback.data.rsplit(":", 1)[1])
        coin, network = await crypto_settings()
        await subscriptions.check_channel_access(callback.bot)
        order = await crypto.create_order(callback.from_user.id, tariff_id, coin, network, WALLET_NUMBER)
    except (ValueError, RuntimeError):
        await callback.message.answer(tr(lang, "Тариф или способ оплаты недоступен.", "Tariff or payment method unavailable."))
        return
    await callback.message.answer(
        tr(lang, "Для оплаты подписки переведи указанную сумму на кошелёк.",
           "To pay for your subscription, transfer the amount to the wallet.") +
        f"\n\n{tr(lang, 'Сумма', 'Amount')}: {order['amount_crypto']} {escape(coin)}"
        f"\n{tr(lang, 'Сеть', 'Network')}: {escape(network)}"
        f"\n{tr(lang, 'Кошелёк', 'Wallet')}: <code>{escape(WALLET_NUMBER)}</code>"
        + "\n\n" + tr(lang, "После перевода нажми «Оплатил».", "After transferring, press I've paid."),
        parse_mode="HTML", reply_markup=crypto_paid_keyboard(order["order_id"], lang))


@router.callback_query(F.data.startswith("crypto:paid:"))
async def crypto_paid(callback: types.CallbackQuery):
    from handlers.private_user import _answer_callback, _require_age
    allowed, lang = await _require_age(callback)
    if not allowed:
        return
    await _answer_callback(callback)
    oid = callback.data.rsplit(":", 1)[1]
    order = await crypto.get_order(oid, callback.from_user.id)
    if not order or order["status"] != "pending":
        await callback.message.answer(tr(lang, "Заказ недоступен.", "Order unavailable."))
        return
    if not await crypto.wait_for_receipt(oid, callback.from_user.id):
        await callback.message.answer(tr(lang, "Заказ недоступен.", "Order unavailable."))
        return
    await callback.message.answer(tr(lang, "Прикрепи скриншот подтверждения оплаты.", "Attach a screenshot of the payment receipt."))


class WaitingForCryptoReceipt(Filter):
    async def __call__(self, message: types.Message):
        if not message.from_user or (message.text or "").startswith("/"):
            return False
        oid = await crypto.waiting_order(message.from_user.id)
        return {"crypto_order_id": oid} if oid else False


@router.message(WaitingForCryptoReceipt())
async def receive_receipt(message: types.Message, crypto_order_id: str):
    lang = await storage.get_user_language(message.from_user.id)
    attachment = message.photo[-1] if message.photo else message.document
    if not attachment or (message.document and not (message.document.mime_type or "").startswith("image/")):
        await message.answer(tr(lang, "Прикрепи изображение чека.", "Please attach a receipt image."))
        return
    if (attachment.file_size or 0) > 20 * 1024 * 1024:
        await message.answer(tr(lang, "Изображение слишком большое (максимум 20 МБ).", "Image is too large (maximum 20 MB)."))
        return
    try:
        buffer = io.BytesIO()
        await asyncio.wait_for(message.bot.download(attachment.file_id, destination=buffer), timeout=60)
        digest = hashlib.sha256(buffer.getbuffer()).hexdigest()
    except Exception:
        logging.exception("Could not download crypto receipt for order %s", crypto_order_id)
        await message.answer(tr(lang, "Не удалось скачать чек. Отправь его ещё раз.", "Could not download receipt. Please try again."))
        return
    try:
        await crypto.accept_receipt(crypto_order_id, message.from_user.id, attachment.file_id,
                                    attachment.file_unique_id, digest, "photo" if message.photo else "document")
    except ValueError:
        await message.answer(tr(lang, "Чек уже использован или заказ недоступен.", "Receipt already used or order unavailable."))
        return
    from service.crypto_worker import crypto_worker
    crypto_worker.wake()


@router.callback_query(F.data.in_({"private_admin:crypto_currency", "private_admin:crypto_network"}))
async def edit_crypto_setting(callback: types.CallbackQuery, state: FSMContext):
    from handlers.private_admin import is_admin_private
    if not is_admin_private(callback):
        await callback.answer("Нет доступа.", show_alert=True)
        return
    key = callback.data.split(":")[1]
    await state.set_state(CryptoAdminState.waiting_for_currency if key == "crypto_currency" else CryptoAdminState.waiting_for_network)
    await callback.answer()
    await callback.message.answer("Введи валюту (например USDT)." if key == "crypto_currency" else "Введи сеть (например TRC20).")


@router.message(CryptoAdminState.waiting_for_currency)
@router.message(CryptoAdminState.waiting_for_network)
async def save_crypto_setting(message: types.Message, state: FSMContext):
    from handlers.private_admin import is_admin_private
    if not is_admin_private(message):
        await state.clear()
        return
    value = (message.text or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", value):
        await message.answer("Используй буквы, цифры, дефис или подчёркивание.")
        return
    key = "crypto_currency" if await state.get_state() == CryptoAdminState.waiting_for_currency.state else "crypto_network"
    await storage.set_setting(key, value.upper())
    await state.clear()
    await message.answer("Настройка сохранена.")
