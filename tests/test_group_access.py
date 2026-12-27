import asyncio
import os
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from aiogram.exceptions import TelegramBadRequest

from config import _optional_group_id
from handlers.group_access import (
    handle_group_join_request,
    show_my_groups,
)
from service import payment_storage
from service.group_access import (
    GROUP_CHAT_IDS,
    GROUP_TITLE_CACHE_TTL_SECONDS,
    check_group_permissions,
    get_group_title,
    get_or_create_invite_link,
    get_user_purchased_protocols,
    send_group_access_message,
)
from service import group_access
from service.payment import PaymentService, delivery_success_text
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    initialize_protocol_storage,
    set_protocol_name,
)


GROUP_IDS = {
    "back": -1001111111111,
    "shoulders": -1002222222222,
    "arms": -1003333333333,
}
GROUP_TITLES = {
    "back": "Back Group",
    "shoulders": "Delts Group",
    "arms": "Arms Group",
}


def fake_bot(group_titles=None):
    group_titles = group_titles or GROUP_TITLES

    def get_chat(chat_id):
        protocol_code = next(
            code
            for code, configured_id in GROUP_IDS.items()
            if configured_id == chat_id
        )
        return SimpleNamespace(
            type="supergroup",
            title=group_titles.get(protocol_code),
        )

    return SimpleNamespace(
        create_chat_invite_link=AsyncMock(
            return_value=SimpleNamespace(
                invite_link="https://t.me/+mock-invite"
            )
        ),
        edit_chat_invite_link=AsyncMock(
            return_value=SimpleNamespace(
                invite_link="https://t.me/+mock-invite"
            )
        ),
        send_message=AsyncMock(),
        approve_chat_join_request=AsyncMock(),
        decline_chat_join_request=AsyncMock(),
        get_me=AsyncMock(return_value=SimpleNamespace(id=777)),
        get_chat=AsyncMock(side_effect=get_chat),
        get_chat_member=AsyncMock(
            return_value=SimpleNamespace(
                status="administrator",
                can_invite_users=True,
            )
        ),
    )


def fake_join_request(chat_id, user_id, invite_link=None):
    return SimpleNamespace(
        chat=SimpleNamespace(id=chat_id),
        from_user=SimpleNamespace(id=user_id),
        invite_link=(
            SimpleNamespace(invite_link=invite_link)
            if invite_link
            else None
        ),
    )


class GroupAccessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "protocols.sqlite3")
        self.previous_db_path = os.environ.get("PROTOCOL_DB_PATH")
        os.environ["PROTOCOL_DB_PATH"] = self.db_path
        await initialize_protocol_storage()
        await payment_storage.initialize_payment_storage()
        self.original_group_ids = dict(GROUP_CHAT_IDS)
        GROUP_CHAT_IDS.update(GROUP_IDS)
        group_access.group_title_cache.clear()

    async def asyncTearDown(self):
        GROUP_CHAT_IDS.clear()
        GROUP_CHAT_IDS.update(self.original_group_ids)
        group_access.group_title_cache.clear()
        if self.previous_db_path is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.previous_db_path
        self.temp_dir.cleanup()

    async def _record_paid_purchase(self, user_id, protocol_code):
        if protocol_code == "all":
            materials = {
                code: [
                    {
                        "type": "text",
                        "text": f"{code}-material",
                        "entities": [],
                    }
                ]
                for code in INDIVIDUAL_PROTOCOL_CODES
            }
        else:
            materials = {
                protocol_code: [
                    {
                        "type": "text",
                        "text": f"{protocol_code}-material",
                        "entities": [],
                    }
                ]
            }
        order_id = uuid.uuid4().hex
        payment_id = f"paid-{order_id}"
        order = await payment_storage.create_order(
            order_id=order_id,
            user_id=user_id,
            protocol_code=protocol_code,
            amount_rub=1000,
            materials=materials,
            idempotency_key=uuid.uuid4().hex,
            request_payload={},
        )
        await payment_storage.bind_provider_payment(
            order["order_id"],
            payment_id,
            "https://pay.example/mock",
            "pending",
        )
        return await payment_storage.mark_order_paid(
            order["order_id"],
            payment_id,
        )

    async def test_single_protocol_buyer_is_allowed_only_in_own_group(self):
        await self._record_paid_purchase(101, "back")
        bot = fake_bot()

        await handle_group_join_request(
            fake_join_request(GROUP_IDS["back"], 101),
            bot,
        )
        await handle_group_join_request(
            fake_join_request(GROUP_IDS["shoulders"], 101),
            bot,
        )

        bot.approve_chat_join_request.assert_awaited_once_with(
            chat_id=GROUP_IDS["back"],
            user_id=101,
        )
        bot.decline_chat_join_request.assert_awaited_once_with(
            chat_id=GROUP_IDS["shoulders"],
            user_id=101,
        )

    async def test_full_bundle_buyer_is_allowed_in_all_groups(self):
        await self._record_paid_purchase(202, "all")
        bot = fake_bot()

        for chat_id in GROUP_IDS.values():
            await handle_group_join_request(
                fake_join_request(chat_id, 202),
                bot,
            )

        self.assertEqual(bot.approve_chat_join_request.await_count, 3)
        bot.decline_chat_join_request.assert_not_awaited()
        self.assertEqual(
            {
                call.kwargs["chat_id"]
                for call in bot.approve_chat_join_request.await_args_list
            },
            set(GROUP_IDS.values()),
        )

    async def test_user_without_purchase_is_denied_even_with_forwarded_link(self):
        bot = fake_bot()
        await handle_group_join_request(
            fake_join_request(
                GROUP_IDS["back"],
                303,
                invite_link="https://t.me/+someone-elses-link",
            ),
            bot,
        )

        bot.approve_chat_join_request.assert_not_awaited()
        bot.decline_chat_join_request.assert_awaited_once_with(
            chat_id=GROUP_IDS["back"],
            user_id=303,
        )

    async def test_unpaid_order_does_not_grant_group_access(self):
        order_id = uuid.uuid4().hex
        await payment_storage.create_order(
            order_id=order_id,
            user_id=404,
            protocol_code="back",
            amount_rub=1000,
            materials={
                "back": [
                    {"type": "text", "text": "back", "entities": []}
                ]
            },
            idempotency_key=uuid.uuid4().hex,
            request_payload={},
        )
        bot = fake_bot()

        await handle_group_join_request(
            fake_join_request(GROUP_IDS["back"], 404),
            bot,
        )

        self.assertEqual(
            await get_user_purchased_protocols(404),
            (),
        )
        bot.approve_chat_join_request.assert_not_awaited()
        bot.decline_chat_join_request.assert_awaited_once()

    async def test_existing_purchase_rows_grant_access_without_new_payment(self):
        await self._record_paid_purchase(505, "shoulders")
        bot = fake_bot()

        self.assertEqual(
            await get_user_purchased_protocols(505),
            ("shoulders",),
        )
        await handle_group_join_request(
            fake_join_request(GROUP_IDS["shoulders"], 505),
            bot,
        )
        bot.approve_chat_join_request.assert_awaited_once()

    async def test_cached_invite_link_is_reused_after_restart(self):
        bot = fake_bot()
        first = await get_or_create_invite_link(bot, "back")
        second = await get_or_create_invite_link(bot, "back")

        self.assertEqual(first, "https://t.me/+mock-invite")
        self.assertEqual(second, first)
        bot.create_chat_invite_link.assert_awaited_once_with(
            chat_id=GROUP_IDS["back"],
            name="Протокол: BACK PROTOCOL",
            creates_join_request=True,
        )
        bot.edit_chat_invite_link.assert_awaited_once_with(
            chat_id=GROUP_IDS["back"],
            invite_link=first,
            name="Протокол: BACK PROTOCOL",
            creates_join_request=True,
        )

    async def test_revoked_cached_invite_link_is_recreated(self):
        bot = fake_bot()
        bot.create_chat_invite_link = AsyncMock(
            side_effect=[
                SimpleNamespace(invite_link="https://t.me/+old-link"),
                SimpleNamespace(invite_link="https://t.me/+new-link"),
            ]
        )
        bot.edit_chat_invite_link = AsyncMock(
            side_effect=TelegramBadRequest(
                method=None,
                message="Bad Request: INVITE_HASH_INVALID",
            )
        )
        self.assertEqual(
            await get_or_create_invite_link(bot, "arms"),
            "https://t.me/+old-link",
        )
        replacement = await get_or_create_invite_link(bot, "arms")
        self.assertEqual(replacement, "https://t.me/+new-link")
        self.assertEqual(bot.create_chat_invite_link.await_count, 2)
        self.assertEqual(
            await payment_storage.get_group_invite_link(GROUP_IDS["arms"]),
            replacement,
        )

    async def test_database_error_never_approves_join_request(self):
        bot = fake_bot()
        with (
            patch.object(
                payment_storage,
                "has_protocol_access",
                new=AsyncMock(
                    side_effect=sqlite3.OperationalError("database locked")
                ),
            ),
            self.assertLogs(level="ERROR"),
        ):
            await handle_group_join_request(
                fake_join_request(GROUP_IDS["back"], 606),
                bot,
            )

        bot.approve_chat_join_request.assert_not_awaited()
        bot.decline_chat_join_request.assert_awaited_once_with(
            chat_id=GROUP_IDS["back"],
            user_id=606,
        )

    async def test_requests_from_unmanaged_groups_are_ignored(self):
        bot = fake_bot()
        with patch.object(
            payment_storage,
            "has_protocol_access",
            new=AsyncMock(),
        ) as has_access:
            await handle_group_join_request(
                fake_join_request(-1009999999999, 707),
                bot,
            )

        has_access.assert_not_awaited()
        bot.approve_chat_join_request.assert_not_awaited()
        bot.decline_chat_join_request.assert_not_awaited()

    async def test_missing_group_ids_disable_group_access_without_errors(self):
        GROUP_CHAT_IDS.update(
            {
                "back": None,
                "shoulders": None,
                "arms": None,
            }
        )
        bot = fake_bot()

        await check_group_permissions(bot)
        self.assertIsNone(
            await get_or_create_invite_link(bot, "back")
        )
        self.assertFalse(await send_group_access_message(bot, 808))
        bot.get_me.assert_not_awaited()
        bot.get_chat.assert_not_awaited()
        bot.create_chat_invite_link.assert_not_awaited()

    async def test_missing_one_group_does_not_disable_other_groups(self):
        await self._record_paid_purchase(808, "all")
        GROUP_CHAT_IDS["shoulders"] = None
        bot = fake_bot()

        self.assertTrue(await send_group_access_message(bot, 808))
        labels = [
            button.text
            for row in bot.send_message.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard
            for button in row
        ]
        self.assertEqual(
            labels,
            [
                "Вступить в группу — Back Group",
                "Вступить в группу — Arms Group",
            ],
        )
        self.assertEqual(bot.create_chat_invite_link.await_count, 2)

    async def test_my_groups_callback_shows_only_purchased_group(self):
        await self._record_paid_purchase(818, "arms")
        bot = fake_bot()
        message = SimpleNamespace(answer=AsyncMock())
        callback = SimpleNamespace(
            answer=AsyncMock(),
            from_user=SimpleNamespace(id=818),
            message=message,
            bot=bot,
        )

        await show_my_groups(callback)

        callback.answer.assert_awaited_once()
        message.answer.assert_awaited_once()
        buttons = message.answer.await_args.kwargs[
            "reply_markup"
        ].inline_keyboard
        self.assertEqual(
            [button.text for row in buttons for button in row],
            ["Вступить в группу — Arms Group"],
        )
        self.assertEqual(bot.create_chat_invite_link.await_count, 1)

    async def test_my_groups_callback_explains_when_user_has_no_purchase(self):
        bot = fake_bot()
        message = SimpleNamespace(answer=AsyncMock())
        callback = SimpleNamespace(
            answer=AsyncMock(),
            from_user=SimpleNamespace(id=828),
            message=message,
            bot=bot,
        )

        await show_my_groups(callback)

        callback.answer.assert_awaited_once()
        message.answer.assert_awaited_once()
        self.assertIn(
            "пока нет доступа",
            message.answer.await_args.args[0],
        )
        bot.create_chat_invite_link.assert_not_awaited()

    async def test_startup_checks_admin_and_invite_permissions(self):
        bot = fake_bot()
        await check_group_permissions(bot, bot_id=777)

        bot.get_chat.assert_has_awaits(
            [
                call(GROUP_IDS["back"]),
                call(GROUP_IDS["shoulders"]),
                call(GROUP_IDS["arms"]),
            ]
        )
        bot.get_chat_member.assert_awaited_with(GROUP_IDS["arms"], 777)

    async def test_negative_group_ids_are_accepted(self):
        with patch.dict(os.environ, {"GROUP_BACK_ID": "-1001234567890"}):
            self.assertEqual(
                _optional_group_id("GROUP_BACK_ID"),
                -1001234567890,
            )

    async def test_group_title_is_cached_between_product_opens(self):
        bot = fake_bot()

        self.assertEqual(await get_group_title(bot, "back"), "Back Group")
        self.assertEqual(await get_group_title(bot, "back"), "Back Group")

        bot.get_chat.assert_awaited_once_with(GROUP_IDS["back"])

    async def test_group_title_cache_refreshes_after_ttl(self):
        group_access.group_title_cache[GROUP_IDS["back"]] = (
            "Old Back Group",
            group_access.time.monotonic()
            - GROUP_TITLE_CACHE_TTL_SECONDS
            - 1,
        )
        bot = fake_bot({"back": "Renamed Back Group"})

        title = await get_group_title(bot, "back")

        self.assertEqual(title, "Renamed Back Group")
        bot.get_chat.assert_awaited_once_with(GROUP_IDS["back"])

    async def test_group_title_api_failure_uses_last_known_title(self):
        group_access.group_title_cache[GROUP_IDS["back"]] = (
            "Last Known Back Group",
            group_access.time.monotonic()
            - GROUP_TITLE_CACHE_TTL_SECONDS
            - 1,
        )
        bot = fake_bot()
        bot.get_chat = AsyncMock(side_effect=RuntimeError("Telegram offline"))

        with self.assertLogs(level="WARNING"):
            title = await get_group_title(bot, "back")

        self.assertEqual(title, "Last Known Back Group")

    async def test_group_title_failure_without_cache_uses_english_fallback(
        self,
    ):
        bot = fake_bot()
        bot.get_chat = AsyncMock(side_effect=RuntimeError("Telegram offline"))

        with self.assertLogs(level="WARNING"):
            title = await get_group_title(bot, "shoulders")

        self.assertEqual(title, "DELTS PROTOCOL")

    async def test_product_rename_does_not_rename_telegram_group(self):
        product_name = "B" * 50
        await set_protocol_name("back", product_name)
        bot = fake_bot()

        configured = await group_access.configured_groups()
        back_group = next(
            group for group in configured
            if group["protocol_code"] == "back"
        )
        titles = await group_access.get_configured_group_titles(
            bot,
            ("back",),
        )

        self.assertEqual(back_group["name"], product_name)
        self.assertEqual(titles["back"], "Back Group")
        bot.get_chat.assert_awaited_once_with(GROUP_IDS["back"])
        await get_or_create_invite_link(bot, "back")
        invite_name = bot.create_chat_invite_link.await_args.kwargs["name"]
        self.assertLessEqual(
            len(invite_name),
            group_access.TELEGRAM_INVITE_LINK_NAME_LIMIT,
        )

    async def test_main_menu_access_buttons_include_only_purchased_groups(self):
        await self._record_paid_purchase(909, "all")
        bot = fake_bot()

        self.assertTrue(await send_group_access_message(bot, 909))
        bot.send_message.assert_awaited_once()
        args = bot.send_message.await_args.kwargs
        self.assertIn("Вам открыт доступ к закрытым группам:", args["text"])
        self.assertTrue(
            args["text"].endswith("Нажмите кнопку ниже, чтобы вступить.")
        )
        for title in GROUP_TITLES.values():
            self.assertIn(title, args["text"])
        self.assertEqual(
            [
                button.text
                for row in args["reply_markup"].inline_keyboard
                for button in row
            ],
            [
                "Вступить в группу — Back Group",
                "Вступить в группу — Delts Group",
                "Вступить в группу — Arms Group",
            ],
        )
        self.assertEqual(bot.create_chat_invite_link.await_count, 3)
        for call in bot.create_chat_invite_link.await_args_list:
            self.assertTrue(call.kwargs["creates_join_request"])

    async def test_invite_failure_does_not_interrupt_paid_material_delivery(self):
        delivery = await self._record_paid_purchase(1001, "back")
        bot = fake_bot()
        bot.create_chat_invite_link = AsyncMock(
            side_effect=RuntimeError("invite API unavailable")
        )
        service = PaymentService(provider=object())
        service._active_bot = bot
        try:
            with self.assertLogs(level="ERROR"):
                service._start_delivery(delivery)
                tasks = list(service._tasks.values())
                await asyncio.gather(*tasks, return_exceptions=True)
            order = await payment_storage.get_order(delivery["order_id"])
            self.assertEqual(order["delivery_status"], "completed")
            self.assertEqual(await payment_storage.get_pending_deliveries(), [])
            self.assertEqual(bot.send_message.await_count, 2)
            self.assertEqual(
                bot.send_message.await_args_list[0].args[1],
                await delivery_success_text("back"),
            )
            self.assertEqual(
                bot.send_message.await_args_list[1].kwargs["text"],
                "back-material",
            )
        finally:
            await service.stop()

    async def test_docker_and_env_example_configure_private_channel_and_support(
        self,
    ):
        project_root = Path(__file__).resolve().parents[1]
        compose = (project_root / "compose.yaml").read_text(encoding="utf-8")
        env_example = (project_root / ".env.example").read_text(
            encoding="utf-8"
        )
        self.assertIn("PRIVATE_CHANNEL_ID", compose)
        self.assertIn("PRIVATE_CHANNEL_ID=", env_example)
        self.assertIn(
            "PAYMENT_SUPPORT_CONTACT: ${PAYMENT_SUPPORT_CONTACT:",
            compose,
        )
        self.assertIn("PAYMENT_SUPPORT_CONTACT=", env_example)
        self.assertNotIn("GROUP_BACK_ID", compose)
        self.assertNotIn("GROUP_SHOULDERS_ID", compose)
        self.assertNotIn("GROUP_ARMS_ID", compose)


if __name__ == "__main__":
    unittest.main()
