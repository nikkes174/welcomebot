import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommandScopeDefault, MenuButtonCommands, BotCommand

from config import BOT_TOKEN, ADMINS, CHANNEL_ID
from handlers.user import router as user_router
from handlers.admin import (
    cancel_admin_background_tasks,
    router as admin_router,
)
from handlers.join_request import router as join_router
from handlers.group_access import router as group_access_router
from service.file_storage import migrate_legacy_storage
from service.group_access import check_group_permissions
from service.message_templates import initialize_message_templates_storage
from service.protocol_storage import initialize_protocol_storage
from service.payment import payment_service
from service.scheduled_messages import scheduled_message_processor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)

async def on_startup(bot: Bot, admin_ids: list[int]):
    try:
        chat = await bot.get_chat(CHANNEL_ID)
        print("CHANNEL OK:", chat.title, chat.id)
    except Exception as e:
        print("CHANNEL ERROR:", e)
    commands = [
        BotCommand(command="start", description="Перезапуск бота"),
        BotCommand(command="admin", description="Панель админа"),
    ]

    # Команды в меню
    await bot.set_my_commands(
        commands,
        scope=BotCommandScopeDefault()
    )

    # Кнопка "Меню" слева от поля ввода
    await bot.set_chat_menu_button(
        menu_button=MenuButtonCommands()
    )



async def main():
    await asyncio.to_thread(migrate_legacy_storage)
    await initialize_protocol_storage()
    await initialize_message_templates_storage()

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())

    dp.include_router(user_router)
    dp.include_router(admin_router)
    dp.include_router(join_router)
    dp.include_router(group_access_router)
    me = await bot.get_me()
    logging.info(f"🤖 Бот запущен: @{me.username} ({me.id})")

    # 🔥 ВОТ ЗДЕСЬ
    await on_startup(bot, ADMINS)
    await check_group_permissions(bot, me.id)
    await payment_service.start(bot)
    try:
        await scheduled_message_processor.start(bot)
    except Exception:
        logging.exception("Could not start purchase reminder processor")

    try:
        allowed_updates = set(dp.resolve_used_update_types())
        allowed_updates.add("chat_join_request")
        await dp.start_polling(
            bot,
            allowed_updates=sorted(allowed_updates),
        )
    finally:
        await scheduled_message_processor.stop()
        await payment_service.stop()
        await cancel_admin_background_tasks()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
