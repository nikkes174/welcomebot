import asyncio
import logging
from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from config import BOT_TOKEN, ADMINS, DB_PATH
from tgbot.store import ReminderStore
from tgbot.worker import ReminderWorker
from tgbot.handlers import make_router


async def main():
    logging.basicConfig(level=logging.INFO)
    store = ReminderStore(DB_PATH)
    await store.init()
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage(), events_isolation=SimpleEventIsolation())
    dp.include_router(make_router(store, set(ADMINS)))
    task = asyncio.create_task(ReminderWorker(store, bot, ADMINS).run())
    try:
        await dp.start_polling(bot, close_bot_session=False)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
