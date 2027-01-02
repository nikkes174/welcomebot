"""Paid access and expiry processing for the private Telegram channel."""

import asyncio
import json
import logging
import os
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.types import InlineKeyboardMarkup

from config import (
    PRIVATE_CHANNEL_ID,
    PROTOCOL_DB_PATH,
    SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS,
)
from keyboards_private import (
    access_link_keyboard,
    subscription_renewal_keyboard,
)
from service import private_storage
from service.payment import (
    ACTIVE_PROVIDER_STATUSES,
    IDEMPOTENCY_KEY_TTL,
    PaymentNeedsReview,
    PaymentService,
    payment_service,
)


MAX_SUBSCRIPTION_REMINDER_ATTEMPTS = 5
MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS = (
    private_storage.MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS
)
PRIVATE_PAYMENT_SUCCESS_COPY = {
    "ru": {
        "paid": "Оплата подтверждена. Доступ активирован до {date}.",
        "paid_lifetime": "Оплата подтверждена. Бессрочный доступ активирован.",
    },
    "en": {
        "paid": "Payment confirmed. Your access is active until {date}.",
        "paid_lifetime": "Payment confirmed. Lifetime access activated.",
    },
}
SUBSCRIPTION_REMINDER_TEXT = {
    "ru": {
        "day_before": (
            "Твоя подписка закончится завтра. Продли её, чтобы сохранить доступ."
        ),
        "last_day": (
            "Сегодня последний день подписки. Продли её, чтобы сохранить доступ."
        ),
    },
    "en": {
        "day_before": (
            "Your subscription ends tomorrow. Renew to keep your access."
        ),
        "last_day": (
            "Today is the last day of your subscription. Renew to keep your access."
        ),
    },
}


def private_payment_success_text(
    subscription: dict,
    language: str,
) -> str:
    selected = language if language in PRIVATE_PAYMENT_SUCCESS_COPY else "ru"
    copy = PRIVATE_PAYMENT_SUCCESS_COPY[selected]
    if (
        subscription.get("is_lifetime")
        or subscription.get("expires_at") is None
    ):
        return copy["paid_lifetime"]
    return copy["paid"].format(
        date=private_storage.format_moscow_datetime(
            subscription["expires_at"],
            language=selected,
        )
    )


