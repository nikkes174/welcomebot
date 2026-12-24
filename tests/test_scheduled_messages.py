import asyncio
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from service import payment_storage
import service.scheduled_messages as scheduled_module
import service.scheduled_messages_storage as scheduled_storage_module
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    initialize_protocol_storage,
    replace_protocol_materials,
    set_protocol_name,
    set_protocol_price,
)
from service.scheduled_messages import ScheduledMessageProcessor
from service.scheduled_messages_storage import (
    cancel_purchase_reminders_after_purchase,
    claim_scheduled_message,
    get_due_scheduled_messages,
    get_marketing_consent_status,
    get_scheduled_message,
    initialize_scheduled_messages_storage,
    mark_scheduled_message_sent,
    recover_processing_scheduled_messages,
    schedule_purchase_reminder,
    set_marketing_consent,
)


class ScheduledMessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = os.environ.get("PROTOCOL_DB_PATH")
        os.environ["PROTOCOL_DB_PATH"] = os.path.join(
            self.temp_dir.name,
            "protocols.sqlite3",
        )
        await initialize_protocol_storage()
        await payment_storage.initialize_payment_storage()
        await initialize_scheduled_messages_storage()
        for code in INDIVIDUAL_PROTOCOL_CODES:
            await set_protocol_price(code, 1000)
            await replace_protocol_materials(
                code,
                [{"type": "text", "text": code, "entities": []}],
            )
        await set_protocol_price("all", 2500)
        self.base = datetime(2026, 1, 1, tzinfo=timezone.utc)

    async def asyncTearDown(self):
        if self.previous_db_path is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.previous_db_path
        self.temp_dir.cleanup()

    async def _allow(self, user_id=1001):
        await set_marketing_consent(user_id, True)

    async def _paid_order(self, user_id, protocol_code, order_id):
        if protocol_code == "all":
            materials = {
                code: [{"type": "text", "text": code, "entities": []}]
                for code in INDIVIDUAL_PROTOCOL_CODES
            }
            amount = 2500
        else:
            materials = {
                protocol_code: [
                    {"type": "text", "text": protocol_code, "entities": []}
                ]
            }
            amount = 1000
        await payment_storage.create_order(
            order_id=order_id,
            user_id=user_id,
            protocol_code=protocol_code,
            amount_rub=amount,
            materials=materials,
            idempotency_key=f"key-{order_id}",
            request_payload={},
        )
        await payment_storage.bind_provider_payment(
            order_id,
            f"payment-{order_id}",
            "https://pay.example/confirmation",
            "pending",
        )
        await payment_storage.mark_order_paid(
            order_id,
            f"payment-{order_id}",
        )

    async def _order_with_status(
        self,
        user_id,
        protocol_code,
        order_id,
        status,
    ):
        materials = (
            {
                code: [{"type": "text", "text": code, "entities": []}]
                for code in INDIVIDUAL_PROTOCOL_CODES
            }
            if protocol_code == "all"
            else {
                protocol_code: [
                    {"type": "text", "text": protocol_code, "entities": []}
                ]
            }
        )
        amount = 2500 if protocol_code == "all" else 1000
        await payment_storage.create_order(
            order_id=order_id,
            user_id=user_id,
            protocol_code=protocol_code,
            amount_rub=amount,
            materials=materials,
            idempotency_key=f"key-{order_id}",
            request_payload={},
        )
        if status == "succeeded":
            await payment_storage.bind_provider_payment(
                order_id,
                f"payment-{order_id}",
                "https://pay.example/confirmation",
                "pending",
            )
            await payment_storage.mark_order_paid(
                order_id,
                f"payment-{order_id}",
            )
        else:
            await payment_storage.update_order_status(order_id, status)

    async def test_schedule_uses_utc_delay_and_is_not_due_early(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        self.assertEqual(job["status"], "pending")
        self.assertEqual(
            job["scheduled_at"],
            (self.base + timedelta(minutes=10)).isoformat(),
        )
        self.assertEqual(await get_due_scheduled_messages(self.base + timedelta(minutes=9)), [])
        self.assertEqual(
            len(await get_due_scheduled_messages(self.base + timedelta(minutes=10))),
            1,
        )

    async def test_reminder_sends_after_ten_minutes_without_consent_or_url_config(
        self,
    ):
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        processor = ScheduledMessageProcessor(bot, interval_seconds=15)
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await processor.process_due(self.base + timedelta(minutes=9))
            bot.send_message.assert_not_awaited()
            await processor.process_due(self.base + timedelta(minutes=10))
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_reopening_same_card_does_not_create_duplicate(self):
        await self._allow()
        first = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        second = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base + timedelta(minutes=1),
            scheduled_at=self.base + timedelta(minutes=11),
        )
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(
            len(await get_due_scheduled_messages(self.base + timedelta(days=1))),
            1,
        )

    async def test_new_product_replaces_previous_active_reminder(self):
        await self._allow()
        first = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        second = await schedule_purchase_reminder(
            1001,
            "shoulders",
            now=self.base + timedelta(minutes=1),
            scheduled_at=self.base + timedelta(minutes=11),
        )
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual((await get_scheduled_message(first["id"]))["status"], "canceled")
        self.assertEqual((await get_scheduled_message(second["id"]))["protocol_code"], "shoulders")

    async def test_payment_checkout_resets_countdown(self):
        await self._allow()
        first = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        second = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="order-1",
            force_reschedule=True,
            now=self.base + timedelta(minutes=5),
            scheduled_at=self.base + timedelta(minutes=15),
        )
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(second["order_id"], "order-1")
        self.assertEqual((await get_scheduled_message(first["id"]))["status"], "canceled")

    async def test_sent_reminder_enforces_24_hour_cooldown(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertTrue(await claim_scheduled_message(job["id"], self.base))
        self.assertTrue(await mark_scheduled_message_sent(job["id"], self.base))
        self.assertIsNone(
            await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base + timedelta(hours=23),
                scheduled_at=self.base + timedelta(hours=23, minutes=10),
            )
        )
        new_job = await schedule_purchase_reminder(
            1001,
            "shoulders",
            now=self.base + timedelta(hours=24, minutes=1),
            scheduled_at=self.base + timedelta(hours=24, minutes=11),
        )
        self.assertIsNotNone(new_job)

    async def test_stored_marketing_consent_is_preserved_but_does_not_control_reminders(
        self,
    ):
        await set_marketing_consent(1001, False)
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertIsNotNone(job)
        self.assertFalse(await get_marketing_consent_status(1001))
        await initialize_scheduled_messages_storage()
        self.assertFalse(await get_marketing_consent_status(1001))
        self.assertEqual(
            (await get_scheduled_message(job["id"]))["status"],
            "pending",
        )
        replacement = await schedule_purchase_reminder(
            1001,
            "arms",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertIsNotNone(replacement)
        self.assertEqual(
            (await get_scheduled_message(job["id"]))["status"],
            "canceled",
        )

    async def test_processor_sends_service_copy_with_purchase_button_only(self):
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        processor = ScheduledMessageProcessor(bot, interval_seconds=15)
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await processor.process_due(self.base)
        bot.send_message.assert_awaited_once()
        kwargs = bot.send_message.await_args.kwargs
        self.assertEqual(kwargs["parse_mode"], "HTML")
        self.assertEqual(
            [button.text for row in kwargs["reply_markup"].inline_keyboard for button in row],
            ["Приобрести протокол"],
        )
        self.assertEqual(
            bot.send_message.await_args.args[1],
            "Ты недавно выбрал протокол BACK PROTOCOL, "
            "но ещё не завершил покупку.\n\n"
            "Если хочешь продолжить оформление, нажми кнопку ниже.",
        )
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_purchase_reminder_uses_current_protocol_name(self):
        await set_protocol_name("back", "Back Momentum")
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)

        sent_text = bot.send_message.await_args.args[1]
        self.assertIn("Back Momentum", sent_text)
        self.assertNotIn("BACK PROTOCOL", sent_text)
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_processor_claim_prevents_parallel_delivery(self):
        await self._allow()
        await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        first = ScheduledMessageProcessor(bot)
        second = ScheduledMessageProcessor(bot)
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await asyncio.gather(
                first.process_due(self.base),
                second.process_due(self.base),
            )
        self.assertEqual(bot.send_message.await_count, 1)

    async def test_processor_sends_without_marketing_consent(self):
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertIsNone(await get_marketing_consent_status(1001))
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_processor_skips_purchased_or_unavailable_product(self):
        await self._allow()
        purchased = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=True),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        self.assertEqual((await get_scheduled_message(purchased["id"]))["status"], "skipped")

        unavailable = await schedule_purchase_reminder(
            1001,
            "shoulders",
            now=self.base + timedelta(minutes=1),
            scheduled_at=self.base + timedelta(minutes=1),
        )
        await set_protocol_price("shoulders", None)
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(
                self.base + timedelta(minutes=1)
            )
        self.assertEqual((await get_scheduled_message(unavailable["id"]))["status"], "skipped")

    async def test_unknown_payment_status_defers_without_sending(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="unknown-order",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with (
            patch.object(
                scheduled_module.payment_service,
                "has_access",
                AsyncMock(return_value=False),
            ),
            patch.object(
                scheduled_module.payment_service,
                "refresh_order_status",
                AsyncMock(return_value="unknown"),
            ),
            patch.object(
                scheduled_module.payment_storage,
                "get_order",
                AsyncMock(return_value={"status": "pending"}),
            ),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_not_awaited()
        stored = await get_scheduled_message(job["id"])
        self.assertEqual(stored["status"], "pending")
        self.assertGreater(stored["scheduled_at"], self.base.isoformat())

    async def test_pending_payment_is_reminded_after_ten_minutes_without_new_payment(self):
        await self._allow()
        await self._order_with_status(1001, "back", "pending-order", "pending")
        job = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="pending-order",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with (
            patch.object(
                scheduled_module.payment_service,
                "has_access",
                AsyncMock(return_value=False),
            ),
            patch.object(
                scheduled_module.payment_service,
                "refresh_order_status",
                AsyncMock(return_value="pending"),
            ) as refresh_order_status,
            patch.object(
                scheduled_module.payment_service,
                "create_payment",
                AsyncMock(),
            ) as create_payment,
        ):
            await ScheduledMessageProcessor(bot).process_due(
                self.base + timedelta(minutes=10)
            )
        bot.send_message.assert_awaited_once()
        refresh_order_status.assert_awaited_once_with("pending-order")
        create_payment.assert_not_awaited()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_canceled_payment_allows_reminder(self):
        await self._allow()
        await self._order_with_status(1001, "back", "canceled-order", "canceled")
        job = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="canceled-order",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_succeeded_payment_prevents_reminder(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="succeeded-order",
            now=self.base,
            scheduled_at=self.base,
        )
        await self._order_with_status(1001, "back", "succeeded-order", "succeeded")
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_not_awaited()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "skipped")

    async def test_waiting_creating_review_and_unknown_statuses_are_deferred(self):
        for index, status in enumerate(
            ("waiting_for_capture", "creating", "review", "unknown")
        ):
            user_id = 1100 + index
            await self._allow(user_id)
            order_id = f"deferred-{status}"
            await self._order_with_status(user_id, "back", order_id, status)
            job = await schedule_purchase_reminder(
                user_id,
                "back",
                order_id=order_id,
                now=self.base,
                scheduled_at=self.base,
            )
            bot = SimpleNamespace(send_message=AsyncMock())
            with patch.object(
                scheduled_module.payment_service,
                "has_access",
                AsyncMock(return_value=False),
            ):
                await ScheduledMessageProcessor(bot).process_due(self.base)
            bot.send_message.assert_not_awaited()
            stored = await get_scheduled_message(job["id"])
            self.assertEqual(stored["status"], "pending")
            self.assertGreater(stored["scheduled_at"], self.base.isoformat())

    async def test_unsupported_provider_status_and_yookassa_error_are_deferred(self):
        for index, refresh_result in enumerate(("unsupported", RuntimeError("YooKassa unavailable"))):
            user_id = 1200 + index
            await self._allow(user_id)
            order_id = f"provider-error-{index}"
            await self._order_with_status(user_id, "back", order_id, "pending")
            job = await schedule_purchase_reminder(
                user_id,
                "back",
                order_id=order_id,
                now=self.base,
                scheduled_at=self.base,
            )
            bot = SimpleNamespace(send_message=AsyncMock())
            refresh = AsyncMock(side_effect=refresh_result) if isinstance(refresh_result, Exception) else AsyncMock(return_value=refresh_result)
            with (
                patch.object(
                    scheduled_module.payment_service,
                    "has_access",
                    AsyncMock(return_value=False),
                ),
                patch.object(
                    scheduled_module.payment_service,
                    "refresh_order_status",
                    refresh,
                ),
                patch.object(
                    scheduled_module.payment_service,
                    "create_payment",
                    AsyncMock(),
                ) as create_payment,
            ):
                await ScheduledMessageProcessor(bot).process_due(self.base)
            bot.send_message.assert_not_awaited()
            create_payment.assert_not_awaited()
            stored = await get_scheduled_message(job["id"])
            self.assertEqual(stored["status"], "pending")
            self.assertGreater(stored["scheduled_at"], self.base.isoformat())

    async def test_related_waiting_bundle_defers_individual_reminder(self):
        await self._allow()
        await self._order_with_status(1001, "all", "bundle-waiting", "waiting_for_capture")
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_not_awaited()
        stored = await get_scheduled_message(job["id"])
        self.assertEqual(stored["status"], "pending")
        self.assertGreater(stored["scheduled_at"], self.base.isoformat())

    async def test_mixed_related_order_states_defer_reminder(self):
        await self._allow()
        await self._order_with_status(1001, "all", "bundle-canceled", "canceled")
        await self._order_with_status(1001, "back", "back-waiting", "waiting_for_capture")
        job = await schedule_purchase_reminder(
            1001,
            "all",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_not_awaited()
        stored = await get_scheduled_message(job["id"])
        self.assertEqual(stored["status"], "pending")
        self.assertGreater(stored["scheduled_at"], self.base.isoformat())

    async def test_individual_success_does_not_count_as_bundle_success(self):
        await self._allow()
        await self._order_with_status(1001, "back", "back-paid", "succeeded")
        job = await schedule_purchase_reminder(
            1001,
            "all",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_unrelated_protocol_order_does_not_defer_reminder(self):
        await self._allow()
        await self._order_with_status(1001, "arms", "arms-waiting", "waiting_for_capture")
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_replacement_during_send_preserves_sent_fact_and_cooldown(self):
        await self._allow()
        first = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        entered = asyncio.Event()
        release = asyncio.Event()

        async def send_message(*args, **kwargs):
            entered.set()
            await release.wait()

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=send_message))
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            processor_task = asyncio.create_task(
                ScheduledMessageProcessor(bot).process_due(self.base)
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            replacement = await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base,
                scheduled_at=self.base,
            )
            self.assertEqual(
                (await get_scheduled_message(first["id"]))["status"],
                "canceled",
            )
            release.set()
            await processor_task

        self.assertEqual((await get_scheduled_message(first["id"]))["status"], "sent")
        self.assertEqual((await get_scheduled_message(replacement["id"]))["status"], "canceled")
        self.assertIsNone(
            await schedule_purchase_reminder(
                1001,
                "arms",
                now=self.base + timedelta(hours=23),
                scheduled_at=self.base + timedelta(hours=23),
            )
        )

    async def test_canceled_before_send_releases_claim_without_cooldown(self):
        await self._allow()
        first = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())

        async def prepare(processor, job, now):
            replacement = await schedule_purchase_reminder(
                job["user_id"],
                "shoulders",
                now=now,
                scheduled_at=now,
            )
            self.assertIsNotNone(replacement)
            return "unused", None

        with patch.object(
            ScheduledMessageProcessor,
            "_prepare_message",
            new=prepare,
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)

        stored = await get_scheduled_message(first["id"])
        self.assertEqual(stored["status"], "canceled")
        self.assertIsNone(stored["claimed_at"])
        bot.send_message.assert_not_awaited()
        self.assertIsNotNone(
            await schedule_purchase_reminder(
                1001,
                "arms",
                now=self.base + timedelta(hours=1),
                scheduled_at=self.base + timedelta(hours=1),
            )
        )

    async def test_cancellation_during_payment_status_check_releases_claim(self):
        await self._allow()
        await self._order_with_status(1001, "back", "pending-order", "pending")
        first = await schedule_purchase_reminder(
            1001,
            "back",
            order_id="pending-order",
            now=self.base,
            scheduled_at=self.base,
        )
        entered = asyncio.Event()
        release = asyncio.Event()

        async def refresh_order_status(order_id):
            self.assertEqual(order_id, "pending-order")
            entered.set()
            await release.wait()
            return "pending"

        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ), patch.object(
            scheduled_module.payment_service,
            "refresh_order_status",
            side_effect=refresh_order_status,
        ):
            processor_task = asyncio.create_task(
                ScheduledMessageProcessor(bot).process_due(self.base)
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            replacement = await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base,
                scheduled_at=self.base,
            )
            self.assertIsNotNone(replacement)
            self.assertIsNotNone(
                (await get_scheduled_message(first["id"]))["claimed_at"]
            )
            release.set()
            await processor_task

        stored = await get_scheduled_message(first["id"])
        self.assertEqual(stored["status"], "canceled")
        self.assertIsNone(stored["claimed_at"])
        bot.send_message.assert_not_awaited()
        self.assertIsNotNone(
            await schedule_purchase_reminder(
                1001,
                "arms",
                now=self.base + timedelta(hours=1),
                scheduled_at=self.base + timedelta(hours=1),
            )
        )

    async def test_replacement_cannot_send_in_parallel_with_inflight_message(self):
        await self._allow()
        await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        entered = asyncio.Event()
        release = asyncio.Event()

        async def send_message(*args, **kwargs):
            entered.set()
            await release.wait()

        bot = SimpleNamespace(send_message=AsyncMock(side_effect=send_message))
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            first_task = asyncio.create_task(
                ScheduledMessageProcessor(bot).process_due(self.base)
            )
            await asyncio.wait_for(entered.wait(), timeout=1)
            await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base,
                scheduled_at=self.base,
            )
            await ScheduledMessageProcessor(bot).process_due(self.base)
            self.assertEqual(bot.send_message.await_count, 1)
            release.set()
            await first_task

    async def test_uncertain_telegram_result_blocks_retry_for_24_hours(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError("timeout")))
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        stored = await get_scheduled_message(job["id"])
        self.assertEqual(stored["status"], "failed")
        self.assertIsNotNone(stored["sent_at"])
        self.assertIn("Delivery outcome is uncertain", stored["last_error"])
        self.assertIsNone(
            await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base + timedelta(hours=23),
                scheduled_at=self.base + timedelta(hours=23),
            )
        )

    async def test_restart_after_send_uncertainty_preserves_cooldown(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertTrue(await claim_scheduled_message(job["id"], self.base))
        self.assertEqual(
            await recover_processing_scheduled_messages(
                self.base + timedelta(minutes=6)
            ),
            1,
        )
        recovered = await get_scheduled_message(job["id"])
        self.assertEqual(recovered["status"], "failed")
        self.assertIsNotNone(recovered["sent_at"])
        self.assertIsNone(
            await schedule_purchase_reminder(
                1001,
                "shoulders",
                now=self.base + timedelta(minutes=7),
                scheduled_at=self.base + timedelta(minutes=17),
            )
        )

    async def test_marketing_consent_is_not_read_when_scheduling_or_sending(self):
        await set_marketing_consent(1001, False)
        bot = SimpleNamespace(send_message=AsyncMock())
        consent_check = AsyncMock(return_value=False)
        with (
            patch.object(
                scheduled_storage_module,
                "get_marketing_consent_status",
                consent_check,
            ),
            patch.object(
                scheduled_module.payment_service,
                "has_access",
                AsyncMock(return_value=False),
            ),
        ):
            job = await schedule_purchase_reminder(
                1001,
                "back",
                now=self.base,
                scheduled_at=self.base,
            )
            await ScheduledMessageProcessor(bot).process_due(self.base)
        consent_check.assert_not_awaited()
        bot.send_message.assert_awaited_once()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "sent")

    async def test_disabled_reminders_do_not_send_existing_jobs(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        with patch.object(scheduled_module, "PURCHASE_REMINDER_ENABLED", False):
            await ScheduledMessageProcessor(bot).process_due(self.base)
        bot.send_message.assert_not_awaited()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "pending")
        with patch.object(scheduled_storage_module, "PURCHASE_REMINDER_ENABLED", False):
            self.assertIsNone(
                await schedule_purchase_reminder(
                    1001,
                    "shoulders",
                    now=self.base,
                    scheduled_at=self.base,
                )
            )

    async def test_missing_consent_does_not_prevent_new_job(self):
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertIsNone(await get_marketing_consent_status(1001))
        self.assertIsNotNone(job)
        self.assertEqual(job["status"], "pending")
        await initialize_scheduled_messages_storage()
        restored = await get_scheduled_message(job["id"])
        self.assertEqual(restored["status"], "pending")

    async def test_failed_send_is_not_retried_automatically(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=RuntimeError("blocked"))
        )
        with patch.object(
            scheduled_module.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            processor = ScheduledMessageProcessor(bot)
            await processor.process_due(self.base)
            await processor.process_due(self.base + timedelta(minutes=1))
        self.assertEqual(bot.send_message.await_count, 1)
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "failed")

    async def test_processing_job_is_failed_after_restart(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "back",
            now=self.base,
            scheduled_at=self.base,
        )
        self.assertTrue(await claim_scheduled_message(job["id"], self.base))
        self.assertEqual(
            await recover_processing_scheduled_messages(
                self.base + timedelta(minutes=6)
            ),
            1,
        )
        await initialize_scheduled_messages_storage()
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "failed")

    async def test_bundle_purchase_cancels_all_related_reminders(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "all",
            now=self.base,
            scheduled_at=self.base,
        )
        await self._paid_order(1001, "all", "bundle-order")
        canceled = await cancel_purchase_reminders_after_purchase(1001, "all")
        self.assertEqual(canceled, 1)
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "canceled")

    async def test_three_individual_purchases_cancel_bundle_reminder(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "all",
            now=self.base,
            scheduled_at=self.base,
        )
        for index, code in enumerate(INDIVIDUAL_PROTOCOL_CODES):
            await self._paid_order(1001, code, f"individual-order-{index}")
        canceled = await cancel_purchase_reminders_after_purchase(1001, "arms")
        self.assertEqual(canceled, 1)
        self.assertEqual((await get_scheduled_message(job["id"]))["status"], "canceled")

    async def test_storage_survives_reinitialization(self):
        await self._allow()
        job = await schedule_purchase_reminder(
            1001,
            "arms",
            now=self.base,
            scheduled_at=self.base + timedelta(minutes=10),
        )
        await initialize_scheduled_messages_storage()
        restored = await get_scheduled_message(job["id"])
        self.assertEqual(restored["protocol_code"], "arms")
        self.assertEqual(restored["status"], "pending")

    async def test_schema_has_required_columns_and_indexes(self):
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(scheduled_messages)"
                )
            }
            self.assertTrue(
                {
                    "id",
                    "user_id",
                    "protocol_code",
                    "order_id",
                    "message_type",
                    "status",
                    "scheduled_at",
                    "created_at",
                    "updated_at",
                    "claimed_at",
                    "sent_at",
                    "attempts",
                    "last_error",
                }.issubset(columns)
            )
            indexes = {
                row[1]
                for row in connection.execute(
                    "PRAGMA index_list(scheduled_messages)"
                )
            }
            self.assertIn("uq_scheduled_messages_active_user", indexes)
        finally:
            connection.close()
