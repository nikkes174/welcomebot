import asyncio
import hashlib
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from service import payment_storage
from service.payment import (
    PaymentAlreadyPurchased,
    PaymentUnavailable,
    PaymentService,
    delivery_success_text,
)
from service.protocol_materials import deduplicate_bundle_items
from service.message_templates import (
    initialize_message_templates_storage,
    render_default_template,
    save_template,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    get_protocol,
    get_protocol_name,
    get_protocol_names,
    get_protocol_materials,
    initialize_protocol_storage,
    persist_material_file_identities,
    replace_protocol_materials,
    set_protocol_name,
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
                f"Протокол «{(await get_protocol(code))['name']}»",
            )
            self.assertIn(
                (await get_protocol(code))["name"],
                await delivery_success_text(code),
            )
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

    async def test_renamed_protocol_appears_in_new_payment_and_keeps_purchase(self):
        await set_protocol_name("back", "Back Prime")
        order = await self.service.create_payment(515, "back")
        payload = self.provider.create_calls[-1][0]
        self.assertEqual(payload["description"], "Протокол «Back Prime»")
        self.assertIn("Back Prime", await delivery_success_text("back"))

        await self._pay_order(order)
        self.assertTrue(await self.service.has_access(515, "back"))
        await set_protocol_name("back", "Back Prime 2")
        self.assertTrue(await self.service.has_access(515, "back"))

    async def test_bundle_grants_and_delivers_protocols_in_fixed_order(self):
        order = await self.service.create_payment(200, "all")
        self.assertEqual(order["amount_rub"], 4990)
        self.assertEqual(
            self.provider.create_calls[-1][0]["description"],
            f"Протокол «{(await get_protocol('all'))['name']}»",
        )
        protocol_names = await get_protocol_names()
        for code in INDIVIDUAL_PROTOCOL_CODES:
            self.assertIn(
                protocol_names[code],
                await delivery_success_text("all"),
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

    async def test_individual_purchase_keeps_its_shared_food_pdf(self):
        await replace_protocol_materials(
            "back",
            [
                {
                    "type": "document",
                    "file_id": "back-training-pdf",
                    "file_unique_id": "back-training",
                    "caption": "",
                    "caption_entities": [],
                },
                {
                    "type": "document",
                    "file_id": "back-food-pdf",
                    "file_unique_id": "shared-food",
                    "caption": "",
                    "caption_entities": [],
                },
            ],
        )
        order = await self.service.create_payment(201, "back")
        bot = fake_bot()

        await self._pay_order(order, bot=bot)
        await self._wait_for_jobs()

        self.assertEqual(
            [call.kwargs["document"] for call in bot.send_document.await_args_list],
            ["back-training-pdf", "back-food-pdf"],
        )

    async def test_bundle_deduplicates_shared_pdf_but_preserves_each_purchase(
        self,
    ):
        bundle_materials = {
            "back": [
                ("back-training-pdf", "back-training"),
                ("back-food-pdf", "shared-food"),
            ],
            "shoulders": [
                ("delts-training-pdf", "delts-training"),
                ("delts-food-pdf", "shared-food"),
            ],
            "arms": [
                ("arms-training-pdf", "arms-training"),
                ("arms-food-pdf", "shared-food"),
            ],
        }
        for code, files in bundle_materials.items():
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "file_unique_id": unique_id,
                        "caption": "",
                        "caption_entities": [],
                    }
                    for file_id, unique_id in files
                ],
            )

        order = await self.service.create_payment(202, "all")
        expected_files = [
            "back-training-pdf",
            "back-food-pdf",
            "delts-training-pdf",
            "arms-training-pdf",
        ]
        self.assertEqual(
            [
                item["material"]["file_id"]
                for item in order["delivery_materials"]
            ],
            expected_files,
        )

        bot = fake_bot()
        await self._pay_order(order, bot=bot)
        await self._wait_for_jobs()
        paid_order = await payment_storage.get_order(order["order_id"])
        delivery = await payment_storage.get_delivery(
            paid_order["initial_delivery_id"]
        )
        self.assertEqual(
            [item["material"]["file_id"] for item in delivery["materials"]],
            expected_files,
        )
        self.assertEqual(
            [call.kwargs["document"] for call in bot.send_document.await_args_list],
            expected_files,
        )

        purchases = await payment_storage.get_protocol_purchase_materials(
            202,
            INDIVIDUAL_PROTOCOL_CODES,
        )
        self.assertEqual(
            {code: len(purchases[code]) for code in INDIVIDUAL_PROTOCOL_CODES},
            {"back": 2, "shoulders": 2, "arms": 2},
        )

        redelivery = await self.service.request_redelivery(202, "all", bot)
        await self._wait_for_jobs()
        self.assertEqual(
            [
                item["material"]["file_id"]
                for item in redelivery["materials"]
            ],
            expected_files,
        )
        self.assertEqual(
            [
                call.kwargs["document"]
                for call in bot.send_document.await_args_list[-4:]
            ],
            expected_files,
        )

    async def test_same_filename_does_not_make_different_files_duplicates(self):
        items = [
            {
                "protocol_code": "back",
                "material": {
                    "type": "document",
                    "file_id": "first-id",
                    "file_unique_id": "first-unique",
                    "file_name": "recommendations.pdf",
                },
            },
            {
                "protocol_code": "shoulders",
                "material": {
                    "type": "document",
                    "file_id": "second-id",
                    "file_unique_id": "second-unique",
                    "file_name": "recommendations.pdf",
                },
            },
        ]

        self.assertEqual(deduplicate_bundle_items(items), items)

    async def test_pdf_content_hash_deduplicates_different_unique_ids(self):
        files = {
            "back-pdf": ("back-unique", b"same-pdf-content"),
            "shoulders-pdf": ("shoulders-unique", b"same-pdf-content"),
            "arms-pdf": ("arms-unique", b"same-pdf-content"),
        }
        for code, file_id in zip(INDIVIDUAL_PROTOCOL_CODES, files):
            unique_id, _ = files[file_id]
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "file_unique_id": unique_id,
                        "file_name": "recommendations.pdf",
                        "mime_type": "application/pdf",
                        "caption": "",
                        "caption_entities": [],
                    }
                ],
            )

        bot = fake_bot()
        bot.get_file = AsyncMock(
            side_effect=lambda file_id: SimpleNamespace(file_path=file_id)
        )

        async def download_file(file_path, destination=None, **kwargs):
            destination.write(files[file_path][1])
            return destination

        bot.download_file = AsyncMock(side_effect=download_file)
        _, snapshot, delivery = await self.service._material_snapshot(
            "all",
            bot,
        )

        self.assertEqual(
            [item["material"]["file_id"] for item in delivery],
            ["back-pdf"],
        )
        expected_sha256 = hashlib.sha256(b"same-pdf-content").hexdigest()
        self.assertTrue(
            all(
                material["file_sha256"] == expected_sha256
                for materials in snapshot.values()
                for material in materials
            )
        )
        self.assertEqual(bot.download_file.await_count, 3)

    async def test_hashes_survive_restart_without_redownloading_files(self):
        contents = {
            "back-pdf": b"back-pdf",
            "shoulders-pdf": b"shoulders-pdf",
            "arms-pdf": b"arms-pdf",
        }
        for code, file_id in zip(INDIVIDUAL_PROTOCOL_CODES, contents):
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "file_unique_id": f"{file_id}-unique",
                        "file_name": "training.pdf",
                        "mime_type": "application/pdf",
                        "caption": "",
                        "caption_entities": [],
                    }
                ],
            )

        first_bot = fake_bot()
        first_bot.get_file = AsyncMock(
            side_effect=lambda file_id: SimpleNamespace(file_path=file_id)
        )

        async def first_download(file_path, destination=None, **kwargs):
            destination.write(contents[file_path])
            return destination

        first_bot.download_file = AsyncMock(side_effect=first_download)
        await self.service._material_snapshot("all", first_bot)
        self.assertEqual(first_bot.download_file.await_count, 3)

        restarted_service = PaymentService(self.provider)
        second_bot = fake_bot()
        second_bot.get_file = AsyncMock()
        second_bot.download_file = AsyncMock()
        try:
            await restarted_service._material_snapshot("all", second_bot)
        finally:
            await restarted_service.stop()

        self.assertEqual(second_bot.get_file.await_count, 0)
        self.assertEqual(second_bot.download_file.await_count, 0)
        for code in INDIVIDUAL_PROTOCOL_CODES:
            stored = await get_protocol_materials(code)
            self.assertTrue(stored[0]["file_sha256"])

    async def test_failed_hash_download_keeps_files_in_purchase_delivery(self):
        bot = fake_bot()
        bot.get_file = AsyncMock(side_effect=OSError("Telegram unavailable"))
        order = await self.service.create_payment(203, "all", bot)

        self.assertEqual(len(order["delivery_materials"]), 6)
        await self._pay_order(order, bot=bot)
        await self._wait_for_jobs()
        paid_order = await payment_storage.get_order(order["order_id"])
        delivery = await payment_storage.get_delivery(
            paid_order["initial_delivery_id"]
        )
        self.assertEqual(len(delivery["materials"]), 6)
        self.assertEqual(bot.send_document.await_count, 3)

    async def test_purchase_identity_update_preserves_a_newer_material_snapshot(
        self,
    ):
        order = await self.service.create_payment(204, "back")
        await self._pay_order(order)
        stale_snapshot = (
            await payment_storage.get_protocol_purchase_materials(
                204,
                ("back",),
            )
        )["back"]
        stale_file = next(
            material
            for material in stale_snapshot
            if material.get("type") == "document"
        )
        edited_snapshot = [
            {
                **stale_file,
                "caption": "edited after purchase",
            },
            *(
                material
                for material in stale_snapshot
                if material is not stale_file
            ),
        ]
        await payment_storage.update_protocol_purchase_materials(
            204,
            "back",
            edited_snapshot,
        )

        await payment_storage.update_protocol_purchase_material_identities(
            204,
            "back",
            [
                {
                    "file_id": stale_file["file_id"],
                    "file_unique_id": "resolved-unique",
                    "file_sha256": "A" * 64,
                }
            ],
        )
        stored = (
            await payment_storage.get_protocol_purchase_materials(
                204,
                ("back",),
            )
        )["back"]
        stored_file = next(
            material
            for material in stored
            if material.get("file_id") == stale_file["file_id"]
        )
        self.assertEqual(stored_file["caption"], "edited after purchase")
        self.assertEqual(stored_file["file_unique_id"], "resolved-unique")
        self.assertEqual(stored_file["file_sha256"], "a" * 64)

    async def test_legacy_files_are_hashed_once_and_persisted(self):
        contents = {
            "legacy-back-training": b"back-training",
            "legacy-back-food": b"same-food-file",
            "legacy-delts-training": b"delts-training",
            "legacy-delts-food": b"same-food-file",
            "legacy-arms-training": b"arms-training",
            "legacy-arms-food": b"same-food-file",
        }
        for code, file_ids in {
            "back": ("legacy-back-training", "legacy-back-food"),
            "shoulders": ("legacy-delts-training", "legacy-delts-food"),
            "arms": ("legacy-arms-training", "legacy-arms-food"),
        }.items():
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "caption": "",
                        "caption_entities": [],
                    }
                    for file_id in file_ids
                ],
            )

        bot = fake_bot()
        bot.get_file = AsyncMock(
            side_effect=lambda file_id: SimpleNamespace(
                file_path=file_id
            )
        )

        async def download_file(file_path, destination=None, **kwargs):
            destination.write(contents[file_path])
            return destination

        bot.download_file = AsyncMock(side_effect=download_file)

        _, snapshot, delivery_materials = await self.service._material_snapshot(
            "all",
            bot,
        )
        self.assertEqual(len(delivery_materials), 4)
        self.assertEqual(
            bot.download_file.await_count,
            6,
        )
        self.assertEqual(bot.get_file.await_count, 6)
        self.assertEqual(
            sum(
                bool(material.get("file_sha256"))
                for materials in snapshot.values()
                for material in materials
            ),
            6,
        )
        for code in INDIVIDUAL_PROTOCOL_CODES:
            stored = await get_protocol_materials(code)
            self.assertTrue(all(item.get("file_sha256") for item in stored))

        await self.service._material_snapshot("all", bot)
        self.assertEqual(bot.download_file.await_count, 6)
        self.assertEqual(bot.get_file.await_count, 6)

    async def test_payment_storage_migration_is_idempotent_for_old_database(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = os.path.join(temp_dir, "legacy-payments.sqlite3")
            connection = sqlite3.connect(db_path)
            try:
                connection.execute(
                    """
                    CREATE TABLE payment_orders (
                        order_id TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL,
                        protocol_code TEXT NOT NULL,
                        amount_rub INTEGER NOT NULL,
                        currency TEXT NOT NULL DEFAULT 'RUB',
                        payment_id TEXT UNIQUE,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        confirmation_url TEXT,
                        status TEXT NOT NULL,
                        materials_json TEXT NOT NULL,
                        request_payload_json TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        paid_at TEXT,
                        delivery_status TEXT NOT NULL DEFAULT 'not_started',
                        initial_delivery_id TEXT,
                        review_reason TEXT
                    )
                    """
                )
                connection.commit()
            finally:
                connection.close()

            with patch.dict(os.environ, {"PROTOCOL_DB_PATH": db_path}):
                await payment_storage.initialize_payment_storage()
                await payment_storage.initialize_payment_storage()

            connection = sqlite3.connect(db_path)
            try:
                columns = {
                    row[1]
                    for row in connection.execute(
                        "PRAGMA table_info(payment_orders)"
                    )
                }
            finally:
                connection.close()
            self.assertIn("delivery_materials_json", columns)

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
                await delivery_success_text("back"),
                parse_mode="HTML",
            )
            bot.send_document.assert_awaited_once()
        finally:
            await restarted_service.stop()

    async def test_invalid_payment_success_template_falls_back_before_delivery(
        self,
    ):
        await replace_protocol_materials(
            "back",
            [
                {
                    "type": "document",
                    "file_id": "fallback-payment-file",
                    "caption": "",
                    "caption_entities": [],
                }
            ],
        )
        order = await self.service.create_payment(701, "back")
        bot = fake_bot()

        with patch(
            "service.payment.render_template",
            new=AsyncMock(side_effect=ValueError("invalid template")),
        ):
            await self._pay_order(order, bot=bot)
            await self._wait_for_jobs()

        protocol_name = await get_protocol_name("back")
        self.assertEqual(
            bot.send_message.await_args_list[0].args[1],
            render_default_template(
                "payment_success",
                {
                    "product_name": (
                        f"материалы Протоколыа «{protocol_name}»"
                    )
                },
            ),
        )
        bot.send_document.assert_awaited_once()
        saved_order = await payment_storage.get_order(order["order_id"])
        self.assertEqual(saved_order["delivery_status"], "completed")

    async def test_telegram_template_parse_error_retries_default_notice(self):
        await initialize_message_templates_storage()
        await save_template(
            "payment_success",
            "<b>Личный текст</b>",
            updated_by=1001,
        )
        await replace_protocol_materials(
            "back",
            [
                {
                    "type": "document",
                    "file_id": "send-fallback-payment-file",
                    "caption": "",
                    "caption_entities": [],
                }
            ],
        )
        order = await self.service.create_payment(702, "back")
        bot = fake_bot()
        bot.send_message.side_effect = [
            TelegramBadRequest(
                method=SendMessage(chat_id=702, text="custom"),
                message="can't parse entities",
            ),
            None,
        ]

        await self._pay_order(order, bot=bot)
        await self._wait_for_jobs()

        protocol_name = await get_protocol_name("back")
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(
            bot.send_message.await_args_list[0].args[1],
            "<b>Личный текст</b>\n\nК отправке готовы "
            f"материалы Протоколыа «{protocol_name}».",
        )
        self.assertEqual(
            bot.send_message.await_args_list[1].args[1],
            render_default_template(
                "payment_success",
                {
                    "product_name": (
                        f"материалы Протоколыа «{protocol_name}»"
                    )
                },
            ),
        )
        bot.send_document.assert_awaited_once()
        saved_order = await payment_storage.get_order(order["order_id"])
        self.assertEqual(saved_order["delivery_status"], "completed")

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

    async def test_bundle_recovery_preserves_started_progress_and_order(self):
        files_by_code = {
            "back": (
                ("legacy-back-training", "back-training"),
                ("legacy-back-food", "shared-food"),
            ),
            "shoulders": (
                ("legacy-delts-training", "delts-training"),
                ("legacy-delts-food", "shared-food"),
            ),
            "arms": (
                ("legacy-arms-training", "arms-training"),
                ("legacy-arms-food", "shared-food"),
            ),
        }
        for code, files in files_by_code.items():
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "caption": "",
                        "caption_entities": [],
                    }
                    for file_id, _ in files
                ],
            )

        order = await self.service.create_payment(910, "all")
        delivery = await payment_storage.mark_order_paid(
            order["order_id"],
            order["payment_id"],
        )
        self.assertEqual(len(delivery["materials"]), 6)

        # Four items, including the duplicate nutrition PDF, were already
        # delivered before the process restarted.
        await payment_storage.advance_delivery(delivery["delivery_id"], 4)
        bot = fake_bot()
        unique_ids = {
            file_id: unique_id
            for files in files_by_code.values()
            for file_id, unique_id in files
        }
        bot.get_file = AsyncMock(
            side_effect=lambda file_id: SimpleNamespace(
                file_unique_id=unique_ids[file_id]
            )
        )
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

            self.assertEqual(
                [
                    call.kwargs["document"]
                    for call in bot.send_document.await_args_list
                ],
                ["legacy-arms-training"],
            )
            recovered = await payment_storage.get_delivery(
                delivery["delivery_id"]
            )
            self.assertEqual(recovered["next_item"], 5)
            self.assertEqual(
                [
                    item["material"]["file_id"]
                    for item in recovered["materials"]
                ],
                [
                    "legacy-back-training",
                    "legacy-back-food",
                    "legacy-delts-training",
                    "legacy-delts-food",
                    "legacy-arms-training",
                ],
            )
            for code in INDIVIDUAL_PROTOCOL_CODES:
                self.assertTrue(await restarted_service.has_access(910, code))
        finally:
            await restarted_service.stop()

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