def _normalize_payment_time(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _private_notification_failure_kind(
    error: Exception,
    *,
    send_started: bool,
) -> str:
    if isinstance(error, (TelegramRetryAfter, TelegramServerError)):
        return "transient"
    if isinstance(error, TelegramNetworkError):
        return "uncertain" if send_started else "transient"
    if isinstance(error, TelegramAPIError):
        return "permanent"
    if send_started:
        return "uncertain"
    if isinstance(error, (ConnectionError, OSError, TimeoutError)):
        return "transient"
    return "permanent"


class PrivateChannelUnavailable(RuntimeError):
    """The bot cannot safely issue or revoke channel access right now."""


class PrivateChannelNotConfigured(PrivateChannelUnavailable):
    pass


class PrivateSubscriptionService:
    def __init__(
        self,
        interval_seconds: int = SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS,
        payment_gateway: PaymentService | None = None,
    ):
        self.interval_seconds = interval_seconds
        self.payment_gateway = payment_gateway or payment_service
        self._user_locks: defaultdict[int, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        self._payment_lock = asyncio.Lock()
        self._worker: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @staticmethod
    def _payment_journal_path() -> str:
        database_path = os.path.abspath(
            os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH)
        )
        return f"{database_path}.successful-payments.jsonl"

    @classmethod
    def _append_payment_event(cls, event: dict) -> None:
        path = cls._payment_journal_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        events = cls._read_payment_events()
        if event not in events:
            cls._write_payment_events(events + [event])

    @classmethod
    def _read_payment_events(cls) -> list[dict]:
        path = cls._payment_journal_path()
        try:
            with open(path, "r", encoding="utf-8") as journal:
                return [json.loads(line) for line in journal if line.strip()]
        except FileNotFoundError:
            return []

    @classmethod
    def _write_payment_events(cls, events: list[dict]) -> None:
        path = cls._payment_journal_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        temporary_path = f"{path}.tmp"
        with open(temporary_path, "w", encoding="utf-8", newline="\n") as journal:
            for event in events:
                journal.write(json.dumps(event, separators=(",", ":")) + "\n")
            journal.flush()
            os.fsync(journal.fileno())
        os.replace(temporary_path, path)

    async def record_successful_payment(
        self,
        order_id: str,
        *,
        user_id: int,
        currency: str,
        total_amount: int,
        payment_charge_id: str,
        paid_at: datetime | None = None,
    ) -> dict:
        paid_at = _normalize_payment_time(paid_at)
        event = {
            "order_id": order_id,
            "user_id": user_id,
            "currency": currency,
            "total_amount": total_amount,
            "payment_charge_id": payment_charge_id,
        }
        if paid_at is not None:
            event["paid_at"] = paid_at.isoformat()
        async with self._payment_lock:
            await asyncio.to_thread(self._append_payment_event, event)
        return event

    async def process_successful_payment(
        self, bot: Bot, order_id: str, *, user_id: int, currency: str,
        total_amount: int, payment_charge_id: str, paid_at: datetime | None = None,
    ) -> dict:
        event = await self.record_successful_payment(
            order_id, user_id=user_id, currency=currency, total_amount=total_amount,
            payment_charge_id=payment_charge_id, paid_at=paid_at,
        )
        result = await self.settle_payment(
            bot, order_id, user_id=user_id, currency=currency,
            total_amount=total_amount, payment_charge_id=payment_charge_id, paid_at=paid_at,
        )
        if result.get("accepted") is True:
            async with self._payment_lock:
                events = await asyncio.to_thread(self._read_payment_events)
                if event in events:
                    await asyncio.to_thread(
                        self._write_payment_events,
                        [
                            stored_event
                            for stored_event in events
                            if stored_event != event
                        ],
                    )
        else:
            logging.warning(
                "Successful payment event retained for reconciliation "
                "(order %s, reason %s, journal %s)",
                order_id, result.get("reason", "unconfirmed"), self._payment_journal_path(),
            )
        return result

    async def replay_pending_payments(self) -> int:
        """Retry events without holding the journal lock during settlement."""
        async with self._payment_lock:
            events = await asyncio.to_thread(self._read_payment_events)
        completed = []
        for event in events:
            try:
                paid_at_value = event.get("paid_at")
                async with self._user_locks[event["user_id"]]:
                    result = await private_storage.settle_star_payment(
                        event["order_id"],
                        user_id=event["user_id"],
                        currency=event["currency"],
                        total_amount=event["total_amount"],
                        payment_charge_id=event["payment_charge_id"],
                        paid_at=datetime.fromisoformat(paid_at_value) if paid_at_value else None,
                    )
            except Exception:
                logging.exception(
                    "Could not replay a journaled payment; event retained in %s",
                    self._payment_journal_path(),
                )
                continue
            if result.get("accepted") is True:
                completed.append(event)
            else:
                logging.warning(
                    "Journaled payment remains unresolved (order %s, reason %s, journal %s)",
                    event.get("order_id", "unknown"),
                    result.get("reason", "unconfirmed"), self._payment_journal_path(),
                )
        if completed:
            async with self._payment_lock:
                current = await asyncio.to_thread(self._read_payment_events)
                await asyncio.to_thread(
                    self._write_payment_events, [e for e in current if e not in completed]
                )
        return len(completed)

    async def check_channel_access(self, bot: Bot) -> None:
        if PRIVATE_CHANNEL_ID is None:
            raise PrivateChannelNotConfigured(
                "PRIVATE_CHANNEL_ID is not configured"
            )
        try:
            channel = await bot.get_chat(PRIVATE_CHANNEL_ID)
            if channel.type != "channel":
                raise PrivateChannelUnavailable(
                    "Configured Telegram chat is not a channel"
                )
            if getattr(channel, "username", None):
                raise PrivateChannelUnavailable(
                    "Configured Telegram channel must be private"
                )
            me = await bot.get_me()
            member = await bot.get_chat_member(PRIVATE_CHANNEL_ID, me.id)
        except PrivateChannelUnavailable:
            raise
        except Exception as error:
            raise PrivateChannelUnavailable(
                "The private channel is unavailable to the bot"
            ) from error

        if member.status == "creator":
            return
        if member.status != "administrator":
            raise PrivateChannelUnavailable(
                "The bot is not an administrator of the private channel"
            )
        if not member.can_invite_users or not member.can_restrict_members:
            raise PrivateChannelUnavailable(
                "The bot lacks channel invite or member restriction rights"
            )

    async def settle_payment(
        self,
        bot: Bot,
        order_id: str,
        *,
        user_id: int,
        currency: str,
        total_amount: int,
        payment_charge_id: str,
        paid_at: datetime | None = None,
    ) -> dict:
        paid_at = _normalize_payment_time(paid_at)
        async with self._user_locks[user_id]:
            result = await private_storage.settle_star_payment(
                order_id,
                user_id=user_id,
                currency=currency,
                total_amount=total_amount,
                payment_charge_id=payment_charge_id,
                paid_at=paid_at,
            )
            return await self._attach_access_result(bot, user_id, result)

    async def _attach_access_result(
        self,
        bot: Bot,
        user_id: int,
        result: dict,
    ) -> dict:
        if not result.get("accepted"):
            return result
        subscription = result.get("subscription")
        if subscription is None:
            result["access_active"] = False
            result["invite_link"] = None
            return result
        is_lifetime = bool(subscription.get("is_lifetime")) or (
            subscription.get("expires_at") is None
        )
        expires_at = (
            datetime.fromisoformat(subscription["expires_at"])
            if subscription["expires_at"] is not None
            else None
        )
        if (
            subscription["status"] != "active"
            or (
                not is_lifetime
                and (
                    expires_at is None
                    or expires_at <= datetime.now(timezone.utc)
                )
            )
        ):
            result["access_active"] = False
            result["invite_link"] = None
            return result
        result["access_active"] = True
        try:
            invite_link = await self._create_invite_link(
                bot,
                user_id,
                subscription["expires_at"],
            )
        except Exception as error:
            logging.exception(
                "Payment was recorded, but an invite link could not be "
                "created for user %s (%s)",
                user_id,
                type(error).__name__,
            )
            result["invite_link"] = None
        else:
            result["invite_link"] = invite_link
        return result

    @staticmethod
    def _provider_payment_time(payment) -> datetime | None:
        value = PaymentService.provider_field(payment, "captured_at")
        if isinstance(value, datetime):
            return _normalize_payment_time(value)
        if isinstance(value, str):
            try:
                return _normalize_payment_time(
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                )
            except ValueError:
                return None
        return None

    @staticmethod
    def _payment_attempt_expired(order: dict) -> bool:
        try:
            created_at = datetime.fromisoformat(order["created_at"])
        except (KeyError, TypeError, ValueError):
            return True
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        else:
            created_at = created_at.astimezone(timezone.utc)
        return datetime.now(timezone.utc) - created_at >= IDEMPOTENCY_KEY_TTL

    @staticmethod
    def _private_payment_payload(order: dict, return_url: str) -> dict:
        return {
            "amount": {
                "value": f"{Decimal(order['amount_rub']):.2f}",
                "currency": "RUB",
            },
            "payment_method_data": {"type": "sbp"},
            "confirmation": {
                "type": "redirect",
                "return_url": return_url,
            },
            "capture": True,
            "description": f"Подписка «{order['tariff_name_ru']}»",
            "metadata": {
                "order_id": order["order_id"],
                "user_id": str(order["user_id"]),
                "tariff_id": str(order["tariff_id"]),
                "product_type": "private_subscription",
            },
        }

    @staticmethod
    def _private_payment_matches(
        payment,
        order: dict,
        expected_payment_id: str,
    ) -> bool:
        field = PaymentService.provider_field
        metadata = field(payment, "metadata", {}) or {}
        amount = field(payment, "amount")
        amount_value = field(amount, "value")
        currency = field(amount, "currency")
        try:
            actual_amount = Decimal(str(amount_value))
            expected_amount = Decimal(str(order["amount_rub"]))
            valid_amount = (
                actual_amount.is_finite() and actual_amount == expected_amount
            )
        except (InvalidOperation, TypeError, ValueError):
            valid_amount = False

        return bool(
            str(field(payment, "id", "")) == str(expected_payment_id)
            and str(field(metadata, "order_id", "")) == order["order_id"]
            and str(field(metadata, "user_id", "")) == str(order["user_id"])
            and str(field(metadata, "tariff_id", ""))
            == str(order["tariff_id"])
            and str(field(metadata, "product_type", ""))
            == "private_subscription"
            and currency == "RUB"
            and valid_amount
        )

    async def _process_paid_order_notifications(
        self,
        bot: Bot,
        order_id: str,
    ) -> None:
        try:
            await self.process_pending_payment_notifications(bot)
        except Exception:
            logging.exception(
                "Payment was confirmed, but its notification could not "
                "be processed for order %s",
                order_id,
            )

    async def _reconcile_stale_yookassa_order(
        self,
        bot: Bot,
        user_id: int,
        order_id: str,
    ) -> None:
        result = await self.check_yookassa_payment(
            bot,
            order_id,
            user_id=user_id,
            reconcile_review=True,
        )
        status = result.get("status")
        if status == "paid":
            await self._process_paid_order_notifications(bot, order_id)
            return
        if status == "canceled":
            return
        if status not in ACTIVE_PROVIDER_STATUSES:
            raise PaymentNeedsReview(
                "Старый платёж требует сверки. Новый заказ не создан."
            )

        stale_order = result.get("order") or await private_storage.get_private_order(
            order_id
        )
        payment_id = stale_order.get("payment_id") if stale_order else None
        if not payment_id:
            raise PaymentNeedsReview(
                "Не удалось безопасно проверить старый платёж. "
                "Новый заказ не создан."
            )

        cancel_key = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"private-yookassa-cancel:{order_id}",
        ).hex
        try:
            await self.payment_gateway.cancel_provider_payment(
                payment_id,
                cancel_key,
            )
        except Exception:
            logging.warning(
                "Could not cancel stale YooKassa payment for private order %s; "
                "checking its provider status",
                order_id,
                exc_info=True,
            )

        result = await self.check_yookassa_payment(
            bot,
            order_id,
            user_id=user_id,
            reconcile_review=True,
        )
        status = result.get("status")
        if status == "paid":
            await self._process_paid_order_notifications(bot, order_id)
            return
        if status == "canceled":
            return
        if status not in ACTIVE_PROVIDER_STATUSES:
            raise PaymentNeedsReview(
                "Старый платёж требует сверки. Новый заказ не создан."
            )

        superseded = await private_storage.update_rub_order_status(
            order_id,
            "superseded",
            "Tariff parameters changed; provider payment remains active",
        )
        if superseded:
            return

        latest = await private_storage.get_private_order(order_id)
        if latest and latest["status"] == "paid":
            result = await self.check_yookassa_payment(
                bot,
                order_id,
                user_id=user_id,
                reconcile_review=True,
            )
            if result.get("status") == "paid":
                await self._process_paid_order_notifications(bot, order_id)
                return
        if latest and latest["status"] in {"canceled", "superseded"}:
            return
        raise PaymentNeedsReview(
            "Состояние старого платежа изменилось. "
            "Повтори выбор тарифа после проверки."
        )

    async def create_yookassa_order(
        self,
        bot: Bot,
        user_id: int,
        tariff_id: int,
    ) -> dict:
        order = await private_storage.create_rub_order(user_id, tariff_id)
        while order.pop("_needs_reconciliation", False):
            await self._reconcile_stale_yookassa_order(
                bot,
                user_id,
                order["order_id"],
            )
            order = await private_storage.create_rub_order(user_id, tariff_id)
        if order["tariff_id"] != tariff_id:
            raise PaymentNeedsReview(
                "A different subscription payment is already in progress"
            )
        result = await self.check_yookassa_payment(
            bot,
            order["order_id"],
            user_id=user_id,
        )
        if result.get("status") == "paid":
            await self._process_paid_order_notifications(
                bot,
                order["order_id"],
            )
        return result

    async def check_yookassa_payment(
        self,
        bot: Bot,
        order_id: str,
        *,
        user_id: int,
        reconcile_review: bool = False,
    ) -> dict:
        async with self._user_locks[user_id]:
            order = await private_storage.get_private_order(order_id)
            if (
                order is None
                or order["user_id"] != user_id
                or order["currency"] != "RUB"
            ):
                return {"status": "not_found"}
            if order["status"] == "paid":
                settlement = {
                    "accepted": True,
                    "duplicate": True,
                    "order": order,
                    "subscription": await private_storage.get_subscription(
                        user_id
                    ),
                }
                return {
                    "status": "paid",
                    "settlement": settlement,
                    "order": order,
                }
            if order["status"] == "canceled" or (
                order["status"] == "review" and not reconcile_review
            ):
                return {"status": order["status"], "order": order}

            if not order["payment_id"]:
                if order["status"] != "creating":
                    return {"status": "review", "order": order}
                if self._payment_attempt_expired(order):
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "Payment creation idempotency window expired",
                    )
                    return {"status": "review", "order": order}
                await self.payment_gateway.prepare_return_url(bot)
                payload = self._private_payment_payload(
                    order,
                    self.payment_gateway.get_return_url(),
                )
                payment = await self.payment_gateway.create_provider_payment(
                    payload,
                    order["idempotency_key"],
                )
                payment_id = PaymentService.provider_field(payment, "id")
                if not payment_id:
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "YooKassa did not return a payment ID",
                    )
                    return {"status": "review", "order": order}
                payment_id = str(payment_id)
                if not self._private_payment_matches(
                    payment,
                    order,
                    payment_id,
                ):
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "YooKassa create response did not match the order",
                    )
                    return {"status": "review", "order": order}
                provider_status = PaymentService.provider_field(
                    payment,
                    "status",
                )
                if provider_status == "canceled":
                    await private_storage.update_rub_order_status(
                        order_id,
                        "canceled",
                    )
                    return {"status": "canceled", "order": order}
                if provider_status not in (
                    *ACTIVE_PROVIDER_STATUSES,
                    "succeeded",
                ):
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        f"Unknown YooKassa status: {provider_status!r}",
                    )
                    return {"status": "review", "order": order}
                confirmation = PaymentService.provider_field(
                    payment,
                    "confirmation",
                )
                confirmation_url = PaymentService.provider_field(
                    confirmation,
                    "confirmation_url",
                )
                if (
                    provider_status in ACTIVE_PROVIDER_STATUSES
                    and not confirmation_url
                ):
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "YooKassa did not return a confirmation URL",
                    )
                    return {"status": "review", "order": order}
                bound_status = (
                    "pending" if provider_status == "succeeded" else provider_status
                )
                order = await private_storage.bind_rub_provider_payment(
                    order_id,
                    payment_id,
                    confirmation_url,
                    bound_status,
                )
                if order is None:
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "YooKassa payment ID is already bound to another order",
                    )
                    return {"status": "review"}
                if provider_status != "succeeded":
                    return {"status": provider_status, "order": order}

            payment = await self.payment_gateway.get_provider_payment(
                order["payment_id"]
            )
            if not self._private_payment_matches(
                payment,
                order,
                order["payment_id"],
            ):
                await private_storage.update_rub_order_status(
                    order_id,
                    "review",
                    "YooKassa payment did not match the stored order",
                )
                return {"status": "review", "order": order}

            provider_status = PaymentService.provider_field(payment, "status")
            if provider_status in ACTIVE_PROVIDER_STATUSES:
                confirmation = PaymentService.provider_field(
                    payment,
                    "confirmation",
                )
                confirmation_url = PaymentService.provider_field(
                    confirmation,
                    "confirmation_url",
                ) or order.get("confirmation_url")
                if not confirmation_url and order["status"] not in {
                    "review",
                    "superseded",
                }:
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "YooKassa payment has no confirmation URL",
                    )
                    return {"status": "review", "order": order}
                if order["status"] not in {"review", "superseded"}:
                    await private_storage.bind_rub_provider_payment(
                        order_id,
                        order["payment_id"],
                        confirmation_url,
                        provider_status,
                    )
                order["confirmation_url"] = confirmation_url
                order["status"] = provider_status
                return {"status": provider_status, "order": order}
            if provider_status == "canceled":
                await private_storage.update_rub_order_status(
                    order_id,
                    "canceled",
                )
                order["status"] = "canceled"
                return {"status": "canceled", "order": order}
            if provider_status != "succeeded" or (
                PaymentService.provider_field(payment, "paid") is not True
            ):
                await private_storage.update_rub_order_status(
                    order_id,
                    "review",
                    "Succeeded YooKassa payment was not marked paid",
                )
                return {"status": "review", "order": order}
            paid_at = self._provider_payment_time(payment)
            if paid_at is None:
                await private_storage.update_rub_order_status(
                    order_id,
                    "review",
                    "YooKassa payment has no valid capture timestamp",
                )
                return {"status": "review", "order": order}

            result = await private_storage.settle_yookassa_payment(
                order_id,
                user_id=user_id,
                amount_rub=order["amount_rub"],
                payment_id=order["payment_id"],
                paid_at=paid_at,
            )
            if not result.get("accepted"):
                if result.get("reason") in {
                    "duplicate_payment_id",
                    "payment_mismatch",
                }:
                    await private_storage.update_rub_order_status(
                        order_id,
                        "review",
                        "Verified payment could not be recorded safely",
                    )
                return {"status": "review", "order": order, "settlement": result}
            return {
                "status": "paid",
                "order": result["order"],
                "settlement": result,
            }

    async def process_open_yookassa_payments(self, bot: Bot) -> int:
        orders = await private_storage.get_open_rub_orders()
        settled = 0
        for order in orders:
            try:
                result = await self.check_yookassa_payment(
                    bot,
                    order["order_id"],
                    user_id=order["user_id"],
                )
            except Exception:
                logging.exception(
                    "Could not reconcile YooKassa private order %s",
                    order["order_id"],
                )
                continue
            if result.get("status") == "paid":
                settled += 1
        await self.process_pending_payment_notifications(bot)
        return settled

    async def process_pending_payment_notifications(self, bot: Bot) -> int:
        notifications = await private_storage.get_due_private_payment_notifications()
        sent = 0
        for notification in notifications:
            order_id = notification["order_id"]
            claimed = await private_storage.claim_private_payment_notification(
                order_id
            )
            if claimed is None:
                continue
            send_started = False
            message_sent = False
            try:
                subscription = await private_storage.get_subscription(
                    claimed["user_id"]
                )
                if subscription is None:
                    raise RuntimeError(
                        "Paid subscription is missing for notification"
                    )
                language = await private_storage.get_user_language(
                    claimed["user_id"]
                )
                invite_link = None
                if await private_storage.has_valid_subscription(
                    claimed["user_id"]
                ):
                    invite_link = await self.create_invite_link(
                        bot,
                        claimed["user_id"],
                    )
                    if invite_link is None:
                        raise RuntimeError(
                            "Active subscription has no invite link"
                        )
                reply_markup = (
                    access_link_keyboard(invite_link, language)
                    if invite_link
                    else None
                )
                text = private_payment_success_text(subscription, language)
                send_started = True
                await bot.send_message(
                    claimed["user_id"],
                    text,
                    reply_markup=reply_markup,
                )
                message_sent = True
                marked = (
                    await private_storage.mark_private_payment_notification_sent(
                        order_id
                    )
                )
                if not marked:
                    raise RuntimeError(
                        "Notification was sent but its state was not updated"
                    )
                sent += 1
            except Exception as error:
                failure_kind = (
                    "uncertain"
                    if message_sent
                    else _private_notification_failure_kind(
                        error,
                        send_started=send_started,
                    )
                )
                error_reason = f"{type(error).__name__}: {error}"[:500]
                if failure_kind == "transient":
                    retry_delay = max(1, self.interval_seconds)
                    retry_after = getattr(error, "retry_after", None)
                    if retry_after is not None:
                        try:
                            retry_delay = max(
                                retry_delay,
                                int(float(retry_after)),
                            )
                        except (TypeError, ValueError):
                            pass
                    try:
                        deferred = (
                            await private_storage.defer_private_payment_notification(
                                order_id,
                                error_reason,
                                retry_delay,
                            )
                        )
                    except Exception:
                        logging.exception(
                            "Could not persist retry state for private payment "
                            "notification order %s",
                            order_id,
                        )
                        continue
                    if claimed["attempts"] >= (
                        MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS
                    ):
                        logging.error(
                            "Private payment notification for order %s failed "
                            "after %s attempts: %s",
                            order_id,
                            claimed["attempts"],
                            error_reason,
                        )
                    elif deferred:
                        logging.warning(
                            "Temporary private payment notification failure for "
                            "order %s; retry %s/%s scheduled: %s",
                            order_id,
                            claimed["attempts"],
                            MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS,
                            error_reason,
                        )
                elif failure_kind == "uncertain":
                    try:
                        mark_uncertain = (
                            private_storage.mark_private_payment_notification_uncertain
                        )
                        await mark_uncertain(order_id, error_reason)
                    except Exception:
                        logging.exception(
                            "Could not persist uncertain outcome for private "
                            "payment notification order %s",
                            order_id,
                        )
                    logging.warning(
                        "Private payment notification outcome is uncertain for "
                        "order %s; retry suppressed to avoid duplicates: %s",
                        order_id,
                        error_reason,
                    )
                else:
                    try:
                        mark_failed = (
                            private_storage.mark_private_payment_notification_failed
                        )
                        await mark_failed(order_id, error_reason)
                    except Exception:
                        logging.exception(
                            "Could not persist failed state for private payment "
                            "notification order %s",
                            order_id,
                        )
                    logging.error(
                        "Permanent private payment notification failure for "
                        "order %s: %s",
                        order_id,
                        error_reason,
                    )
        try:
            await self.process_admin_payment_notifications(bot)
        except Exception:
            logging.exception("Could not process admin payment notifications")
        return sent

    async def process_admin_payment_notifications(self, bot: Bot) -> int:
        sent = 0
        for row in await private_storage.due_admin_payment_notifications():
            order_id, admin_id = row["order_id"], row["admin_id"]
            claimed = await private_storage.claim_admin_payment_notification(order_id, admin_id)
            if not claimed:
                continue
            period = "Бессрочно" if claimed["is_lifetime"] else f"{claimed['duration_days']} дней"
            text = (
                "💰 Успешная оплата\n\n"
                f"Пользователь: {claimed['user_label']}\n"
                f"Telegram ID: {claimed['user_id']}\n"
                f"Период: {period}"
            )
            try:
                await bot.send_message(admin_id, text, parse_mode=None)
            except TelegramRetryAfter as exc:
                await private_storage.finish_admin_payment_notification(
                    order_id, admin_id, "pending", type(exc).__name__, exc.retry_after + 1
                )
            except TelegramAPIError as exc:
                status = "uncertain" if isinstance(exc, (TelegramNetworkError, TelegramServerError)) else "failed"
                await private_storage.finish_admin_payment_notification(
                    order_id, admin_id, status, type(exc).__name__
                )
            except Exception as exc:
                await private_storage.finish_admin_payment_notification(
                    order_id, admin_id, "uncertain", type(exc).__name__
                )
                logging.exception("Admin payment notification outcome unknown for %s", order_id)
            else:
                await private_storage.finish_admin_payment_notification(order_id, admin_id, "sent")
                sent += 1
        return sent

    async def create_invite_link(self, bot: Bot, user_id: int) -> str | None:
        async with self._user_locks[user_id]:
            if not await private_storage.has_valid_subscription(user_id):
                return None
            subscription = await private_storage.get_subscription(user_id)
            if subscription is None:
                return None
            return await self._create_invite_link(
                bot,
                user_id,
                subscription["expires_at"],
            )

    async def _create_invite_link(
        self,
        bot: Bot,
        user_id: int,
        expires_at: str | None,
    ) -> str:
        if PRIVATE_CHANNEL_ID is None:
            raise PrivateChannelNotConfigured(
                "PRIVATE_CHANNEL_ID is not configured"
            )
        await bot.unban_chat_member(
            chat_id=PRIVATE_CHANNEL_ID,
            user_id=user_id,
            only_if_banned=True,
        )
        invite_options = {
            "chat_id": PRIVATE_CHANNEL_ID,
            "creates_join_request": True,
        }
        if expires_at is not None:
            invite_options["expire_date"] = datetime.fromisoformat(expires_at)
        invite = await bot.create_chat_invite_link(**invite_options)
        invite_link = invite.invite_link
        try:
            await private_storage.save_subscription_invite_link(
                user_id,
                invite_link,
                expires_at,
            )
        except Exception:
            try:
                await bot.revoke_chat_invite_link(
                    chat_id=PRIVATE_CHANNEL_ID,
                    invite_link=invite_link,
                )
            except Exception:
                logging.exception(
                    "Could not revoke an unpersisted invite link for user %s",
                    user_id,
                )
            raise
        return invite_link

    async def revoke_subscription_invite_link(
        self,
        bot: Bot,
        user_id: int,
        invite_link: str,
    ) -> None:
        async with self._user_locks[user_id]:
            storage_error = None
            marked_revoked = False
            try:
                marked_revoked = (
                    await private_storage.mark_subscription_invite_link_revoked(
                        user_id,
                        invite_link,
                    )
                )
            except Exception as error:
                storage_error = error

            if not marked_revoked and storage_error is None:
                return
            if PRIVATE_CHANNEL_ID is None:
                logging.error(
                    "Cannot revoke a consumed invite link for user %s: "
                    "PRIVATE_CHANNEL_ID is not configured",
                    user_id,
                )
            else:
                try:
                    await bot.revoke_chat_invite_link(
                        chat_id=PRIVATE_CHANNEL_ID,
                        invite_link=invite_link,
                    )
                    await private_storage.mark_subscription_invite_link_provider_revoked(
                        user_id,
                        invite_link,
                    )
                except Exception:
                    logging.exception(
                        "Could not revoke a consumed invite link for user %s",
                        user_id,
                    )
            if storage_error is not None:
                raise storage_error

    async def expire_due_subscriptions(self, bot: Bot) -> int:
        if PRIVATE_CHANNEL_ID is None:
            logging.warning(
                "Subscription expiry check skipped: PRIVATE_CHANNEL_ID "
                "is not configured."
            )
            return 0

        expired = 0
        due = await private_storage.get_due_subscriptions()
        for candidate in due:
            user_id = candidate["user_id"]
            async with self._user_locks[user_id]:
                current = await private_storage.get_subscription(user_id)
                if (
                    current is None
                    or current["status"] != "active"
                    or current["expires_at"] != candidate["expires_at"]
                    or datetime.fromisoformat(current["expires_at"])
                    > datetime.now(timezone.utc)
                ):
                    continue
                try:
                    await bot.ban_chat_member(
                        chat_id=PRIVATE_CHANNEL_ID,
                        user_id=user_id,
                    )
                except Exception as error:
                    logging.exception(
                        "Could not remove expired subscriber %s (%s)",
                        user_id,
                        type(error).__name__,
                    )
                    continue
                changed = await private_storage.mark_subscription_expired(
                    user_id,
                    candidate["expires_at"],
                )
                if changed:
                    expired += 1
        return expired

    async def process_due_subscription_reminders(
        self,
        bot: Bot,
        now: datetime | None = None,
    ) -> int:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        current = current.astimezone(timezone.utc)
        jobs = await private_storage.get_due_subscription_reminders(current)
        sent = 0

        for job in jobs:
            user_id = job["user_id"]
            async with self._user_locks[user_id]:
                subscription = await private_storage.get_subscription(user_id)
                expires_at = (
                    datetime.fromisoformat(subscription["expires_at"])
                    if subscription is not None
                    and subscription["expires_at"] is not None
                    else None
                )
                if (
                    subscription is None
                    or subscription["status"] != "active"
                    or subscription["is_lifetime"]
                    or expires_at is None
                    or subscription["expires_at"] != job["expires_at"]
                    or expires_at <= current
                ):
                    await private_storage.skip_subscription_reminder(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        "Subscription changed before delivery",
                    )
                    continue

                if datetime.fromisoformat(
                    job["created_at"]
                ) > datetime.fromisoformat(job["scheduled_at"]):
                    await private_storage.skip_subscription_reminder(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        "Reminder was scheduled after its delivery time",
                    )
                    continue
                if job["reminder_type"] == "day_before":
                    next_reminder_at = (
                        private_storage.next_subscription_reminder_at(
                            job["expires_at"],
                            job["reminder_type"],
                        )
                    )
                    if next_reminder_at is None or current >= next_reminder_at:
                        await private_storage.skip_subscription_reminder(
                            user_id,
                            job["expires_at"],
                            job["reminder_type"],
                            "Next reminder time has passed",
                        )
                        continue

                claimed = await private_storage.claim_subscription_reminder(
                    user_id,
                    job["expires_at"],
                    job["reminder_type"],
                    current,
                )
                if claimed is None:
                    continue

                language = await private_storage.get_user_language(user_id)
                text = SUBSCRIPTION_REMINDER_TEXT.get(
                    language,
                    SUBSCRIPTION_REMINDER_TEXT["ru"],
                )[job["reminder_type"]]
                reply_markup: InlineKeyboardMarkup = (
                    subscription_renewal_keyboard(language)
                )
                try:
                    await bot.send_message(
                        chat_id=user_id,
                        text=text,
                        reply_markup=reply_markup,
                    )
                except asyncio.CancelledError:
                    raise
                except TelegramRetryAfter as error:
                    retry_after = max(1, int(error.retry_after))
                    await self._defer_or_fail_subscription_reminder(
                        claimed,
                        current,
                        error,
                        retry_after,
                    )
                    continue
                except TelegramServerError as error:
                    retry_after = min(
                        900,
                        30 * (2 ** max(0, claimed["attempts"] - 1)),
                    )
                    await self._defer_or_fail_subscription_reminder(
                        claimed,
                        current,
                        error,
                        retry_after,
                    )
                    continue
                except TelegramNetworkError as error:
                    # The request may have reached Telegram even when its
                    # response did not, so retrying could send a duplicate.
                    await private_storage.mark_subscription_reminder_failed(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        "Delivery outcome unknown: Telegram network error",
                    )
                    logging.warning(
                        "Subscription reminder delivery outcome is unknown "
                        "for user %s; retry suppressed",
                        user_id,
                        exc_info=error,
                    )
                    continue
                except TelegramAPIError as error:
                    await private_storage.mark_subscription_reminder_failed(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        f"{type(error).__name__}: {error}",
                    )
                    logging.warning(
                        "Telegram rejected subscription reminder for user %s "
                        "(%s)",
                        user_id,
                        type(error).__name__,
                    )
                    continue
                except Exception as error:
                    await private_storage.mark_subscription_reminder_failed(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        f"{type(error).__name__}: {error}",
                    )
                    logging.exception(
                        "Could not send subscription reminder to user %s",
                        user_id,
                    )
                    continue

                persisted = await private_storage.mark_subscription_reminder_sent(
                    user_id,
                    job["expires_at"],
                    job["reminder_type"],
                    current,
                )
                if persisted:
                    sent += 1
                else:
                    logging.error(
                        "Sent subscription reminder for user %s but could not "
                        "persist its delivery state",
                        user_id,
                    )

        return sent

    async def _defer_or_fail_subscription_reminder(
        self,
        claimed: dict,
        now: datetime,
        error: Exception,
        retry_after_seconds: int,
    ) -> None:
        user_id = claimed["user_id"]
        expires_at = claimed["expires_at"]
        reminder_type = claimed["reminder_type"]
        if claimed["attempts"] >= MAX_SUBSCRIPTION_REMINDER_ATTEMPTS:
            await private_storage.mark_subscription_reminder_failed(
                user_id,
                expires_at,
                reminder_type,
                f"Retry limit reached: {type(error).__name__}",
            )
            logging.warning(
                "Subscription reminder retry limit reached for user %s",
                user_id,
            )
            return
        await private_storage.defer_subscription_reminder(
            user_id,
            expires_at,
            reminder_type,
            now + timedelta(seconds=retry_after_seconds),
            f"{type(error).__name__}: {error}",
        )

    async def start(self, bot: Bot) -> None:
        if self._worker is not None and not self._worker.done():
            return
        await private_storage.initialize_private_storage()
        unresolved = await private_storage.fail_unresolved_subscription_reminders()
        if unresolved:
            logging.warning(
                "Suppressed %s subscription reminder retry/retries after "
                "restart because delivery outcomes were unknown",
                unresolved,
            )
        await private_storage.recover_admin_payment_notifications()
        recovered_notifications = (
            await private_storage.recover_inflight_private_payment_notifications()
        )
        if recovered_notifications:
            logging.info(
                "Recovered %s private payment notification(s) after restart",
                recovered_notifications,
            )
        self._stop.clear()
        self._worker = asyncio.create_task(
            self._run_expiry_worker(bot),
            name="private-subscription-expiry",
        )

    async def _run_expiry_worker(self, bot: Bot) -> None:
        while not self._stop.is_set():
            try:
                await self.replay_pending_payments()
            except Exception:
                logging.exception("Payment recovery cycle failed")
            try:
                await self.process_open_yookassa_payments(bot)
            except Exception:
                logging.exception(
                    "YooKassa private payment recovery cycle failed"
                )
            try:
                await self.process_due_subscription_reminders(bot)
            except Exception:
                logging.exception("Subscription reminder cycle failed")
            try:
                await self.expire_due_subscriptions(bot)
            except Exception:
                logging.exception("Subscription expiry cycle failed")
            try:
                await asyncio.wait_for(
                    self._stop.wait(),
                    timeout=self.interval_seconds,
                )
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        self._stop.set()
        if self._worker is not None:
            await self._worker
            self._worker = None


private_subscription_service = PrivateSubscriptionService()
