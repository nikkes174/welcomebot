import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from tgbot.handlers import AdminOnly


def message(uid, chat_type):
    return SimpleNamespace(from_user=SimpleNamespace(id=uid), chat=SimpleNamespace(type=chat_type))


def callback(uid, chat_type):
    return SimpleNamespace(from_user=SimpleNamespace(id=uid),
                           message=message(uid, chat_type) if chat_type else None,
                           answer=AsyncMock())


class AdminOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_admin_private_messages_reach_handler(self):
        guard = AdminOnly({42})
        handler = AsyncMock(return_value='ok')
        self.assertEqual(await guard(handler, message(42, 'private'), {}), 'ok')
        handler.reset_mock()
        await guard(handler, message(7, 'private'), {})
        await guard(handler, message(42, 'group'), {})
        handler.assert_not_awaited()

    async def test_callbacks_are_guarded_even_without_chat(self):
        guard = AdminOnly({42})
        handler = AsyncMock()
        for event in (callback(7, 'private'), callback(42, 'group'), callback(42, None)):
            await guard(handler, event, {})
            event.answer.assert_awaited_once()
        handler.assert_not_awaited()
        await guard(handler, callback(42, 'private'), {})
        handler.assert_awaited_once()
