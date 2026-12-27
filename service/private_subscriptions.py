"""Paid access and expiry processing for the private Telegram channel."""

import asyncio
import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone

from aiogram import Bot

from config import (
    PRIVATE_CHANNEL_ID,
    PROTOCOL_DB_PATH,
    SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS,
)
from service import private_storage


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
            expires_at = datetime.fromisoformat(subscription["expires_at"])
            if (
                subscription["status"] != "active"
                or expires_at <= datetime.now(timezone.utc)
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
        expires_at: str,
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
        invite = await bot.create_chat_invite_link(
            chat_id=PRIVATE_CHANNEL_ID,
            expire_date=datetime.fromisoformat(expires_at),
            creates_join_request=True,
        )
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

    async def start(self, bot: Bot) -> None:
        if self._worker is not None and not self._worker.done():
            return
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
