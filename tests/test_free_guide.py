import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendDocument

import service.file_storage as file_storage
import service.free_guide as free_guide
from service.free_guide import GuideDeliveryResult, send_free_guide


class FreeGuideTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.storage_path = os.path.join(self.temp_dir.name, "storage.json")
        self.storage_patch = patch.object(
            file_storage,
            "STORAGE_FILE",
            self.storage_path,
        )
        self.legacy_patch = patch.object(
            file_storage,
            "LEGACY_STORAGE_FILE",
            os.path.join(self.temp_dir.name, "legacy.json"),
        )
        self.storage_patch.start()
        self.legacy_patch.start()

    async def asyncTearDown(self):
        self.storage_patch.stop()
        self.legacy_patch.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def _bot():
        return SimpleNamespace(
            id=123456,
            send_document=AsyncMock(),
            send_photo=AsyncMock(),
            send_video=AsyncMock(),
            send_audio=AsyncMock(),
            send_message=AsyncMock(),
        )

    async def test_guide_uses_file_id_with_the_matching_telegram_method(self):
        bot = self._bot()
        for file_type in ("document", "photo", "video", "audio"):
            file_id = f"current-bot-{file_type}-id"
            file_storage.save_file(file_id, file_type, bot_id=bot.id)
            result = await send_free_guide(bot, 987)
            self.assertIs(result, GuideDeliveryResult.SENT)
            sender = getattr(bot, f"send_{file_type}")
            sender.assert_awaited_with(
                chat_id=987,
                **{file_type: file_id},
            )
            self.assertNotIn("file_unique_id", sender.await_args.kwargs)

    async def test_legacy_storage_without_bot_id_remains_usable(self):
        with open(self.storage_path, "w", encoding="utf-8") as storage_file:
            json.dump(
                {"file_id": "legacy-file-id", "file_type": "document"},
                storage_file,
            )
        bot = self._bot()

        result = await send_free_guide(bot, 987)

        self.assertIs(result, GuideDeliveryResult.SENT)
        bot.send_document.assert_awaited_once_with(
            chat_id=987,
            document="legacy-file-id",
        )

    async def test_missing_or_malformed_guide_is_unavailable(self):
        bot = self._bot()
        self.assertIs(
            await send_free_guide(bot, 987),
            GuideDeliveryResult.UNAVAILABLE,
        )
        for invalid_data in (
            ["not", "an", "object"],
            {"file_id": "missing-type"},
            {"file_id": "unique-id", "file_type": "unsupported"},
            {"file_id": "bad-bot-id", "file_type": "document", "bot_id": "123"},
        ):
            with open(self.storage_path, "w", encoding="utf-8") as storage_file:
                json.dump(invalid_data, storage_file)
            self.assertIs(
                await send_free_guide(bot, 987),
                GuideDeliveryResult.UNAVAILABLE,
            )
        with open(self.storage_path, "wb") as storage_file:
            storage_file.write(b"\xff")
        self.assertIs(
            await send_free_guide(bot, 987),
            GuideDeliveryResult.UNAVAILABLE,
        )
        bot.send_document.assert_not_awaited()

    async def test_bot_mismatch_is_not_sent_and_notifies_admin_once(self):
        bot = self._bot()
        file_storage.save_file("wrong-bot-file", "document", bot_id=999)
        with patch.object(free_guide, "ADMINS", [8001]):
            first = await send_free_guide(bot, 987)
            second = await send_free_guide(bot, 988)

        self.assertIs(first, GuideDeliveryResult.INVALID_FILE)
        self.assertIs(second, GuideDeliveryResult.INVALID_FILE)
        bot.send_document.assert_not_awaited()
        bot.send_message.assert_awaited_once_with(
            chat_id=8001,
            text=free_guide.INVALID_GUIDE_ADMIN_TEXT,
        )

    async def test_telegram_bad_request_notifies_admin_only_once(self):
        bot = self._bot()
        file_id = "invalid-guide-id-notify-once"
        file_storage.save_file(file_id, "document", bot_id=bot.id)
        bad_request = TelegramBadRequest(
            method=SendDocument(chat_id=987, document=file_id),
            message="wrong file identifier/HTTP URL specified",
        )
        bot.send_document.side_effect = bad_request

        with patch.object(free_guide, "ADMINS", [8001, 8002]):
            first = await send_free_guide(bot, 987)
            second = await send_free_guide(bot, 988)

        self.assertIs(first, GuideDeliveryResult.INVALID_FILE)
        self.assertIs(second, GuideDeliveryResult.INVALID_FILE)
        self.assertEqual(bot.send_document.await_count, 2)
        self.assertEqual(bot.send_message.await_count, 2)
        self.assertEqual(
            [call.kwargs["chat_id"] for call in bot.send_message.await_args_list],
            [8001, 8002],
        )
        self.assertTrue(
            all(
                call.kwargs["text"] == free_guide.INVALID_GUIDE_ADMIN_TEXT
                for call in bot.send_message.await_args_list
            )
        )

    async def test_failed_replacement_keeps_the_existing_guide(self):
        file_storage.save_file("existing-guide-id", "document", bot_id=123456)
        with patch(
            "service.file_storage.os.replace",
            side_effect=OSError("simulated storage failure"),
        ):
            with self.assertRaises(OSError):
                file_storage.save_file(
                    "new-guide-id",
                    "video",
                    bot_id=123456,
                )

        self.assertEqual(
            file_storage.load_file(),
            {
                "file_id": "existing-guide-id",
                "file_type": "document",
                "bot_id": 123456,
            },
        )

    async def test_invalid_replacement_keeps_the_existing_guide(self):
        file_storage.save_file("existing-guide-id", "document", bot_id=123456)

        with self.assertRaises(ValueError):
            file_storage.save_file("", "document", bot_id=123456)
        with self.assertRaises(ValueError):
            file_storage.save_file("new-guide-id", "unsupported", bot_id=123456)

        self.assertEqual(
            file_storage.load_file(),
            {
                "file_id": "existing-guide-id",
                "file_type": "document",
                "bot_id": 123456,
            },
        )


if __name__ == "__main__":
    unittest.main()
