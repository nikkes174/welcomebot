import os
import tempfile
import unittest
from decimal import Decimal

from service import private_storage as storage, crypto_payments as crypto


class CryptoPaymentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("PROTOCOL_DB_PATH")
        os.environ["PROTOCOL_DB_PATH"] = self.tmp.name + "/test.sqlite3"
        await storage.initialize_private_storage()
        for uid in (101, 102):
            await storage.register_user(uid, username=None, display_name=str(uid))
            await storage.confirm_user_age(uid)
        self.tariff = await storage.create_tariff("Месяц", "Month", 1100, 30)
        await storage.update_tariff(self.tariff["tariff_id"], "price_crypto", "2,125")

    async def asyncTearDown(self):
        if self.old is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.old
        self.tmp.cleanup()

    async def test_crypto_settlement_and_duplicate_receipt(self):
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "file", "unique")
        result = await crypto.settle(oid, 101)
        self.assertTrue(result["accepted"])
        self.assertIsNotNone(result["subscription"]["expires_at"])
        duplicate = await crypto.settle(oid, 101)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(result["subscription"]["expires_at"], duplicate["subscription"]["expires_at"])
        second = await crypto.create_order(102, self.tariff["tariff_id"], "USDT", "TRC20", "wallet")
        with self.assertRaises(ValueError):
            await crypto.accept_receipt(second["order_id"], 102, "file", "unique")
        self.assertIsNone(await crypto.get_order(oid, 102))

    async def test_migration_repeat_and_price_snapshot(self):
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await storage.update_tariff(self.tariff["tariff_id"], "price_crypto", "3.5")
        await storage.initialize_private_storage()
        order = await crypto.get_order(oid, 101)
        self.assertEqual(order["amount_crypto"], "2.125")
        self.assertEqual((await storage.get_tariff(self.tariff["tariff_id"]))["price_rub"], 1100)
        for invalid in ("0", "-1", "NaN", "1e9", "1.2.3"):
            with self.assertRaises(ValueError):
                crypto.parse_amount(invalid)
