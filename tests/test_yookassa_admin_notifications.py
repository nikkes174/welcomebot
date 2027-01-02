import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from aiogram.methods import SendMessage

from service import private_storage as storage
from service.private_subscriptions import PrivateSubscriptionService


class YooKassaAdminNotificationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = patch.dict(os.environ, {"PROTOCOL_DB_PATH": self.tmp.name + "/test.sqlite3"})
        self.env.start()
        self.admins = patch.object(storage, "ADMINS", [900, 901])
        self.admins.start()
        await storage.initialize_private_storage()
        await storage.register_user(101, username="buyer", display_name="Buyer Name")
        await storage.confirm_user_age(101)
        self.tariff = await storage.create_tariff("Месяц", "Month", 100, 30)
        self.service = PrivateSubscriptionService()

    async def asyncTearDown(self):
        self.admins.stop()
        self.env.stop()
        self.tmp.cleanup()

    async def pay(self, tariff):
        order = await storage.create_rub_order(101, tariff["tariff_id"])
        oid = order["order_id"]
        await storage.bind_rub_provider_payment(oid, "pay-" + oid, "https://example.com", "pending")
        result = await storage.settle_yookassa_payment(
            oid, user_id=101, amount_rub=tariff["price_rub"], payment_id="pay-" + oid)
        self.assertTrue(result["accepted"])
        return oid

    async def test_only_confirmed_once_per_admin_and_renewal(self):
        order = await storage.create_rub_order(101, self.tariff["tariff_id"])
        self.assertEqual(await storage.due_admin_payment_notifications(), [])
        await storage.update_rub_order_status(order["order_id"], "canceled")
        oid = await self.pay(self.tariff)
        bot = AsyncMock()
        await asyncio.gather(self.service.process_admin_payment_notifications(bot),
                             self.service.process_admin_payment_notifications(bot))
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertIn("Пользователь: @buyer", bot.send_message.await_args.args[1])
        self.assertIn("Период: 30 дней", bot.send_message.await_args.args[1])
        await storage.initialize_private_storage()
        await self.service.process_admin_payment_notifications(bot)
        self.assertEqual(bot.send_message.await_count, 2)
        await self.pay(self.tariff)
        await self.service.process_admin_payment_notifications(bot)
        self.assertEqual(bot.send_message.await_count, 4)

    async def test_lifetime_name_fallback_and_admin_failure(self):
        await storage.register_user(101, username=None, display_name="Buyer Name")
        lifetime = await storage.create_tariff("Навсегда", "Lifetime", 500, None, is_lifetime=True)
        await self.pay(lifetime)
        bot = AsyncMock()
        bot.send_message.side_effect = [
            TelegramForbiddenError(method=SendMessage(chat_id=900, text="x"), message="blocked"),
            None,
        ]
        await self.service.process_admin_payment_notifications(bot)
        self.assertEqual(bot.send_message.await_count, 2)
        text = bot.send_message.await_args.args[1]
        self.assertIn("Пользователь: Buyer Name", text)
        self.assertIn("Период: Бессрочно", text)
        self.assertTrue((await storage.get_subscription(101))["is_lifetime"])
        self.assertEqual(await storage.due_admin_payment_notifications(), [])

    async def test_crypto_does_not_enqueue_yookassa_notifications(self):
        from service import crypto_payments as crypto
        await storage.update_tariff(self.tariff["tariff_id"], "price_crypto", "10")
        order = await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet")
        await crypto.accept_receipt(order["order_id"], 101, "file", "unique", "a"*64, "photo")
        await crypto.settle(order["order_id"], 101)
        self.assertEqual(await storage.due_admin_payment_notifications(), [])
