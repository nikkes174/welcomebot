"""Paid access and expiry processing for the private Telegram channel."""

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone

from aiogram import Bot

from config import (
    PRIVATE_CHANNEL_ID,
    SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS,
)
from service import private_storage


class PrivateChannelNotConfigured(RuntimeError):
    pass


class PrivateSubscriptionService:
    def __init__(self, interval_seconds: int = SUBSCRIPTION_EXPIRY_INTERVAL_SECONDS):
        self.interval_seconds = interval_seconds
        self._user_locks: defaultdict[int, asyncio.Lock] = defaultdict(
            asyncio.Lock
        )
        self._worker: asyncio.Task | None = None
        self._stop = asyncio.Event()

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
