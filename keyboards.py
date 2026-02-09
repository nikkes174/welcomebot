from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder


def start_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="📲 Проконсультироваться лично",
            url="https://t.me/pavlovfits"
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="✅ Подписался",
            callback_data="check_sub"
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="🎁Получить гайд",
            callback_data="get_file"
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
