from typing import Optional

from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from config import CHANNEL_LINK, CONTACT_URL
from service.protocol_storage import PROTOCOL_NAMES, list_protocols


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
            url=CHANNEL_LINK,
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
            url=CONTACT_URL,
            icon_custom_emoji_id="5244940072473599757"
        )
    )

    kb.adjust(1)
    return kb.as_markup()


def format_protocol_price(price: Optional[int]) -> str:
    if price is None:
        return "Цена"

    return f"{price:,}".replace(",", " ") + " ₽"


async def protocols_keyboard():
    protocol_data = await list_protocols()
    prices = {
        protocol["code"]: protocol["price_rub"]
        for protocol in protocol_data
    }
    kb = InlineKeyboardBuilder()

    kb.add(
        InlineKeyboardButton(
            text=(
                f"{PROTOCOL_NAMES['back']} | "
                f"{format_protocol_price(prices.get('back'))}"
            ),
            callback_data="protocol_back",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=(
                f"{PROTOCOL_NAMES['shoulders']} | "
                f"{format_protocol_price(prices.get('shoulders'))}"
            ),
            callback_data="protocol_shoulders",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=(
                f"{PROTOCOL_NAMES['arms']} | "
                f"{format_protocol_price(prices.get('arms'))}"
            ),
            callback_data="protocol_arms",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=(
                f"{PROTOCOL_NAMES['all']} | "
                f"{format_protocol_price(prices.get('all'))}"
            ),
            callback_data="protocol_all",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text="Мои группы",
            callback_data="my_groups",
        )
    )

    kb.adjust(1)
    return kb.as_markup()


def protocol_detail_keyboard(
    protocol_code: str,
    *,
    can_pay: bool,
    already_purchased: bool = False,
):
    kb = InlineKeyboardBuilder()
    if already_purchased:
        kb.add(
            InlineKeyboardButton(
                text="📥 Получить материалы ещё раз",
                callback_data=f"protocol_redeliver:{protocol_code}",
            )
        )
    elif can_pay:
        kb.add(
            InlineKeyboardButton(
                text="Оплатить",
                callback_data=f"protocol_pay:{protocol_code}",
                style="success",
                icon_custom_emoji_id="5242609103527746759",
            )
        )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data="protocol_menu",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def purchase_reminder_keyboard(protocol_code: str):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="Приобрести протокол",
            callback_data=f"protocol_{protocol_code}",
            style="success",
            icon_custom_emoji_id="5242722640988219255",
        )
    )
    return kb.as_markup()


def payment_confirmation_keyboard(confirmation_url: str):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="Перейти к оплате",
            url=confirmation_url,
            style="success",
            icon_custom_emoji_id="5242609103527746759",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад к протоколам",
            callback_data="protocol_menu",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def group_invite_keyboard(groups: list[dict]):
    kb = InlineKeyboardBuilder()
    for group in groups:
        kb.add(
            InlineKeyboardButton(
                text=f"Вступить в группу — {group['name']}",
                url=group["invite_link"],
            )
        )
    kb.adjust(1)
    return kb.as_markup()


def admin_keyboard():
    kb = InlineKeyboardBuilder()
    for text, callback_data in (
        (PROTOCOL_NAMES["back"], "admin_protocol:back"),
        (PROTOCOL_NAMES["shoulders"], "admin_protocol:shoulders"),
        (PROTOCOL_NAMES["arms"], "admin_protocol:arms"),
        (PROTOCOL_NAMES["all"], "admin_protocol:all"),
        ("Управление гайдом", "admin_guide"),
        ("Редактирование текстов", "mt:open"),
    ):
        kb.add(
            InlineKeyboardButton(
                text=text,
                callback_data=callback_data,
            )
        )
    kb.adjust(1)
    return kb.as_markup()


def message_templates_keyboard(templates):
    kb = InlineKeyboardBuilder()
    for template in templates:
        if template["section"] == "main":
            kb.add(
                InlineKeyboardButton(
                    text=template["label"],
                    callback_data=f"mt:select:{template['template_key']}",
                )
            )
    kb.add(
        InlineKeyboardButton(
            text="Сообщения о доступе к группам",
            callback_data="mt:group",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data="admin_back",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def group_access_templates_keyboard(templates):
    kb = InlineKeyboardBuilder()
    for template in templates:
        if template["section"] == "group_access":
            kb.add(
                InlineKeyboardButton(
                    text=template["label"],
                    callback_data=f"mt:select:{template['template_key']}",
                )
            )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data="mt:main",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def message_template_editor_keyboard(
    template_key: str,
    section: str,
):
    kb = InlineKeyboardBuilder()
    for text, action in (
        ("Изменить текст", "edit"),
        ("Получить текст для редактирования", "copy"),
        ("Предпросмотр", "preview"),
        ("Восстановить стандартный текст", "restore"),
    ):
        kb.add(
            InlineKeyboardButton(
                text=text,
                callback_data=f"mt:{action}:{template_key}",
            )
        )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data=f"mt:back:{section}",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def message_template_review_keyboard(template_key: str, token: str):
    kb = InlineKeyboardBuilder()
    for text, action in (
        ("Сохранить", "save"),
        ("Редактировать повторно", "again"),
        ("Отмена", "cancel"),
    ):
        kb.add(
            InlineKeyboardButton(
                text=text,
                callback_data=f"mt:{action}:{template_key}:{token}",
            )
        )
    kb.adjust(1)
    return kb.as_markup()


def message_template_restore_keyboard(template_key: str, token: str):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="Подтвердить сброс",
            callback_data=f"mt:restore_confirm:{template_key}:{token}",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="Отмена",
            callback_data=f"mt:restore_cancel:{template_key}:{token}",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def protocol_admin_keyboard(protocol_code: str):
    kb = InlineKeyboardBuilder()
    if protocol_code != "all":
        kb.add(
            InlineKeyboardButton(
                text="📂 Загрузить / заменить материалы",
                callback_data=f"admin_protocol_upload:{protocol_code}",
            )
        )
    kb.add(
        InlineKeyboardButton(
            text="💰 Установить цену",
            callback_data=f"admin_protocol_price:{protocol_code}",
        )
    )
    preview_text = (
        "👁 Предпросмотр комплекта"
        if protocol_code == "all"
        else "👁 Предпросмотр"
    )
    kb.add(
        InlineKeyboardButton(
            text=preview_text,
            callback_data=f"admin_protocol_preview:{protocol_code}",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data="admin_back",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def protocol_upload_keyboard(protocol_code: str, upload_id: str):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="💾 Сохранить материалы",
            callback_data=(
                f"admin_protocol_save:{protocol_code}:{upload_id}"
            ),
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="❌ Отменить",
            callback_data=(
                f"admin_protocol_cancel_upload:{protocol_code}:{upload_id}"
            ),
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def protocol_price_cancel_keyboard(price_id: str):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="❌ Отменить",
            callback_data=f"admin_protocol_cancel_price:{price_id}",
        )
    )
    return kb.as_markup()


def guide_admin_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="📤 Загрузить / заменить файл",
            callback_data="admin_upload",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="◀️ Назад",
            callback_data="admin_back",
        )
    )
    kb.adjust(1)
    return kb.as_markup()


def guide_upload_cancel_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="❌ Отменить",
            callback_data="admin_upload_cancel",
        )
    )
    return kb.as_markup()


def only_subscribed_keyboard():
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="Подписаться на канал",
            url=CHANNEL_LINK,
            icon_custom_emoji_id="5242461751789757679",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="Проверить подписку",
            callback_data="check_sub"
        )
    )
    return kb.as_markup()
