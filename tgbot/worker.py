import asyncio
import logging
from datetime import datetime, timezone

from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramRetryAfter, TelegramServerError, TelegramForbiddenError, TelegramBadRequest

log = logging.getLogger(__name__)


class ReminderWorker:
    def __init__(self, store, bot, admins):
        self.store, self.bot, self.admins = store, bot, set(admins)

    async def tick(self, now=None):
        # Configuration changes and competing workers must wait until the
        # Telegram result has been acknowledged in SQLite.
        async with self.store.serialized():
            await self._tick(now)

    async def _tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        for _ in range(100):
            rows = await self.store.claim_due(now, limit=1)
            if not rows:
                break
            row = rows[0]
            if row["owner"] not in self.admins:
                await self.store.pause(row["owner"], row["id"])
                continue
            if not await self.store.current(row["id"], row["token"]):
                continue
            try:
                await self.bot.send_message(row["owner"], "🔔 Напоминание\n\n" + row["text"])
            except TelegramRetryAfter as exc:
                await self.store.failed(row["id"], row["token"], now, exc.retry_after)
            except (TelegramNetworkError, TelegramServerError, asyncio.TimeoutError):
                # A transport failure may occur after Telegram accepted the message.
                log.warning("Uncertain Telegram delivery for reminder %s; skipping retry", row["id"])
                await self.store.sent(row["id"], row["token"], now)
            except (TelegramForbiddenError, TelegramBadRequest):
                log.warning("Permanent Telegram rejection for reminder %s; pausing", row["id"])
                await self.store.pause(row["owner"], row["id"])
            except (TelegramAPIError, RuntimeError):
                log.warning("Telegram delivery failed for reminder %s", row["id"])
                await self.store.failed(row["id"], row["token"], now)
            else:
                await self.store.sent(row["id"], row["token"], now)

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("Reminder worker failed")
            await asyncio.sleep(5)
