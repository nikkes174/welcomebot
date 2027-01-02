import asyncio
import logging
from contextlib import asynccontextmanager

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from aiogram.types import BotCommand, BotCommandScopeDefault, MenuButtonCommands

from config import ADMINS, BOT_TOKEN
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


async def journal_payment_updates(updates):
    """Persist successful payments before polling can confirm their updates."""
    async for update in updates:
        message = update.message
        if message and message.successful_payment and message.from_user:
            payment = message.successful_payment
            while True:
                try:
                    await private_subscription_service.record_successful_payment(
                        payment.invoice_payload,
                        user_id=message.from_user.id,
                        currency=payment.currency,
                        total_amount=payment.total_amount,
                        payment_charge_id=payment.telegram_payment_charge_id,
                        paid_at=message.date,
                    )
                    break
                except Exception:
                    logging.exception("Could not journal payment update %s", update.update_id)
                    await asyncio.sleep(5)
        yield update


class PaymentDispatcher(Dispatcher):
    @classmethod
    async def _listen_updates(cls, *args, **kwargs):
        async for update in journal_payment_updates(super()._listen_updates(*args, **kwargs)):
            yield update


class AdminEventIsolation(SimpleEventIsolation):
    @asynccontextmanager
    async def lock(self, key, **kwargs):
        if key.user_id in ADMINS:
            async with super().lock(key, **kwargs):
                yield
        else:
            yield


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
    dispatcher = PaymentDispatcher(
        storage=MemoryStorage(), events_isolation=AdminEventIsolation()
    )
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
            handle_as_tasks=True,
        )
    finally:
        await crypto_worker.stop()
        await private_subscription_service.stop()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
