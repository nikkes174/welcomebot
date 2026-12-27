import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import Message

import handlers.admin as admin_handlers
from handlers.handlers_texts import MESSAGE_TEMPLATE_DEFINITIONS
from service.message_templates import (
    canonicalize_protocol_name_references,
    get_template,
    get_template_info,
    initialize_message_templates_storage,
    list_templates,
    message_to_html,
    render_default_template,
    render_template,
    render_template_content,
    restore_default_template,
    save_template,
    validate_template,
    validate_editable_template,
)
from service.protocol_storage import get_protocol_names, set_protocol_name
from service.states import AdminMessageTemplateState, AdminProtocolState


class MemoryState:
    def __init__(self, current_state=None, data=None):
        self.current_state = current_state
        self.data = dict(data or {})

    async def get_state(self):
        return self.current_state

    async def set_state(self, state):
        self.current_state = state.state

    async def update_data(self, **kwargs):
        self.data.update(kwargs)
        return dict(self.data)

    async def get_data(self):
        return dict(self.data)

    async def clear(self):
        self.current_state = None
        self.data.clear()


def fake_message(user_id=1001, text=None):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(type="private"),
        text=text,
        entities=[],
        message_id=1,
        answer=AsyncMock(),
    )


def fake_callback(data, user_id=1001, message=None):
    return SimpleNamespace(
        data=data,
        from_user=SimpleNamespace(id=user_id),
        message=message or fake_message(user_id),
        answer=AsyncMock(),
    )


def _utf16_span(text: str, value: str) -> tuple[int, int]:
    start = text.index(value)
    end = start + len(value)
    return (
        len(text[:start].encode("utf-16-le")) // 2,
        len(text[start:end].encode("utf-16-le")) // 2,
    )


def _entity(text: str, entity_type: str, value: str, **kwargs) -> dict:
    offset, length = _utf16_span(text, value)
    return {
        "type": entity_type,
        "offset": offset,
        "length": length,
        **kwargs,
    }


class MessageTemplateStorageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = os.environ.get("PROTOCOL_DB_PATH")
        os.environ["PROTOCOL_DB_PATH"] = os.path.join(
            self.temp_dir.name,
            "templates.sqlite3",
        )
        await initialize_message_templates_storage()

    async def asyncTearDown(self):
        if self.previous_db_path is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.previous_db_path
        self.temp_dir.cleanup()

    async def test_initialization_seeds_every_current_default(self):
        templates = await list_templates()
        self.assertEqual(
            {item["template_key"] for item in templates},
            set(MESSAGE_TEMPLATE_DEFINITIONS),
        )
        for key, definition in MESSAGE_TEMPLATE_DEFINITIONS.items():
            self.assertEqual(await get_template(key), definition["default"])
            if definition["variables"]:
                self.assertFalse(
                    any(
                        "{" + name + "}" in definition["default"]
                        for name in definition["variables"]
                    )
                )

    async def test_sqlite_schema_has_requested_template_columns(self):
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(message_templates)"
                )
            }
        finally:
            connection.close()
        self.assertTrue(
            {
                "template_key",
                "content_html",
                "editable_content_html",
                "updated_at",
                "updated_by",
            }
            <= columns
        )

    async def test_save_and_get_persist_across_initialization(self):
        await save_template(
            "guide_upsell",
            "Новый <b>текст</b> 🔥",
            updated_by=1001,
        )
        info = await get_template_info("guide_upsell")
        self.assertEqual(info["content_html"], "Новый <b>текст</b> 🔥")
        self.assertEqual(info["updated_by"], 1001)
        self.assertTrue(info["updated_at"])
        self.assertTrue(info["is_custom"])

        await initialize_message_templates_storage()
        self.assertEqual(
            await get_template("guide_upsell"),
            "Новый <b>текст</b> 🔥",
        )

    async def test_protocol_reference_canonicalization_is_idempotent(self):
        await set_protocol_name("back", "protocol:arms")
        names = {"back": "protocol:arms"}
        content = "Existing [[protocol:arms]]; visible protocol:arms."

        canonical = canonicalize_protocol_name_references(content, names)

        self.assertEqual(
            canonical,
            "Existing [[protocol:arms]]; visible [[protocol:back]].",
        )
        self.assertEqual(
            canonicalize_protocol_name_references(canonical, names),
            canonical,
        )

    async def test_back_arms_and_bundle_names_render_from_storage(self):
        names = {
            "back": "Back Edition",
            "arms": "Arms Edition",
            "all": "Complete Edition",
        }
        for code, name in names.items():
            await set_protocol_name(code, name)

        rendered = {
            "back": await render_template("product_back"),
            "arms": await render_template("product_arms"),
            "all": await render_template("product_bundle"),
        }

        self.assertIn("Back Edition", rendered["back"])
        self.assertIn("Arms Edition", rendered["arms"])
        self.assertIn("Complete Edition", rendered["all"])
        self.assertIn("Back Edition", rendered["all"])
        self.assertIn("Arms Edition", rendered["all"])
        for text in rendered.values():
            self.assertNotIn("[[protocol:", text)

    async def test_sequential_renames_keep_template_reference_current(self):
        await set_protocol_name("back", "Back Prime One")
        await save_template("guide_upsell", "Choice: Back Prime One", 1001)
        self.assertEqual(
            await get_template("guide_upsell"),
            "Choice: [[protocol:back]]",
        )

        for name in ("Back Prime Two", "Back Prime Three", "Back & Prime Four"):
            await set_protocol_name("back", name)
            rendered = await render_template("guide_upsell")
            expected_name = name.replace("&", "&amp;")
            self.assertEqual(rendered, f"Choice: {expected_name}")
            self.assertNotIn("[[protocol:", rendered)

    async def test_rendering_escapes_names_and_leaves_dynamic_group_and_legal_data(
        self,
    ):
        await set_protocol_name("back", "Back <& Prime>")
        await set_protocol_name("arms", "Arms Prime")

        product_text = await render_template("product_back")
        self.assertIn("Back &lt;&amp; Prime&gt;", product_text)
        self.assertNotIn("[[protocol:", product_text)

        group_text = await render_template(
            "group_access_success",
            {"group_name": "ARMS PROTOCOL"},
        )
        self.assertIn("<b>ARMS PROTOCOL</b>", group_text)
        self.assertNotIn("<b>Arms Prime</b>", group_text)

        legal_link = (
            '<a href="https://example.org/BACK%20PROTOCOL">'
            "BACK PROTOCOL</a>"
        )
        legacy_template = (
            "<b>BACK PROTOCOL</b>\n"
            "{product_name}\n{amount}\n{legal_block}"
        )
        rendered_legacy = render_template_content(
            "payment_prompt",
            legacy_template,
            {
                "product_name": "BACK PROTOCOL",
                "amount": "1 590 ₽",
                "legal_block": legal_link,
            },
            protocol_names=await get_protocol_names(),
        )
        self.assertIn("<b>Back &lt;&amp; Prime&gt;</b>", rendered_legacy)
        self.assertIn("\nBACK PROTOCOL\n", rendered_legacy)
        self.assertIn(legal_link, rendered_legacy)

    async def test_legacy_schema_and_saved_copy_survive_editor_upgrade(self):
        legacy_path = os.path.join(self.temp_dir.name, "legacy.sqlite3")
        legacy_copy = (
            "<b>Авторское описание</b>\n\n"
            "Сохранённая фраза {group_section}\n"
            "<b>Своя цена: {price}</b>"
        )
        legacy_group_message = MESSAGE_TEMPLATE_DEFINITIONS[
            "group_access_success"
        ]["legacy_default"]
        connection = sqlite3.connect(legacy_path)
        try:
            connection.execute(
                """
                CREATE TABLE message_templates (
                    template_key TEXT PRIMARY KEY,
                    content_html TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    updated_by INTEGER
                )
                """
            )
            connection.execute(
                """
                INSERT INTO message_templates (
                    template_key, content_html, updated_at, updated_by
                )
                VALUES (?, ?, ?, ?)
                """,
                ("product_back", legacy_copy, "legacy-time", 1001),
            )
            connection.execute(
                """
                INSERT INTO message_templates (
                    template_key, content_html, updated_at, updated_by
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    "group_access_success",
                    legacy_group_message,
                    "legacy-time",
                    1001,
                ),
            )
            connection.commit()
        finally:
            connection.close()

        old_path = os.environ["PROTOCOL_DB_PATH"]
        os.environ["PROTOCOL_DB_PATH"] = legacy_path
        try:
            await initialize_message_templates_storage()
            info = await get_template_info("product_back")
            self.assertTrue(info["has_legacy_content"])
            self.assertEqual(info["legacy_content_html"], legacy_copy)
            self.assertIn("Авторское описание", info["content_html"])
            self.assertIn("Сохранённая фраза", info["content_html"])
            self.assertNotIn("{price}", info["content_html"])
            self.assertNotIn("{group_section}", info["content_html"])

            rendered = await render_template(
                "product_back",
                {
                    "group_section": "Группа текущего курса",
                    "price": "1 590 ₽",
                },
            )
            self.assertIn("Сохранённая фраза Группа текущего курса", rendered)
            self.assertIn("Своя цена: 1 590 ₽", rendered)
            group_rendered = await render_template(
                "group_access_success",
                {"group_name": "Back Group"},
            )
            self.assertIn("Back Group", group_rendered)

            await save_template(
                "product_back",
                "<b>Новая редактируемая часть</b>",
                1002,
            )
            connection = sqlite3.connect(legacy_path)
            try:
                raw_copy, editable_copy = connection.execute(
                    """
                    SELECT content_html, editable_content_html
                    FROM message_templates
                    WHERE template_key = ?
                    """,
                    ("product_back",),
                ).fetchone()
            finally:
                connection.close()
            self.assertEqual(raw_copy, legacy_copy)
            self.assertEqual(editable_copy, "<b>Новая редактируемая часть</b>")
        finally:
            os.environ["PROTOCOL_DB_PATH"] = old_path

    async def test_restore_default_replaces_custom_text(self):
        await save_template("protocol_selection", "Кастомный вариант", 1001)
        restored = await restore_default_template("protocol_selection", 1002)
        self.assertEqual(
            restored["content_html"],
            MESSAGE_TEMPLATE_DEFINITIONS["protocol_selection"]["default"],
        )
        self.assertFalse(restored["is_custom"])
        self.assertEqual(restored["updated_by"], 1002)

    async def test_missing_database_row_falls_back_to_code_default(self):
        await save_template("guide_upsell", "Пользовательский текст", 1001)
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            connection.execute(
                "DELETE FROM message_templates WHERE template_key = ?",
                ("guide_upsell",),
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(
            await get_template("guide_upsell"),
            MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
        )

    async def test_legacy_variables_still_render_but_cannot_be_saved_for_editing(
        self,
    ):
        custom = (
            "<b>{product_name}</b>\n"
            "{amount}\n\n"
            "{legal_block}"
        )
        validate_template("payment_prompt", custom)
        with self.assertRaisesRegex(ValueError, "редактируемую часть"):
            validate_editable_template("payment_prompt", custom)
        rendered = render_template_content(
            "payment_prompt",
            custom,
            {
                "product_name": "<BACK>",
                "amount": "1 590 ₽",
                "legal_block": '<a href="https://example.com">Правила</a>',
            },
        )
        self.assertIn("&lt;BACK&gt;", rendered)
        self.assertIn("1 590 ₽", rendered)
        self.assertIn(
            '<a href="https://example.com">Правила</a>',
            rendered,
        )

    async def test_rejects_placeholders_and_malformed_template_values(self):
        with self.assertRaisesRegex(ValueError, "Неизвестная переменная"):
            validate_template("guide_upsell", "Текст {unknown}")
        validate_editable_template("payment_prompt", "Обычный текст")
        with self.assertRaisesRegex(ValueError, "редактируемую часть"):
            validate_editable_template("payment_prompt", "Оплата {amount}")
        with self.assertRaisesRegex(ValueError, "HTML-тег"):
            validate_template("guide_upsell", "<script>bad</script>")
        with self.assertRaisesRegex(ValueError, "Нарушена вложенность"):
            validate_template("guide_upsell", "<b>текст</i>")

    async def test_rendering_uses_default_when_custom_template_cannot_render(self):
        malformed_custom_template = "<b>{unknown}</b>"
        with (
            patch(
                "service.message_templates._get_template_info",
                new=AsyncMock(
                    return_value={
                        "has_legacy_content": False,
                        "content_html": malformed_custom_template,
                    }
                ),
            ),
            self.assertLogs("service.message_templates", level="ERROR"),
        ):
            rendered = await render_template("guide_upsell")

        self.assertEqual(
            rendered,
            render_default_template("guide_upsell"),
        )

    async def test_final_rendered_html_is_validated_and_length_checked(self):
        with self.assertRaisesRegex(ValueError, "Не закрыт HTML-тег"):
            render_template_content(
                "product_back",
                "{group_section}{price}",
                {"group_section": "<b>без закрытия", "price": "1 ₽"},
            )

        with self.assertRaisesRegex(ValueError, "превышает лимит Telegram"):
            render_template_content(
                "payment_success",
                "{product_name}",
                {"product_name": "🔥" * 2049},
            )

    async def test_legacy_values_cannot_be_placed_in_html_attributes(self):
        with self.assertRaisesRegex(ValueError, "HTML-атрибутах"):
            validate_template(
                "payment_prompt",
                '<a href="{product_name}">Протоколы</a>'
                "\n{amount}\n{legal_block}",
            )

    def test_aiogram_html_text_preserves_premium_and_nested_entities(self):
        text = (
            "Bold italic underline strike spoiler link\n"
            "quote\n"
            "code 🚀😎\n"
            "next"
        )
        entities = [
            _entity(text, "bold", "Bold italic"),
            _entity(text, "italic", "italic"),
            _entity(text, "underline", "underline"),
            _entity(text, "strikethrough", "strike"),
            _entity(text, "spoiler", "spoiler"),
            _entity(
                text,
                "text_link",
                "link",
                url="https://example.com/?a=1&b=2",
            ),
            _entity(text, "blockquote", "quote"),
            _entity(text, "code", "code"),
            _entity(
                text,
                "custom_emoji",
                "😎",
                custom_emoji_id="5368324170671202286",
            ),
            _entity(text, "pre", "next"),
        ]
        message = Message.model_validate(
            {
                "message_id": 1,
                "date": 0,
                "chat": {"id": 1001, "type": "private"},
                "from": {
                    "id": 1001,
                    "is_bot": False,
                    "first_name": "Admin",
                },
                "text": text,
                "entities": entities,
            }
        )

        converted = message_to_html(message)
        self.assertIn("<b>Bold <i>italic</i></b>", converted)
        self.assertIn("<u>underline</u>", converted)
        self.assertIn("<s>strike</s>", converted)
        self.assertIn("<tg-spoiler>spoiler</tg-spoiler>", converted)
        self.assertIn(
            '<a href="https://example.com/?a=1&amp;b=2">link</a>',
            converted,
        )
        self.assertIn("<blockquote>quote</blockquote>", converted)
        self.assertIn("<code>code</code>", converted)
        self.assertIn(
            '<tg-emoji emoji-id="5368324170671202286">😎</tg-emoji>',
            converted,
        )
        self.assertIn("<pre>next</pre>", converted)
        self.assertIn("🚀", converted)
        self.assertIn("\n", converted)
        validate_template("guide_upsell", converted)

    def test_message_to_html_fallback_escapes_plain_text_without_html_text(self):
        message = SimpleNamespace(text='A & B < "quoted"', entities=[])

        converted = message_to_html(message)

        self.assertEqual(converted, 'A &amp; B &lt; "quoted"')


class MessageTemplateAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_db_path = os.environ.get("PROTOCOL_DB_PATH")
        os.environ["PROTOCOL_DB_PATH"] = os.path.join(
            self.temp_dir.name,
            "templates.sqlite3",
        )
        await initialize_message_templates_storage()

    async def asyncTearDown(self):
        await admin_handlers.cancel_admin_background_tasks()
        if self.previous_db_path is None:
            os.environ.pop("PROTOCOL_DB_PATH", None)
        else:
            os.environ["PROTOCOL_DB_PATH"] = self.previous_db_path
        self.temp_dir.cleanup()

    async def test_protocol_name_references_keep_html_attributes_and_premium_emoji(
        self,
    ):
        custom_html = (
            "<b>BACK PROTOCOL</b> and BACK PROTOCOLS.\n"
            '<a href="https://example.org/BACK%20PROTOCOL">'
            "BACK PROTOCOL</a>\n"
            '<tg-emoji emoji-id="5204160122502263825">💪</tg-emoji>'
        )
        await save_template("guide_upsell", "temporary copy", 1001)
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            connection.execute(
                """
                UPDATE message_templates
                SET editable_content_html = ?
                WHERE template_key = ?
                """,
                (custom_html, "guide_upsell"),
            )
            connection.commit()
        finally:
            connection.close()

        await set_protocol_name("back", "Back & Strong")
        info = await get_template_info("guide_upsell")
        self.assertIn("<b>Back &amp; Strong</b>", info["content_html"])
        self.assertIn("BACK PROTOCOLS", info["content_html"])
        self.assertIn(
            '<a href="https://example.org/BACK%20PROTOCOL">'
            "Back &amp; Strong</a>",
            info["content_html"],
        )
        premium_emoji = (
            '<tg-emoji emoji-id="5204160122502263825">💪</tg-emoji>'
        )
        self.assertIn(premium_emoji, info["content_html"])
        self.assertNotIn("[[protocol:", info["content_html"])
        rendered = await render_template("guide_upsell")
        self.assertIn("<b>Back &amp; Strong</b>", rendered)
        self.assertIn(premium_emoji, rendered)
        self.assertNotIn("[[protocol:", rendered)

        callback = fake_callback("mt:edit:guide_upsell")
        state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(callback, state)
        self.assertIn(
            "<b>Back &amp; Strong</b>",
            callback.message.answer.await_args_list[0].args[0],
        )
        self.assertIn(
            premium_emoji,
            callback.message.answer.await_args_list[0].args[0],
        )

    async def test_editor_header_escapes_dynamic_protocol_name(self):
        await set_protocol_name("back", "Back <& Prime>")
        message = fake_message()

        await admin_handlers._show_message_template_editor(
            message,
            "product_back",
        )

        header_call = message.answer.await_args_list[1]
        self.assertEqual(
            header_call.args[0],
            "<b>Описание Back &lt;&amp; Prime&gt;</b>\n"
            "Редактируемая часть · Стандартная версия.",
        )
        self.assertEqual(header_call.kwargs["parse_mode"], "HTML")
        self.assertNotIn("[[protocol:", header_call.args[0])

    async def test_preview_then_confirm_saves_template(self):
        state = MemoryState()
        edit_callback = fake_callback("mt:edit:guide_upsell")
        candidate_message = fake_message(text="Новый текст 🔥")

        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(edit_callback, state)
            await admin_handlers.receive_message_template_text(
                candidate_message,
                state,
            )

            self.assertEqual(
                state.current_state,
                AdminMessageTemplateState.reviewing_text.state,
            )
            preview_markup = candidate_message.answer.await_args.kwargs[
                "reply_markup"
            ]
            self.assertEqual(
                [
                    button.text
                    for row in preview_markup.inline_keyboard
                    for button in row
                ],
                ["Сохранить", "Изменить", "Отмена"],
            )
            self.assertEqual(
                candidate_message.answer.await_args.kwargs["parse_mode"],
                "HTML",
            )
            self.assertEqual(
                await get_template("guide_upsell"),
                MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
            )
            save_callback = fake_callback(
                preview_markup.inline_keyboard[0][0].callback_data
            )
            await admin_handlers.save_message_template(save_callback, state)

        self.assertEqual(await get_template("guide_upsell"), "Новый текст 🔥")
        self.assertEqual(state.current_state, None)
        self.assertEqual(
            (await get_template_info("guide_upsell"))["updated_by"],
            1001,
        )

    async def test_admin_template_menus_contain_all_requested_messages(self):
        with patch.object(admin_handlers, "ADMINS", [1001]):
            main_callback = fake_callback("mt:open")
            await admin_handlers.open_message_template_menu(
                main_callback,
                MemoryState(),
            )
            main_buttons = [
                button
                for row in main_callback.message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ]
            main_labels = [button.text for button in main_buttons]
            for expected in (
                "Стартовое сообщение",
                "Запрос подписки на канал",
                "Прогрев после получения гайда",
                "Выбор протокола",
                "Описание BACK PROTOCOL",
                "Описание DELTS PROTOCOL",
                "Описание ARMS PROTOCOL",
                "Описание полного комплекта",
                "Сообщение перед переходом к оплате",
                "Напоминание о незавершённой покупке",
                "Сообщение об успешной оплате",
                "Сообщения о доступе к группам",
            ):
                self.assertIn(expected, main_labels)

            group_callback = fake_callback("mt:group")
            await admin_handlers.open_group_access_template_menu(
                group_callback,
                MemoryState(),
            )
            group_labels = [
                button.text
                for row in group_callback.message.answer.await_args.kwargs[
                    "reply_markup"
                ].inline_keyboard
                for button in row
            ]
            self.assertEqual(
                group_labels,
                [
                    "Доступ к группам: ссылка на вступление",
                    "Доступ к группам: нет покупки",
                    "Доступ к группам: группы не настроены",
                    "Доступ к группам: ошибка ссылки",
                    "Доступ к группам: ошибка проверки",
                    "◀️ Назад",
                ],
            )

    async def test_editor_shows_only_the_editable_part(self):
        template_key = "product_back"
        content_html = (
            "<b>Пользовательское описание</b>\n"
            '<a href="https://example.com/?a=1&amp;b=2">Ссылка</a> '
            '<tg-emoji emoji-id="5368324170671202286">😎</tg-emoji>'
        )
        await save_template(template_key, content_html, 1001)

        editor_callback = fake_callback(f"mt:select:{template_key}")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.select_message_template(
                editor_callback,
                MemoryState(),
            )

        editor_labels = [
            button.text
            for row in editor_callback.message.answer.await_args.kwargs[
                "reply_markup"
            ].inline_keyboard
            for button in row
        ]
        self.assertEqual(
            editor_labels,
            ["Изменить текст", "Восстановить стандартный текст", "◀️ Назад"],
        )
        self.assertEqual(
            editor_callback.message.answer.await_args_list[0].args[0],
            content_html,
        )
        self.assertEqual(
            editor_callback.message.answer.await_args_list[0].kwargs[
                "parse_mode"
            ],
            "HTML",
        )
        self.assertNotIn("{price}", str(editor_labels))
        self.assertNotIn("{group_section}", str(editor_labels))

    async def test_edit_sends_current_formatted_copy_before_prompt(self):
        content_html = (
            "<b>Текущий текст</b> "
            '<tg-emoji emoji-id="5368324170671202286">😎</tg-emoji>'
        )
        await save_template("guide_upsell", content_html, 1001)
        callback = fake_callback("mt:edit:guide_upsell")
        state = MemoryState()

        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(callback, state)

        self.assertEqual(callback.message.answer.await_count, 2)
        current_text_call, prompt_call = callback.message.answer.await_args_list
        self.assertEqual(current_text_call.args[0], content_html)
        self.assertEqual(current_text_call.kwargs["parse_mode"], "HTML")
        self.assertEqual(await get_template("guide_upsell"), content_html)
        self.assertNotIn("{", prompt_call.args[0])
        self.assertNotIn("HTML", prompt_call.args[0])

    async def test_cancel_edit_keeps_previous_version(self):
        old_text = "Старая пользовательская версия"
        await save_template("guide_upsell", old_text, 1001)
        state = MemoryState()
        candidate_message = fake_message(text="Новый текст")

        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(
                fake_callback("mt:edit:guide_upsell"),
                state,
            )
            await admin_handlers.receive_message_template_text(
                candidate_message,
                state,
            )
            markup = candidate_message.answer.await_args.kwargs["reply_markup"]
            cancel_callback = fake_callback(
                markup.inline_keyboard[2][0].callback_data
            )
            await admin_handlers.cancel_message_template_edit(
                cancel_callback,
                state,
            )

        self.assertEqual(await get_template("guide_upsell"), old_text)
        self.assertIsNone(state.current_state)

    async def test_restore_requires_confirmation_and_can_be_cancelled(self):
        custom_text = "Сохранённая версия"
        await save_template("guide_upsell", custom_text, 1001)
        state = MemoryState()

        with patch.object(admin_handlers, "ADMINS", [1001]):
            restore_callback = fake_callback("mt:restore:guide_upsell")
            await admin_handlers.preview_message_template_restore(
                restore_callback,
                state,
            )
            self.assertEqual(await get_template("guide_upsell"), custom_text)
            self.assertEqual(
                state.current_state,
                AdminMessageTemplateState.confirming_restore.state,
            )
            markup = restore_callback.message.answer.await_args.kwargs[
                "reply_markup"
            ]
            cancel_callback = fake_callback(
                markup.inline_keyboard[1][0].callback_data
            )
            await admin_handlers.cancel_message_template_restore(
                cancel_callback,
                state,
            )

        self.assertEqual(await get_template("guide_upsell"), custom_text)
        self.assertIsNone(state.current_state)

        state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            restore_callback = fake_callback("mt:restore:guide_upsell")
            await admin_handlers.preview_message_template_restore(
                restore_callback,
                state,
            )
            markup = restore_callback.message.answer.await_args.kwargs[
                "reply_markup"
            ]
            confirm_callback = fake_callback(
                markup.inline_keyboard[0][0].callback_data
            )
            await admin_handlers.confirm_message_template_restore(
                confirm_callback,
                state,
            )

        self.assertEqual(
            await get_template("guide_upsell"),
            MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
        )

    async def test_telegram_preview_failure_does_not_save_candidate(self):
        state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(
                fake_callback("mt:edit:guide_upsell"),
                state,
            )
            message = fake_message(text="Текст без разметки")
            message.answer = AsyncMock(
                side_effect=[
                    TelegramBadRequest(
                        method=SendMessage(chat_id=1001, text="preview"),
                        message="can't parse entities",
                    ),
                    None,
                ]
            )
            await admin_handlers.receive_message_template_text(message, state)

        self.assertEqual(
            await get_template("guide_upsell"),
            MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
        )
        self.assertEqual(
            state.current_state,
            AdminMessageTemplateState.waiting_for_text.state,
        )
        self.assertIn(
            "Не удалось показать сообщение",
            message.answer.await_args.args[0],
        )

    async def test_non_admin_cannot_start_or_save_template_changes(self):
        state = MemoryState()
        with patch.object(admin_handlers, "ADMINS", [1001]):
            unauthorized = fake_callback(
                "mt:edit:guide_upsell",
                user_id=2002,
            )
            await admin_handlers.edit_message_template(unauthorized, state)
            self.assertIsNone(state.current_state)

            state.current_state = AdminMessageTemplateState.reviewing_text.state
            state.data = {
                "template_key": "guide_upsell",
                "candidate_html": "Несанкционированный текст",
                "session_token": "deadbeef",
            }
            save_callback = fake_callback(
                "mt:save:guide_upsell:deadbeef",
                user_id=2002,
            )
            await admin_handlers.save_message_template(save_callback, state)

        self.assertEqual(
            await get_template("guide_upsell"),
            MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
        )

    async def test_template_edit_does_not_overlap_price_fsm(self):
        state = MemoryState(AdminProtocolState.waiting_for_price.state)
        callback = fake_callback("mt:edit:guide_upsell")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(callback, state)
        self.assertEqual(
            state.current_state,
            AdminProtocolState.waiting_for_price.state,
        )
        callback.answer.assert_awaited_once()
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_template_editor_cannot_replace_another_template_session(self):
        state = MemoryState(
            AdminMessageTemplateState.waiting_for_text.state,
            {
                "template_key": "guide_upsell",
                "session_token": "active-session",
            },
        )
        callback = fake_callback("mt:edit:payment_success")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.edit_message_template(callback, state)

        self.assertEqual(
            state.current_state,
            AdminMessageTemplateState.waiting_for_text.state,
        )
        self.assertEqual(
            await state.get_data(),
            {
                "template_key": "guide_upsell",
                "session_token": "active-session",
            },
        )
        self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_other_admin_operations_do_not_clear_template_session(self):
        operations = (
            (
                "admin_protocol_upload:back",
                admin_handlers.start_protocol_upload,
                {},
            ),
            (
                "admin_upload",
                admin_handlers.admin_upload,
                {},
            ),
            (
                "admin_protocol_price:back",
                admin_handlers.start_protocol_price,
                {
                    "get_protocol": AsyncMock(
                        return_value={"price_rub": 1000}
                    )
                },
            ),
        )
        for callback_data, handler, patches in operations:
            with self.subTest(callback_data=callback_data):
                state = MemoryState(
                    AdminMessageTemplateState.reviewing_text.state,
                    {
                        "template_key": "guide_upsell",
                        "candidate_html": "Черновик",
                        "session_token": "active-session",
                    },
                )
                callback = fake_callback(callback_data)
                with patch.object(admin_handlers, "ADMINS", [1001]):
                    if patches:
                        with patch.object(
                            admin_handlers,
                            "get_protocol",
                            patches["get_protocol"],
                        ):
                            await handler(callback, state)
                    else:
                        await handler(callback, state)

                self.assertEqual(
                    state.current_state,
                    AdminMessageTemplateState.reviewing_text.state,
                )
                self.assertEqual(
                    await state.get_data(),
                    {
                        "template_key": "guide_upsell",
                        "candidate_html": "Черновик",
                        "session_token": "active-session",
                    },
                )
                self.assertTrue(callback.answer.await_args.kwargs["show_alert"])

    async def test_async_text_processing_rechecks_template_and_token(self):
        original_definition = admin_handlers._message_template_definition
        for changed_data in (
            {
                "template_key": "payment_success",
                "session_token": "original-session",
            },
            {
                "template_key": "guide_upsell",
                "session_token": "new-session",
            },
        ):
            with self.subTest(changed_data=changed_data):
                state = MemoryState(
                    AdminMessageTemplateState.waiting_for_text.state,
                    {
                        "template_key": "guide_upsell",
                        "session_token": "original-session",
                    },
                )
                message = fake_message(text="Не сохранять в новой сессии")

                async def switch_session(template_key):
                    template = await original_definition(template_key)
                    await state.update_data(**changed_data)
                    return template

                with (
                    patch.object(
                        admin_handlers,
                        "ADMINS",
                        [1001],
                    ),
                    patch.object(
                        admin_handlers,
                        "_message_template_definition",
                        side_effect=switch_session,
                    ),
                ):
                    await admin_handlers.receive_message_template_text(
                        message,
                        state,
                    )

                self.assertEqual(await state.get_data(), changed_data)
                message.answer.assert_not_awaited()

    async def test_cancel_command_clears_template_fsm_without_saving(self):
        state = MemoryState(
            AdminMessageTemplateState.waiting_for_text.state,
            {"template_key": "guide_upsell", "session_token": "deadbeef"},
        )
        message = fake_message(text="/cancel")
        with patch.object(admin_handlers, "ADMINS", [1001]):
            await admin_handlers.cancel_admin_operation(message, state)
        self.assertIsNone(state.current_state)
        self.assertEqual(
            await get_template("guide_upsell"),
            MESSAGE_TEMPLATE_DEFINITIONS["guide_upsell"]["default"],
        )


if __name__ == "__main__":
    unittest.main()
