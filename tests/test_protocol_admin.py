import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

from aiogram.types import MessageEntity

from config import (
    CHANNEL_LINK,
    OFFER_URL,
    PERSONAL_DATA_CONSENT_URL,
    PRIVACY_POLICY_URL,
)
import bot as application_bot
import service.group_access as group_access
import handlers.admin as admin_handlers
import handlers.user as user_handlers
import service.file_storage as file_storage
import service.payment_storage as payment_storage
from service.payment import PaymentService
from handlers.user import buy_protocol, select_protocol
from handlers.handlers_texts import (
    FOOD_EMOJI,
    LOCK_EMOJI,
    MONEY_EMOJI,
    PDF_EMOJI,
)
from keyboards import (
    only_subscribed_keyboard,
    payment_confirmation_keyboard,
    protocol_detail_keyboard,
    protocols_keyboard,
    start_keyboard,
)
from service.scheduled_messages_storage import (
    get_marketing_consent_status,
)
from service.free_guide import GuideDeliveryResult
from service.protocol_materials import extract_material
from service.protocol_storage import (
    get_bundle_materials,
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
from service.states import AdminProtocolState, AdminUploadState


class MemoryState:
    def __init__(self, current_state=None, data=None):
        self.current_state = current_state
        self.data = data or {}

    async def get_state(self):
        return self.current_state

    async def set_state(self, state):
        self.current_state = state.state

    async def update_data(self, **kwargs):
        self.data.update(kwargs)
        return self.data

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.current_state = None
        self.data = {}


def fake_message(user_id=1001, text=None, message_id=1, **kwargs):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(type="private"),
        text=text,
        message_id=message_id,
        entities=kwargs.pop("entities", []),
        media_group_id=kwargs.pop("media_group_id", None),
        answer=AsyncMock(),
        edit_reply_markup=AsyncMock(),
        **kwargs,
    )


def fake_callback(data, user_id=1001, message=None, bot=None):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=message or fake_message(user_id),
        bot=bot,
        answer=AsyncMock(),
    )


class ProtocolAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "protocols.sqlite3")
        self.env_patch = patch.dict(
            os.environ,
            {"PROTOCOL_DB_PATH": self.db_path},
        )
        self.env_patch.start()
        await initialize_protocol_storage()
        await payment_storage.initialize_payment_storage()

    async def asyncTearDown(self):
        await admin_handlers.cancel_admin_background_tasks()
        self.env_patch.stop()
        self.temp_dir.cleanup()

    async def test_admin_menu_and_non_admin_rejection(self):
        admin_message = fake_message()
        state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.admin_panel(admin_message, state)
        admin_message.answer.assert_awaited_once()
        text = admin_message.answer.await_args.args[0]
        self.assertIn("⚙️ Управление протоколами", text)
        self.assertIn("Материалов: 0", text)
        self.assertEqual(
            [
                button.callback_data
                for row in admin_message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ],
            [
                "admin_protocol:back",
                "admin_protocol:shoulders",
                "admin_protocol:arms",
                "admin_protocol:all",
                "admin_guide",
                "mt:open",
            ],
        )

        non_admin_message = fake_message(user_id=2002)
        non_admin_state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.admin_panel(non_admin_message, non_admin_state)
        non_admin_message.answer.assert_not_awaited()
        self.assertIsNone(non_admin_state.current_state)

    async def test_bundle_is_ready_only_when_all_three_protocols_have_materials(
        self,
    ):
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back", "entities": []}],
        )
        partial_menu = fake_message()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.admin_panel(partial_menu, MemoryState())
        self.assertRegex(
            partial_menu.answer.await_args.args[0],
            r"Купить всё\nЦена: Не установлена\nМатериалов: 1\n"
            r"Статус: не заполнен",
        )

        await replace_protocol_materials(
            "shoulders",
            [{"type": "text", "text": "shoulders", "entities": []}],
        )
        await replace_protocol_materials(
            "arms",
            [{"type": "text", "text": "arms", "entities": []}],
        )
        complete_menu = fake_message()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.admin_panel(complete_menu, MemoryState())
        self.assertRegex(
            complete_menu.answer.await_args.args[0],
            r"Купить всё\nЦена: Не установлена\nМатериалов: 3\n"
            r"Статус: заполнен",
        )

    async def test_prices_persist_validate_and_bundle_price_is_independent(self):
        await set_protocol_price("back", 1590)
        await set_protocol_price("shoulders", 2290)
        await set_protocol_price("arms", 990)
        await set_protocol_price("all", 3490)
        self.assertEqual((await get_protocol("all"))["price_rub"], 3490)

        await initialize_protocol_storage()
        self.assertEqual((await get_protocol("back"))["price_rub"], 1590)
        self.assertEqual((await get_protocol("all"))["price_rub"], 3490)

        for invalid_price in (0, -1, 1.5, "1590", True):
            with self.subTest(invalid_price=invalid_price):
                with self.assertRaises(ValueError):
                    await set_protocol_price("back", invalid_price)
        self.assertEqual((await get_protocol("back"))["price_rub"], 1590)

    async def test_protocol_names_persist_without_changing_price_or_materials(self):
        materials = [
            {"type": "text", "text": "existing material", "entities": []}
        ]
        await set_protocol_price("back", 1590)
        await replace_protocol_materials("back", materials)

        await set_protocol_name("back", "Спина Prime")

        protocol = await get_protocol("back")
        self.assertEqual(protocol["name"], "Спина Prime")
        self.assertEqual(protocol["price_rub"], 1590)
        self.assertEqual(protocol["materials"], materials)
        await initialize_protocol_storage()
        self.assertEqual(await get_protocol_name("back"), "Спина Prime")
        self.assertEqual((await get_protocol_names())["back"], "Спина Prime")
        self.assertEqual((await get_protocol("back"))["materials"], materials)

    async def test_protocol_name_validation_and_duplicate_protection(self):
        for invalid_name in ("", " " * 2, "x" * 51, "Line\nbreak", "Tab\tname"):
            with self.subTest(invalid_name=invalid_name):
                with self.assertRaises(ValueError):
                    await set_protocol_name("back", invalid_name)

        await set_protocol_name("back", "Custom Back")
        with self.assertRaisesRegex(ValueError, "разные названия"):
            await set_protocol_name("shoulders", "custom back")
        self.assertEqual(await get_protocol_name("back"), "Custom Back")
        self.assertEqual(await get_protocol_name("shoulders"), "DELTS PROTOCOL")

    async def test_admin_name_confirmation_saves_and_refreshes_protocol_menu(self):
        state = MemoryState()
        start_callback = fake_callback("admin_protocol_name:back")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.start_protocol_name(start_callback, state)
        self.assertIn(
            "Текущее название: BACK PROTOCOL",
            start_callback.message.answer.await_args.args[0],
        )
        self.assertEqual(
            state.current_state,
            AdminProtocolState.waiting_for_name.state,
        )

        input_message = fake_message(text="Спина & Сила")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.receive_protocol_name(input_message, state)
        self.assertEqual(
            state.current_state,
            AdminProtocolState.confirming_name.state,
        )
        preview_args = input_message.answer.await_args
        self.assertIn("Спина & Сила", preview_args.args[0])
        save_button, cancel_button = [
            row[0]
            for row in preview_args.kwargs["reply_markup"].inline_keyboard
        ]
        self.assertEqual(save_button.text, "Сохранить")
        self.assertEqual(cancel_button.text, "Отмена")
        self.assertTrue(
            save_button.callback_data.startswith(
                "admin_protocol_name_save:back:"
            )
        )

        saved_message = fake_message()
        save_callback = fake_callback(
            save_button.callback_data,
            message=saved_message,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.save_protocol_name(save_callback, state)
        self.assertEqual(await get_protocol_name("back"), "Спина & Сила")
        self.assertIsNone(state.current_state)
        self.assertIn(
            "Протоколы: Спина & Сила",
            saved_message.answer.await_args.args[0],
        )
        menu_buttons = [
            button
            for row in saved_message.answer.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard
            for button in row
        ]
        self.assertIn(
            ("Изменить название", "admin_protocol_name:back"),
            [(button.text, button.callback_data) for button in menu_buttons],
        )

    async def test_regular_user_cannot_start_protocol_name_edit(self):
        state = MemoryState()
        callback = fake_callback(
            "admin_protocol_name:back",
            user_id=2002,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.start_protocol_name(callback, state)
        callback.answer.assert_awaited_once()
        self.assertIsNone(state.current_state)
        self.assertEqual(await get_protocol_name("back"), "BACK PROTOCOL")

    async def test_renamed_names_flow_to_start_buttons_cards_and_admin_menu(self):
        new_names = {
            "back": "Back & Strong",
            "shoulders": "Delts Max",
            "arms": "Arms Plus",
            "all": "All Access",
        }
        for code, name in new_names.items():
            await set_protocol_name(code, name)

        start_message = fake_message()
        await user_handlers.start(start_message)
        for code in ("back", "shoulders", "arms"):
            self.assertIn(
                new_names[code].replace("&", "&amp;"),
                start_message.answer.await_args.args[0],
            )

        protocol_markup = await protocols_keyboard()
        self.assertEqual(
            [row[0].text.split(" | ", 1)[0] for row in protocol_markup.inline_keyboard[:4]],
            [new_names[code] for code in ("back", "shoulders", "arms", "all")],
        )
        self.assertEqual(
            [row[0].callback_data for row in protocol_markup.inline_keyboard[:4]],
            [
                "protocol_back",
                "protocol_shoulders",
                "protocol_arms",
                "protocol_all",
            ],
        )

        for code in ("back", "shoulders", "arms", "all"):
            message = fake_message()
            await select_protocol(
                fake_callback(f"protocol_{code}", message=message)
            )
            description = message.answer.await_args.args[0]
            self.assertIn(new_names[code].replace("&", "&amp;"), description)
            included_codes = (
                ("back", "shoulders", "arms")
                if code == "all"
                else (code,)
            )
            for individual_code in included_codes:
                self.assertIn(
                    new_names[individual_code].replace("&", "&amp;"),
                    description,
                )

        admin_message = fake_message()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.admin_panel(admin_message, MemoryState())
        admin_keyboard_names = [
            row[0].text
            for row in admin_message.answer.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard[:4]
        ]
        self.assertEqual(
            admin_keyboard_names,
            [new_names[code] for code in ("back", "shoulders", "arms", "all")],
        )

    async def test_client_keyboard_uses_fresh_prices(self):
        unpriced = await protocols_keyboard()
        self.assertEqual(
            unpriced.inline_keyboard[0][0].text,
            "BACK PROTOCOL | Цена",
        )
        await set_protocol_price("back", 1590)
        await set_protocol_price("shoulders", 1590)
        await set_protocol_price("arms", 990)
        await set_protocol_price("all", 3490)

        markup = await protocols_keyboard()
        buttons = [row[0] for row in markup.inline_keyboard]
        self.assertEqual(
            [button.text for button in buttons],
            [
                "BACK PROTOCOL | 1 590 ₽",
                "DELTS PROTOCOL | 1 590 ₽",
                "ARMS PROTOCOL | 990 ₽",
                "Купить всё | 3 490 ₽",
                "Мои группы",
            ],
        )
        self.assertEqual(
            [button.callback_data for button in buttons],
            [
                "protocol_back",
                "protocol_shoulders",
                "protocol_arms",
                "protocol_all",
                "my_groups",
            ],
        )
        my_groups = buttons[-1]
        self.assertEqual(my_groups.text, "Мои группы")
        self.assertIsNone(my_groups.icon_custom_emoji_id)
        self.assertIsNone(my_groups.style)

        start_callbacks = [
            button.callback_data
            for row in start_keyboard().inline_keyboard
            for button in row
        ]
        self.assertNotIn("my_groups", start_callbacks)
        self.assertIn("buy_protocol", start_callbacks)

        message = fake_message()
        callback = fake_callback("buy_protocol", message=message)
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await buy_protocol(callback)
        callback.answer.assert_awaited_once_with()
        message.answer.assert_awaited_once()
        self.assertIn(
            "BACK PROTOCOL | 1 590 ₽",
            [
                button.text
                for row in message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ],
        )
        await set_protocol_price("back", 1990)
        refreshed = await protocols_keyboard()
        self.assertEqual(
            refreshed.inline_keyboard[0][0].text,
            "BACK PROTOCOL | 1 990 ₽",
        )

    async def test_payment_buttons_use_green_style_and_custom_emoji(self):
        payment_buttons = [
            protocol_detail_keyboard("back", can_pay=True).inline_keyboard[0][0],
            payment_confirmation_keyboard(
                "https://pay.example/order-1"
            ).inline_keyboard[0][0],
        ]

        self.assertEqual(
            [button.text for button in payment_buttons],
            ["Оплатить", "Перейти к оплате"],
        )
        for button in payment_buttons:
            self.assertEqual(button.style, "success")
            self.assertEqual(
                button.icon_custom_emoji_id,
                "5242609103527746759",
            )
            self.assertFalse(any(char in button.text for char in "💳💰✅"))

    async def test_start_message_uses_exact_requested_copy(self):
        message = fake_message()
        await user_handlers.start(message)

        self.assertEqual(
            message.answer.await_args.args[0],
            "Добро пожаловать в <b>SHURA.FITS</b> 🔥\n\n"
            "Здесь ты можешь приобрести авторские тренировочные протоколы "
            "для развития:\n\n"
            "<b>BACK PROTOCOL ✌🏻</b>\n"
            "<b>DELTS PROTOCOL 🌰</b>\n"
            "<b>ARMS PROTOCOL "
            '<tg-emoji emoji-id="5204160122502263825">💪</tg-emoji></b>\n\n'
            "Это полноценные системы тренировок с продуманной методикой, "
            "биомеханикой, техникой упражнений и прогрессией нагрузок.\n\n"
            "А ещё я подготовил для тебя подарок 🎁 — бесплатный гайд лично "
            "от меня!\n\n"
            "Чтобы его получить, подпишись на мой <b>ТГ - канал.</b>\n\n"
            "Рад видеть тебя здесь! Поехали строить тело, которым будешь "
            "гордиться 🫱🏾‍🫲🏻",
        )
        self.assertEqual(
            message.answer.await_args.kwargs["parse_mode"],
            "HTML",
        )
        self.assertEqual(
            message.answer.await_args.kwargs["reply_markup"],
            start_keyboard(),
        )

    async def test_bot_menu_exposes_start_admin_and_payment_support(self):
        bot = SimpleNamespace(
            set_my_commands=AsyncMock(),
            set_chat_menu_button=AsyncMock(),
        )
        with patch.object(
            application_bot.private_subscription_service,
            "check_channel_access",
            new=AsyncMock(),
        ):
            await application_bot.on_startup(bot)

        commands = bot.set_my_commands.await_args.args[0]
        self.assertEqual(
            [command.command for command in commands],
            ["start", "admin", "paysupport"],
        )

    async def test_polling_waits_for_payment_journal_before_update_ack(self):
        bot = SimpleNamespace(
            get_me=AsyncMock(
                return_value=SimpleNamespace(username="test_bot", id=999)
            ),
            session=SimpleNamespace(close=AsyncMock()),
        )
        dispatcher = SimpleNamespace(
            include_router=unittest.mock.Mock(),
            resolve_used_update_types=unittest.mock.Mock(
                return_value={"message"}
            ),
            start_polling=AsyncMock(),
        )
        with (
            patch.object(
                application_bot,
                "initialize_private_storage",
                new=AsyncMock(),
            ),
            patch.object(application_bot, "Bot", return_value=bot),
            patch.object(application_bot, "PaymentDispatcher", return_value=dispatcher),
            patch.object(application_bot, "on_startup", new=AsyncMock()),
            patch.object(
                application_bot.private_subscription_service,
                "replay_pending_payments",
                new=AsyncMock(return_value=0),
            ),
            patch.object(
                application_bot.private_subscription_service,
                "start",
                new=AsyncMock(),
            ),
            patch.object(
                application_bot.private_subscription_service,
                "stop",
                new=AsyncMock(),
            ),
        ):
            await application_bot.main()

        self.assertTrue(
            dispatcher.start_polling.await_args.kwargs["handle_as_tasks"]
        )

    async def test_channel_button_opens_channel_and_guide_button_is_separate(self):
        buttons = [
            button
            for row in start_keyboard().inline_keyboard
            for button in row
        ]
        channel_button = next(
            button for button in buttons
            if button.text == "Подписаться на канал"
        )
        guide_button = next(
            button for button in buttons
            if button.text == "Получить гайдик"
        )
        self.assertEqual(channel_button.url, CHANNEL_LINK)
        self.assertIsNone(channel_button.callback_data)
        self.assertEqual(
            channel_button.icon_custom_emoji_id,
            "5242461751789757679",
        )
        self.assertEqual(guide_button.callback_data, "get_file")
        self.assertIsNone(guide_button.url)

        guide_buttons = [
            button
            for row in only_subscribed_keyboard().inline_keyboard
            for button in row
        ]
        self.assertEqual(
            [button.text for button in guide_buttons],
            ["Подписаться на канал", "Проверить подписку"],
        )
        self.assertEqual(guide_buttons[0].url, CHANNEL_LINK)
        self.assertEqual(guide_buttons[0].icon_custom_emoji_id, "5242461751789757679")
        self.assertEqual(guide_buttons[1].callback_data, "check_sub")

    async def test_invalid_price_does_not_replace_existing_value(self):
        await set_protocol_price("back", 1590)
        state = MemoryState(
            AdminProtocolState.waiting_for_price.state,
            {"protocol_code": "back"},
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            for invalid_text in ("0", "-1", "1.5", "words"):
                message = fake_message(text=invalid_text)
                await admin_handlers.save_protocol_price(message, state)
                message.answer.assert_awaited_once()
        self.assertEqual((await get_protocol("back"))["price_rub"], 1590)
        self.assertEqual(
            state.current_state,
            AdminProtocolState.waiting_for_price.state,
        )

    async def test_price_cancel_preserves_previous_price(self):
        await set_protocol_price("back", 1590)
        state = MemoryState(
            AdminProtocolState.waiting_for_price.state,
            {"protocol_code": "back", "price_id": "price-session"},
        )
        callback = fake_callback(
            "admin_protocol_cancel_price:price-session"
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.cancel_protocol_price(callback, state)
        callback.answer.assert_awaited_once()
        self.assertIsNone(state.current_state)
        self.assertEqual((await get_protocol("back"))["price_rub"], 1590)

    async def test_admin_callbacks_reject_non_admin_and_group_chat(self):
        state = MemoryState()
        non_admin_callback = fake_callback(
            "admin_protocol_price:back",
            user_id=2002,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.start_protocol_price(
                non_admin_callback,
                state,
            )
        non_admin_callback.answer.assert_awaited_once()
        self.assertIsNone(state.current_state)

        group_callback = fake_callback(
            "admin_protocol_price:back",
            user_id=1001,
        )
        group_callback.message.chat.type = "group"
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.start_protocol_price(group_callback, state)
        group_callback.answer.assert_awaited_once()
        self.assertIsNone(state.current_state)

    async def test_price_handler_persists_valid_price(self):
        state = MemoryState(
            AdminProtocolState.waiting_for_price.state,
            {"protocol_code": "all", "price_id": "price-session"},
        )
        message = fake_message(text="3490")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.save_protocol_price(message, state)
        self.assertEqual((await get_protocol("all"))["price_rub"], 3490)
        self.assertIsNone(state.current_state)
        self.assertIn("3 490 ₽", message.answer.await_args.args[0])
        self.assertEqual(message.answer.await_count, 2)
        self.assertIn(
            "Протоколы: Купить всё",
            message.answer.await_args_list[1].args[0],
        )
        self.assertIn("Цена: 3 490 ₽", message.answer.await_args_list[1].args[0])

    async def test_upload_replaces_atomically_and_bundle_uses_three_protocols(self):
        back = [{"type": "text", "text": "old back", "entities": []}]
        await replace_protocol_materials("back", back)
        await replace_protocol_materials(
            "shoulders",
            [{"type": "text", "text": "old back", "entities": []}],
        )
        await replace_protocol_materials(
            "arms",
            [{"type": "text", "text": "arms", "entities": []}],
        )

        with self.assertRaises(ValueError):
            await replace_protocol_materials("back", [])
        self.assertEqual(await get_protocol_materials("back"), back)
        self.assertEqual(
            [item["text"] for item in await get_bundle_materials()],
            ["old back", "arms"],
        )
        with self.assertRaises(ValueError):
            await replace_protocol_materials("all", back)

        replacement = [{"type": "text", "text": "new back", "entities": []}]
        await replace_protocol_materials("back", replacement)
        self.assertEqual(await get_protocol_materials("back"), replacement)
        self.assertEqual(
            [item["text"] for item in await get_bundle_materials()],
            ["new back", "old back", "arms"],
        )

    async def test_concurrent_material_edit_does_not_drop_file_identity(self):
        original = {
            "type": "document",
            "file_id": "back-pdf",
            "file_unique_id": "back-unique",
            "caption": "old",
            "caption_entities": [],
        }
        await replace_protocol_materials("back", [original])

        replacement = {
            **original,
            "file_unique_id": None,
            "caption": "edited",
        }
        await asyncio.gather(
            replace_protocol_materials("back", [replacement]),
            persist_material_file_identities(
                "back",
                [
                    {
                        **original,
                        "file_sha256": "B" * 64,
                    }
                ],
            ),
        )

        stored = await get_protocol_materials("back")
        self.assertEqual(stored[0]["caption"], "edited")
        self.assertEqual(stored[0]["file_unique_id"], "back-unique")
        self.assertEqual(stored[0]["file_sha256"], "b" * 64)

    async def test_upload_order_album_last_item_and_duplicate_save(self):
        state = MemoryState(
            AdminProtocolState.waiting_for_materials.state,
            {
                "protocol_code": "back",
                "upload_id": "upload-1",
                "materials": [],
                "media_group_last_seen": {},
            },
        )
        first = fake_message(
            text="second",
            message_id=11,
            media_group_id="album-1",
        )
        second = fake_message(
            text="first",
            message_id=10,
            media_group_id="album-1",
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.upload_protocol_material(first, state)
            save_callback = fake_callback(
                "admin_protocol_save:back:upload-1"
            )
            with (
                patch.object(admin_handlers, "ALBUM_QUIET_SECONDS", 0.05),
                patch.object(admin_handlers, "ALBUM_MAX_WAIT_SECONDS", 1),
            ):
                await admin_handlers.save_protocol_materials(
                    save_callback,
                    state,
                )
                duplicate_callback = fake_callback(
                    "admin_protocol_save:back:upload-1"
                )
                await admin_handlers.save_protocol_materials(
                    duplicate_callback,
                    state,
                )
                await asyncio.sleep(0.1)
                await admin_handlers.upload_protocol_material(second, state)
                await asyncio.sleep(0.4)

        duplicate_callback.answer.assert_awaited_once()
        saved = await get_protocol_materials("back")
        self.assertEqual([item["text"] for item in saved], ["first", "second"])
        self.assertTrue(
            all("_source_message_id" not in item for item in saved)
        )

    async def test_stale_save_and_cancel_do_not_replace_old_materials(self):
        old_materials = [
            {"type": "text", "text": "old", "entities": []}
        ]
        await replace_protocol_materials("back", old_materials)
        state = MemoryState(
            AdminProtocolState.waiting_for_materials.state,
            {
                "protocol_code": "back",
                "upload_id": "new-upload",
                "materials": [
                    {
                        "type": "text",
                        "text": "not saved",
                        "_source_message_id": 10,
                    }
                ],
                "media_group_last_seen": {},
            },
        )

        stale_callback = fake_callback(
            "admin_protocol_save:back:old-upload"
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.save_protocol_materials(
                stale_callback,
                state,
            )
        stale_callback.answer.assert_awaited_once()
        self.assertEqual(await get_protocol_materials("back"), old_materials)

        cancel_callback = fake_callback(
            "admin_protocol_cancel_upload:back:new-upload"
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.cancel_protocol_upload(
                cancel_callback,
                state,
            )
        self.assertEqual(await get_protocol_materials("back"), old_materials)

    async def test_service_commands_are_not_stored_as_protocol_materials(self):
        state = MemoryState(
            AdminProtocolState.waiting_for_materials.state,
            {
                "protocol_code": "back",
                "upload_id": "upload-cancel",
                "materials": [],
                "media_group_last_seen": {},
            },
        )
        message = fake_message(text="/cancel")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            self.assertFalse(
                await admin_handlers._is_not_service_command(message)
            )
            await admin_handlers.upload_protocol_material(message, state)
        self.assertEqual((await state.get_data())["materials"], [])
        self.assertEqual(await get_protocol_materials("back"), [])

    async def test_cancel_command_clears_each_active_state_without_saving(self):
        old_materials = [
            {"type": "text", "text": "already saved", "entities": []}
        ]
        await replace_protocol_materials("back", old_materials)
        await set_protocol_price("back", 1590)
        active_states = (
            (
                AdminProtocolState.waiting_for_materials.state,
                {
                    "protocol_code": "back",
                    "upload_id": "draft",
                    "materials": [
                        {
                            "type": "text",
                            "text": "draft only",
                            "_source_message_id": 2,
                        }
                    ],
                },
            ),
            (
                AdminProtocolState.waiting_for_price.state,
                {"protocol_code": "back", "price_id": "price-draft"},
            ),
            (
                AdminProtocolState.waiting_for_name.state,
                {"protocol_code": "back", "name_session_id": "name-draft"},
            ),
            (
                AdminProtocolState.confirming_name.state,
                {
                    "protocol_code": "back",
                    "name_session_id": "name-draft",
                    "candidate_protocol_name": "Not saved",
                },
            ),
            (admin_handlers.AdminUploadState.waiting_for_file.state, {}),
        )

        for current_state, state_data in active_states:
            state = MemoryState(current_state, state_data)
            message = fake_message(text="/cancel")
            with (
                patch.object(admin_handlers, "ADMINS", [1001]),
                patch.object(
                    admin_handlers,
                    "load_file",
                    return_value={
                        "file_id": "existing-guide",
                        "file_type": "document",
                    },
                ),
            ):
                await admin_handlers.cancel_admin_operation(message, state)
            self.assertIsNone(state.current_state)
            self.assertIn(
                "Сохранённые данные не изменены",
                message.answer.await_args_list[0].args[0],
            )
            self.assertEqual(
                await get_protocol_materials("back"),
                old_materials,
            )
            self.assertEqual(
                (await get_protocol("back"))["price_rub"],
                1590,
            )

    async def test_preview_sends_saved_materials_to_admin_only(self):
        await replace_protocol_materials(
            "back",
            [
                {"type": "text", "text": "admin preview", "entities": []},
                {
                    "type": "document",
                    "file_id": "admin-file-id",
                    "caption": "",
                    "caption_entities": [],
                },
            ],
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_document=AsyncMock(),
        )
        message = fake_message()
        callback = fake_callback(
            "admin_protocol_preview:back",
            message=message,
            bot=bot,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.preview_protocol(callback, MemoryState())
        bot.send_message.assert_awaited_once_with(
            chat_id=1001,
            text="admin preview",
            entities=[],
            parse_mode=None,
        )
        bot.send_document.assert_awaited_once_with(
            chat_id=1001,
            document="admin-file-id",
            caption=None,
            caption_entities=[],
            parse_mode=None,
        )

    async def test_bundle_preview_sends_three_protocols_in_order_and_continues_on_error(
        self,
    ):
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back material", "entities": []}],
        )
        await replace_protocol_materials(
            "shoulders",
            [
                {
                    "type": "document",
                    "file_id": "unavailable-file",
                    "caption": "",
                    "caption_entities": [],
                }
            ],
        )
        await replace_protocol_materials(
            "arms",
            [{"type": "text", "text": "arms material", "entities": []}],
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(),
            send_document=AsyncMock(side_effect=RuntimeError("unavailable")),
        )
        message = fake_message()
        callback = fake_callback(
            "admin_protocol_preview:all",
            message=message,
            bot=bot,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.preview_protocol(callback, MemoryState())

        self.assertEqual(
            [call.kwargs["text"] for call in bot.send_message.await_args_list],
            ["back material", "arms material"],
        )
        bot.send_document.assert_awaited_once()
        self.assertIn("Не удалось отправить материалов: 1", message.answer.await_args_list[-1].args[0])

    async def test_bundle_preview_deduplicates_pdf_and_matches_payment_snapshot(
        self,
    ):
        file_contents = {
            "back-training": b"back-training",
            "nutrition-back": b"same-nutrition-pdf",
            "nutrition-delts": b"same-nutrition-pdf",
            "delts-training": b"delts-training",
            "nutrition-arms": b"same-nutrition-pdf",
            "arms-training": b"arms-training",
        }
        materials = {
            "back": ("back-training", "nutrition-back"),
            "shoulders": ("nutrition-delts", "delts-training"),
            "arms": ("nutrition-arms", "arms-training"),
        }
        for code, file_ids in materials.items():
            await replace_protocol_materials(
                code,
                [
                    {
                        "type": "document",
                        "file_id": file_id,
                        "file_unique_id": f"upload-{file_id}",
                        "file_name": (
                            "NUTRITION.pdf"
                            if file_id.startswith("nutrition-")
                            else f"{file_id}.pdf"
                        ),
                        "caption": "",
                        "caption_entities": [],
                    }
                    for file_id in file_ids
                ],
            )
        await set_protocol_price("all", 3490)

        async def download_file(file_path, destination=None, **kwargs):
            destination.write(file_contents[file_path])
            return destination

        def create_preview_bot():
            return SimpleNamespace(
                id=123456,
                send_message=AsyncMock(),
                send_document=AsyncMock(),
                get_file=AsyncMock(
                    side_effect=lambda file_id: SimpleNamespace(
                        file_path=file_id,
                        file_unique_id=f"telegram-{file_id}",
                    )
                ),
                download_file=AsyncMock(side_effect=download_file),
            )

        bot = create_preview_bot()
        callback = fake_callback(
            "admin_protocol_preview:all",
            message=fake_message(),
            bot=bot,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.preview_protocol(callback, MemoryState())

        expected_file_ids = [
            "back-training",
            "nutrition-back",
            "delts-training",
            "arms-training",
        ]
        self.assertEqual(
            [
                call.kwargs["document"]
                for call in bot.send_document.await_args_list
            ],
            expected_file_ids,
        )
        self.assertEqual(bot.get_file.await_count, 6)
        self.assertEqual(bot.download_file.await_count, 6)
        total_stored_materials = 0
        for code in materials:
            total_stored_materials += len(await get_protocol_materials(code))
        self.assertEqual(total_stored_materials, 6)

        await initialize_protocol_storage()
        restarted_bot = create_preview_bot()
        restarted_callback = fake_callback(
            "admin_protocol_preview:all",
            message=fake_message(),
            bot=restarted_bot,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.preview_protocol(
                restarted_callback,
                MemoryState(),
            )
        self.assertEqual(
            [
                call.kwargs["document"]
                for call in restarted_bot.send_document.await_args_list
            ],
            expected_file_ids,
        )
        restarted_bot.get_file.assert_not_awaited()
        restarted_bot.download_file.assert_not_awaited()

        payment_bot = create_preview_bot()
        _, _, payment_delivery = await PaymentService()._material_snapshot(
            "all",
            payment_bot,
        )
        self.assertEqual(
            [
                item["material"]["file_id"]
                for item in payment_delivery
            ],
            expected_file_ids,
        )
        payment_bot.get_file.assert_not_awaited()
        payment_bot.download_file.assert_not_awaited()
        connection = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM payment_orders"
                ).fetchone()[0],
                0,
            )
        finally:
            connection.close()

    async def test_bundle_preview_keeps_same_named_files_with_different_content(
        self,
    ):
        file_contents = {
            "same-name-back": b"back-content",
            "same-name-delts": b"delts-content",
        }
        await replace_protocol_materials(
            "back",
            [
                {
                    "type": "document",
                    "file_id": "same-name-back",
                    "file_name": "NUTRITION.pdf",
                }
            ],
        )
        await replace_protocol_materials(
            "shoulders",
            [
                {
                    "type": "document",
                    "file_id": "same-name-delts",
                    "file_name": "NUTRITION.pdf",
                }
            ],
        )
        await replace_protocol_materials(
            "arms",
            [{"type": "text", "text": "arms note", "entities": []}],
        )

        async def download_file(file_path, destination=None, **kwargs):
            destination.write(file_contents[file_path])
            return destination

        bot = SimpleNamespace(
            id=123456,
            send_message=AsyncMock(),
            send_document=AsyncMock(),
            get_file=AsyncMock(
                side_effect=lambda file_id: SimpleNamespace(
                    file_path=file_id,
                    file_unique_id=f"unique-{file_id}",
                )
            ),
            download_file=AsyncMock(side_effect=download_file),
        )
        callback = fake_callback(
            "admin_protocol_preview:all",
            message=fake_message(),
            bot=bot,
        )
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.preview_protocol(callback, MemoryState())

        self.assertEqual(
            [call.kwargs["document"] for call in bot.send_document.await_args_list],
            ["same-name-back", "same-name-delts"],
        )

    async def test_formatted_text_entities_are_preserved(self):
        bold = MessageEntity(type="bold", offset=0, length=5)
        message = fake_message(
            text="Hello",
            entities=[bold],
        )
        material = extract_material(message)
        self.assertEqual(material["type"], "text")
        self.assertEqual(material["text"], "Hello")
        self.assertEqual(material["entities"][0]["type"], "bold")

    async def test_supported_media_types_are_extracted(self):
        for media_type in (
            "document",
            "video",
            "photo",
            "audio",
            "voice",
            "animation",
            "video_note",
        ):
            media = SimpleNamespace(
                file_id=f"{media_type}-id",
                file_unique_id=f"{media_type}-unique-id",
            )
            value = [media] if media_type == "photo" else media
            message = SimpleNamespace(
                text=None,
                caption="caption",
                caption_entities=[],
                **{media_type: value},
            )
            material = extract_material(message)
            self.assertEqual(material["type"], media_type)
            self.assertEqual(material["file_id"], f"{media_type}-id")
            self.assertEqual(
                material["file_unique_id"],
                f"{media_type}-unique-id",
            )

    async def test_guide_storage_migrates_without_overwriting_and_remains_usable(
        self,
    ):
        legacy_path = os.path.join(self.temp_dir.name, "legacy.json")
        persistent_path = os.path.join(self.temp_dir.name, "data", "storage.json")
        with open(legacy_path, "w", encoding="utf-8") as legacy_file:
            json.dump({"file_id": "legacy-guide", "file_type": "document"}, legacy_file)

        with (
            patch.object(file_storage, "LEGACY_STORAGE_FILE", legacy_path),
            patch.object(file_storage, "STORAGE_FILE", persistent_path),
        ):
            os.makedirs(os.path.dirname(persistent_path), exist_ok=True)
            with open(persistent_path, "w", encoding="utf-8") as mounted_file:
                json.dump(
                    {"file_id": "mounted-guide", "file_type": "audio"},
                    mounted_file,
                )
            file_storage.migrate_legacy_storage()
            self.assertEqual(
                file_storage.load_file()["file_id"],
                "mounted-guide",
            )
            os.unlink(persistent_path)
            file_storage.migrate_legacy_storage()
            self.assertEqual(
                file_storage.load_file()["file_id"],
                "legacy-guide",
            )
            file_storage.save_file("new-guide", "video")
            self.assertEqual(
                file_storage.load_file(),
                {"file_id": "new-guide", "file_type": "video"},
            )

    async def test_admin_guide_upload_saves_current_bot_id(self):
        message = fake_message(
            bot=SimpleNamespace(id=812345),
            document=SimpleNamespace(file_id="new-current-bot-guide"),
        )
        state = MemoryState(AdminUploadState.waiting_for_file.state)
        with (
            patch.object(admin_handlers, "ADMINS", [1001]),
            patch.object(admin_handlers, "save_file") as save_file,
        ):
            await admin_handlers.handle_admin_file(message, state)

        save_file.assert_called_once_with(
            "new-current-bot-guide",
            "document",
            812345,
        )
        self.assertIsNone(state.current_state)
        self.assertIn(
            "Файл гайда обновлён",
            message.answer.await_args_list[0].args[0],
        )

    async def test_protocol_selection_shows_payment_without_extra_messages(
        self,
    ):
        for code in ("back", "shoulders", "arms"):
            await set_protocol_price(code, 1000)
            await replace_protocol_materials(
                code,
                [{"type": "text", "text": code, "entities": []}],
            )
        await set_protocol_price("all", 2500)

        for protocol_code in (
            "protocol_back",
            "protocol_shoulders",
            "protocol_arms",
            "protocol_all",
        ):
            message = fake_message()
            callback = fake_callback(protocol_code, message=message)
            await select_protocol(callback)
            callback.answer.assert_awaited_once_with()
            message.answer.assert_awaited_once()
            self.assertTrue(
                any(
                    marker in message.answer.await_args.args[0]
                    for marker in (
                        "<b>Что входит:</b>",
                        "<b>В комплект входят:</b>",
                    )
                )
            )
            self.assertEqual(
                message.answer.await_args.kwargs["parse_mode"],
                "HTML",
            )
            buttons = [
                button
                for row in message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ]
            self.assertIn(
                f"protocol_pay:{protocol_code.removeprefix('protocol_')}",
                [button.callback_data for button in buttons],
            )

        self.assertIsNone(await get_marketing_consent_status(1001))

    async def test_product_descriptions_use_group_titles_and_database_prices(
        self,
    ):
        group_ids = {
            "back": -1009000000001,
            "shoulders": -1009000000002,
            "arms": -1009000000003,
        }
        titles = {
            group_ids["back"]: "Back <Members> & Friends",
            group_ids["shoulders"]: "Delts Club",
            group_ids["arms"]: "Arms Club",
        }
        bot = SimpleNamespace(
            get_chat=AsyncMock(
                side_effect=lambda chat_id: SimpleNamespace(
                    title=titles[chat_id]
                )
            )
        )
        group_access.group_title_cache.clear()
        with patch.dict(group_access.GROUP_CHAT_IDS, group_ids):
            try:
                for code in ("back", "shoulders", "arms"):
                    await set_protocol_price(code, 1590)
                    await replace_protocol_materials(
                        code,
                        [{"type": "text", "text": code, "entities": []}],
                    )
                await set_protocol_price("all", 3490)

                expected_titles = {
                    "back": "<b>🔙 BACK PROTOCOL</b>",
                    "shoulders": "<b>🔥 DELTS PROTOCOL</b>",
                    "arms": "<b>💪 ARMS PROTOCOL</b>",
                    "all": "<b>💎 Купить всё</b>",
                }
                for code in ("back", "shoulders", "arms", "all"):
                    message = fake_message()
                    callback = fake_callback(
                        f"protocol_{code}",
                        message=message,
                        bot=bot,
                    )
                    await select_protocol(callback)
                    description = message.answer.await_args_list[0].args[0]
                    self.assertIn(expected_titles[code], description)
                    self.assertIn("1 590 ₽" if code != "all" else "3 490 ₽", description)
                    self.assertNotIn("публичной оферты", description)
                    self.assertNotIn("href=", description)
                    self.assertNotIn("политикой конфиденциальности", description)
                    self.assertEqual(
                        message.answer.await_args_list[0].kwargs["parse_mode"],
                        "HTML",
                    )
                    self.assertTrue(
                        message.answer.await_args_list[0].kwargs[
                            "link_preview_options"
                        ].is_disabled
                    )

                self.assertIn("4 770 ₽", description)
                self.assertIn("1 280 ₽", description)

                bot.get_chat.assert_has_awaits(
                    [
                        call(group_ids["back"]),
                        call(group_ids["shoulders"]),
                        call(group_ids["arms"]),
                    ]
                )
                self.assertEqual(bot.get_chat.await_count, 3)
            finally:
                group_access.group_title_cache.clear()

    async def test_product_template_review_uses_live_price_and_group_title(
        self,
    ):
        await set_protocol_price("back", 1590)
        state = MemoryState()
        edit_callback = fake_callback(
            "mt:edit:product_back",
            bot=SimpleNamespace(),
        )
        candidate_message = fake_message(
            text="Дополнительное описание продукта.",
            bot=SimpleNamespace(),
        )

        with (
            patch.object(admin_handlers, "ADMINS", [1001]),
            patch.object(
                admin_handlers,
                "get_configured_group_titles",
                AsyncMock(return_value={"back": "Back <Members>"}),
            ),
        ):
            await admin_handlers.edit_message_template(edit_callback, state)
            await admin_handlers.receive_message_template_text(
                candidate_message,
                state,
            )

        preview = candidate_message.answer.await_args.args[0]
        self.assertIn("Дополнительное описание продукта.", preview)
        self.assertIn("1 590 ₽", preview)
        self.assertIn("Back &lt;Members&gt;", preview)
        self.assertNotIn("{price}", preview)
        self.assertNotIn("{group_section}", preview)
        self.assertEqual(
            candidate_message.answer.await_args.kwargs["parse_mode"],
            "HTML",
        )

    async def test_product_description_omits_unconfigured_group_access(self):
        with patch.dict(
            group_access.GROUP_CHAT_IDS,
            {"back": None, "shoulders": None, "arms": None},
        ):
            await set_protocol_price("back", 1000)
            await replace_protocol_materials(
                "back",
                [{"type": "text", "text": "back", "entities": []}],
            )
            message = fake_message()
            callback = fake_callback("protocol_back", message=message)
            await select_protocol(callback)
            bundle_message = fake_message()
            bundle_callback = fake_callback(
                "protocol_all",
                message=bundle_message,
            )
            await select_protocol(bundle_callback)

        description = message.answer.await_args_list[0].args[0]
        self.assertIn("<b>🔙 BACK PROTOCOL</b>", description)
        self.assertNotIn("закрытой группе", description)
        self.assertNotIn(
            "А также доступ к закрытым группам",
            bundle_message.answer.await_args_list[0].args[0],
        )

    async def test_bundle_card_omits_fake_savings(self):
        for code in ("back", "shoulders", "arms"):
            await set_protocol_price(code, 1000)
            await replace_protocol_materials(
                code,
                [{"type": "text", "text": code, "entities": []}],
            )

        await set_protocol_price("all", 3000)
        no_savings_message = fake_message()
        await select_protocol(
            fake_callback("protocol_all", message=no_savings_message)
        )
        no_savings_text = no_savings_message.answer.await_args_list[0].args[0]
        self.assertNotIn("Обычная стоимость", no_savings_text)
        self.assertNotIn("Твоя экономия", no_savings_text)

        await set_protocol_price("all", 3500)
        expensive_bundle_message = fake_message()
        await select_protocol(
            fake_callback("protocol_all", message=expensive_bundle_message)
        )
        expensive_bundle_text = expensive_bundle_message.answer.await_args_list[0].args[0]
        self.assertNotIn("Обычная стоимость", expensive_bundle_text)
        self.assertNotIn("Твоя экономия", expensive_bundle_text)

        await set_protocol_price("shoulders", None)
        await set_protocol_price("all", 2500)
        missing_price_message = fake_message()
        await select_protocol(
            fake_callback("protocol_all", message=missing_price_message)
        )
        missing_price_text = missing_price_message.answer.await_args_list[0].args[0]
        self.assertNotIn("Обычная стоимость", missing_price_text)
        self.assertNotIn("Твоя экономия", missing_price_text)

    async def test_payment_callback_uses_provider_confirmation_url(self):
        await set_protocol_name("back", "Back Momentum")
        message = fake_message()
        callback = fake_callback(
            "protocol_pay:back",
            message=message,
            bot=SimpleNamespace(),
        )
        order = {
            "confirmation_url": "https://pay.example/order-1",
            "amount_rub": 1234,
        }
        with patch.object(
            user_handlers.payment_service,
            "create_payment",
            AsyncMock(return_value=order),
        ) as create_payment:
            await user_handlers.start_protocol_payment(callback)

        create_payment.assert_awaited_once_with(1001, "back", callback.bot)
        callback.answer.assert_awaited_once_with()
        message.answer.assert_awaited_once()
        self.assertIn(
            "Протоколы: Back Momentum",
            message.answer.await_args.args[0],
        )
        self.assertIn(
            "Стоимость заказа: 1 234 ₽",
            message.answer.await_args.args[0],
        )
        self.assertNotIn("СБП", message.answer.await_args.args[0])
        buttons = [
            button
            for row in message.answer.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard
            for button in row
        ]
        self.assertEqual(
            buttons[0].url,
            "https://pay.example/order-1",
        )
        self.assertEqual(buttons[0].style, "success")
        self.assertEqual(
            buttons[0].icon_custom_emoji_id,
            "5242609103527746759",
        )
        self.assertIn(
            'Нажимая кнопку „Перейти к оплате“,',
            message.answer.await_args.args[0],
        )
        self.assertIn(
            f'условия <a href="{OFFER_URL}">публичной оферты</a> и '
            "подтверждаете, что ознакомились с ",
            message.answer.await_args.args[0],
        )
        self.assertIn(
            f'<a href="{PERSONAL_DATA_CONSENT_URL}">'
            "уведомлением об обработке персональных данных в Telegram</a>",
            message.answer.await_args.args[0],
        )
        self.assertIn(
            f'<a href="{PRIVACY_POLICY_URL}">'
            "политикой конфиденциальности и обработки персональных данных</a>.",
            message.answer.await_args.args[0],
        )
        self.assertEqual(
            message.answer.await_args.args[0].count("<a href="),
            3,
        )
        self.assertEqual(
            OFFER_URL,
            "https://drive.google.com/file/d/1x740YqTX6gKDwiHlhqYLrufgGhWU6bd9/view",
        )
        self.assertEqual(
            PERSONAL_DATA_CONSENT_URL,
            "https://drive.google.com/file/d/1do5ZEkyLuNjqYUpxb8eiRmvkCMwg_Jp0/view",
        )
        self.assertEqual(
            PRIVACY_POLICY_URL,
            "https://drive.google.com/file/d/1ZJHpquajfShJxjrWX3dq4F1Uds5z8HhT/view",
        )
        self.assertEqual(
            message.answer.await_args.kwargs["parse_mode"],
            "HTML",
        )
        self.assertTrue(
            message.answer.await_args.kwargs[
                "link_preview_options"
            ].is_disabled
        )
        self.assertIsNone(await get_marketing_consent_status(1001))

    async def test_existing_purchase_and_redelivery_messages_use_current_name(
        self,
    ):
        await set_protocol_name("back", "Back Momentum")
        already_purchased_message = fake_message()
        purchased_callback = fake_callback(
            "protocol_pay:back",
            message=already_purchased_message,
        )
        with (
            patch.object(admin_handlers, "ADMINS", [1001]),
            patch.object(
                user_handlers.payment_service,
                "create_payment",
                AsyncMock(side_effect=user_handlers.PaymentAlreadyPurchased),
            ),
        ):
            await user_handlers.start_protocol_payment(purchased_callback)
        self.assertIn(
            "Протоколы «Back Momentum» уже приобретён.",
            already_purchased_message.answer.await_args.args[0],
        )

        redelivery_message = fake_message()
        redelivery_callback = fake_callback(
            "protocol_redeliver:back",
            message=redelivery_message,
        )
        with patch.object(
            user_handlers.payment_service,
            "request_redelivery",
            AsyncMock(return_value=None),
        ):
            await user_handlers.redeliver_protocol(redelivery_callback)
        self.assertIn(
            "Покупка Протоколыа «Back Momentum» не найдена.",
            redelivery_message.answer.await_args.args[0],
        )

    async def test_product_cards_do_not_include_legal_agreements(self):
        await set_protocol_price("back", 1290)
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back", "entities": []}],
        )

        available_message = fake_message()
        with patch.object(
            user_handlers.payment_service,
            "has_access",
            AsyncMock(return_value=False),
        ):
            await select_protocol(
                fake_callback("protocol_back", message=available_message)
            )
        available_text = available_message.answer.await_args_list[0].args[0]
        self.assertNotIn("Нажимая кнопку", available_text)
        self.assertNotIn("href=", available_text)
        self.assertEqual(
            [
                button.text
                for row in available_message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ],
            ["Оплатить", "◀️ Назад"],
        )

        owned_message = fake_message()
        with patch.object(
            user_handlers.payment_service,
            "has_access",
            AsyncMock(return_value=True),
        ):
            await select_protocol(
                fake_callback("protocol_back", message=owned_message)
            )
        owned_text = owned_message.answer.await_args.args[0]
        self.assertIn("Ты уже приобрёл этот Протоколы", owned_text)
        self.assertNotIn("публичной оферты", owned_text)
        self.assertNotIn("href=", owned_text)

        unavailable_message = fake_message()
        await select_protocol(
            fake_callback("protocol_shoulders", message=unavailable_message)
        )
        self.assertNotIn(
            "публичной оферты",
            unavailable_message.answer.await_args.args[0],
        )
        self.assertNotIn(
            "href=",
            unavailable_message.answer.await_args.args[0],
        )

    async def test_all_product_cards_use_verified_emojis_and_only_legal_links(
        self,
    ):
        self.assertEqual(
            PDF_EMOJI,
            '<tg-emoji emoji-id="5251558986443932784">📄</tg-emoji>',
        )
        self.assertEqual(
            FOOD_EMOJI,
            '<tg-emoji emoji-id="5224224418707820283">🥗</tg-emoji>',
        )
        self.assertEqual(
            LOCK_EMOJI,
            '<tg-emoji emoji-id="5197288608620360453">🔒</tg-emoji>',
        )
        self.assertEqual(
            MONEY_EMOJI,
            '<tg-emoji emoji-id="5366223171454278937">💰</tg-emoji>',
        )

        product_codes = ("back", "shoulders", "arms", "all")
        for code in product_codes:
            await set_protocol_price(code, 2500 if code == "all" else 1000)
        for code in ("back", "shoulders", "arms"):
            await replace_protocol_materials(
                code,
                [{"type": "text", "text": code, "entities": []}],
            )

        messages = {}
        schedule_reminder = AsyncMock()
        with (
            patch.object(user_handlers, "PURCHASE_REMINDER_ENABLED", True),
            patch.object(
                user_handlers,
                "get_configured_group_titles",
                AsyncMock(
                    return_value={
                        "back": "Back Club",
                        "shoulders": "Delts Club",
                        "arms": "Arms Club",
                    }
                ),
            ),
            patch.object(
                user_handlers,
                "schedule_purchase_reminder",
                schedule_reminder,
            ),
        ):
            for code in product_codes:
                message = fake_message()
                await select_protocol(
                    fake_callback(f"protocol_{code}", message=message)
                )
                messages[code] = message

        for code, message in messages.items():
            message.answer.assert_awaited_once()
            card_text = message.answer.await_args.args[0]
            self.assertNotIn(
                "Разрешить присылать редкие напоминания",
                card_text,
            )
            self.assertNotIn(
                "Ознакомиться с согласием на получение рекламных сообщений",
                card_text,
            )
            self.assertNotIn(
                "Хочешь получать напоминания",
                card_text,
            )
            self.assertIn(PDF_EMOJI, card_text)
            self.assertIn(FOOD_EMOJI, card_text)
            self.assertIn(LOCK_EMOJI, card_text)
            self.assertIn(MONEY_EMOJI, card_text)
            self.assertEqual(card_text.count("<a href="), 0)
            self.assertNotIn("публичной оферты", card_text)
            self.assertNotIn("уведомлением об обработке", card_text)
            self.assertNotIn("политикой конфиденциальности", card_text)
            card_buttons = [
                button
                for row in message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ]
            self.assertEqual(
                [button.text for button in card_buttons],
                ["Оплатить", "◀️ Назад"],
            )
            self.assertEqual(
                [button.callback_data for button in card_buttons],
                [f"protocol_pay:{code}", "protocol_menu"],
            )

        self.assertEqual(schedule_reminder.await_count, len(product_codes))
        self.assertEqual(
            [call.args[:2] for call in schedule_reminder.await_args_list],
            [(1001, code) for code in product_codes],
        )
        self.assertIsNone(await get_marketing_consent_status(1001))

    async def test_group_access_uses_shared_lock_custom_emoji(self):
        await set_protocol_price("back", 1290)
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back", "entities": []}],
        )
        with patch.object(
            user_handlers,
            "get_configured_group_titles",
            AsyncMock(return_value={"back": "Back Club"}),
        ):
            message = fake_message()
            await select_protocol(
                fake_callback("protocol_back", message=message)
            )
        card_text = message.answer.await_args.args[0]
        self.assertIn(LOCK_EMOJI, card_text)
        self.assertIn("«Back Club»", card_text)

    async def test_protocol_selection_schedules_without_recording_consent(self):
        await set_protocol_price("back", 1290)
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back", "entities": []}],
        )
        schedule_reminder = AsyncMock()
        message = fake_message()
        with (
            patch.object(user_handlers, "PURCHASE_REMINDER_ENABLED", True),
            patch.object(
                user_handlers,
                "schedule_purchase_reminder",
                schedule_reminder,
            ),
        ):
            await select_protocol(
                fake_callback("protocol_back", message=message)
            )

        schedule_reminder.assert_awaited_once()
        self.assertEqual(schedule_reminder.await_args.args[:2], (1001, "back"))
        self.assertIsNone(await get_marketing_consent_status(1001))

    async def test_disabled_reminders_do_not_schedule(self):
        await set_protocol_price("back", 1290)
        await replace_protocol_materials(
            "back",
            [{"type": "text", "text": "back", "entities": []}],
        )
        message = fake_message()
        schedule_reminder = AsyncMock()
        with (
            patch.object(user_handlers, "PURCHASE_REMINDER_ENABLED", False),
            patch.object(
                user_handlers,
                "schedule_purchase_reminder",
                schedule_reminder,
            ),
        ):
            await select_protocol(
                fake_callback("protocol_back", message=message)
            )
        self.assertEqual(message.answer.await_count, 1)
        schedule_reminder.assert_not_awaited()

    async def test_protocol_without_price_or_materials_has_no_pay_button(self):
        message = fake_message()
        callback = fake_callback("protocol_back", message=message)
        await select_protocol(callback)
        self.assertIn(
            "Стоимость: не установлена",
            message.answer.await_args.args[0],
        )
        self.assertNotIn(
            "protocol_pay:back",
            [
                button.callback_data
                for row in message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ],
        )

        await set_protocol_price("back", 1290)
        message = fake_message()
        callback = fake_callback("protocol_back", message=message)
        await select_protocol(callback)
        self.assertIn(
            "необходимые материалы ещё не загружены",
            message.answer.await_args.args[0],
        )
        self.assertNotIn(
            "protocol_pay:back",
            [
                button.callback_data
                for row in message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ],
        )

    async def test_get_file_uses_shared_guide_delivery_for_subscribed_user(self):
        bot = SimpleNamespace(id=123, send_document=AsyncMock())
        callback = fake_callback("get_file", bot=bot)
        send_guide = AsyncMock(return_value=GuideDeliveryResult.SENT)
        schedule_reminder = AsyncMock()
        with (
            patch.object(
                user_handlers,
                "is_subscribed",
                AsyncMock(return_value=True),
            ),
            patch.object(
                user_handlers,
                "send_free_guide",
                send_guide,
            ),
            patch.object(
                user_handlers,
                "schedule_purchase_reminder",
                schedule_reminder,
            ),
        ):
            await user_handlers.get_file(callback)
        send_guide.assert_awaited_once_with(bot, 1001)
        callback.answer.assert_awaited_once_with("✅")
        callback.message.answer.assert_awaited_once()
        self.assertEqual(
            callback.message.answer.await_args.args[0],
            "Теперь у тебя есть всё, чтобы сделать первый шаг 🔥\n\n"
            "Но если ты хочешь системно прогрессировать,\n"
            "а не просто тренироваться наугад, я подготовил\n"
            "для тебя авторские тренировочные протоколы.\n\n"
            "В них уже продуманы упражнения, техника выполнения,\n"
            "биомеханика и прогрессия нагрузок.\n\n"
            "BACK PROTOCOL · DELTS PROTOCOL · ARMS PROTOCOL\n\n"
            "Выбирай свой протокол и начинай двигаться\n"
            "к результату!",
        )
        self.assertEqual(
            callback.message.answer.await_args.kwargs["reply_markup"],
            await protocols_keyboard(),
        )
        self.assertEqual(
            callback.message.answer.await_args.kwargs["parse_mode"],
            "HTML",
        )
        schedule_reminder.assert_not_awaited()

    async def test_get_file_does_not_deliver_before_subscription(self):
        bot = SimpleNamespace(id=123, send_document=AsyncMock())
        callback = fake_callback("get_file", bot=bot)
        send_guide = AsyncMock()
        with (
            patch.object(
                user_handlers,
                "is_subscribed",
                AsyncMock(return_value=False),
            ),
            patch.object(user_handlers, "send_free_guide", send_guide),
        ):
            await user_handlers.get_file(callback)

        self.assertEqual(
            callback.message.answer.await_args.args[0],
            "Чтобы получить бесплатный гайд, подпишись на мой "
            "Telegram-канал.",
        )
        self.assertEqual(
            [button.text for row in callback.message.answer.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard for button in row],
            ["Подписаться на канал", "Проверить подписку"],
        )
        send_guide.assert_not_awaited()
        callback.answer.assert_awaited_once_with()

    async def test_check_sub_repeats_subscription_request_until_confirmed(self):
        bot = SimpleNamespace(id=123, send_document=AsyncMock())
        callback = fake_callback("check_sub", bot=bot)
        with patch.object(
            user_handlers,
            "is_subscribed",
            AsyncMock(return_value=False),
        ):
            await user_handlers.check_sub(callback)
        self.assertEqual(callback.message.answer.await_count, 1)
        self.assertEqual(
            callback.message.answer.await_args.kwargs["reply_markup"],
            only_subscribed_keyboard(),
        )

    async def test_check_sub_delivers_guide_after_subscription_is_confirmed(self):
        bot = SimpleNamespace(id=123, send_document=AsyncMock())
        callback = fake_callback("check_sub", bot=bot)
        send_guide = AsyncMock(return_value=GuideDeliveryResult.SENT)
        with (
            patch.object(
                user_handlers,
                "is_subscribed",
                AsyncMock(return_value=True),
            ),
            patch.object(user_handlers, "send_free_guide", send_guide),
        ):
            await user_handlers.check_sub(callback)

        send_guide.assert_awaited_once_with(bot, 1001)
        callback.answer.assert_awaited_once_with("✅")
        callback.message.answer.assert_awaited_once()
        self.assertEqual(
            callback.message.answer.await_args.kwargs["reply_markup"],
            await protocols_keyboard(),
        )

    async def test_invalid_guide_shows_unavailable_without_success_ack(self):
        bot = SimpleNamespace(id=123, send_document=AsyncMock())
        callback = fake_callback("get_file", bot=bot)
        with (
            patch.object(
                user_handlers,
                "is_subscribed",
                AsyncMock(return_value=True),
            ),
            patch.object(
                user_handlers,
                "send_free_guide",
                AsyncMock(return_value=GuideDeliveryResult.INVALID_FILE),
            ),
        ):
            await user_handlers.get_file(callback)

        self.assertEqual(
            callback.message.answer.await_args.args[0],
            "Гайд временно недоступен. Попробуй немного позже.",
        )
        self.assertEqual(callback.message.answer.await_count, 1)
        callback.answer.assert_awaited_once_with()

if __name__ == "__main__":
    unittest.main()
