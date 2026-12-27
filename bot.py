import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeDefault, MenuButtonCommands

from config import BOT_TOKEN, PRIVATE_CHANNEL_ID
from handlers.join_request import router as join_router
from handlers.private_admin import router as private_admin_router
from handlers.private_user import router as private_user_router
from service.private_storage import initialize_private_storage
from service.private_subscriptions import private_subscription_service


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


async def on_startup(bot: Bot) -> None:
    commands = [
        BotCommand(command="start", description="Выбрать язык / Start"),
        BotCommand(command="admin", description="Панель администратора"),
    ]
    await bot.set_my_commands(
        commands,
        scope=BotCommandScopeDefault(),
    )
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    if PRIVATE_CHANNEL_ID is None:
        logging.error(
            "PRIVATE_CHANNEL_ID is not configured. Payments can be received, "
            "but channel access cannot be granted or expired."
        )


async def main() -> None:
    await initialize_private_storage()
    bot = Bot(token=BOT_TOKEN)
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(private_user_router)
    dispatcher.include_router(private_admin_router)
    dispatcher.include_router(join_router)

    me = await bot.get_me()
    logging.info("Bot started: @%s (%s)", me.username, me.id)
    await on_startup(bot)
    await private_subscription_service.start(bot)

    try:
        allowed_updates = set(dispatcher.resolve_used_update_types())
        allowed_updates.add("chat_join_request")
        await dispatcher.start_polling(
            bot,
            allowed_updates=sorted(allowed_updates),
        )
    finally:
        await private_subscription_service.stop()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
