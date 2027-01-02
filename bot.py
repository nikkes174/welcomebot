import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand, BotCommandScopeDefault, MenuButtonCommands

from config import BOT_TOKEN
from service.crypto_worker import crypto_worker
from handlers.join_request import router as join_router
from handlers.crypto import router as crypto_router
from handlers.private_admin import router as private_admin_router
from handlers.private_user import router as private_user_router
from service.private_storage import initialize_private_storage
from service.private_subscriptions import (
    PrivateChannelUnavailable,
    private_subscription_service,
)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)


async def on_startup(bot: Bot) -> None:
    commands = [
        BotCommand(command="start", description="Выбрать язык / Start"),
        BotCommand(command="admin", description="Панель администратора"),
        BotCommand(
            command="paysupport",
            description="Поддержка оплаты / Payment support",
        ),
    ]
    await bot.set_my_commands(
        commands,
        scope=BotCommandScopeDefault(),
    )
    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    try:
        await private_subscription_service.check_channel_access(bot)
    except PrivateChannelUnavailable:
        logging.error(
            "Private channel access is unavailable; subscription payments "
            "will be "
            "blocked until channel configuration and bot rights are fixed."
        )
    else:
        logging.info("Private channel availability and bot rights verified.")


async def main() -> None:
    await initialize_private_storage()
    bot = Bot(token=BOT_TOKEN)
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(private_user_router)
    dispatcher.include_router(private_admin_router)
    dispatcher.include_router(join_router)
    dispatcher.include_router(crypto_router)

    me = await bot.get_me()
    logging.info("Bot started: @%s (%s)", me.username, me.id)
    await on_startup(bot)
    try:
        recovered = await private_subscription_service.replay_pending_payments()
        if recovered:
            logging.info("Recovered %s pending payment event(s).", recovered)
    except Exception:
        logging.exception("Could not replay pending payment events at startup")
    await private_subscription_service.start(bot)
    await crypto_worker.start(bot)

    try:
        allowed_updates = set(dispatcher.resolve_used_update_types())
        allowed_updates.update({"chat_join_request", "chat_member"})
        await dispatcher.start_polling(
            bot,
            allowed_updates=sorted(allowed_updates),
            # With task-per-update polling, getUpdates may acknowledge the
            # payment before the handler has fsynced its recovery journal.
            handle_as_tasks=False,
        )
    finally:
        await crypto_worker.stop()
        await private_subscription_service.stop()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
