from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder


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
