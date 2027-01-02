"""Background processing of crypto receipts and notifications."""
import asyncio
import hashlib
import io
import logging
import time
from html import escape

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from config import ADMINS
from keyboards_private import access_link_keyboard
from service import private_storage as storage, crypto_payments as crypto
from service.private_subscriptions import private_subscription_service as subscriptions, private_payment_success_text


def _notification_error(error):
    return f"{type(error).__name__}: {error}"[:500]


async def index_legacy_receipts(bot):
    async def index_one(item):
        try:
            buffer = io.BytesIO()
            await asyncio.wait_for(bot.download(item["file_id"], destination=buffer), timeout=20)
            await crypto.index_legacy_receipt(item["order_id"], hashlib.sha256(buffer.getbuffer()).hexdigest())
        except Exception as exc:
            logging.warning("Legacy receipt indexing failed for %s (%s)", item["order_id"], type(exc).__name__)
            await crypto.record_index_failure(item["order_id"], type(exc).__name__)
    await asyncio.gather(*(index_one(item) for item in await crypto.legacy_receipts()))


async def _deliver(bot, item, token, recipient, send):
    oid = item["order_id"]
    if not await crypto.renew_claim(oid, token):
        return False
    if not await crypto.begin_delivery(oid, recipient, token):
        return await crypto.delivery_state(oid, recipient) == "sent"
    try:
        await asyncio.wait_for(send(), timeout=45)
    except TelegramRetryAfter as exc:
        await crypto.finish_delivery(
            oid,
            recipient,
            token,
            "pending",
            exc.retry_after + 1,
            error=_notification_error(exc),
        )
    except TelegramForbiddenError as exc:
        error = _notification_error(exc)
        logging.error(
            "Telegram permanently rejected crypto delivery %s / %s: %s",
            oid,
            recipient,
            error,
        )
        await crypto.finish_delivery(
            oid,
            recipient,
            token,
            "failed",
            error=error,
        )
    except TelegramBadRequest as exc:
        logging.warning(
            "Telegram rejected crypto delivery %s / %s: %s",
            oid,
            recipient,
            _notification_error(exc),
        )
        await crypto.finish_delivery(
            oid,
            recipient,
            token,
            "pending",
            300,
            error=_notification_error(exc),
        )
    except Exception as exc:
        # A network timeout can happen after Telegram accepted the message.
        error = _notification_error(exc)
        logging.exception(
            "Crypto delivery outcome uncertain %s / %s: %s",
            oid,
            recipient,
            error,
        )
        await crypto.finish_delivery(
            oid,
            recipient,
            token,
            "uncertain",
            error=error,
        )
    else:
        await crypto.finish_delivery(oid, recipient, token, "sent")
        return True
    return False


async def process_crypto_notifications(bot: Bot):
    try:
        await index_legacy_receipts(bot)
    except Exception:
        logging.exception("Could not index historical crypto receipts")
    for item in await crypto.pending_orders():
        oid = item["order_id"]
        token = await crypto.claim_order(oid)
        if not token:
            continue
        try:
            item = await crypto.get_order(oid, item["user_id"])
            if not item:
                continue
            result = await crypto.settle(oid, item["user_id"])
            if not result.get("accepted"):
                logging.error("Crypto settlement rejected for %s: %s", oid, result.get("reason"))
                continue
            sub = result["subscription"]
            item = await crypto.get_order(oid, item["user_id"])
            if not item["access_snapshot_set"]:
                await crypto.save_delivery_data(oid, token, expiry=sub["expires_at"], snapshot=True)
                item["access_until"] = sub["expires_at"]
            if (not item["user_sent"] and not item["invite_abandoned"]
                    and item["invite_next_at"] <= time.time()
                    and await crypto.delivery_state(oid, "user")
                    not in {"failed", "uncertain"}):
                lang = await storage.get_user_language(item["user_id"])
                link = item["invite_link"]
                if not link:
                    try:
                        link = await asyncio.wait_for(subscriptions.create_invite_link(bot, item["user_id"]), timeout=30)
                        if link and not await crypto.save_delivery_data(oid, token, link=link):
                            link = None
                    except Exception:
                        logging.exception("Crypto invite creation failed for %s", oid)
                        link = None
                    if not link:
                        await crypto.defer_invite(oid, token, abandoned=not await storage.has_valid_subscription(item["user_id"]))
                if link:
                    if await _deliver(bot, item, token, "user", lambda: bot.send_message(
                        item["user_id"], private_payment_success_text(
                            {"is_lifetime": item["is_lifetime"], "expires_at": item["access_until"]}, lang),
                        reply_markup=access_link_keyboard(link, lang))):
                        await crypto.mark_sent(oid, "user_sent")
                        item["user_sent"] = 1
            if not item["admin_sent"]:
                user = await storage.get_user(item["user_id"])
                expiry = storage.format_moscow_datetime(item["access_until"]) if item["access_until"] else "Бессрочно"
                caption = (
                    "💰 Оплата криптовалютой\n\n"
                    f"Пользователь: {escape((user or {}).get('display_name') or str(item['user_id']))}\n"
                    f"Username: {escape('@' + (user or {}).get('username')) if (user or {}).get('username') else '—'}\n"
                    f"Telegram ID: {item['user_id']}\n"
                    f"Тариф: {escape(item['tariff_name_ru'])}\n"
                    f"Сумма: {item['amount_crypto']} {escape(item['coin'])}\n"
                    f"Доступ до: {escape(expiry)}\n\n"
                    "✅ Доступ активирован. "
                    + ("Приглашение отправлено.\n" if item["user_sent"] else "Приглашение ожидает отправки.\n")
                    + "Статус оплаты: предоставлен скриншот, поступление средств не проверено."
                )
                for admin_id in ADMINS:
                    if await crypto.admin_received(oid, admin_id):
                        continue
                    recipient = f"admin:{admin_id}"
                    if await crypto.delivery_state(oid, recipient) in {
                        "failed",
                        "uncertain",
                    }:
                        continue
                    method = bot.send_document if item["media_type"] == "document" else bot.send_photo
                    if await _deliver(bot, item, token, recipient, lambda: method(
                            admin_id, item["file_id"], caption=caption, parse_mode="HTML")):
                        await crypto.mark_admin_received(oid, admin_id)
                if not ADMINS or all([
                    await crypto.admin_received(oid, aid) or
                    await crypto.delivery_state(oid, f"admin:{aid}")
                    in {"failed", "uncertain"}
                    for aid in ADMINS
                ]):
                    await crypto.mark_sent(oid, "admin_sent")
        except Exception:
            logging.exception("Crypto notification failed for order %s", oid)
        finally:
            await crypto.release_claim(oid, token)



class CryptoWorker:
    def __init__(self):
        self._event = asyncio.Event()
        self._stopping = False
        self._task = None

    def wake(self):
        self._event.set()

    async def start(self, bot):
        if self._task and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(bot), name="crypto-payments")

    async def _run(self, bot):
        while not self._stopping:
            self._event.clear()
            try:
                await process_crypto_notifications(bot)
            except Exception:
                logging.exception("Crypto worker cycle failed")
            if not self._stopping:
                try:
                    await asyncio.wait_for(self._event.wait(), timeout=15)
                except asyncio.TimeoutError:
                    pass

    async def stop(self):
        self._stopping = True
        self.wake()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=60)
            except asyncio.TimeoutError:
                logging.warning("Crypto worker stopped with unfinished deliveries")
            self._task = None


crypto_worker = CryptoWorker()
