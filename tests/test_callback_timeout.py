"""Regression tests for callback acknowledgement and age checks."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram import types
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery

from handlers import crypto, private_user


def bad_request(message):
    return TelegramBadRequest(
        method=AnswerCallbackQuery(callback_query_id="query"), message=message
    )


def callback(data="method:crypto"):
    return SimpleNamespace(
        id="query",
        data=data,
        from_user=SimpleNamespace(id=123),
        bot=object(),
        answer=AsyncMock(),
        message=SimpleNamespace(answer=AsyncMock()),
    )


class CallbackTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_ack_is_ignored_but_other_bad_requests_propagate(self):
        query = callback()
        query.answer.side_effect = bad_request(
            "Bad Request: query is too old and response timeout expired or query ID is invalid"
        )
        self.assertFalse(await private_user._answer_callback(query))
        query.answer.side_effect = bad_request("Bad Request: message is not modified")
        with self.assertRaises(TelegramBadRequest):
            await private_user._answer_callback(query)

    async def test_unconfirmed_age_never_enters_payment_even_with_expired_query(self):
        query = callback()
        query.message = unittest.mock.MagicMock(spec=types.Message)
        query.message.answer = AsyncMock()
        query.answer.side_effect = bad_request("Bad Request: query is too old")
        with patch.object(private_user.private_storage, "get_user", AsyncMock(
            return_value={"language": "en", "age_confirmed_at": None}
        )), patch.object(crypto, "crypto_settings", AsyncMock()) as settings:
            await crypto.select_method(query)
        query.answer.assert_awaited_once()
        query.message.answer.assert_awaited_once()
        settings.assert_not_awaited()

    async def test_method_ack_precedes_payment_settings_and_occurs_once(self):
        query = callback()

        async def settings():
            query.answer.assert_awaited_once()
            return "", ""

        with patch.object(private_user.private_storage, "get_user", AsyncMock(
            return_value={"language": "ru", "age_confirmed_at": "confirmed"}
        )), patch.object(crypto, "crypto_settings", side_effect=settings):
            await crypto.select_method(query)
        query.answer.assert_awaited_once()
        query.message.answer.assert_awaited_once()

    async def test_expired_ack_does_not_stop_valid_navigation(self):
        query = callback("method:rub")
        query.answer.side_effect = bad_request("Bad Request: query ID is invalid")
        with patch.object(private_user.private_storage, "get_user", AsyncMock(
            return_value={"language": "en", "age_confirmed_at": "confirmed"}
        )), patch.object(private_user, "_show_format", AsyncMock()) as show:
            await crypto.select_method(query)
        query.answer.assert_awaited_once()
        show.assert_awaited_once_with(query.message, "en", 123)

    async def test_crypto_order_failure_uses_message_after_ack(self):
        query = callback("crypto:buy:bad")
        with patch.object(private_user.private_storage, "get_user", AsyncMock(
            return_value={"language": "en", "age_confirmed_at": "confirmed"}
        )):
            await crypto.buy_crypto(query)
        query.answer.assert_awaited_once()
        query.message.answer.assert_awaited_once()

    async def test_payment_check_ack_precedes_provider_and_is_not_repeated(self):
        query = callback("private_payment:check:order")

        async def check(*args, **kwargs):
            query.answer.assert_awaited_once()
            return {"status": "pending"}

        with patch.object(private_user.private_storage, "get_user", AsyncMock(
            return_value={"language": "en", "age_confirmed_at": "confirmed"}
        )), patch.object(private_user.private_subscription_service, "check_yookassa_payment",
                        side_effect=check):
            await private_user.check_private_payment(query)
        query.answer.assert_awaited_once()
        query.message.answer.assert_awaited_once()
