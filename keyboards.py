from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from config import PROTOCOL_PRICES


def start_keyboard():
    kb = InlineKeyboardBuilder()

    kb.add(
        InlineKeyboardButton(
            text="Приобрести протокол",
            callback_data="buy_protocol",
            icon_custom_emoji_id="5242722640988219255",
            style="success"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text="Подписаться на канал",
            callback_data="check_sub",
            icon_custom_emoji_id="5242461751789757679"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text="Получить гайдик",
            callback_data="get_file",
            icon_custom_emoji_id="5242574971422646559"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text="Связаться лично",
            url="https://t.me/pavlovfits",
            icon_custom_emoji_id="5244940072473599757"
        )
    )

    kb.adjust(1)
    return kb.as_markup()


def format_protocol_price(protocol_key: str) -> str:
    price = PROTOCOL_PRICES.get(protocol_key)

    if price is None:
        return "Цена"

    return f"{price:,}".replace(",", " ") + " ₽"


def protocols_keyboard():
    kb = InlineKeyboardBuilder()

    kb.add(
        InlineKeyboardButton(
            text=f"Спина | {format_protocol_price('back')}",
            callback_data="protocol_back"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=f"Плечи | {format_protocol_price('shoulders')}",
            callback_data="protocol_shoulders"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=f"Руки | {format_protocol_price('arms')}",
            callback_data="protocol_arms"
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=f"Купить все | {format_protocol_price('all')}",
            callback_data="protocol_all"
        )
    )

    kb.adjust(1)
    return kb.as_markup()


def only_subscribed_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="✅ Подписался",
            callback_data="check_sub"
        )
    )
    return kb.as_markup()

def admin_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="📤 Загрузить / заменить файл",
            callback_data="admin_upload"
        )
    )
    kb.adjust(1)
    return kb.as_markup()
