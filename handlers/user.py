import logging
from html import escape

from aiogram import F, Router, types

from config import CHANNEL_LINK
from keyboards import (
    start_keyboard,
    only_subscribed_keyboard,
    protocols_keyboard,
    format_protocol_price,
    protocol_detail_keyboard,
    payment_confirmation_keyboard,
)
from service.payment import (
    PaymentAlreadyPurchased,
    PaymentNeedsReview,
    PaymentUnavailable,
    payment_service,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    PROTOCOL_NAMES,
    get_protocol,
    get_protocol_materials,
)
from service.file_storage import load_file
from service.subscription import is_subscribed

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
    protocol_code = callback.data.removeprefix("protocol_")
    protocol = await get_protocol(protocol_code)
    if protocol is None:
        await callback.message.answer("Этот протокол сейчас недоступен.")
        return

    owned = await payment_service.has_access(
        callback.from_user.id,
        protocol_code,
    )
    if protocol_code == "all":
        material_codes = INDIVIDUAL_PROTOCOL_CODES
    else:
        material_codes = (protocol_code,)
    materials_available = True
    for code in material_codes:
        if not await get_protocol_materials(code):
            materials_available = False
            break
    price_available = (
        type(protocol["price_rub"]) is int
        and protocol["price_rub"] > 0
    )
    price_text = (
        format_protocol_price(protocol["price_rub"])
        if price_available
        else "не установлена"
    )

    lines = [
        f"Протокол: {PROTOCOL_NAMES[protocol_code]}",
        f"Стоимость: {price_text}",
        "",
    ]
    if owned:
        lines.append(
            "Ты уже приобрёл этот протокол. "
            "Можно получить материалы ещё раз без оплаты."
        )
    elif not price_available:
        lines.append("Покупка пока недоступна: цена ещё не установлена.")
    elif not materials_available:
        lines.append(
            "Покупка пока недоступна: необходимые материалы ещё не загружены."
        )
    else:
        lines.append(
            "После успешной оплаты материалы будут выданы автоматически."
        )

    await callback.message.answer(
        "\n".join(lines),
        reply_markup=protocol_detail_keyboard(
            protocol_code,
            can_pay=price_available and materials_available and not owned,
            already_purchased=owned,
        ),
    )


@router.callback_query(F.data == "protocol_menu")
async def show_protocol_menu(callback: types.CallbackQuery):
    await callback.answer()
    await callback.message.answer(
        "Выбери для себя интересующий протокол",
        reply_markup=await protocols_keyboard(),
    )


@router.callback_query(
    F.data.in_(
        {
            "protocol_pay:back",
            "protocol_pay:shoulders",
            "protocol_pay:arms",
            "protocol_pay:all",
        }
    )
)
async def start_protocol_payment(callback: types.CallbackQuery):
    await callback.answer()
    protocol_code = callback.data.split(":", 1)[1]
    try:
        order = await payment_service.create_payment(
            callback.from_user.id,
            protocol_code,
            callback.bot,
        )
    except PaymentAlreadyPurchased:
        await callback.message.answer(
            "Этот протокол уже приобретён. Можно получить материалы ещё раз.",
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
                already_purchased=True,
            ),
        )
        return
    except PaymentUnavailable as error:
        await callback.message.answer(
            str(error),
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return
    except PaymentNeedsReview as error:
        await callback.message.answer(
            str(error),
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return
    except Exception:
        logging.exception(
            "Could not create payment for user %s / %s",
            callback.from_user.id,
            protocol_code,
        )
        await callback.message.answer(
            "Не удалось создать платёж. Попробуй позже.",
            reply_markup=protocol_detail_keyboard(
                protocol_code,
                can_pay=False,
            ),
        )
        return

    confirmation_url = order.get("confirmation_url")
    if not confirmation_url:
        await callback.message.answer(
            "Платёж создан и проверяется. Ссылка появится после ответа "
            "платёжной системы; повторное списание не создавалось."
        )
        return

    await callback.message.answer(
        f"Стоимость заказа: {format_protocol_price(order['amount_rub'])}\n\n"
        "Для оплаты через СБП нажми кнопку ниже. Материалы будут выданы "
        "после серверного подтверждения платежа.",
        reply_markup=payment_confirmation_keyboard(confirmation_url),
    )


@router.callback_query(
    F.data.in_(
        {
            "protocol_redeliver:back",
            "protocol_redeliver:shoulders",
            "protocol_redeliver:arms",
            "protocol_redeliver:all",
        }
    )
)
async def redeliver_protocol(callback: types.CallbackQuery):
    await callback.answer()
    protocol_code = callback.data.split(":", 1)[1]
    delivery = await payment_service.request_redelivery(
        callback.from_user.id,
        protocol_code,
        callback.bot,
    )
    if delivery is None:
        await callback.message.answer(
            "Покупка этого протокола не найдена.",
            reply_markup=await protocols_keyboard(),
        )
        return
    await callback.message.answer(
        "Повторно отправляю материалы приобретённого протокола."
    )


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

