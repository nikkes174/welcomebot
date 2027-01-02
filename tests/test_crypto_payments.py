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
        await crypto.accept_receipt(oid, 101, "file", "unique", "a" * 64, "photo")
        result = await crypto.settle(oid, 101)
        self.assertTrue(result["accepted"])
        self.assertIsNotNone(result["subscription"]["expires_at"])
        duplicate = await crypto.settle(oid, 101)
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(result["subscription"]["expires_at"], duplicate["subscription"]["expires_at"])
        second = await crypto.create_order(102, self.tariff["tariff_id"], "USDT", "TRC20", "wallet")
        with self.assertRaises(ValueError):
            await crypto.accept_receipt(second["order_id"], 102, "file", "unique", "a" * 64, "photo")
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

    async def test_hash_and_file_id_are_atomic_across_users(self):
        import asyncio
        orders = [await crypto.create_order(uid, self.tariff["tariff_id"], "USDT", "TRC20", "wallet")
                  for uid in (101, 102)]
        results = await asyncio.gather(
            crypto.accept_receipt(orders[0]["order_id"], 101, "photo", "uid1", "b"*64, "photo"),
            crypto.accept_receipt(orders[1]["order_id"], 102, "doc", "uid2", "b"*64, "document"),
            return_exceptions=True)
        self.assertEqual(sum(isinstance(x, ValueError) for x in results), 1)
        loser = 0 if isinstance(results[0], ValueError) else 1
        with self.assertRaises(ValueError):
            await crypto.accept_receipt(orders[loser]["order_id"], (101, 102)[loser],
                                        "other", "uid1" if loser == 1 else "uid2", "c"*64, "document")

    async def test_waiting_survives_reinitialization_and_is_owned(self):
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        self.assertFalse(await crypto.wait_for_receipt(oid, 102))
        self.assertTrue(await crypto.wait_for_receipt(oid, 101))
        await storage.initialize_private_storage()
        self.assertEqual(await crypto.waiting_order(101), oid)
        self.assertIsNone(await crypto.waiting_order(102))
        await crypto.accept_receipt(oid, 101, "doc", "unique", "d"*64, "document")
        self.assertIsNone(await crypto.waiting_order(101))
        self.assertEqual((await crypto.get_order(oid, 101))["media_type"], "document")

    async def test_claim_and_interrupted_delivery(self):
        import asyncio
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "photo", "unique", "e"*64, "photo")
        claims = await asyncio.gather(crypto.claim_order(oid), crypto.claim_order(oid))
        self.assertEqual(sum(bool(c) for c in claims), 1)
        token = next(c for c in claims if c)
        self.assertTrue(await crypto.begin_delivery(oid, "user", token))
        self.assertFalse(await crypto.begin_delivery(oid, "user", token))
        await crypto.release_claim(oid, token)
        token2 = await crypto.claim_order(oid)
        self.assertEqual(await crypto.delivery_state(oid, "user"), "uncertain")
        self.assertFalse(await crypto.begin_delivery(oid, "user", token2))
        await crypto.release_claim(oid, token2)

    async def test_history_uses_order_currency_and_activation_snapshot(self):
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "photo", "unique", "f"*64, "photo")
        await crypto.settle(oid, 101)
        await storage.set_setting("crypto_currency", "BTC")
        row = (await storage.list_payment_history())[0]
        self.assertEqual(row["crypto_coin"], "USDT")
        self.assertEqual(row["amount_crypto"], "2.125")
        self.assertTrue((await crypto.get_order(oid, 101))["access_snapshot_set"])

    async def test_legacy_receipt_migration_preserves_rows(self):
        def downgrade(db):
            db.execute("DROP INDEX ux_crypto_receipt_sha256")
            db.execute("""CREATE TABLE old_receipts AS SELECT order_id,file_id,file_unique_id,currency,
                       network,wallet,admin_sent,user_sent FROM private_crypto_receipts""")
            db.execute("DROP TABLE private_crypto_receipts")
            db.execute("ALTER TABLE old_receipts RENAME TO private_crypto_receipts")
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        storage._with_connection(downgrade)
        await storage.initialize_private_storage()
        self.assertEqual((await crypto.get_order(oid, 101))["coin"], "USDT")
        self.assertEqual((await crypto.get_order(oid, 101))["media_type"], "photo")

    async def test_concurrent_worker_sends_document_once_and_retries_rejection(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from aiogram.exceptions import TelegramBadRequest
        from aiogram.methods import SendDocument
        from service import crypto_worker as handler
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "doc", "unique", "1"*64, "document")
        bot = AsyncMock()
        bot.send_document.side_effect = TelegramBadRequest(
            method=SendDocument(chat_id=900, document="doc"), message="rejected")
        with patch.object(handler, "ADMINS", [900]), patch.object(
                handler.subscriptions, "create_invite_link", AsyncMock(return_value="https://t.me/+test")):
            await asyncio.gather(handler.process_crypto_notifications(bot), handler.process_crypto_notifications(bot))
            self.assertEqual(bot.send_message.await_count, 1)
            self.assertEqual(bot.send_document.await_count, 1)
            bot.send_photo.assert_not_awaited()
            # Simulate the retry time arriving.
            storage._with_connection(lambda db: db.execute(
                "UPDATE private_crypto_outbox SET next_at=0 WHERE order_id=?", (oid,)))
            bot.send_document.side_effect = None
            await handler.process_crypto_notifications(bot)
            await handler.process_crypto_notifications(bot)
            self.assertEqual(bot.send_document.await_count, 2)
            self.assertEqual(bot.send_message.await_count, 1)
            self.assertTrue(await crypto.admin_received(oid, 900))

    async def test_photo_delivery_and_uncertain_send_does_not_repeat(self):
        from unittest.mock import AsyncMock, patch
        from service import crypto_worker as handler
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "photo", "unique", "2"*64, "photo")
        bot = AsyncMock()
        bot.send_message.side_effect = TimeoutError()
        with patch.object(handler, "ADMINS", [900]), patch.object(
                handler.subscriptions, "create_invite_link", AsyncMock(return_value="https://t.me/+test")):
            await handler.process_crypto_notifications(bot)
            await handler.process_crypto_notifications(bot)
        self.assertEqual(bot.send_message.await_count, 1)
        self.assertEqual(bot.send_photo.await_count, 1)
        bot.send_document.assert_not_awaited()
        self.assertEqual(await crypto.delivery_state(oid, "user"), "uncertain")

    async def test_receipt_router_is_private_only(self):
        from aiogram.types import Message, Chat, CallbackQuery, User
        from handlers.crypto import router
        user = User(id=101, is_bot=False, first_name="Test")
        for kind, allowed in (("private", True), ("group", False)):
            chat = Chat(id=101, type=kind)
            msg = Message(message_id=1, date=0, chat=chat, from_user=user)
            cb = CallbackQuery(id="1", from_user=user, chat_instance="1", message=msg)
            self.assertEqual(bool(router.message._handler.filters), True)
            self.assertEqual(await router.message._handler.check(msg), (allowed, {}) if allowed else (False, {}))
            self.assertEqual((await router.callback_query._handler.check(cb))[0], allowed)

    async def test_legacy_hash_backfill_prevents_reuse(self):
        old = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(old, 101, "old-file", "old-id", "a"*64, "photo")
        storage._with_connection(lambda db: db.execute(
            "UPDATE private_crypto_receipts SET content_sha256=NULL,hash_checked=0 WHERE order_id=?", (old,)))
        new = (await crypto.create_order(102, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.record_index_failure(old, "TelegramBadRequest")
        await crypto.accept_receipt(new, 102, "new-file", "new-id", "b"*64, "document")
        self.assertEqual(await crypto.legacy_receipts(), [])
        await crypto.index_legacy_receipt(old, "a"*64)
        third = (await crypto.create_order(102, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        with self.assertRaises(ValueError):
            await crypto.accept_receipt(third, 102, "another", "another-id", "a"*64, "photo")

    async def test_failed_index_does_not_block_other_receipts(self):
        from unittest.mock import AsyncMock
        from service import crypto_worker as worker
        old = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(old, 101, "old", "old-id", "a"*64, "photo")
        storage._with_connection(lambda db: db.execute(
            "UPDATE private_crypto_receipts SET content_sha256=NULL,hash_checked=0 WHERE order_id=?", (old,)))
        bot = AsyncMock()
        bot.download.side_effect = RuntimeError("unavailable")
        await worker.index_legacy_receipts(bot)
        row = storage._with_connection(lambda db: dict(db.execute(
            "SELECT index_status,index_error,index_next_at FROM private_crypto_receipts WHERE order_id=?", (old,)).fetchone()))
        self.assertEqual(row["index_status"], "retry")
        self.assertEqual(row["index_error"], "RuntimeError")
        self.assertGreater(row["index_next_at"], 0)
        await worker.index_legacy_receipts(bot)
        self.assertEqual(bot.download.await_count, 1)
        new = (await crypto.create_order(102, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(new, 102, "new", "new-id", "b"*64, "document")

    async def test_admin_notified_when_invite_fails_then_user_recovers(self):
        from unittest.mock import AsyncMock, patch
        from service import crypto_worker as worker
        oid = (await crypto.create_order(101, self.tariff["tariff_id"], "USDT", "TRC20", "wallet"))["order_id"]
        await crypto.accept_receipt(oid, 101, "doc", "unique", "c"*64, "document")
        bot = AsyncMock()
        invite = AsyncMock(side_effect=[RuntimeError("unavailable"), "https://t.me/+test"])
        with patch.object(worker, "ADMINS", [900]), patch.object(worker.subscriptions, "create_invite_link", invite):
            await worker.process_crypto_notifications(bot)
            self.assertTrue(await crypto.admin_received(oid, 900))
            self.assertIn("ожидает", bot.send_document.await_args.kwargs["caption"])
            expiry = (await storage.get_subscription(101))["expires_at"]
            storage._with_connection(lambda db: db.execute(
                "UPDATE private_crypto_receipts SET invite_next_at=0 WHERE order_id=?", (oid,)))
            await worker.process_crypto_notifications(bot)
            self.assertEqual((await storage.get_subscription(101))["expires_at"], expiry)
            self.assertEqual(bot.send_document.await_count, 1)
            self.assertEqual(bot.send_message.await_count, 1)

    async def test_worker_starts_wakes_and_stops(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from service import crypto_worker as worker
        instance = worker.CryptoWorker()
        process = AsyncMock()
        with patch.object(worker, "process_crypto_notifications", process):
            await instance.start(AsyncMock())
            await asyncio.sleep(0)
            await instance.start(AsyncMock())
            instance.wake()
            await asyncio.sleep(0.01)
            await instance.stop()
        self.assertGreaterEqual(process.await_count, 2)
        self.assertIsNone(instance._task)
