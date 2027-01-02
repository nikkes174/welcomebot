import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
    TelegramServerError,
)
from aiogram.methods import SendMessage
from handlers import join_request
from handlers import private_admin
from handlers import private_user
from keyboards_private import (
    access_link_keyboard,
    age_confirmation_keyboard,
    language_keyboard,
    private_admin_list_keyboard,
    subscription_renewal_keyboard,
    tariff_keyboard,
)
from service import private_storage
from service.private_subscriptions import (
    PrivateChannelNotConfigured,
    PrivateChannelUnavailable,
    PrivateSubscriptionService,
    private_payment_success_text,
)
from service.payment import PaymentService


class MockPrivateYooKassa:
    def __init__(self):
        self.payments = {}
        self.idempotency_payments = {}
        self.create_calls = []
        self.cancel_calls = []
        self.cancel_error = None

    def create_payment(self, payload, idempotency_key):
        self.create_calls.append((payload, idempotency_key))
        existing = self.idempotency_payments.get(idempotency_key)
        if existing is not None:
            return self.payments[existing]
        payment_id = f"private-payment-{len(self.payments) + 1}"
        payment = {
            "id": payment_id,
            "status": "pending",
            "paid": False,
            "amount": dict(payload["amount"]),
            "metadata": dict(payload["metadata"]),
            "confirmation": {
                "confirmation_url": f"https://yookassa.test/{payment_id}"
            },
            "captured_at": None,
        }
        self.payments[payment_id] = payment
        self.idempotency_payments[idempotency_key] = payment_id
        return payment

    def find_payment(self, payment_id):
        return self.payments[payment_id]

    def cancel_payment(self, payment_id, idempotency_key):
        self.cancel_calls.append((payment_id, idempotency_key))
        if self.cancel_error is not None:
            raise self.cancel_error
        payment = self.payments[payment_id]
        if payment["status"] in {"pending", "waiting_for_capture"}:
            payment["status"] = "canceled"
            payment["paid"] = False
        return payment


class PrivateSubscriptionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.env_patch = patch.dict(
            os.environ,
            {
                "PROTOCOL_DB_PATH": os.path.join(
                    self.temp_dir.name,
                    "private.sqlite3",
                ),
                "YOOKASSA_RETURN_URL": "https://t.me/test_private_bot",
            },
        )
        self.env_patch.start()
        await private_storage.initialize_private_storage()

    async def asyncTearDown(self):
        self.env_patch.stop()
        self.temp_dir.cleanup()

    async def _ready_user(self, user_id=1001, language="ru"):
        await private_storage.register_user(
            user_id,
            username=f"user{user_id}",
            display_name=f"User {user_id}",
        )
        await private_storage.set_user_language(user_id, language)
        await private_storage.confirm_user_age(user_id)
        return user_id

    async def _order(self, user_id, tariff):
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            connection.execute(
                "UPDATE private_tariffs SET price_stars = ? WHERE tariff_id = ?",
                (tariff["price_rub"], tariff["tariff_id"]),
            )
            connection.commit()
        finally:
            connection.close()
        return await private_storage.create_star_order(
            user_id,
            tariff["tariff_id"],
        )

    async def _paid_rub_order(self, user_id, tariff):
        order = await private_storage.create_rub_order(
            user_id,
            tariff["tariff_id"],
        )
        payment_id = f"notification-payment-{order['order_id']}"
        bound = await private_storage.bind_rub_provider_payment(
            order["order_id"],
            payment_id,
            "https://yookassa.test/notification",
            "pending",
        )
        self.assertIsNotNone(bound)
        settlement = await private_storage.settle_yookassa_payment(
            order["order_id"],
            user_id=user_id,
            amount_rub=tariff["price_rub"],
            payment_id=payment_id,
            paid_at=datetime.now(timezone.utc),
        )
        self.assertTrue(settlement["accepted"])
        return order, settlement

    async def test_language_and_age_confirmation_persist(self):
        await private_storage.register_user(
            11,
            username="eleven",
            display_name="Eleven",
        )
        user = await private_storage.get_user(11)
        self.assertIsNone(user["language_selected_at"])
        self.assertIsNone(user["age_confirmed_at"])

        await private_storage.set_user_language(11, "en")
        first_confirmation = await private_storage.confirm_user_age(11)
        await private_storage.initialize_private_storage()
        user = await private_storage.get_user(11)

        self.assertEqual(user["language"], "en")
        self.assertIsNotNone(user["language_selected_at"])
        self.assertLessEqual(
            user["language_selected_at"],
            user["updated_at"],
        )
        self.assertEqual(user["age_confirmed_at"], first_confirmation)
        self.assertTrue(await private_storage.has_confirmed_age(11))
        self.assertEqual(private_user._text("ru", "format"), "Выбери интересующий формат")
        self.assertEqual(
            private_user._text("en", "format"),
            "Choose the format you're interested in",
        )

    async def test_keyboard_copy_and_custom_emoji_contract(self):
        language_buttons = language_keyboard().inline_keyboard[0]
        self.assertEqual(language_buttons[0].text, "🇷🇺 Русский")
        self.assertIn("English", language_buttons[1].text)
        self.assertEqual(language_buttons[0].callback_data, "language:ru")

        russian = age_confirmation_keyboard("ru").inline_keyboard
        self.assertEqual(russian[0][0].text, "Мне есть 18")
        self.assertEqual(
            russian[0][0].icon_custom_emoji_id,
            "5353015915090811666",
        )
        self.assertEqual(russian[1][0].text, "\u2063")
        self.assertEqual(russian[1][0].callback_data, "age:secondary")
        self.assertEqual(
            russian[1][0].icon_custom_emoji_id,
            "5217877998937595307",
        )
        self.assertEqual(
            age_confirmation_keyboard("en").inline_keyboard[0][0].text,
            "I'm 18 or older",
        )
        self.assertIn(
            'emoji-id="5980853929477410389"',
            (
                '<tg-emoji emoji-id="5980853929477410389">🔞</tg-emoji>'
            ),
        )
        plans = tariff_keyboard(
            [
                {
                    "tariff_id": 7,
                    "name_ru": "Неделя",
                    "name_en": "Week",
                    "price_rub": 99,
                    "duration_days": 7,
                },
                {
                    "tariff_id": 8,
                    "name_ru": "Месяц",
                    "name_en": "Month",
                    "price_rub": 299,
                    "duration_days": 30,
                },
            ],
            "en",
        ).inline_keyboard
        self.assertEqual(len(plans), 2)
        self.assertIn("Week", plans[0][0].text)
        self.assertIn("Month", plans[1][0].text)
        self.assertIsNone(plans[0][0].icon_custom_emoji_id)
        self.assertEqual(plans[1][0].callback_data, "tariff:buy:8")
        custom_tariff = {
            "tariff_id": 9,
            "name_ru": "План",
            "name_en": "Plan",
            "price_rub": 499,
            "duration_days": 30,
            "custom_emoji_id_ru": "ru-premium-id",
            "custom_emoji_id_en": "en-premium-id",
        }
        russian_button = tariff_keyboard([custom_tariff], "ru").inline_keyboard[0][0]
        english_button = tariff_keyboard([custom_tariff], "en").inline_keyboard[0][0]
        self.assertEqual(russian_button.icon_custom_emoji_id, "ru-premium-id")
        self.assertEqual(english_button.icon_custom_emoji_id, "en-premium-id")
        self.assertEqual(russian_button.style, "success")
        self.assertIn("499", russian_button.text)
        self.assertEqual(tariff_keyboard([], "en").inline_keyboard, [])
        renewal_button = subscription_renewal_keyboard("ru").inline_keyboard[0][0]
        self.assertEqual(renewal_button.text, "Продлить подписку")
        self.assertEqual(renewal_button.callback_data, "subscription:renew")
        self.assertEqual(renewal_button.style, "success")
        self.assertEqual(
            subscription_renewal_keyboard("en").inline_keyboard[0][0].text,
            "Renew subscription",
        )
        self.assertEqual(
            [
                button.text
                for row in access_link_keyboard(
                    "https://t.me/+paid",
                    "ru",
                ).inline_keyboard
                for button in row
            ],
            ["Вступить в канал"],
        )
        self.assertEqual(
            access_link_keyboard(
                "https://t.me/+paid",
                "ru",
            ).inline_keyboard[0][0].url,
            "https://t.me/+paid",
        )
        self.assertEqual(
            [
                button.text
                for row in access_link_keyboard(
                    "https://t.me/+paid",
                    "en",
                ).inline_keyboard
                for button in row
            ],
            ["Join the channel"],
        )
        self.assertEqual(
            access_link_keyboard(
                "https://t.me/+paid",
                "en",
            ).inline_keyboard[0][0].url,
            "https://t.me/+paid",
        )

    async def test_admin_authorization_is_required_for_private_panel(self):
        state = SimpleNamespace(clear=AsyncMock())
        non_admin = SimpleNamespace(
            from_user=SimpleNamespace(id=200),
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
        )
        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.admin_panel(non_admin, state)
        state.clear.assert_not_awaited()
        non_admin.answer.assert_not_awaited()

        admin = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(type="private"),
            answer=AsyncMock(),
        )
        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.admin_panel(admin, state)
        state.clear.assert_awaited_once()
        self.assertIn("Панель", admin.answer.await_args.args[0])

    async def test_private_schema_initialization_keeps_existing_order_rows(self):
        database_path = os.environ["PROTOCOL_DB_PATH"]
        connection = sqlite3.connect(database_path)
        try:
            connection.execute(
                """
                CREATE TABLE payment_orders (
                    order_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL
                )
                """
            )
            connection.execute(
                "INSERT INTO payment_orders (order_id, user_id) VALUES (?, ?)",
                ("legacy-order", 12345),
            )
            connection.commit()
        finally:
            connection.close()
        await private_storage.initialize_private_storage()
        connection = sqlite3.connect(database_path)
        try:
            row = connection.execute(
                "SELECT order_id, user_id FROM payment_orders"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row, ("legacy-order", 12345))

    async def test_notification_status_migration_preserves_existing_rows(self):
        database_path = os.environ["PROTOCOL_DB_PATH"]
        connection = sqlite3.connect(database_path)
        try:
            connection.execute("DROP TABLE private_payment_notifications")
            connection.execute(
                """
                CREATE TABLE private_payment_notifications (
                    order_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'sending', 'sent')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at TEXT NOT NULL,
                    claimed_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    sent_at TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT INTO private_payment_notifications (
                    order_id, user_id, status, attempts, next_attempt_at,
                    last_error, created_at, updated_at
                )
                VALUES (?, ?, 'pending', ?, ?, ?, ?, ?)
                """,
                (
                    "legacy-notification",
                    1001,
                    3,
                    "2030-01-01T00:00:00+00:00",
                    "previous transient error",
                    "2026-12-01T00:00:00+00:00",
                    "2026-12-01T00:00:00+00:00",
                ),
            )
            connection.execute(
                """
                CREATE INDEX ix_private_payment_notifications_due
                ON private_payment_notifications(status, next_attempt_at)
                """
            )
            connection.commit()
        finally:
            connection.close()

        await private_storage.initialize_private_storage()

        connection = sqlite3.connect(database_path)
        try:
            row = connection.execute(
                """
                SELECT status, attempts, last_error
                FROM private_payment_notifications
                WHERE order_id = ?
                """,
                ("legacy-notification",),
            ).fetchone()
            connection.execute(
                """
                UPDATE private_payment_notifications
                SET status = 'failed' WHERE order_id = ?
                """,
                ("legacy-notification",),
            )
            connection.execute(
                """
                UPDATE private_payment_notifications
                SET status = 'uncertain' WHERE order_id = ?
                """,
                ("legacy-notification",),
            )
            terminal_status = connection.execute(
                """
                SELECT status FROM private_payment_notifications
                WHERE order_id = ?
                """,
                ("legacy-notification",),
            ).fetchone()
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(
            row,
            ("pending", 3, "previous transient error"),
        )
        self.assertEqual(terminal_status, ("uncertain",))

    async def test_payment_schema_reinitialization_preserves_bound_yookassa_order(
        self,
    ):
        user_id = await self._ready_user(1201)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        result = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        before = result["order"]

        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            connection.execute(
                "DELETE FROM private_settings WHERE setting_key = ?",
                (private_storage.PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY,),
            )
            connection.commit()
        finally:
            connection.close()

        await private_storage.initialize_private_storage()
        after = await private_storage.get_private_order(before["order_id"])

        self.assertEqual(after["payment_id"], before["payment_id"])
        self.assertEqual(after["idempotency_key"], before["idempotency_key"])
        self.assertEqual(
            after["confirmation_url"],
            before["confirmation_url"],
        )
        self.assertEqual(after["amount_rub"], 500)
        self.assertEqual(after["currency"], "RUB")

    async def test_lifetime_schema_migration_preserves_legacy_entitlements(self):
        user_id = await self._ready_user(1200)
        database_path = os.environ["PROTOCOL_DB_PATH"]
        expires_at = "2030-04-11T12:34:56+00:00"
        connection = sqlite3.connect(database_path)
        try:
            connection.executescript(
                """
                DROP TABLE private_tariffs;
                DROP TABLE private_orders;
                DROP TABLE private_subscriptions;

                CREATE TABLE private_tariffs (
                    tariff_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name_ru TEXT NOT NULL,
                    name_en TEXT NOT NULL,
                    price_stars INTEGER NOT NULL,
                    duration_days INTEGER NOT NULL,
                    sort_order INTEGER NOT NULL,
                    is_active INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE private_orders (
                    order_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    tariff_id INTEGER NOT NULL,
                    tariff_name_ru TEXT NOT NULL,
                    tariff_name_en TEXT NOT NULL,
                    amount_stars INTEGER NOT NULL,
                    duration_days INTEGER NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payment_charge_id TEXT UNIQUE,
                    created_at TEXT NOT NULL,
                    paid_at TEXT
                );
                CREATE TABLE private_subscriptions (
                    user_id INTEGER PRIMARY KEY,
                    tariff_id INTEGER NOT NULL,
                    tariff_name_ru TEXT NOT NULL,
                    tariff_name_en TEXT NOT NULL,
                    last_order_id TEXT NOT NULL,
                    paid_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                """
            )
            connection.execute(
                """
                DELETE FROM private_settings WHERE setting_key = ?
                """,
                (private_storage.LIFETIME_SCHEMA_MIGRATION_KEY,),
            )
            connection.execute(
                """
                DELETE FROM private_settings WHERE setting_key = ?
                """,
                (private_storage.PAYMENT_PROVIDER_SCHEMA_MIGRATION_KEY,),
            )
            connection.execute(
                """
                INSERT INTO private_tariffs (
                    tariff_id, name_ru, name_en, price_stars, duration_days,
                    sort_order, is_active, created_at, updated_at
                ) VALUES (4, 'Старый тариф', 'Legacy plan', 250, 30, 0, 1, ?, ?)
                """,
                ("2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
            )
            connection.execute(
                """
                INSERT INTO private_orders (
                    order_id, user_id, tariff_id, tariff_name_ru,
                    tariff_name_en, amount_stars, duration_days, currency,
                    status, payment_charge_id, created_at, paid_at
                ) VALUES (
                    'legacy-paid-order', ?, 4, 'Старый тариф', 'Legacy plan',
                    250, 30, 'XTR', 'paid', 'legacy-charge', ?, ?
                )
                """,
                (
                    user_id,
                    "2026-01-01T00:00:00+00:00",
                    "2026-01-01T00:00:00+00:00",
                ),
            )
            connection.execute(
                """
                INSERT INTO private_subscriptions (
                    user_id, tariff_id, tariff_name_ru, tariff_name_en,
                    last_order_id, paid_at, expires_at, status
                ) VALUES (?, 4, 'Старый тариф', 'Legacy plan',
                          'legacy-paid-order', ?, ?, 'active')
                """,
                (
                    user_id,
                    "2026-01-01T00:00:00+00:00",
                    expires_at,
                ),
            )
            connection.commit()
        finally:
            connection.close()

        await private_storage.initialize_private_storage()

        tariff = await private_storage.get_tariff(4)
        order = await private_storage.get_star_order("legacy-paid-order")
        subscription = await private_storage.get_subscription(user_id)
        self.assertEqual(tariff["duration_days"], 30)
        self.assertEqual(tariff["name_ru"], "Старый тариф")
        self.assertIsNone(tariff["custom_emoji_id_ru"])
        self.assertIsNone(tariff["custom_emoji_id_en"])
        self.assertFalse(tariff["is_lifetime"])
        self.assertEqual(tariff["price_stars"], 250)
        self.assertIsNone(tariff["price_rub"])
        self.assertEqual(order["payment_charge_id"], "legacy-charge")
        self.assertEqual(order["amount_stars"], 250)
        self.assertIsNone(order["amount_rub"])
        self.assertEqual(order["duration_days"], 30)
        self.assertFalse(order["is_lifetime"])
        self.assertEqual(subscription["expires_at"], expires_at)
        self.assertFalse(subscription["is_lifetime"])

    async def test_admin_creates_localized_tariff_custom_emojis_using_utf16_offsets(
        self,
    ):
        ru_line = "🌟 ✨ Премиум"
        en_line = "⭐ 💎 Premium"
        text = f"{ru_line}\n{en_line}\n500\n30 дней"
        ru_offset = len("🌟 ".encode("utf-16-le")) // 2
        en_offset = len(f"{ru_line}\n⭐ ".encode("utf-16-le")) // 2
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(type="private"),
            text=text,
            entities=[
                SimpleNamespace(
                    type="custom_emoji",
                    offset=ru_offset,
                    length=1,
                    custom_emoji_id="ru-custom-id",
                ),
                SimpleNamespace(
                    type="custom_emoji",
                    offset=en_offset,
                    length=2,
                    custom_emoji_id="en-custom-id",
                ),
            ],
            answer=AsyncMock(),
        )
        state = SimpleNamespace(clear=AsyncMock())

        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.add_tariff_receive(message, state)

        tariff = (await private_storage.list_tariffs())[0]
        self.assertEqual(tariff["name_ru"], "🌟 Премиум")
        self.assertEqual(tariff["name_en"], "⭐ Premium")
        self.assertEqual(tariff["custom_emoji_id_ru"], "ru-custom-id")
        self.assertEqual(tariff["custom_emoji_id_en"], "en-custom-id")
        state.clear.assert_awaited_once()

        await private_storage.initialize_private_storage()
        persisted = await private_storage.get_tariff(tariff["tariff_id"])
        self.assertEqual(persisted["custom_emoji_id_ru"], "ru-custom-id")
        self.assertEqual(persisted["custom_emoji_id_en"], "en-custom-id")

    async def test_admin_edit_replaces_then_clears_tariff_custom_emoji(self):
        tariff = await private_storage.create_tariff(
            "Старое",
            "Old",
            500,
            30,
            custom_emoji_id_ru="old-ru-id",
            custom_emoji_id_en="old-en-id",
        )
        replace_message = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(type="private"),
            text="🚀💎 Новый тариф",
            entities=[
                SimpleNamespace(
                    type="custom_emoji",
                    offset=2,
                    length=2,
                    custom_emoji_id="new-ru-id",
                )
            ],
            answer=AsyncMock(),
        )
        replace_state = SimpleNamespace(
            get_data=AsyncMock(
                return_value={
                    "field": "name_ru",
                    "tariff_id": tariff["tariff_id"],
                }
            ),
            clear=AsyncMock(),
        )
        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.edit_tariff_receive(
                replace_message,
                replace_state,
            )

        replaced = await private_storage.get_tariff(tariff["tariff_id"])
        self.assertEqual(replaced["name_ru"], "🚀 Новый тариф")
        self.assertEqual(replaced["custom_emoji_id_ru"], "new-ru-id")
        self.assertEqual(replaced["custom_emoji_id_en"], "old-en-id")

        clear_message = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(type="private"),
            text="🚀 Обычный Unicode",
            entities=None,
            answer=AsyncMock(),
        )
        clear_state = SimpleNamespace(
            get_data=AsyncMock(
                return_value={
                    "field": "name_ru",
                    "tariff_id": tariff["tariff_id"],
                }
            ),
            clear=AsyncMock(),
        )
        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.edit_tariff_receive(clear_message, clear_state)

        cleared = await private_storage.get_tariff(tariff["tariff_id"])
        self.assertEqual(cleared["name_ru"], "🚀 Обычный Unicode")
        self.assertIsNone(cleared["custom_emoji_id_ru"])
        self.assertEqual(cleared["custom_emoji_id_en"], "old-en-id")

        await private_storage.initialize_private_storage()
        persisted = await private_storage.get_tariff(tariff["tariff_id"])
        self.assertIsNone(persisted["custom_emoji_id_ru"])
        self.assertEqual(persisted["custom_emoji_id_en"], "old-en-id")

    async def test_admin_rejects_multiple_custom_emojis_in_one_tariff_name(self):
        tariff = await private_storage.create_tariff(
            "План",
            "Plan",
            500,
            30,
            custom_emoji_id_ru="existing-id",
        )
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(type="private"),
            text="✨💎 Новый план",
            entities=[
                SimpleNamespace(
                    type="custom_emoji",
                    offset=0,
                    length=1,
                    custom_emoji_id="first-id",
                ),
                SimpleNamespace(
                    type="custom_emoji",
                    offset=1,
                    length=2,
                    custom_emoji_id="second-id",
                ),
            ],
            answer=AsyncMock(),
        )
        state = SimpleNamespace(
            get_data=AsyncMock(
                return_value={
                    "field": "name_ru",
                    "tariff_id": tariff["tariff_id"],
                }
            ),
            clear=AsyncMock(),
        )

        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.edit_tariff_receive(message, state)

        message.answer.assert_awaited_once()
        self.assertIn("только один", message.answer.await_args.args[0])
        state.clear.assert_not_awaited()
        stored = await private_storage.get_tariff(tariff["tariff_id"])
        self.assertEqual(stored["name_ru"], "План")
        self.assertEqual(stored["custom_emoji_id_ru"], "existing-id")

    async def test_language_callback_leads_to_age_gate_and_confirm_unlocks_format(
        self,
    ):
        user_id = 18
        message = SimpleNamespace(answer=AsyncMock())
        callback = SimpleNamespace(
            from_user=SimpleNamespace(
                id=user_id,
                username="adult",
                first_name="Adult",
                last_name=None,
            ),
            message=message,
            data="language:en",
            answer=AsyncMock(),
        )
        await private_user.choose_language(callback)
        self.assertEqual(
            message.answer.await_args.kwargs["parse_mode"],
            "HTML",
        )
        age_text = message.answer.await_args.args[0]
        self.assertIn("Adults only", age_text)
        self.assertIn("This bot contains 18+ content.", age_text)
        self.assertEqual(await private_storage.get_user_language(user_id), "en")
        self.assertFalse(await private_storage.has_confirmed_age(user_id))

        age_callback = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(answer=AsyncMock()),
            answer=AsyncMock(),
        )
        await private_user.confirm_age(age_callback)
        self.assertTrue(await private_storage.has_confirmed_age(user_id))
        self.assertEqual(
            age_callback.message.answer.await_args.args[0],
            "There are no available plans right now. Please try later.",
        )

    async def test_subscription_renew_button_opens_existing_tariff_screen(self):
        user_id = await self._ready_user(language="en")
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(),
            answer=AsyncMock(),
        )
        with patch.object(
            private_user,
            "_show_format",
            new_callable=AsyncMock,
        ) as show_format:
            await private_user.renew_subscription(callback)

        callback.answer.assert_awaited_once_with()
        show_format.assert_awaited_once_with(callback.message, "en", user_id)

    async def test_age_callback_without_language_does_not_confirm_age(self):
        user_id = 19
        await private_storage.register_user(
            user_id,
            username=None,
            display_name="User",
        )
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            answer=AsyncMock(),
        )
        await private_user.confirm_age(callback)
        callback.answer.assert_awaited_once_with(
            "Сначала выберите язык.",
            show_alert=True,
        )
        self.assertFalse(await private_storage.has_confirmed_age(user_id))

    async def test_age_is_required_before_order_creation_and_precheckout(self):
        tariff = await private_storage.create_tariff("Месяц", "Month", 250, 30)
        await private_storage.register_user(
            21,
            username="twentyone",
            display_name="Twenty One",
        )
        with self.assertRaises(PermissionError):
            await self._order(21, tariff)

        await private_storage.set_user_language(21, "en")
        await private_storage.confirm_user_age(21)
        order = await self._order(21, tariff)
        self.assertTrue(
            await private_storage.validate_pre_checkout(
                order["order_id"],
                21,
                "XTR",
                250,
            )
        )
        self.assertFalse(
            await private_storage.validate_pre_checkout(
                order["order_id"],
                22,
                "XTR",
                250,
            )
        )
        self.assertFalse(
            await private_storage.validate_pre_checkout(
                order["order_id"],
                21,
                "XTR",
                251,
            )
        )
        await private_storage.fail_pre_checkout(order["order_id"], 22)
        self.assertEqual(
            (await private_storage.get_star_order(order["order_id"]))["status"],
            "pending",
        )
        await private_storage.fail_pre_checkout(order["order_id"], 21)
        failed = await private_storage.get_star_order(order["order_id"])
        self.assertEqual(failed["status"], "failed")

    async def test_lifetime_access_blocks_existing_checkout_but_not_paid_events(self):
        user_id = await self._ready_user(22)
        temporary = await private_storage.create_tariff(
            "Месяц",
            "Month",
            250,
            30,
        )
        lifetime = await private_storage.create_tariff(
            "Бессрочно",
            "Lifetime",
            700,
            None,
            is_lifetime=True,
        )
        pending_order = await self._order(user_id, temporary)
        lifetime_order = await self._order(user_id, lifetime)
        lifetime_payment = await private_storage.settle_star_payment(
            lifetime_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=700,
            payment_charge_id="precheckout-lifetime",
        )
        self.assertTrue(lifetime_payment["accepted"])
        self.assertFalse(
            await private_storage.validate_pre_checkout(
                pending_order["order_id"],
                user_id,
                "XTR",
                250,
            )
        )

        already_paid = await private_storage.settle_star_payment(
            pending_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=250,
            payment_charge_id="precheckout-already-paid",
        )
        self.assertTrue(already_paid["accepted"])
        self.assertTrue(already_paid["subscription"]["is_lifetime"])
        self.assertIsNone(already_paid["subscription"]["expires_at"])
        self.assertEqual(
            (await private_storage.get_star_order(pending_order["order_id"]))[
                "status"
            ],
            "paid",
        )

    async def test_tariff_checkout_opens_yookassa_payment_page(self):
        user_id = await self._ready_user(31, "en")
        tariff = await private_storage.create_tariff(
            "Три дня",
            "Three days",
            42,
            3,
        )
        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(type="channel")),
            get_me=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_chat_member=AsyncMock(
                return_value=SimpleNamespace(status="creator")
            ),
        )
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(answer=AsyncMock()),
            data=f"tariff:buy:{tariff['tariff_id']}",
            bot=bot,
            answer=AsyncMock(),
        )
        order = {
            "order_id": "rub-order-test",
            "confirmation_url": "https://yookassa.test/checkout",
        }
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            with patch.object(
                private_user.private_subscription_service,
                "create_yookassa_order",
                new=AsyncMock(
                    return_value={"status": "pending", "order": order}
                ),
            ) as create_order:
                await private_user.buy_tariff(callback)

        create_order.assert_awaited_once_with(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        payment_message = callback.message.answer.await_args
        self.assertIn("YooKassa page", payment_message.args[0])
        markup = payment_message.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(
            len(markup),
            1,
        )
        self.assertEqual(len(markup[0]), 1)
        self.assertEqual(markup[0][0].url, order["confirmation_url"])
        self.assertIn(
            "42 ₽",
            tariff_keyboard([tariff], "en").inline_keyboard[0][0].text,
        )

    async def test_yookassa_payment_is_idempotent_and_activates_only_after_server_check(
        self,
    ):
        user_id = await self._ready_user(33)
        tariff = await private_storage.create_tariff("Месяц", "Month", 500, 30)
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        paid_at = datetime(2026, 12, 20, 9, 30, tzinfo=timezone.utc)
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot")),
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+paid")
            ),
            send_message=AsyncMock(),
        )

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            first = await service.create_yookassa_order(
                bot,
                user_id,
                tariff["tariff_id"],
            )
            second = await service.create_yookassa_order(
                bot,
                user_id,
                tariff["tariff_id"],
            )
            self.assertEqual(first["status"], "pending")
            self.assertEqual(second["status"], "pending")
            self.assertEqual(len(provider.create_calls), 1)
            self.assertIsNone(await private_storage.get_subscription(user_id))

            order = first["order"]
            self.assertEqual(order["amount_rub"], 500)
            self.assertIsNone(order["amount_stars"])
            self.assertEqual(order["currency"], "RUB")
            payment = provider.payments[order["payment_id"]]
            payment["status"] = "succeeded"
            payment["paid"] = True
            payment["captured_at"] = paid_at.isoformat()

            self.assertEqual(
                await service.process_open_yookassa_payments(bot),
                1,
            )
            subscription = await private_storage.get_subscription(user_id)
            self.assertEqual(
                datetime.fromisoformat(subscription["expires_at"]),
                paid_at + timedelta(days=30),
            )
            duplicate = await service.check_yookassa_payment(
                bot,
                order["order_id"],
                user_id=user_id,
            )
            self.assertTrue(duplicate["settlement"]["duplicate"])
            self.assertEqual(bot.send_message.await_count, 1)
            self.assertIn("Оплата подтверждена.", bot.send_message.await_args.args[1])
            sent_markup = bot.send_message.await_args.kwargs["reply_markup"]
            self.assertEqual(
                sent_markup.inline_keyboard[0][0].url,
                "https://t.me/+paid",
            )
            self.assertEqual(len(sent_markup.inline_keyboard), 1)
            self.assertEqual(
                sent_markup.inline_keyboard[0][0].text,
                "Вступить в канал",
            )
            self.assertEqual(
                (await private_storage.get_subscription(user_id))["expires_at"],
                subscription["expires_at"],
            )

    async def test_yookassa_mismatched_payment_is_not_activated(self):
        user_id = await self._ready_user(34)
        tariff = await private_storage.create_tariff("90 дней", "90 days", 900, 90)
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        order = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        payment = provider.payments[order["order"]["payment_id"]]
        payment["status"] = "succeeded"
        payment["paid"] = True
        payment["amount"]["value"] = "901.00"
        payment["captured_at"] = datetime.now(timezone.utc).isoformat()

        result = await service.check_yookassa_payment(
            bot,
            order["order"]["order_id"],
            user_id=user_id,
        )

        self.assertEqual(result["status"], "review")
        self.assertIsNone(await private_storage.get_subscription(user_id))

    async def test_yookassa_rejects_payment_with_wrong_buyer_metadata(self):
        user_id = await self._ready_user(36)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        order_result = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        payment = provider.payments[order_result["order"]["payment_id"]]
        payment["status"] = "succeeded"
        payment["paid"] = True
        payment["metadata"]["user_id"] = "999999"
        payment["captured_at"] = datetime.now(timezone.utc).isoformat()

        result = await service.check_yookassa_payment(
            bot,
            order_result["order"]["order_id"],
            user_id=user_id,
        )

        self.assertEqual(result["status"], "review")
        self.assertIsNone(await private_storage.get_subscription(user_id))

    async def test_yookassa_canceled_payment_allows_a_new_order(self):
        user_id = await self._ready_user(37)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        first = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        provider.payments[first["order"]["payment_id"]]["status"] = "canceled"

        canceled = await service.check_yookassa_payment(
            bot,
            first["order"]["order_id"],
            user_id=user_id,
        )
        second = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )

        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(second["status"], "pending")
        self.assertNotEqual(
            second["order"]["payment_id"],
            first["order"]["payment_id"],
        )
        self.assertEqual(len(provider.create_calls), 2)
        self.assertIsNone(await private_storage.get_subscription(user_id))

    async def test_changed_tariff_price_creates_yookassa_payment_at_current_price(
        self,
    ):
        user_id = await self._ready_user(43)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            1100,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )

        first = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        old_order = first["order"]
        old_payment = provider.payments[old_order["payment_id"]]
        self.assertEqual(old_payment["amount"]["value"], "1100.00")

        self.assertTrue(
            await private_storage.update_tariff(
                tariff["tariff_id"],
                "price_rub",
                1,
            )
        )
        second = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )

        new_order = second["order"]
        new_payment = provider.payments[new_order["payment_id"]]
        current_tariff = await private_storage.get_tariff(tariff["tariff_id"])
        current_button = tariff_keyboard(
            [current_tariff],
            "ru",
        ).inline_keyboard[0][0]
        self.assertEqual(second["status"], "pending")
        self.assertNotEqual(new_order["order_id"], old_order["order_id"])
        self.assertNotEqual(
            new_order["idempotency_key"],
            old_order["idempotency_key"],
        )
        self.assertNotEqual(
            new_order["confirmation_url"],
            old_order["confirmation_url"],
        )
        self.assertEqual(old_order["amount_rub"], 1100)
        self.assertEqual(
            (await private_storage.get_private_order(old_order["order_id"]))[
                "amount_rub"
            ],
            1100,
        )
        self.assertEqual(new_order["amount_rub"], 1)
        self.assertEqual(new_payment["amount"]["value"], "1.00")
        self.assertIn("1 ₽", current_button.text)
        self.assertEqual(old_payment["status"], "canceled")
        self.assertEqual(len(provider.create_calls), 2)
        self.assertEqual(len(provider.cancel_calls), 1)

    async def test_already_paid_stale_order_settles_before_current_order_creation(
        self,
    ):
        user_id = await self._ready_user(45)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            1100,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        first = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        old_order = first["order"]
        paid_at = datetime(2026, 12, 23, 9, 30, tzinfo=timezone.utc)
        old_payment = provider.payments[old_order["payment_id"]]
        old_payment["status"] = "succeeded"
        old_payment["paid"] = True
        old_payment["captured_at"] = paid_at.isoformat()
        await private_storage.update_tariff(tariff["tariff_id"], "price_rub", 1)
        await private_storage.update_tariff(
            tariff["tariff_id"],
            "duration_days",
            7,
        )

        with patch.object(
            service,
            "process_pending_payment_notifications",
            new=AsyncMock(return_value=0),
        ) as process_notifications:
            second = await service.create_yookassa_order(
                bot,
                user_id,
                tariff["tariff_id"],
            )

        subscription = await private_storage.get_subscription(user_id)
        new_order = second["order"]
        stored_old_order = await private_storage.get_private_order(
            old_order["order_id"]
        )
        self.assertEqual(stored_old_order["status"], "paid")
        self.assertEqual(new_order["amount_rub"], 1)
        self.assertEqual(new_order["duration_days"], 7)
        self.assertEqual(
            datetime.fromisoformat(subscription["expires_at"]),
            paid_at + timedelta(days=30),
        )
        process_notifications.assert_awaited_once()

    async def test_uncancelable_stale_payment_is_separate_and_settles_snapshot_once(
        self,
    ):
        user_id = await self._ready_user(44)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            1100,
            30,
        )
        provider = MockPrivateYooKassa()
        provider.cancel_error = RuntimeError("payment cannot be canceled")
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        first = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        old_order = first["order"]

        await private_storage.update_tariff(tariff["tariff_id"], "price_rub", 1)
        await private_storage.update_tariff(
            tariff["tariff_id"],
            "duration_days",
            7,
        )
        second = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        new_order = second["order"]
        stored_old_order = await private_storage.get_private_order(
            old_order["order_id"]
        )
        self.assertEqual(stored_old_order["status"], "superseded")
        self.assertEqual(stored_old_order["amount_rub"], 1100)
        self.assertEqual(stored_old_order["duration_days"], 30)
        self.assertIn(
            old_order["order_id"],
            {
                order["order_id"]
                for order in await private_storage.get_open_rub_orders()
            },
        )
        self.assertEqual(new_order["amount_rub"], 1)
        self.assertEqual(new_order["duration_days"], 7)
        self.assertNotEqual(new_order["order_id"], old_order["order_id"])
        self.assertNotEqual(
            new_order["idempotency_key"],
            old_order["idempotency_key"],
        )

        paid_at = datetime(2026, 12, 22, 9, 30, tzinfo=timezone.utc)
        old_payment = provider.payments[old_order["payment_id"]]
        old_payment["status"] = "succeeded"
        old_payment["paid"] = True
        old_payment["captured_at"] = paid_at.isoformat()
        settled = await service.check_yookassa_payment(
            bot,
            old_order["order_id"],
            user_id=user_id,
        )
        duplicate = await service.check_yookassa_payment(
            bot,
            old_order["order_id"],
            user_id=user_id,
        )

        subscription = await private_storage.get_subscription(user_id)
        self.assertEqual(settled["status"], "paid")
        self.assertEqual(duplicate["status"], "paid")
        self.assertTrue(duplicate["settlement"]["duplicate"])
        self.assertEqual(
            datetime.fromisoformat(subscription["expires_at"]),
            paid_at + timedelta(days=30),
        )

    async def test_yookassa_unknown_status_is_reviewed_without_access(self):
        user_id = await self._ready_user(38)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot"))
        )
        order_result = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        provider.payments[order_result["order"]["payment_id"]]["status"] = (
            "processing_unknown"
        )

        result = await service.check_yookassa_payment(
            bot,
            order_result["order"]["order_id"],
            user_id=user_id,
        )

        self.assertEqual(result["status"], "review")
        self.assertIsNone(await private_storage.get_subscription(user_id))

    async def test_yookassa_payment_recovery_uses_provider_capture_time(self):
        user_id = await self._ready_user(35)
        tariff = await private_storage.create_tariff("90 дней", "90 days", 900, 90)
        provider = MockPrivateYooKassa()
        first_service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot")),
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+recovered")
            ),
            send_message=AsyncMock(),
        )
        order_result = await first_service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        paid_at = datetime(2026, 12, 21, 11, 15, tzinfo=timezone.utc)
        payment = provider.payments[order_result["order"]["payment_id"]]
        payment["status"] = "succeeded"
        payment["paid"] = True
        payment["captured_at"] = paid_at.isoformat()

        restarted_service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            self.assertEqual(
                await restarted_service.process_open_yookassa_payments(bot),
                1,
            )
        subscription = await private_storage.get_subscription(user_id)
        self.assertEqual(
            datetime.fromisoformat(subscription["expires_at"]),
            paid_at + timedelta(days=90),
        )
        bot.send_message.assert_awaited_once()

    async def test_inflight_payment_notification_is_not_retried_after_restart(
        self,
    ):
        user_id = await self._ready_user(39, "en")
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot")),
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+restarted")
            ),
            send_message=AsyncMock(),
        )
        order_result = await service.create_yookassa_order(
            bot,
            user_id,
            tariff["tariff_id"],
        )
        payment = provider.payments[order_result["order"]["payment_id"]]
        payment["status"] = "succeeded"
        payment["paid"] = True
        payment["captured_at"] = datetime.now(timezone.utc).isoformat()
        await service.check_yookassa_payment(
            bot,
            order_result["order"]["order_id"],
            user_id=user_id,
        )

        claimed = await private_storage.claim_private_payment_notification(
            order_result["order"]["order_id"]
        )
        self.assertEqual(claimed["status"], "sending")
        recovered = (
            await private_storage.recover_inflight_private_payment_notifications()
        )
        restarted_service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            sent = await restarted_service.process_pending_payment_notifications(bot)

        self.assertEqual(recovered, 1)
        self.assertEqual(sent, 0)
        bot.send_message.assert_not_awaited()
        row = (await private_storage.list_payment_history(1))[0]
        self.assertEqual(row["notification_status"], "uncertain")
        self.assertIn("unknown after process restart", row["notification_error"])
        self.assertEqual(
            await private_storage.get_due_private_payment_notifications(),
            [],
        )

    async def test_permanent_payment_notification_failure_is_saved_and_visible(
        self,
    ):
        user_id = await self._ready_user(39, "en")
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        order, _ = await self._paid_rub_order(user_id, tariff)
        telegram_error = TelegramBadRequest(
            method=SendMessage(chat_id=user_id, text=""),
            message="chat not found",
        )
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+paid")
            ),
            send_message=AsyncMock(side_effect=telegram_error),
        )
        service = PrivateSubscriptionService()

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )

        bot.send_message.assert_awaited_once()
        await private_storage.initialize_private_storage()
        history_row = next(
            row
            for row in await private_storage.list_payment_history(10)
            if row["order_id"] == order["order_id"]
        )
        self.assertEqual(history_row["notification_status"], "failed")
        self.assertEqual(history_row["notification_attempts"], 1)
        self.assertIn("chat not found", history_row["notification_error"])
        self.assertEqual(
            await private_storage.get_due_private_payment_notifications(),
            [],
        )

        admin_callback = SimpleNamespace(
            data="private_admin:payments",
            from_user=SimpleNamespace(id=100),
            message=SimpleNamespace(
                chat=SimpleNamespace(type="private"),
                answer=AsyncMock(),
            ),
            answer=AsyncMock(),
        )
        with patch.object(private_admin, "ADMINS", [100]):
            await private_admin.payment_history(admin_callback)
        messages = "\n".join(
            call.args[0]
            for call in admin_callback.message.answer.await_args_list
            if call.args
        )
        self.assertIn("Ошибка доставки уведомления", messages)
        self.assertIn("Уведомление: Ошибка доставки", messages)
        self.assertIn("chat not found", messages)

    async def test_transient_payment_notification_failure_has_attempt_limit(self):
        user_id = await self._ready_user(40)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        order, _ = await self._paid_rub_order(user_id, tariff)
        retry = TelegramRetryAfter(
            method=SendMessage(chat_id=user_id, text=""),
            message="Please retry",
            retry_after=0,
        )
        create_invite = AsyncMock()
        create_invite.side_effect = lambda **kwargs: SimpleNamespace(
            invite_link=f"https://t.me/+paid-{create_invite.await_count}"
        )
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=create_invite,
            send_message=AsyncMock(side_effect=retry),
        )
        service = PrivateSubscriptionService(interval_seconds=0)
        max_attempts = private_storage.MAX_PRIVATE_PAYMENT_NOTIFICATION_ATTEMPTS

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            for attempt in range(max_attempts):
                self.assertEqual(
                    await service.process_pending_payment_notifications(bot),
                    0,
                )
                if attempt + 1 < max_attempts:
                    connection = sqlite3.connect(
                        os.environ["PROTOCOL_DB_PATH"]
                    )
                    try:
                        connection.execute(
                            """
                            UPDATE private_payment_notifications
                            SET next_attempt_at = '2000-01-01T00:00:00+00:00'
                            WHERE order_id = ?
                            """,
                            (order["order_id"],),
                        )
                        connection.commit()
                    finally:
                        connection.close()

            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )

        self.assertEqual(bot.send_message.await_count, max_attempts)
        self.assertEqual(bot.send_message.await_args.args[0], user_id)
        history_row = next(
            row
            for row in await private_storage.list_payment_history(10)
            if row["order_id"] == order["order_id"]
        )
        self.assertEqual(history_row["notification_status"], "failed")
        self.assertEqual(history_row["notification_attempts"], max_attempts)
        self.assertIn("Please retry", history_row["notification_error"])
        self.assertEqual(
            await private_storage.get_due_private_payment_notifications(),
            [],
        )

    async def test_telegram_server_error_is_retried_as_transient(self):
        user_id = await self._ready_user(42)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        order, _ = await self._paid_rub_order(user_id, tariff)
        server_error = TelegramServerError(
            method=SendMessage(chat_id=user_id, text=""),
            message="Internal Server Error",
        )
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+paid")
            ),
            send_message=AsyncMock(side_effect=server_error),
        )
        service = PrivateSubscriptionService()

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )

        bot.send_message.assert_awaited_once()
        history_row = next(
            row
            for row in await private_storage.list_payment_history(10)
            if row["order_id"] == order["order_id"]
        )
        self.assertEqual(history_row["notification_status"], "pending")
        self.assertEqual(history_row["notification_attempts"], 1)

    async def test_uncertain_payment_notification_result_is_not_retried(self):
        user_id = await self._ready_user(41)
        tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        order, _ = await self._paid_rub_order(user_id, tariff)
        network_error = TelegramNetworkError(
            method=SendMessage(chat_id=user_id, text=""),
            message="Connection closed",
        )
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+paid")
            ),
            send_message=AsyncMock(side_effect=network_error),
        )
        service = PrivateSubscriptionService()

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001122334455,
        ):
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )
            self.assertEqual(
                await service.process_pending_payment_notifications(bot),
                0,
            )

        bot.send_message.assert_awaited_once()
        history_row = next(
            row
            for row in await private_storage.list_payment_history(10)
            if row["order_id"] == order["order_id"]
        )
        self.assertEqual(history_row["notification_status"], "uncertain")
        self.assertIn("Connection closed", history_row["notification_error"])
        self.assertEqual(
            await private_storage.get_due_private_payment_notifications(),
            [],
        )

    async def test_successful_payment_passes_message_time_to_settlement(self):
        user_id = await self._ready_user(32, "en")
        paid_at = datetime(2026, 12, 28, 10, 15, tzinfo=timezone.utc)
        bot = SimpleNamespace()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            successful_payment=SimpleNamespace(
                invoice_payload="paid-order",
                currency="XTR",
                total_amount=42,
                telegram_payment_charge_id="paid-charge",
            ),
            date=paid_at,
            bot=bot,
            answer=AsyncMock(),
        )
        result = {
            "accepted": True,
            "duplicate": False,
            "subscription": {
                "is_lifetime": False,
                "expires_at": "2027-01-01T10:15:00+00:00",
            },
            "invite_link": "https://t.me/+paid",
        }

        with patch.object(
            private_user.private_subscription_service,
            "process_successful_payment",
            new=AsyncMock(return_value=result),
        ) as process_payment:
            await private_user.successful_payment(message)

        process_payment.assert_awaited_once_with(
            bot,
            "paid-order",
            user_id=user_id,
            currency="XTR",
            total_amount=42,
            payment_charge_id="paid-charge",
            paid_at=paid_at,
        )
        reply_markup = message.answer.await_args.kwargs["reply_markup"]
        self.assertEqual(len(reply_markup.inline_keyboard), 1)
        invite_button = reply_markup.inline_keyboard[0][0]
        self.assertEqual(invite_button.url, "https://t.me/+paid")
        self.assertEqual(invite_button.text, "Join the channel")

    async def test_payment_success_copy_treats_null_expiry_as_lifetime(self):
        self.assertEqual(
            private_payment_success_text(
                {"is_lifetime": False, "expires_at": None},
                "en",
            ),
            "Payment confirmed. Lifetime access activated.",
        )

    async def test_successful_payment_handles_null_expiry_and_sends_invite(self):
        user_id = await self._ready_user(32, "en")
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            successful_payment=SimpleNamespace(
                invoice_payload="paid-order",
                currency="XTR",
                total_amount=700,
                telegram_payment_charge_id="lifetime-charge",
            ),
            date=datetime(2026, 12, 28, 10, 15, tzinfo=timezone.utc),
            bot=SimpleNamespace(),
            answer=AsyncMock(),
        )
        result = {
            "accepted": True,
            "duplicate": False,
            "subscription": {
                "is_lifetime": False,
                "expires_at": None,
            },
            "invite_link": "https://t.me/+lifetime",
        }

        with patch.object(
            private_user.private_subscription_service,
            "process_successful_payment",
            new=AsyncMock(return_value=result),
        ):
            await private_user.successful_payment(message)

        self.assertIn(
            "Lifetime access activated.",
            message.answer.await_args.args[0],
        )
        invite_button = message.answer.await_args.kwargs["reply_markup"]
        self.assertEqual(
            invite_button.inline_keyboard[0][0].url,
            "https://t.me/+lifetime",
        )

    async def test_successful_payment_link_failure_has_no_retry_button(self):
        user_id = await self._ready_user(32, "en")
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            successful_payment=SimpleNamespace(
                invoice_payload="paid-order",
                currency="XTR",
                total_amount=42,
                telegram_payment_charge_id="paid-charge",
            ),
            date=datetime(2026, 12, 28, 10, 15, tzinfo=timezone.utc),
            bot=SimpleNamespace(),
            answer=AsyncMock(),
        )
        result = {
            "accepted": True,
            "duplicate": False,
            "subscription": {
                "is_lifetime": False,
                "expires_at": "2027-01-01T10:15:00+00:00",
            },
            "invite_link": None,
        }

        with patch.object(
            private_user.private_subscription_service,
            "process_successful_payment",
            new=AsyncMock(return_value=result),
        ):
            await private_user.successful_payment(message)

        message.answer.assert_awaited_once()
        self.assertNotIn(
            "reply_markup",
            message.answer.await_args.kwargs,
        )
        self.assertIn(
            "contact the administrator",
            message.answer.await_args.args[0],
        )

    async def test_tariff_edit_delete_preserve_order_snapshot_and_history(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff(
            "Неделя",
            "Week",
            90,
            7,
            sort_order=4,
        )
        order = await self._order(user_id, tariff)

        self.assertTrue(
            await private_storage.update_tariff(
                tariff["tariff_id"],
                "price_rub",
                140,
            )
        )
        self.assertTrue(
            await private_storage.update_tariff(
                tariff["tariff_id"],
                "duration_days",
                14,
            )
        )
        self.assertTrue(
            await private_storage.set_tariff_active(
                tariff["tariff_id"],
                False,
            )
        )
        self.assertFalse(
            (await private_storage.get_tariff(tariff["tariff_id"]))["is_active"]
        )
        self.assertEqual(order["amount_stars"], 90)
        self.assertEqual(order["duration_days"], 7)
        self.assertEqual(order["tariff_name_en"], "Week")

        self.assertTrue(await private_storage.delete_tariff(tariff["tariff_id"]))
        stored_order = await private_storage.get_star_order(order["order_id"])
        self.assertEqual(stored_order["amount_stars"], 90)
        self.assertEqual(stored_order["duration_days"], 7)
        self.assertEqual(stored_order["tariff_name_ru"], "Неделя")

    async def test_tariff_reordering_and_active_filter(self):
        first = await private_storage.create_tariff("Первый", "First", 10, 1)
        second = await private_storage.create_tariff("Второй", "Second", 20, 2)
        third = await private_storage.create_tariff("Третий", "Third", 30, 3)
        self.assertTrue(await private_storage.move_tariff(third["tariff_id"], -1))
        all_tariffs = await private_storage.list_tariffs()
        self.assertEqual(
            [item["tariff_id"] for item in all_tariffs],
            [first["tariff_id"], third["tariff_id"], second["tariff_id"]],
        )
        await private_storage.set_tariff_active(second["tariff_id"], False)
        active = await private_storage.list_tariffs(active_only=True)
        self.assertNotIn(second["tariff_id"], [item["tariff_id"] for item in active])

    async def test_success_payment_duplicate_and_active_renewal(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Период", "Period", 70, 10)
        paid_at = datetime(2026, 4, 1, tzinfo=timezone.utc)
        first_order = await self._order(user_id, tariff)
        first = await private_storage.settle_star_payment(
            first_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="charge-1",
            paid_at=paid_at,
        )
        self.assertTrue(first["accepted"])
        self.assertFalse(first["duplicate"])
        first_expiry = first["subscription"]["expires_at"]
        self.assertEqual(
            datetime.fromisoformat(first_expiry),
            paid_at + timedelta(days=10),
        )

        duplicate = await private_storage.settle_star_payment(
            first_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="charge-1",
            paid_at=paid_at,
        )
        self.assertTrue(duplicate["accepted"])
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(duplicate["subscription"]["expires_at"], first_expiry)

        second_order = await self._order(user_id, tariff)
        renewed = await private_storage.settle_star_payment(
            second_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="charge-2",
            paid_at=paid_at + timedelta(days=2),
        )
        self.assertTrue(renewed["accepted"])
        self.assertEqual(
            datetime.fromisoformat(renewed["subscription"]["expires_at"]),
            paid_at + timedelta(days=20),
        )
        history = await private_storage.list_payment_history()
        self.assertEqual([row["status"] for row in history], ["paid", "paid"])

    async def test_expired_subscription_starts_new_period_from_payment_time(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Период", "Period", 70, 10)
        first_order = await self._order(user_id, tariff)
        first_paid_at = datetime(2026, 4, 1, 12, tzinfo=timezone.utc)
        first = await private_storage.settle_star_payment(
            first_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="expired-period-first",
            paid_at=first_paid_at,
        )
        second_order = await self._order(user_id, tariff)
        second_paid_at = first_paid_at + timedelta(days=12, hours=5)
        renewed = await private_storage.settle_star_payment(
            second_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="expired-period-second",
            paid_at=second_paid_at,
        )

        self.assertTrue(first["accepted"])
        self.assertTrue(renewed["accepted"])
        self.assertEqual(
            datetime.fromisoformat(renewed["subscription"]["expires_at"]),
            second_paid_at + timedelta(days=10),
        )

    async def test_yookassa_payment_processed_after_expiry_keeps_paid_remaining_time(
        self,
    ):
        user_id = await self._ready_user(40)
        tariff = await private_storage.create_tariff(
            "Период",
            "Period",
            500,
            10,
        )
        first_paid_at = datetime.now(timezone.utc).replace(
            microsecond=0
        ) - timedelta(days=10, hours=1)
        clock = [first_paid_at - timedelta(minutes=5)]
        provider = MockPrivateYooKassa()
        service = PrivateSubscriptionService(
            payment_gateway=PaymentService(provider=provider)
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(username="private_bot")),
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+renewed")
            ),
            send_message=AsyncMock(),
        )
        with patch(
            "service.private_storage._now",
            side_effect=lambda: clock[0],
        ):
            first_order = await self._order(user_id, tariff)
            first = await private_storage.settle_star_payment(
                first_order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=500,
                payment_charge_id="legacy-expiring-payment",
                paid_at=first_paid_at,
            )
            old_expiry = first["subscription"]["expires_at"]
            paid_at = datetime.fromisoformat(old_expiry) - timedelta(hours=1)
            clock[0] = paid_at
            new_order = await service.create_yookassa_order(
                bot,
                user_id,
                tariff["tariff_id"],
            )
            payment = provider.payments[new_order["order"]["payment_id"]]
            payment["status"] = "succeeded"
            payment["paid"] = True
            payment["captured_at"] = paid_at.isoformat()

            clock[0] = datetime.fromisoformat(old_expiry) + timedelta(seconds=1)
            self.assertTrue(
                await private_storage.mark_subscription_expired(
                    user_id,
                    old_expiry,
                )
            )
            with patch(
                "service.private_subscriptions.PRIVATE_CHANNEL_ID",
                -1001122334455,
            ):
                self.assertEqual(
                    await service.process_open_yookassa_payments(bot),
                    1,
                )

            subscription = await private_storage.get_subscription(user_id)
            self.assertEqual(subscription["status"], "active")
            self.assertEqual(
                datetime.fromisoformat(subscription["expires_at"]),
                datetime.fromisoformat(old_expiry) + timedelta(days=10),
            )
            self.assertEqual(subscription["paid_at"], paid_at.isoformat())
            bot.send_message.assert_awaited_once()

    async def test_lifetime_access_is_persistent_and_not_renewable(self):
        self.assertEqual(private_admin._parse_tariff_term("30 дней"), (30, False))
        self.assertEqual(private_admin._parse_tariff_term("90"), (90, False))
        self.assertEqual(
            private_admin._parse_tariff_term("Бессрочно"),
            (None, True),
        )
        user_id = await self._ready_user()
        lifetime = await private_storage.create_tariff(
            "Бессрочно",
            "Lifetime",
            700,
            None,
            is_lifetime=True,
        )
        order = await self._order(user_id, lifetime)
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                side_effect=[
                    SimpleNamespace(invite_link="https://t.me/+lifetime"),
                    SimpleNamespace(
                        invite_link="https://t.me/+lifetime-recheck"
                    ),
                ]
            ),
        )
        service = PrivateSubscriptionService()
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            result = await service.settle_payment(
                bot,
                order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=700,
                payment_charge_id="lifetime-charge",
            )
            self.assertEqual(
                await service.create_invite_link(bot, user_id),
                "https://t.me/+lifetime-recheck",
            )

        subscription = await private_storage.get_subscription(user_id)
        self.assertTrue(result["accepted"])
        self.assertTrue(subscription["is_lifetime"])
        self.assertIsNone(subscription["expires_at"])
        self.assertTrue(await private_storage.has_lifetime_subscription(user_id))
        self.assertTrue(await private_storage.has_valid_subscription(user_id))
        self.assertEqual(
            await private_storage.get_due_subscriptions(
                datetime(2035, 1, 1, tzinfo=timezone.utc)
            ),
            [],
        )
        self.assertEqual(
            bot.create_chat_invite_link.await_args.kwargs,
            {
                "chat_id": -1001234567890,
                "creates_join_request": True,
            },
        )
        self.assertEqual(bot.create_chat_invite_link.await_count, 2)
        await private_storage.initialize_private_storage()
        self.assertTrue(
            await private_storage.can_use_subscription_invite_link(
                user_id,
                "https://t.me/+lifetime",
            )
        )
        self.assertEqual(
            tariff_keyboard(
                [lifetime],
                "ru",
                has_lifetime_subscription=True,
            ).inline_keyboard,
            [],
        )
        temporary = await private_storage.create_tariff(
            "Месяц",
            "Month",
            250,
            30,
        )
        with self.assertRaises(PermissionError):
            await self._order(user_id, temporary)
        self.assertEqual(
            private_user._text("ru", "paid_lifetime"),
            "Оплата подтверждена. Бессрочный доступ активирован.",
        )
        self.assertEqual(
            private_user._text("en", "paid_lifetime"),
            "Payment confirmed. Lifetime access activated.",
        )
        admin_message = SimpleNamespace(answer=AsyncMock())
        await private_admin._show_tariff(admin_message, lifetime["tariff_id"])
        self.assertIn(
            "Доступ: Бессрочно",
            admin_message.answer.await_args.args[0],
        )

    async def test_preexisting_order_settlement_preserves_lifetime_access(self):
        user_id = await self._ready_user(1402, "en")
        finite_tariff = await private_storage.create_tariff(
            "Месяц",
            "Month",
            500,
            30,
        )
        finite_order = await private_storage.create_rub_order(
            user_id,
            finite_tariff["tariff_id"],
        )
        finite_payment_id = "finite-order-paid-later"
        self.assertIsNotNone(
            await private_storage.bind_rub_provider_payment(
                finite_order["order_id"],
                finite_payment_id,
                "https://yookassa.test/old-order",
                "pending",
            )
        )
        lifetime_tariff = await private_storage.create_tariff(
            "Бессрочно",
            "Lifetime",
            700,
            None,
            is_lifetime=True,
        )
        lifetime_order = await self._order(user_id, lifetime_tariff)
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                side_effect=[
                    SimpleNamespace(invite_link="https://t.me/+lifetime"),
                    SimpleNamespace(
                        invite_link="https://t.me/+lifetime-preserved"
                    ),
                ]
            ),
            send_message=AsyncMock(),
        )
        service = PrivateSubscriptionService()

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            lifetime_result = await service.settle_payment(
                bot,
                lifetime_order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=700,
                payment_charge_id="lifetime-first",
            )
            old_order_result = await private_storage.settle_yookassa_payment(
                finite_order["order_id"],
                user_id=user_id,
                amount_rub=500,
                payment_id=finite_payment_id,
            )
            sent = await service.process_pending_payment_notifications(bot)

        subscription = await private_storage.get_subscription(user_id)
        self.assertTrue(lifetime_result["accepted"])
        self.assertTrue(old_order_result["accepted"])
        self.assertEqual(sent, 1)
        self.assertTrue(subscription["is_lifetime"])
        self.assertIsNone(subscription["expires_at"])
        self.assertEqual(subscription["last_order_id"], lifetime_order["order_id"])
        self.assertEqual(
            private_payment_success_text(old_order_result["subscription"], "en"),
            "Payment confirmed. Lifetime access activated.",
        )
        self.assertNotIn(
            "expire_date",
            bot.create_chat_invite_link.await_args_list[-1].kwargs,
        )
        bot.send_message.assert_awaited_once()
        self.assertIn(
            "Lifetime access activated.",
            bot.send_message.await_args.args[1],
        )
        self.assertEqual(
            bot.send_message.await_args.kwargs["reply_markup"]
            .inline_keyboard[0][0]
            .url,
            "https://t.me/+lifetime-preserved",
        )

    async def test_calendar_expiry_migration_is_idempotent_and_never_shortens(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Период", "Period", 70, 10)
        order = await self._order(user_id, tariff)
        payment = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="legacy-expiry",
            paid_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        legacy_expiry = datetime(
            2026,
            4,
            11,
            9,
            30,
            tzinfo=timezone.utc,
        )
        self.assertTrue(payment["accepted"])

        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            connection.execute(
                "UPDATE private_subscriptions SET expires_at = ? WHERE user_id = ?",
                (legacy_expiry.isoformat(), user_id),
            )
            connection.execute(
                """
                DELETE FROM private_settings WHERE setting_key = ?
                """,
                (private_storage.SUBSCRIPTION_EXPIRY_MIGRATION_KEY,),
            )
            connection.execute(
                "DELETE FROM private_subscription_reminders WHERE user_id = ?",
                (user_id,),
            )
            connection.commit()
        finally:
            connection.close()

        expected_expiry = datetime.combine(
            legacy_expiry.astimezone(private_storage.MOSCOW_TZ).date()
            + timedelta(days=1),
            datetime.min.time(),
            private_storage.MOSCOW_TZ,
        ).astimezone(timezone.utc)
        await private_storage.initialize_private_storage()
        migrated = await private_storage.get_subscription(user_id)
        self.assertEqual(
            datetime.fromisoformat(migrated["expires_at"]),
            expected_expiry,
        )
        self.assertGreaterEqual(
            datetime.fromisoformat(migrated["expires_at"]),
            legacy_expiry,
        )

        await private_storage.initialize_private_storage()
        second_migration = await private_storage.get_subscription(user_id)
        self.assertEqual(second_migration["expires_at"], migrated["expires_at"])
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            reminder_count = connection.execute(
                """
                SELECT COUNT(*) FROM private_subscription_reminders
                WHERE user_id = ?
                """,
                (user_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(reminder_count, 2)

    async def test_expiry_is_due_at_exact_paid_time_plus_duration(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Период", "Period", 70, 3)
        order = await self._order(user_id, tariff)
        result = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="calendar-boundary",
            paid_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        self.assertTrue(result["accepted"])
        expires_at = datetime.fromisoformat(
            result["subscription"]["expires_at"]
        )
        expected_deadline = datetime(2026, 4, 4, tzinfo=timezone.utc)
        self.assertEqual(expires_at, expected_deadline)
        self.assertEqual(
            private_storage.format_moscow_datetime(expires_at),
            "04.04.2026 в 03:00 (МСК)",
        )
        displayed_expiry = datetime(2027, 1, 31, 9, tzinfo=timezone.utc)
        self.assertEqual(
            private_storage.format_moscow_datetime(displayed_expiry),
            "31.01.2027 в 12:00 (МСК)",
        )
        self.assertEqual(
            private_storage.format_moscow_datetime(
                displayed_expiry,
                language="en",
            ),
            "31.01.2027 at 12:00 (MSK)",
        )
        self.assertEqual(
            private_user._text(
                "ru",
                "paid",
                date="31.01.2027 в 12:00 (МСК)",
            ),
            "Оплата подтверждена. Доступ активирован до "
            "31.01.2027 в 12:00 (МСК).",
        )
        self.assertEqual(
            private_user._text(
                "en",
                "paid",
                date="31.01.2027 at 12:00 (MSK)",
            ),
            "Payment confirmed. Your access is active until "
            "31.01.2027 at 12:00 (MSK).",
        )
        self.assertEqual(
            await private_storage.get_due_subscriptions(
                expires_at - timedelta(seconds=1)
            ),
            [],
        )
        self.assertEqual(
            len(await private_storage.get_due_subscriptions(expires_at)),
            1,
        )

    async def test_subscription_reminders_are_localized_persistent_and_unique(self):
        user_id = await self._ready_user(language="en")
        tariff = await private_storage.create_tariff("Period", "Period", 70, 4)
        order = await self._order(user_id, tariff)
        result = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-copy",
            paid_at=datetime(2026, 4, 1, 12, tzinfo=timezone.utc),
        )
        self.assertTrue(result["accepted"])
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            scheduled = connection.execute(
                """
                SELECT reminder_type, scheduled_at
                FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(
            scheduled,
            [
                ("day_before", "2026-04-04T12:00:00+00:00"),
                ("last_day", "2026-04-05T06:00:00+00:00"),
            ],
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        service = PrivateSubscriptionService()
        before_end = datetime(2026, 4, 4, 12, tzinfo=timezone.utc)
        final_day = datetime(2026, 4, 5, 6, tzinfo=timezone.utc)

        self.assertEqual(
            await service.process_due_subscription_reminders(bot, before_end),
            1,
        )
        self.assertEqual(
            bot.send_message.await_args.kwargs["text"],
            "Your subscription ends tomorrow. Renew to keep your access.",
        )
        markup = bot.send_message.await_args.kwargs["reply_markup"]
        self.assertEqual(
            markup.inline_keyboard[0][0].callback_data,
            "subscription:renew",
        )
        self.assertEqual(markup.inline_keyboard[0][0].style, "success")
        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                before_end + timedelta(minutes=1),
            ),
            0,
        )

        await private_storage.set_user_language(user_id, "ru")
        self.assertEqual(
            await service.process_due_subscription_reminders(bot, final_day),
            1,
        )
        self.assertEqual(
            bot.send_message.await_args.kwargs["text"],
            "Сегодня последний день подписки. Продли её, чтобы сохранить доступ.",
        )
        restarted_service = PrivateSubscriptionService()
        self.assertEqual(
            await restarted_service.process_due_subscription_reminders(
                bot,
                final_day + timedelta(minutes=1),
            ),
            0,
        )
        self.assertEqual(bot.send_message.await_count, 2)

        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            statuses = connection.execute(
                """
                SELECT reminder_type, status
                FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(
            statuses,
            [("day_before", "sent"), ("last_day", "sent")],
        )

    async def test_early_expiry_reminder_is_sent_one_hour_before_end(self):
        exact_nine_expiry = datetime(2026, 4, 2, 6, tzinfo=timezone.utc)
        self.assertEqual(
            private_storage._subscription_reminder_schedule(
                exact_nine_expiry.isoformat()
            )[1][1],
            datetime(2026, 4, 2, 5, tzinfo=timezone.utc),
        )

        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Day", "Day", 70, 1)
        order = await self._order(user_id, tariff)
        result = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="early-expiry-reminders",
            paid_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        expires_at = result["subscription"]["expires_at"]
        self.assertEqual(
            private_storage._subscription_reminder_schedule(expires_at)[1][1],
            datetime(2026, 4, 1, 23, tzinfo=timezone.utc),
        )
        bot = SimpleNamespace(send_message=AsyncMock())

        self.assertEqual(
            await PrivateSubscriptionService().process_due_subscription_reminders(
                bot,
                datetime(2026, 4, 1, 23, tzinfo=timezone.utc),
            ),
            1,
        )
        self.assertEqual(
            bot.send_message.await_args.kwargs["text"],
            "Сегодня последний день подписки. Продли её, чтобы сохранить доступ.",
        )
        self.assertEqual(
            await PrivateSubscriptionService().process_due_subscription_reminders(
                bot,
                datetime(2026, 4, 2, 0, 0, 1, tzinfo=timezone.utc),
            ),
            0,
        )
        self.assertEqual(bot.send_message.await_count, 1)
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            statuses = connection.execute(
                """
                SELECT reminder_type, status
                FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(
            statuses,
            [("day_before", "skipped"), ("last_day", "sent")],
        )

    async def test_missed_reminder_survives_restart_before_next_reminder(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 4)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-after-restart",
            paid_at=datetime(2026, 4, 1, 12, tzinfo=timezone.utc),
        )
        await private_storage.initialize_private_storage()
        bot = SimpleNamespace(send_message=AsyncMock())
        service = PrivateSubscriptionService()

        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                datetime(2026, 4, 5, 5, tzinfo=timezone.utc),
            ),
            1,
        )
        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                datetime(2026, 4, 5, 10, tzinfo=timezone.utc),
            ),
            1,
        )
        self.assertEqual(bot.send_message.await_count, 2)

    async def test_temporary_telegram_reminder_error_retries_persistently(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 4)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-retry",
            paid_at=datetime(2026, 4, 1, 12, tzinfo=timezone.utc),
        )
        retry = TelegramRetryAfter(
            method=SendMessage(chat_id=user_id, text=""),
            message="Please retry",
            retry_after=60,
        )
        bot = SimpleNamespace(
            send_message=AsyncMock(side_effect=[retry, None])
        )
        service = PrivateSubscriptionService()
        send_time = datetime(2026, 4, 4, 12, tzinfo=timezone.utc)

        self.assertEqual(
            await service.process_due_subscription_reminders(bot, send_time),
            0,
        )
        await private_storage.initialize_private_storage()
        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                send_time + timedelta(seconds=59),
            ),
            0,
        )
        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                send_time + timedelta(seconds=60),
            ),
            1,
        )
        self.assertEqual(bot.send_message.await_count, 2)
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            row = connection.execute(
                """
                SELECT status, attempts FROM private_subscription_reminders
                WHERE user_id = ? AND reminder_type = 'day_before'
                """,
                (user_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row, ("sent", 2))

    async def test_uncertain_telegram_network_failure_is_not_retried(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 4)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-network",
            paid_at=datetime(2026, 4, 1, 12, tzinfo=timezone.utc),
        )
        network_error = TelegramNetworkError(
            method=SendMessage(chat_id=user_id, text=""),
            message="Connection closed",
        )
        bot = SimpleNamespace(send_message=AsyncMock(side_effect=network_error))
        service = PrivateSubscriptionService()
        send_time = datetime(2026, 4, 4, 12, tzinfo=timezone.utc)

        self.assertEqual(
            await service.process_due_subscription_reminders(bot, send_time),
            0,
        )
        self.assertEqual(
            await PrivateSubscriptionService().process_due_subscription_reminders(
                bot,
                send_time + timedelta(minutes=1),
            ),
            0,
        )
        bot.send_message.assert_awaited_once()
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            row = connection.execute(
                """
                SELECT status, last_error FROM private_subscription_reminders
                WHERE user_id = ? AND reminder_type = 'day_before'
                """,
                (user_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row[0], "failed")
        self.assertIn("outcome unknown", row[1])

    async def test_renewal_cancels_old_pending_reminders(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 10)
        paid_at = datetime(2026, 4, 1, tzinfo=timezone.utc)
        first_order = await self._order(user_id, tariff)
        first = await private_storage.settle_star_payment(
            first_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-old",
            paid_at=paid_at,
        )
        second_order = await self._order(user_id, tariff)
        second = await private_storage.settle_star_payment(
            second_order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-new",
            paid_at=paid_at + timedelta(days=2),
        )
        self.assertTrue(first["accepted"])
        self.assertTrue(second["accepted"])
        self.assertGreater(
            datetime.fromisoformat(second["subscription"]["expires_at"]),
            datetime.fromisoformat(first["subscription"]["expires_at"]),
        )
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            statuses = connection.execute(
                """
                SELECT expires_at, status
                FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY expires_at, reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        old_statuses = [
            status
            for expires_at, status in statuses
            if expires_at == first["subscription"]["expires_at"]
        ]
        new_statuses = [
            status
            for expires_at, status in statuses
            if expires_at == second["subscription"]["expires_at"]
        ]
        self.assertEqual(old_statuses, ["canceled", "canceled"])
        self.assertEqual(new_statuses, ["pending", "pending"])

    async def test_missed_subscription_reminders_are_not_sent_late(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 4)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-missed",
            paid_at=datetime(2026, 4, 1, tzinfo=timezone.utc),
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        service = PrivateSubscriptionService()
        after_expiry = datetime(2026, 4, 6, 0, tzinfo=private_storage.MOSCOW_TZ)
        self.assertEqual(
            await service.process_due_subscription_reminders(bot, after_expiry),
            0,
        )
        bot.send_message.assert_not_awaited()
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            statuses = connection.execute(
                """
                SELECT status FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(statuses, [("skipped",), ("skipped",)])

    async def test_payment_does_not_send_reminder_before_24_hour_deadline(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Period", "Period", 70, 2)
        order = await self._order(user_id, tariff)
        paid_at = datetime(2026, 4, 3, 10, tzinfo=timezone.utc)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=70,
            payment_charge_id="reminder-created-late",
            paid_at=paid_at,
        )
        bot = SimpleNamespace(send_message=AsyncMock())
        service = PrivateSubscriptionService()
        self.assertEqual(
            await service.process_due_subscription_reminders(
                bot,
                paid_at,
            ),
            0,
        )
        bot.send_message.assert_not_awaited()
        connection = sqlite3.connect(os.environ["PROTOCOL_DB_PATH"])
        try:
            statuses = connection.execute(
                """
                SELECT status FROM private_subscription_reminders
                WHERE user_id = ? ORDER BY reminder_type
                """,
                (user_id,),
            ).fetchall()
        finally:
            connection.close()
        self.assertEqual(statuses, [("pending",), ("pending",)])

    async def test_invalid_or_failed_payment_does_not_grant_access(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Тест", "Test", 50, 5)
        order = await self._order(user_id, tariff)
        mismatch = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="USD",
            total_amount=50,
            payment_charge_id="wrong-currency",
        )
        self.assertFalse(mismatch["accepted"])
        self.assertFalse(await private_storage.has_valid_subscription(user_id))

        await private_storage.mark_star_order_failed(order["order_id"])
        rejected = await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=50,
            payment_charge_id="failed-payment",
        )
        self.assertFalse(rejected["accepted"])
        self.assertEqual(rejected["reason"], "not_pending")
        self.assertFalse(await private_storage.has_valid_subscription(user_id))

    async def test_duplicate_payment_id_cannot_extend_another_order(self):
        user_id = await self._ready_user()
        tariff = await private_storage.create_tariff("Тест", "Test", 25, 1)
        first = await self._order(user_id, tariff)
        second = await self._order(user_id, tariff)
        paid_at = datetime.now(timezone.utc)
        await private_storage.settle_star_payment(
            first["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=25,
            payment_charge_id="same-charge",
            paid_at=paid_at,
        )
        before = await private_storage.get_subscription(user_id)
        rejected = await private_storage.settle_star_payment(
            second["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=25,
            payment_charge_id="same-charge",
            paid_at=paid_at,
        )
        after = await private_storage.get_subscription(user_id)
        self.assertFalse(rejected["accepted"])
        self.assertEqual(rejected["reason"], "duplicate_payment_id")
        self.assertEqual(before["expires_at"], after["expires_at"])
        self.assertEqual(
            (await private_storage.get_star_order(second["order_id"]))["status"],
            "pending",
        )

    async def test_join_request_requires_age_and_active_paid_subscription(self):
        channel_id = -1009876543210
        request = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            from_user=SimpleNamespace(id=801),
            invite_link=None,
            approve=AsyncMock(),
            decline=AsyncMock(),
        )
        bot = SimpleNamespace(revoke_chat_invite_link=AsyncMock())
        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_join_request(request, bot)
        request.approve.assert_not_awaited()
        request.decline.assert_awaited_once()

        user_id = await self._ready_user(802)
        tariff = await private_storage.create_tariff("День", "Day", 1, 1)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=1,
            payment_charge_id="join-paid",
        )
        invite_link = "https://t.me/+join-paid"
        subscription = await private_storage.get_subscription(user_id)
        await private_storage.save_subscription_invite_link(
            user_id,
            invite_link,
            subscription["expires_at"],
        )
        allowed_request = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            from_user=SimpleNamespace(id=user_id),
            invite_link=SimpleNamespace(invite_link=invite_link),
            approve=AsyncMock(),
            decline=AsyncMock(),
        )
        with (
            patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id),
            patch(
                "service.private_subscriptions.PRIVATE_CHANNEL_ID",
                channel_id,
            ),
        ):
            await join_request.on_join_request(allowed_request, bot)
            await join_request.on_chat_member(
                SimpleNamespace(
                    chat=SimpleNamespace(id=channel_id),
                    invite_link=SimpleNamespace(invite_link=invite_link),
                    new_chat_member=SimpleNamespace(
                        status="member",
                        user=SimpleNamespace(id=user_id),
                    ),
                ),
                bot,
            )
        allowed_request.approve.assert_awaited_once()
        allowed_request.decline.assert_not_awaited()
        bot.revoke_chat_invite_link.assert_awaited_once_with(
            chat_id=channel_id,
            invite_link=invite_link,
        )
        self.assertFalse(
            await private_storage.can_use_subscription_invite_link(
                user_id,
                invite_link,
            )
        )

        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_join_request(allowed_request, bot)
        allowed_request.approve.assert_awaited_once()
        allowed_request.decline.assert_awaited_once()

    async def test_forwarded_personal_invite_is_declined_for_another_user(self):
        channel_id = -1009876543210
        owner_id = await self._ready_user(803)
        other_user_id = await self._ready_user(804)
        tariff = await private_storage.create_tariff("Месяц", "Month", 10, 30)
        order = await self._order(owner_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=owner_id,
            currency="XTR",
            total_amount=10,
            payment_charge_id="forwarded-link-paid",
        )
        subscription = await private_storage.get_subscription(owner_id)
        invite_link = "https://t.me/+owner-only"
        await private_storage.save_subscription_invite_link(
            owner_id,
            invite_link,
            subscription["expires_at"],
        )
        event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            from_user=SimpleNamespace(id=other_user_id),
            invite_link=SimpleNamespace(invite_link=invite_link),
            approve=AsyncMock(),
            decline=AsyncMock(),
        )

        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_join_request(
                event,
                SimpleNamespace(revoke_chat_invite_link=AsyncMock()),
            )

        event.approve.assert_not_awaited()
        event.decline.assert_awaited_once()

    async def test_expired_subscription_cannot_use_invite_at_deadline(self):
        channel_id = -1009876543210
        user_id = await self._ready_user(805)
        tariff = await private_storage.create_tariff("День", "Day", 1, 1)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=1,
            payment_charge_id="expired-invite-paid",
            paid_at=datetime.now(timezone.utc) - timedelta(days=2),
        )
        subscription = await private_storage.get_subscription(user_id)
        invite_link = "https://t.me/+expired-invite"
        await private_storage.save_subscription_invite_link(
            user_id,
            invite_link,
            subscription["expires_at"],
        )
        deadline = datetime.fromisoformat(subscription["expires_at"])
        self.assertFalse(
            await private_storage.can_use_subscription_invite_link(
                user_id,
                invite_link,
                now=deadline,
            )
        )
        bot = SimpleNamespace(
            ban_chat_member=AsyncMock(),
            revoke_chat_invite_link=AsyncMock(),
        )
        event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            from_user=SimpleNamespace(id=user_id),
            invite_link=SimpleNamespace(invite_link=invite_link),
            approve=AsyncMock(),
            decline=AsyncMock(),
        )

        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_join_request(event, bot)
            await join_request.on_chat_member(
                SimpleNamespace(
                    chat=SimpleNamespace(id=channel_id),
                    new_chat_member=SimpleNamespace(
                        status="member",
                        user=SimpleNamespace(id=user_id),
                    ),
                ),
                bot,
            )

        event.approve.assert_not_awaited()
        event.decline.assert_awaited_once()
        bot.ban_chat_member.assert_awaited_once_with(
            chat_id=channel_id,
            user_id=user_id,
        )

    async def test_lifetime_subscription_allows_personal_join_request(self):
        channel_id = -1009876543210
        user_id = await self._ready_user(806)
        tariff = await private_storage.create_tariff(
            "Бессрочно",
            "Lifetime",
            700,
            None,
            is_lifetime=True,
        )
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=700,
            payment_charge_id="lifetime-invite-paid",
        )
        invite_link = "https://t.me/+lifetime-owner"
        await private_storage.save_subscription_invite_link(
            user_id,
            invite_link,
            None,
        )
        event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            from_user=SimpleNamespace(id=user_id),
            invite_link=SimpleNamespace(invite_link=invite_link),
            approve=AsyncMock(),
            decline=AsyncMock(),
        )
        bot = SimpleNamespace(revoke_chat_invite_link=AsyncMock())

        with (
            patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id),
            patch(
                "service.private_subscriptions.PRIVATE_CHANNEL_ID",
                channel_id,
            ),
        ):
            await join_request.on_join_request(event, bot)

        event.approve.assert_awaited_once()
        event.decline.assert_not_awaited()
        bot.revoke_chat_invite_link.assert_awaited_once_with(
            chat_id=channel_id,
            invite_link=invite_link,
        )

    async def test_chat_member_guard_removes_bypass_and_preserves_paid_member(
        self,
    ):
        channel_id = -1009876543210
        unpaid_user_id = await self._ready_user(807)
        bot = SimpleNamespace(ban_chat_member=AsyncMock())
        unpaid_member_event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            new_chat_member=SimpleNamespace(
                status="member",
                user=SimpleNamespace(id=unpaid_user_id),
            ),
        )

        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_chat_member(unpaid_member_event, bot)

        bot.ban_chat_member.assert_awaited_once_with(
            chat_id=channel_id,
            user_id=unpaid_user_id,
        )

        lifetime_user_id = await self._ready_user(808)
        lifetime = await private_storage.create_tariff(
            "Бессрочно",
            "Lifetime",
            700,
            None,
            is_lifetime=True,
        )
        lifetime_order = await self._order(lifetime_user_id, lifetime)
        await private_storage.settle_star_payment(
            lifetime_order["order_id"],
            user_id=lifetime_user_id,
            currency="XTR",
            total_amount=700,
            payment_charge_id="lifetime-member-paid",
        )
        paid_member_event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            new_chat_member=SimpleNamespace(
                status="member",
                user=SimpleNamespace(id=lifetime_user_id),
            ),
        )
        admin_member_event = SimpleNamespace(
            chat=SimpleNamespace(id=channel_id),
            new_chat_member=SimpleNamespace(
                status="administrator",
                user=SimpleNamespace(id=809),
            ),
        )
        with patch.object(join_request, "PRIVATE_CHANNEL_ID", channel_id):
            await join_request.on_chat_member(paid_member_event, bot)
            await join_request.on_chat_member(admin_member_event, bot)

        bot.ban_chat_member.assert_awaited_once()

    async def test_expiry_worker_removes_and_persists_expired_subscription(self):
        user_id = await self._ready_user(901)
        tariff = await private_storage.create_tariff("День", "Day", 1, 1)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=1,
            payment_charge_id="expired-charge",
            paid_at=datetime.now(timezone.utc) - timedelta(days=3),
        )
        bot = SimpleNamespace(
            ban_chat_member=AsyncMock(),
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+renewed")
            ),
        )
        service = PrivateSubscriptionService(interval_seconds=1)
        channel_id = -1009988776655
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            channel_id,
        ):
            # The worker starts after the process restart and catches up from
            # the persisted expiry timestamp.
            await private_storage.initialize_private_storage()
            self.assertEqual(await service.expire_due_subscriptions(bot), 1)
            self.assertEqual(await service.expire_due_subscriptions(bot), 0)
            bot.ban_chat_member.assert_awaited_once_with(
                chat_id=channel_id,
                user_id=user_id,
            )
            subscription = await private_storage.get_subscription(user_id)
            self.assertEqual(subscription["status"], "expired")
            duplicate = await service.settle_payment(
                bot,
                order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=1,
                payment_charge_id="expired-charge",
            )
            self.assertTrue(duplicate["duplicate"])
            self.assertFalse(duplicate["access_active"])
            bot.unban_chat_member.assert_not_awaited()

            # A later successful purchase restores channel access and starts
            # a fresh period rather than extending the expired one.
            new_order = await self._order(
                user_id,
                await private_storage.get_tariff(tariff["tariff_id"]),
            )
            result = await service.settle_payment(
                bot,
                new_order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=1,
                payment_charge_id="after-expiry",
            )
            self.assertTrue(result["accepted"])
            self.assertEqual(result["invite_link"], "https://t.me/+renewed")
            self.assertEqual(
                (await private_storage.get_subscription(user_id))["status"],
                "active",
            )
            self.assertTrue(
                await private_storage.has_valid_subscription(user_id)
            )
        bot.unban_chat_member.assert_awaited_once()

    async def test_paid_event_creates_join_request_link_and_renewal_does_not_race(self):
        user_id = await self._ready_user(1002)
        tariff = await private_storage.create_tariff("Месяц", "Month", 10, 30)
        order = await self._order(user_id, tariff)
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+paid")
            ),
        )
        service = PrivateSubscriptionService(interval_seconds=1)
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            result = await service.settle_payment(
                bot,
                order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=10,
                payment_charge_id="channel-charge",
            )
        self.assertTrue(result["accepted"])
        self.assertEqual(result["invite_link"], "https://t.me/+paid")
        bot.create_chat_invite_link.assert_awaited_once()
        self.assertTrue(
            bot.create_chat_invite_link.await_args.kwargs["creates_join_request"]
        )
        bot.unban_chat_member.assert_awaited_once()
        await private_storage.initialize_private_storage()
        self.assertTrue(
            await private_storage.can_use_subscription_invite_link(
                user_id,
                result["invite_link"],
            )
        )

    async def test_channel_access_health_check_requires_usable_admin_rights(self):
        service = PrivateSubscriptionService()
        bot = SimpleNamespace(
            get_chat=AsyncMock(return_value=SimpleNamespace(type="channel")),
            get_me=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_chat_member=AsyncMock(
                return_value=SimpleNamespace(
                    status="administrator",
                    can_invite_users=True,
                    can_restrict_members=True,
                )
            ),
        )
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            await service.check_channel_access(bot)
            bot.get_chat.return_value.username = "public_channel"
            with self.assertRaises(PrivateChannelUnavailable):
                await service.check_channel_access(bot)
            bot.get_chat.return_value.username = None
            bot.get_chat_member.return_value.can_invite_users = False
            with self.assertRaises(PrivateChannelUnavailable):
                await service.check_channel_access(bot)
            bot.get_chat_member.return_value.can_invite_users = True
            bot.get_chat_member.return_value.can_restrict_members = False
            with self.assertRaises(PrivateChannelUnavailable):
                await service.check_channel_access(bot)
            bot.get_chat_member.return_value.can_restrict_members = True
            bot.get_chat_member.return_value.status = "member"
            with self.assertRaises(PrivateChannelUnavailable):
                await service.check_channel_access(bot)

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            None,
        ):
            with self.assertRaises(PrivateChannelNotConfigured):
                await service.check_channel_access(bot)

    async def test_unavailable_channel_blocks_payment_before_order_creation(self):
        user_id = await self._ready_user(1201)
        tariff = await private_storage.create_tariff("Месяц", "Month", 250, 30)
        bot = SimpleNamespace(
            send_invoice=AsyncMock(),
            get_chat=AsyncMock(return_value=SimpleNamespace(type="channel")),
            get_me=AsyncMock(return_value=SimpleNamespace(id=999)),
            get_chat_member=AsyncMock(
                return_value=SimpleNamespace(
                    status="administrator",
                    can_invite_users=False,
                    can_restrict_members=True,
                )
            ),
        )
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=user_id),
            message=SimpleNamespace(answer=AsyncMock()),
            data=f"tariff:buy:{tariff['tariff_id']}",
            bot=bot,
            answer=AsyncMock(),
        )
        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            await private_user.buy_tariff(callback)

        bot.send_invoice.assert_not_awaited()
        self.assertEqual(await private_storage.list_payment_history(), [])
        self.assertIn(
            "Не удалось открыть оплату",
            callback.message.answer.await_args.args[0],
        )

    async def test_successful_payment_journal_recovers_sqlite_failure_after_restart(
        self,
    ):
        user_id = await self._ready_user(1301)
        tariff = await private_storage.create_tariff("Месяц", "Month", 250, 30)
        order = await self._order(user_id, tariff)
        paid_at = datetime.now(timezone.utc) - timedelta(
            days=2,
            minutes=7,
            seconds=13,
        )
        event = {
            "order_id": order["order_id"],
            "user_id": user_id,
            "currency": "XTR",
            "total_amount": 250,
            "payment_charge_id": "journal-charge",
            "paid_at": paid_at,
        }
        service = PrivateSubscriptionService()
        bot = SimpleNamespace(
            unban_chat_member=AsyncMock(),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+journal")
            ),
        )

        with patch.object(
            private_storage,
            "settle_star_payment",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            with patch(
                "service.private_subscriptions.PRIVATE_CHANNEL_ID",
                -1001234567890,
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    await service.process_successful_payment(bot, **event)

        journal_path = service._payment_journal_path()
        with open(journal_path, encoding="utf-8") as journal:
            journal_entry = journal.read()
        self.assertIn(order["order_id"], journal_entry)
        self.assertIn(paid_at.isoformat(), journal_entry)
        self.assertIsNone(await private_storage.get_subscription(user_id))

        restarted_service = PrivateSubscriptionService()
        self.assertEqual(await restarted_service.replay_pending_payments(), 1)
        subscription = await private_storage.get_subscription(user_id)
        self.assertEqual(subscription["status"], "active")
        first_expiry = subscription["expires_at"]
        self.assertEqual(
            datetime.fromisoformat(first_expiry),
            paid_at.replace(microsecond=0) + timedelta(days=30),
        )
        self.assertEqual(await restarted_service.replay_pending_payments(), 0)

        with patch(
            "service.private_subscriptions.PRIVATE_CHANNEL_ID",
            -1001234567890,
        ):
            duplicate = await restarted_service.process_successful_payment(
                bot,
                **event,
            )
        self.assertTrue(duplicate["duplicate"])
        self.assertEqual(
            (await private_storage.get_subscription(user_id))["expires_at"],
            first_expiry,
        )
        with open(journal_path, encoding="utf-8") as journal:
            self.assertEqual(journal.read(), "")

    async def test_unresolved_payment_journal_entries_are_kept_for_review(self):
        service = PrivateSubscriptionService()
        bot = SimpleNamespace()
        event = {
            "order_id": "unresolved-order",
            "user_id": 1302,
            "currency": "XTR",
            "total_amount": 250,
            "payment_charge_id": "unresolved-charge",
        }
        rejected = {"accepted": False, "reason": "not_found"}

        with patch.object(
            private_storage,
            "settle_star_payment",
            new=AsyncMock(return_value=rejected),
        ):
            result = await service.process_successful_payment(bot, **event)
        self.assertFalse(result["accepted"])

        journal_path = service._payment_journal_path()
        with open(journal_path, encoding="utf-8") as journal:
            saved_event = journal.read()
        self.assertIn("unresolved-order", saved_event)
        with patch.object(
            private_storage,
            "settle_star_payment",
            side_effect=sqlite3.OperationalError("database is locked"),
        ):
            with self.assertLogs(level="ERROR"):
                self.assertEqual(await service.replay_pending_payments(), 0)
        with open(journal_path, encoding="utf-8") as journal:
            self.assertEqual(journal.read(), saved_event)

        self.assertEqual(await service.replay_pending_payments(), 0)
        with open(journal_path, encoding="utf-8") as journal:
            self.assertEqual(journal.read(), saved_event)

        with patch.object(
            private_storage,
            "settle_star_payment",
            new=AsyncMock(
                return_value={
                    "accepted": True,
                    "duplicate": True,
                }
            ),
        ):
            self.assertEqual(await service.replay_pending_payments(), 1)
        with open(journal_path, encoding="utf-8") as journal:
            self.assertEqual(journal.read(), "")

    async def test_paid_user_does_not_get_invite_action_in_tariff_menu(self):
        user_id = await self._ready_user(1401, "en")
        tariff = await private_storage.create_tariff("Month", "Month", 250, 30)
        order = await self._order(user_id, tariff)
        await private_storage.settle_star_payment(
            order["order_id"],
            user_id=user_id,
            currency="XTR",
            total_amount=250,
            payment_charge_id="menu-link-charge",
        )
        message = SimpleNamespace(answer=AsyncMock())

        await private_user._show_format(message, "en", user_id)

        keyboard = message.answer.await_args.kwargs["reply_markup"]
        callback_data = [
            button.callback_data
            for row in keyboard.inline_keyboard
            for button in row
        ]
        self.assertNotIn(
            "subscription:get_link",
            callback_data,
        )
        self.assertEqual(callback_data, [f"tariff:buy:{tariff['tariff_id']}"])

    async def test_payment_support_is_localized_and_uses_configured_contact(self):
        await self._ready_user(1501, "en")
        english_message = SimpleNamespace(
            from_user=SimpleNamespace(id=1501),
            answer=AsyncMock(),
        )
        with patch.object(
            private_user,
            "PAYMENT_SUPPORT_CONTACT",
            "@custom_support",
        ):
            await private_user.payment_support(english_message)
        self.assertEqual(
            english_message.answer.await_args.args[0],
            "For payment assistance, contact support: @custom_support",
        )

        await self._ready_user(1502, "ru")
        russian_message = SimpleNamespace(
            from_user=SimpleNamespace(id=1502),
            answer=AsyncMock(),
        )
        with patch.object(
            private_user,
            "PAYMENT_SUPPORT_CONTACT",
            "@custom_support",
        ):
            await private_user.payment_support(russian_message)
        self.assertEqual(
            russian_message.answer.await_args.args[0],
            "По вопросам оплаты обратись в поддержку: @custom_support",
        )

        unconfigured_message = SimpleNamespace(
            from_user=SimpleNamespace(id=1502),
            answer=AsyncMock(),
        )
        with patch.object(private_user, "PAYMENT_SUPPORT_CONTACT", ""):
            await private_user.payment_support(unconfigured_message)
        self.assertEqual(
            unconfigured_message.answer.await_args.args[0],
            "По вопросам оплаты обратись к администратору бота.",
        )
        self.assertNotIn(
            "pavlovfits",
            unconfigured_message.answer.await_args.args[0],
        )

    async def test_admin_payment_history_paginates(self):
        tariff = await private_storage.create_tariff("Тариф", "Plan", 1, 1)
        for index in range(21):
            user_id = 1600 + index
            await self._ready_user(user_id)
            order = await self._order(user_id, tariff)
            await private_storage.settle_star_payment(
                order["order_id"],
                user_id=user_id,
                currency="XTR",
                total_amount=1,
                payment_charge_id=f"page-charge-{index}",
            )

        first_page = await private_storage.list_payment_history(11, 0)
        second_page = await private_storage.list_payment_history(11, 10)
        self.assertEqual(len(first_page), 11)
        self.assertEqual(len(second_page), 11)
        self.assertFalse(
            {row["order_id"] for row in first_page[:10]}
            & {row["order_id"] for row in second_page[:10]}
        )
        first_subscriptions = await private_storage.list_subscriptions(11, 0)
        second_subscriptions = await private_storage.list_subscriptions(11, 10)
        self.assertEqual(len(first_subscriptions), 11)
        self.assertEqual(len(second_subscriptions), 11)
        self.assertFalse(
            {row["user_id"] for row in first_subscriptions[:10]}
            & {row["user_id"] for row in second_subscriptions[:10]}
        )
        self.assertEqual(
            private_admin_list_keyboard(
                "payments",
                1,
                True,
            ).inline_keyboard[0][0].callback_data,
            "private_admin:payments:0",
        )


if __name__ == "__main__":
    unittest.main()
