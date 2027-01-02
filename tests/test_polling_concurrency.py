import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import bot as app
from handlers import private_user
from service.yookassa_client import TimedApiClient


class PollingConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_runs_while_payment_is_waiting(self):
        payment_started = asyncio.Event()
        release_payment = asyncio.Event()
        start_finished = asyncio.Event()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=123), answer=AsyncMock()
        )

        class TestDispatcher(app.PaymentDispatcher):
            @classmethod
            async def _listen_updates(cls, *args, **kwargs):
                yield "payment"
                await payment_started.wait()
                yield "start"
                await start_finished.wait()
                release_payment.set()

            async def _process_update(self, bot, update, **kwargs):
                if update == "payment":
                    payment_started.set()
                    await release_payment.wait()
                else:
                    await private_user.start(message)
                    start_finished.set()

        bot = SimpleNamespace(
            id=1, me=AsyncMock(return_value=SimpleNamespace(username="test", full_name="Test"))
        )
        with patch.object(private_user, "_register_user", AsyncMock()):
            await asyncio.wait_for(TestDispatcher()._polling(bot, handle_as_tasks=True), 2)
            await asyncio.wait_for(start_finished.wait(), 2)
        message.answer.assert_awaited_once()
        self.assertTrue(release_payment.is_set())

    async def test_payment_is_recorded_before_update_is_yielded(self):
        payment = SimpleNamespace(invoice_payload="order", currency="XTR",
                                  total_amount=10, telegram_payment_charge_id="charge")
        update = SimpleNamespace(update_id=1, message=SimpleNamespace(
            successful_payment=payment, from_user=SimpleNamespace(id=123), date=None
        ))

        async def updates():
            yield update

        record = AsyncMock()
        with patch.object(app.private_subscription_service, "record_successful_payment", record):
            received = [item async for item in app.journal_payment_updates(updates())]
        self.assertEqual(received, [update])
        record.assert_awaited_once_with("order", user_id=123, currency="XTR",
                                        total_amount=10, payment_charge_id="charge", paid_at=None)

    def test_sdk_session_has_http_timeout(self):
        with patch.dict("os.environ", {"YOOKASSA_SHOP_ID": "test"}):
            from yookassa import Configuration
            with patch.object(Configuration, "account_id", "test"), patch.object(Configuration, "secret_key", "test"):
                session = TimedApiClient().get_session()
                try:
                    self.assertEqual(session.request.keywords["timeout"], (5, 30))
                finally:
                    session.close()
