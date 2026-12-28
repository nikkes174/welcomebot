"""Paid access and expiry processing for the private Telegram channel."""

import asyncio
import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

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
from keyboards_private import subscription_renewal_keyboard
from service import private_storage


MAX_SUBSCRIPTION_REMINDER_ATTEMPTS = 5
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


class PrivateChannelUnavailable(RuntimeError):
    """The bot cannot safely issue or revoke channel access right now."""


class PrivateChannelNotConfigured(PrivateChannelUnavailable):
    pass


class PrivateSubscriptionService:
    def __init__(self, interval_seconds: int = SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS):
        self.interval_seconds = interval_seconds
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

    async def process_successful_payment(
        self,
        bot: Bot,
        order_id: str,
        *,
        user_id: int,
        currency: str,
        total_amount: int,
        payment_charge_id: str,
    ) -> dict:
        event = {
            "order_id": order_id,
            "user_id": user_id,
            "currency": currency,
            "total_amount": total_amount,
            "payment_charge_id": payment_charge_id,
        }
        async with self._payment_lock:
            await asyncio.to_thread(self._append_payment_event, event)
            result = await self.settle_payment(
                bot,
                order_id,
                user_id=user_id,
                currency=currency,
                total_amount=total_amount,
                payment_charge_id=payment_charge_id,
            )
            if result.get("accepted") is True:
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
                    order_id,
                    result.get("reason", "unconfirmed"),
                    self._payment_journal_path(),
                )
            return result

    async def replay_pending_payments(self) -> int:
        """Retry events; rejected or failed records remain for manual review."""
        async with self._payment_lock:
            events = await asyncio.to_thread(self._read_payment_events)
            completed = 0
            unresolved = []
            for event in events:
                try:
                    async with self._user_locks[event["user_id"]]:
                        result = await private_storage.settle_star_payment(
                            event["order_id"],
                            user_id=event["user_id"],
                            currency=event["currency"],
                            total_amount=event["total_amount"],
                            payment_charge_id=event["payment_charge_id"],
                        )
                except Exception:
                    logging.exception(
                        "Could not replay a journaled Telegram Stars payment; "
                        "event retained for reconciliation in %s",
                        self._payment_journal_path(),
                    )
                    unresolved.append(event)
                    continue
                if result.get("accepted") is True:
                    completed += 1
                else:
                    unresolved.append(event)
                    logging.warning(
                        "Journaled payment remains unresolved "
                        "(order %s, reason %s, journal %s)",
                        event.get("order_id", "unknown"),
                        result.get("reason", "unconfirmed"),
                        self._payment_journal_path(),
                    )
            await asyncio.to_thread(self._write_payment_events, unresolved)
            return completed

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
    ) -> dict:
        async with self._user_locks[user_id]:
            result = await private_storage.settle_star_payment(
                order_id,
                user_id=user_id,
                currency=currency,
                total_amount=total_amount,
                payment_charge_id=payment_charge_id,
            )
            if not result["accepted"]:
                return result
            subscription = result["subscription"]
            is_lifetime = bool(subscription["is_lifetime"])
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
        return invite.invite_link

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
                on_expiry_day = (
                    expires_at is not None
                    and current.astimezone(private_storage.MOSCOW_TZ).date()
                    == expires_at.astimezone(
                        private_storage.MOSCOW_TZ
                    ).date()
                )
                last_day_reminder = job["reminder_type"] == "last_day"
                allow_after_expiry = last_day_reminder and on_expiry_day
                if (
                    subscription is None
                    or (
                        subscription["status"] != "active"
                        and not (
                            subscription["status"] == "expired"
                            and allow_after_expiry
                        )
                    )
                    or subscription["is_lifetime"]
                    or expires_at is None
                    or subscription["expires_at"] != job["expires_at"]
                    or (expires_at <= current and not allow_after_expiry)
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
                scheduled_at = datetime.fromisoformat(job["scheduled_at"])
                delivery_grace = timedelta(
                    seconds=max(1, self.interval_seconds * 2)
                )
                if (
                    job["attempts"] == 0
                    and current > scheduled_at + delivery_grace
                ):
                    await private_storage.skip_subscription_reminder(
                        user_id,
                        job["expires_at"],
                        job["reminder_type"],
                        "Reminder delivery time was missed",
                    )
                    continue
                first_reminder_at = (
                    datetime.fromisoformat(job["expires_at"])
                    - timedelta(hours=24)
                )
                if (
                    job["reminder_type"] == "last_day"
                    and first_reminder_at > current
                ):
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
