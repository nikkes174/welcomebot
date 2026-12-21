import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from service import payment_storage
from service.payment import (
    PaymentAlreadyPurchased,
    PaymentUnavailable,
    PaymentService,
    delivery_success_text,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    PROTOCOL_NAMES,
    get_protocol,
    get_protocol_materials,
    initialize_protocol_storage,
    replace_protocol_materials,
    set_protocol_price,
)


class MockYooKassa:
    def __init__(self):
        self.create_calls = []
        self.payments = {}
        self.responses_by_key = {}
        self.fail_after_create_once = False

    async def create_payment(self, payload, idempotency_key):
        self.create_calls.append((payload, idempotency_key))
        if idempotency_key in self.responses_by_key:
            return dict(self.responses_by_key[idempotency_key])
        payment_id = f"payment-{len(self.create_calls)}"
        payment = {
            "id": payment_id,
            "status": "pending",
            "paid": False,
            "amount": dict(payload["amount"]),
            "metadata": dict(payload["metadata"]),
            "confirmation": {
                "confirmation_url": f"https://pay.example/{payment_id}",
            },
        }
        self.payments[payment_id] = payment
        self.responses_by_key[idempotency_key] = payment
        if self.fail_after_create_once:
            self.fail_after_create_once = False
            raise TimeoutError("response lost after provider created payment")
        return payment

    async def find_payment(self, payment_id):
        return dict(self.payments[payment_id])

    def mark_succeeded(self, payment_id, **overrides):
        self.payments[payment_id].update(
            status="succeeded",
            paid=True,
            **overrides,
        )

    def mark_canceled(self, payment_id):
        self.payments[payment_id].update(
            status="canceled",
            paid=False,
        )


def fake_bot(document_side_effect=None):
    return SimpleNamespace(
        send_message=AsyncMock(),
        send_document=AsyncMock(side_effect=document_side_effect),
    )


class ProtocolPaymentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "protocols.sqlite3")
        self.previous_db_path = os.environ.get("PROTOCOL_DB_PATH")
        self.return_url_env = patch.dict(
            os.environ, {"YOOKASSA_RETURN_URL": "https://t.me/example_test_bot"}
        )
        self.return_url_env.start()
        self.addCleanup(self.return_url_env.stop)
        os.environ["PROTOCOL_DB_PATH"] = self.db_path
        await initialize_protocol_storage()
        await payment_storage.initialize_payment_storage()
        for index, code in enumerate(INDIVIDUAL_PROTOCOL_CODES, start=1):
            await set_protocol_price(code, index * 1000)
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "text",
                        "text": f"{code}-first",
                        "entities": [],
                    },
                    {
                        "type": "document",
                        "file_id": f"{code}-file",
                        "caption": "",
                        "caption_entities": [],
                    },
                ],
            )
        await set_protocol_price("all", 4990)
        self.provider = MockYooKassa()
        self.service = PaymentService(
            self.provider,
            payment_check_interval=3600,
            recovery_interval=3600,
            retry_delay=0,
            sleep=AsyncMock(),
        )

    async def asyncTearDown(self):
        await self.service.stop()
        if self.previous_db_path is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.previous_db_path
        self.temp_dir.cleanup()

    async def _pay_order(self, order, *, bot=None):
        self.provider.mark_succeeded(order["payment_id"])
        if bot is not None:
            self.service._active_bot = bot
        await self.service._check_order_once(order)

    async def _wait_for_jobs(self):
        tasks = list(self.service._tasks.values())
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_each_individual_protocol_is_granted_independently(self):
        for user_id, code in enumerate(INDIVIDUAL_PROTOCOL_CODES, start=100):
            order = await self.service.create_payment(user_id, code)
            self.assertEqual(order["protocol_code"], code)
            self.assertEqual(
                order["amount_rub"],
                INDIVIDUAL_PROTOCOL_CODES.index(code) * 1000 + 1000,
            )
            self.assertEqual(order["currency"], "RUB")
            payload, _ = self.provider.create_calls[-1]
            self.assertEqual(payload["payment_method_data"], {"type": "sbp"})
            self.assertEqual(
                payload["description"],
                f"Протокол «{PROTOCOL_NAMES[code]}»",
            )
            self.assertIn(PROTOCOL_NAMES[code], delivery_success_text(code))
            self.assertTrue(payload["capture"])
            self.assertEqual(
                payload["confirmation"]["return_url"],
                "https://t.me/example_test_bot",
            )

            await self._pay_order(order)
            self.assertTrue(await self.service.has_access(user_id, code))
            for other_code in INDIVIDUAL_PROTOCOL_CODES:
                if other_code != code:
                    self.assertFalse(
                        await self.service.has_access(user_id, other_code)
                    )

    async def test_bundle_grants_and_delivers_protocols_in_fixed_order(self):
        order = await self.service.create_payment(200, "all")
        self.assertEqual(order["amount_rub"], 4990)
        self.assertEqual(
            self.provider.create_calls[-1][0]["description"],
            f"Протокол «{PROTOCOL_NAMES['all']}»",
        )
        for code in INDIVIDUAL_PROTOCOL_CODES:
            self.assertIn(
                PROTOCOL_NAMES[code],
                delivery_success_text("all"),
            )
        self.assertEqual(
            list(order["materials"]),
            list(INDIVIDUAL_PROTOCOL_CODES),
        )
        await self._pay_order(order)

        for code in INDIVIDUAL_PROTOCOL_CODES:
            self.assertTrue(await self.service.has_access(200, code))
        pending = await payment_storage.get_pending_deliveries()
        initial_delivery = next(
            item for item in pending if item["order_id"] == order["order_id"]
        )
        self.assertEqual(
            [item["protocol_code"] for item in initial_delivery["materials"]],
            [
                "back",
                "back",
                "shoulders",
                "shoulders",
                "arms",
                "arms",
            ],
        )

    async def test_canceled_payment_never_grants_access_and_can_be_retried(self):
        first_order = await self.service.create_payment(300, "back")
        self.provider.mark_canceled(first_order["payment_id"])
        self.assertEqual(
            await self.service._check_order_once(first_order),
            "canceled",
        )
        self.assertFalse(await self.service.has_access(300, "back"))

        second_order = await self.service.create_payment(300, "back")
        self.assertNotEqual(first_order["order_id"], second_order["order_id"])
        self.assertEqual(len(self.provider.create_calls), 2)

    async def test_order_keeps_price_snapshot_when_admin_changes_price(self):
        order = await self.service.create_payment(400, "back")
        self.assertEqual(order["amount_rub"], 1000)
        await set_protocol_price("back", 7777)

        await self._pay_order(order)
        paid_order = await payment_storage.get_order(order["order_id"])
        self.assertEqual(paid_order["amount_rub"], 1000)
        self.assertEqual((await get_protocol("back"))["price_rub"], 7777)
        self.assertTrue(await self.service.has_access(400, "back"))

    async def test_second_pay_click_reuses_order_and_payment(self):
        first = await self.service.create_payment(500, "shoulders")
        second = await self.service.create_payment(500, "shoulders")

        self.assertEqual(first["order_id"], second["order_id"])
        self.assertEqual(first["payment_id"], second["payment_id"])
        self.assertEqual(first["confirmation_url"], second["confirmation_url"])
        self.assertEqual(len(self.provider.create_calls), 1)
        self.assertEqual(
            self.provider.create_calls[0][1],
            first["idempotency_key"],
        )

    async def test_bundle_and_individual_active_orders_conflict_both_ways(self):
        single = await self.service.create_payment(510, "back")
        with self.assertRaises(PaymentUnavailable):
            await self.service.create_payment(510, "all")
        other = await self.service.create_payment(510, "arms")
        self.assertNotEqual(single["order_id"], other["order_id"])

        bundle = await self.service.create_payment(511, "all")
        for code in INDIVIDUAL_PROTOCOL_CODES:
            with self.assertRaises(PaymentUnavailable):
                await self.service.create_payment(511, code)
        self.assertEqual(len(self.provider.create_calls), 3)

        self.provider.mark_canceled(bundle["payment_id"])
        await self.service._check_order_once(bundle)
        self.assertEqual(
            (await self.service.create_payment(511, "shoulders"))["protocol_code"],
            "shoulders",
        )

    async def test_overlapping_orders_are_atomic_across_service_instances(self):
        another = PaymentService(self.provider)
        try:
            results = await asyncio.gather(
                self.service.create_payment(512, "back"),
                another.create_payment(512, "all"),
                return_exceptions=True,
            )
            self.assertEqual(sum(isinstance(x, dict) for x in results), 1)
            self.assertEqual(
                sum(isinstance(x, PaymentUnavailable) for x in results), 1
            )
            self.assertEqual(len(self.provider.create_calls), 1)
            self.assertEqual(len(await payment_storage.get_open_orders()), 1)
        finally:
            await another.stop()

    async def test_review_order_prevents_overlapping_purchase(self):
        order = await self.service.create_payment(513, "back")
        await payment_storage.update_order_status(order["order_id"], "review")
        with self.assertRaises(PaymentUnavailable):
            await self.service.create_payment(513, "all")
        self.assertEqual(len(self.provider.create_calls), 1)

    async def test_return_url_defaults_to_current_bot(self):
        for index, configured in enumerate(("", "https://t.me/")):
            service = PaymentService(self.provider)
            bot = fake_bot()
            bot.get_me = AsyncMock(
                return_value=SimpleNamespace(username="actual_protocol_bot")
            )
            try:
                with patch.dict(os.environ, {"YOOKASSA_RETURN_URL": configured}):
                    await service._configure_return_url(bot)
                    order = await service.create_payment(520 + index, "back")
                self.assertEqual(
                    order["request_payload"]["confirmation"]["return_url"],
                    "https://t.me/actual_protocol_bot",
                )
                bot.get_me.assert_awaited_once()
            finally:
                await service.stop()

    async def test_concurrent_redelivery_reuses_unfinished_job(self):
        order = await self.service.create_payment(530, "arms")
        await self._pay_order(order)
        initial = (await payment_storage.get_order(order["order_id"]))[
            "initial_delivery_id"
        ]
        requests = await asyncio.gather(*(
            payment_storage.create_redelivery(530, "arms") for _ in range(5)
        ))
        self.assertEqual({job["delivery_id"] for job in requests}, {initial})
        await payment_storage.complete_delivery(initial)
        requests = await asyncio.gather(*(
            payment_storage.create_redelivery(530, "arms") for _ in range(5)
        ))
        self.assertEqual(len({job["delivery_id"] for job in requests}), 1)
        self.assertNotEqual(requests[0]["delivery_id"], initial)
        self.assertEqual(len(await payment_storage.get_pending_deliveries()), 1)

    async def test_ambiguous_provider_timeout_retries_same_idempotency_key(self):
        self.provider.fail_after_create_once = True
        with self.assertRaises(TimeoutError):
            await self.service.create_payment(550, "back")

        await self._wait_for_jobs()
        active = await payment_storage.get_active_order(550, "back")
        self.assertIsNotNone(active)
        self.assertEqual(active["status"], "pending")
        self.assertEqual(len(self.provider.payments), 1)
        self.assertEqual(len(self.provider.create_calls), 2)
        self.assertEqual(
            self.provider.create_calls[0][1],
            self.provider.create_calls[1][1],
        )

    async def test_server_verification_rejects_unpaid_or_mismatched_payment(self):
        order = await self.service.create_payment(600, "arms")
        self.provider.payments[order["payment_id"]].update(
            status="succeeded",
            paid=False,
        )
        self.assertEqual(
            await self.service._check_order_once(order),
            "review",
        )
        self.assertFalse(await self.service.has_access(600, "arms"))

        payment = self.provider.payments[order["payment_id"]]
        payment.update(paid=True)
        payment["amount"]["value"] = "1.00"
        self.assertEqual(
            await self.service._check_order_once(order),
            "review",
        )
        self.assertFalse(await self.service.has_access(600, "arms"))

    async def test_server_verification_rejects_wrong_order_or_buyer(self):
        order = await self.service.create_payment(650, "back")
        self.provider.mark_succeeded(order["payment_id"])
        self.provider.payments[order["payment_id"]]["metadata"][
            "user_id"
        ] = "different-user"

        self.assertEqual(
            await self.service._check_order_once(order),
            "review",
        )
        self.assertFalse(await self.service.has_access(650, "back"))

    async def test_missing_price_does_not_create_payment(self):
        await set_protocol_price("arms", None)
        with self.assertRaises(PaymentUnavailable):
            await self.service.create_payment(675, "arms")
        self.assertEqual(len(self.provider.create_calls), 0)

    async def test_sdk_adapter_uses_yookassa_create_and_find_one(self):
        import sys
        from unittest.mock import Mock, patch

        payment = SimpleNamespace(status="pending")
        sdk_payment = SimpleNamespace(
            create=Mock(return_value=payment),
            find_one=Mock(return_value=payment),
        )
        sdk = SimpleNamespace(
            Configuration=SimpleNamespace(),
            Payment=sdk_payment,
        )
        service = PaymentService()
        with (
            patch.dict(
                sys.modules,
                {"yookassa": sdk},
            ),
            patch.dict(
                os.environ,
                {
                    "YOOKASSA_SHOP_ID": "shop-test",
                    "YOOKASSA_SECRET_KEY": "secret-test",
                },
            ),
        ):
            created = await service._provider_call(
                "create_payment",
                {"capture": True},
                "idempotency",
            )
            found = await service._provider_call(
                "find_payment",
                "payment-id",
            )
        self.assertIs(created, payment)
        self.assertIs(found, payment)
        sdk_payment.create.assert_called_once_with(
            {"capture": True},
            "idempotency",
        )
        sdk_payment.find_one.assert_called_once_with("payment-id")
        self.assertEqual(sdk.Configuration.account_id, "shop-test")
        self.assertEqual(sdk.Configuration.secret_key, "secret-test")

    async def test_recovery_after_restart_checks_pending_payment(self):
        order = await self.service.create_payment(700, "back")
        self.provider.mark_succeeded(order["payment_id"])
        bot = fake_bot()
        restarted_service = PaymentService(
            self.provider,
            payment_check_interval=3600,
            recovery_interval=3600,
            retry_delay=0,
            sleep=AsyncMock(),
        )
        try:
            await restarted_service.recover_pending_payments(bot)
            await self._wait_for_service_tasks(restarted_service)
            self.assertTrue(await restarted_service.has_access(700, "back"))
            bot.send_message.assert_any_await(
                700,
                delivery_success_text("back"),
            )
            bot.send_document.assert_awaited_once()
        finally:
            await restarted_service.stop()

    async def _wait_for_service_tasks(self, service):
        for _ in range(10):
            tasks = list(service._tasks.values())
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)

    async def test_purchased_materials_can_be_requested_again_without_payment(self):
        order = await self.service.create_payment(800, "shoulders")
        await self._pay_order(order)
        create_count = len(self.provider.create_calls)
        bot = fake_bot()

        delivery = await self.service.request_redelivery(
            800,
            "shoulders",
            bot,
        )
        await self._wait_for_jobs()

        self.assertIsNotNone(delivery)
        self.assertEqual(len(self.provider.create_calls), create_count)
        bot.send_message.assert_awaited()
        bot.send_document.assert_awaited_once_with(
            chat_id=800,
            document="shoulders-file",
            caption=None,
            caption_entities=[],
            parse_mode=None,
        )
        self.assertEqual(
            await self.service.request_redelivery(800, "arms", bot),
            None,
        )

    async def test_failed_file_delivery_resumes_from_saved_progress(self):
        order = await self.service.create_payment(900, "back")
        bot = fake_bot(
            document_side_effect=[
                RuntimeError("temporary Telegram error"),
                None,
            ]
        )
        with self.assertLogs(level="ERROR"):
            await self._pay_order(order, bot=bot)
            await self._wait_for_jobs()

        jobs = await payment_storage.get_pending_deliveries()
        job = next(item for item in jobs if item["order_id"] == order["order_id"])
        self.assertEqual(job["next_item"], 1)
        self.assertEqual(job["status"], "pending")

        await self.service.recover_pending_payments(bot)
        await self._wait_for_jobs()
        self.assertEqual(bot.send_document.await_count, 2)
        final_order = await payment_storage.get_order(order["order_id"])
        self.assertEqual(final_order["delivery_status"], "completed")
        self.assertEqual(await payment_storage.get_pending_deliveries(), [])

    async def test_unconfigured_protocol_cannot_create_payment(self):
        with (
            patch(
                "service.payment.get_protocol_materials",
                new=AsyncMock(return_value=[]),
            ),
            self.assertRaises(PaymentUnavailable),
        ):
            await self.service.create_payment(1000, "arms")
        self.assertEqual(len(self.provider.create_calls), 0)

    async def test_access_does_not_allow_buying_another_protocol(self):
        order = await self.service.create_payment(1100, "back")
        await self._pay_order(order)
        with self.assertRaises(PaymentAlreadyPurchased):
            await self.service.create_payment(1100, "back")

        other = await self.service.create_payment(1100, "arms")
        self.assertEqual(other["protocol_code"], "arms")


if __name__ == "__main__":
    unittest.main()
