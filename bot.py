import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommandScopeDefault, MenuButtonCommands, BotCommand

from config import BOT_TOKEN, ADMINS, CHANNEL_ID
from handlers.user import router as user_router
from handlers.admin import router as admin_router
from handlers.join_request import router as join_router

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

    # Уведомление админам
    for admin_id in admin_ids:
        try:
            await bot.send_message(admin_id, "🚀 Бот запущен")
        except Exception:
            pass

async def main():
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())

    dp.include_router(user_router)
    dp.include_router(admin_router)
    dp.include_router(join_router)
    me = await bot.get_me()
    logging.info(f"🤖 Бот запущен: @{me.username} ({me.id})")

    # 🔥 ВОТ ЗДЕСЬ
    await on_startup(bot, ADMINS)

    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
