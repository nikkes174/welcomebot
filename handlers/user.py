from html import escape
from keyboards import (
    start_keyboard,
    only_subscribed_keyboard,
    protocols_keyboard,
)
from service.subscription import is_subscribed
from aiogram import Router, F, types
from service.file_storage import load_file
from config import CHANNEL_LINK

router = Router()


@router.message(F.text == "/start")
async def start(message: types.Message):
    user = message.from_user

    name = escape(
        f"@{user.username}" if user.username else user.first_name
    )

    text = (
        f'{name}, привет! '
        '<tg-emoji emoji-id="5309882984466228650">👋</tg-emoji>\n\n'

        'В боте ты можешь приобрести протоколы по тренировкам '
        'на твои обожаемые спину, плечи и руки '
        '<tg-emoji emoji-id="5287537811518399157">💪</tg-emoji>\n\n'

        'А также забрать подарок лично от меня.\n'
        'Чтобы получить гайд — подпишись на канал.\n\n'

        f"{CHANNEL_LINK}"
    )

    await message.answer(
        text,
        parse_mode="HTML",
        reply_markup=start_keyboard()
    )


@router.callback_query(F.data == "buy_protocol")
async def buy_protocol(callback: types.CallbackQuery):
    await callback.answer()

    await callback.message.answer(
        "Выбери для себя интересующий протокол",
        reply_markup=await protocols_keyboard()
    )


@router.callback_query(
    F.data.in_({
        "protocol_back",
        "protocol_shoulders",
        "protocol_arms",
        "protocol_all",
    })
)
async def select_protocol(callback: types.CallbackQuery):
    await callback.answer()


@router.callback_query(F.data == "get_file")
async def get_file(callback: types.CallbackQuery):
    user_id = callback.from_user.id

    # ❌ не подписан
    if not await is_subscribed(callback.bot, user_id):
        await callback.message.answer(
            "❌ Я не вижу твою подписку.\n"
            "Подпишись на канал и нажми «Подписался».\n"
            f"{CHANNEL_LINK}",
            reply_markup=only_subscribed_keyboard()
        )
        await callback.answer()
        return

    # ✅ подписан — отправляем файл
    file_data = load_file()
    if not file_data:
        await callback.message.answer("⚠️ Файл пока не загружен")
        await callback.answer()
        return

    file_id = file_data["file_id"]
    file_type = file_data["file_type"]

    if file_type == "document":
        await callback.bot.send_document(user_id, file_id)
    elif file_type == "video":
        await callback.bot.send_video(user_id, file_id)
    elif file_type == "audio":
        await callback.bot.send_audio(user_id, file_id)
    elif file_type == "photo":
        await callback.bot.send_photo(user_id, file_id)

    await callback.answer("✅")


@router.callback_query(F.data == "check_sub")
async def check_sub(callback: types.CallbackQuery):
    user_id = callback.from_user.id

    if not await is_subscribed(callback.bot, user_id):
        await callback.message.answer(
            "❌ Я всё ещё не вижу твою подписку.\n"
            "Подпишись на канал и дождись принятия заявки."
        )
        await callback.answer()
        return

    # если подписка уже есть — сразу файл
    file_data = load_file()
    if not file_data:
        await callback.message.answer("⚠️ Файл пока не загружен")
        await callback.answer()
        return

    file_id = file_data["file_id"]
    file_type = file_data["file_type"]

    if file_type == "document":
        await callback.bot.send_document(user_id, file_id)
    elif file_type == "video":
        await callback.bot.send_video(user_id, file_id)
    elif file_type == "audio":
        await callback.bot.send_audio(user_id, file_id)
    elif file_type == "photo":
        await callback.bot.send_photo(user_id, file_id)

    await callback.answer("✅")

