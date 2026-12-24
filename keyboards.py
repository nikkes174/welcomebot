from typing import Optional

from aiogram.types import InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from config import CHANNEL_LINK, CONTACT_URL
from service.protocol_storage import PROTOCOL_CODES, list_protocols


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


def _protocol_button_text(name: str, price: Optional[int]) -> str:
    text = f"{name} | {format_protocol_price(price)}"
    if len(text.encode("utf-16-le")) // 2 <= 64:
        return text
    return name


async def protocols_keyboard():
    protocol_data = await list_protocols()
    prices = {
        protocol["code"]: protocol["price_rub"]
        for protocol in protocol_data
    }
    names = {
        protocol["code"]: protocol["name"]
        for protocol in protocol_data
    }
    kb = InlineKeyboardBuilder()

    kb.add(
        InlineKeyboardButton(
            text=_protocol_button_text(
                names["back"],
                prices.get("back"),
            ),
            callback_data="protocol_back",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=_protocol_button_text(
                names["shoulders"],
                prices.get("shoulders"),
            ),
            callback_data="protocol_shoulders",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=_protocol_button_text(
                names["arms"],
                prices.get("arms"),
            ),
            callback_data="protocol_arms",
        )
    )

    kb.add(
        InlineKeyboardButton(
            text=_protocol_button_text(
                names["all"],
                prices.get("all"),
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


async def admin_keyboard():
    protocols = {
        protocol["code"]: protocol["name"]
        for protocol in await list_protocols()
    }
    kb = InlineKeyboardBuilder()
    entries = [
        (protocols[code], f"admin_protocol:{code}")
        for code in PROTOCOL_CODES
    ]
    entries.extend(
        (
            ("Управление гайдом", "admin_guide"),
            ("Редактирование текстов", "mt:open"),
        )
    )
    for text, callback_data in entries:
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
        ("Изменить", "again"),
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
    kb.add(
        InlineKeyboardButton(
            text="Изменить название",
            callback_data=f"admin_protocol_name:{protocol_code}",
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


def protocol_name_confirmation_keyboard(
    protocol_code: str,
    session_id: str,
):
    kb = InlineKeyboardBuilder()
    kb.add(
        InlineKeyboardButton(
            text="Сохранить",
            callback_data=(
                f"admin_protocol_name_save:{protocol_code}:{session_id}"
            ),
            style="success",
        )
    )
    kb.add(
        InlineKeyboardButton(
            text="Отмена",
            callback_data=(
                f"admin_protocol_name_cancel:{protocol_code}:{session_id}"
            ),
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
