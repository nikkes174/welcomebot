"""Inline keyboards for the new private-channel subscription flow."""

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


INVISIBLE_BUTTON_TEXT = "\u2063"


def language_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="🇷🇺 Русский", callback_data="language:ru"),
        InlineKeyboardButton(
            text=(
                "🏴\U000e0067\U000e0062\U000e0065\U000e006e"
                "\U000e0067\U000e007f English"
            ),
            callback_data="language:en",
        ),
    )
    return builder.as_markup()


def age_confirmation_keyboard(language: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    label = "Мне есть 18" if language == "ru" else "I'm 18 or older"
    builder.add(
        InlineKeyboardButton(
            text=label,
            callback_data="age:confirm",
            icon_custom_emoji_id="5353015915090811666",
            style="success",
        ),
        InlineKeyboardButton(
            text=INVISIBLE_BUTTON_TEXT,
            callback_data="age:secondary",
            icon_custom_emoji_id="5217877998937595307",
        ),
    )
    builder.adjust(1, 1)
    return builder.as_markup()


def tariff_keyboard(
    tariffs: list[dict],
    language: str,
    *,
    has_lifetime_subscription: bool = False,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if not has_lifetime_subscription:
        for tariff in tariffs:
            price_rub = tariff.get("price_rub")
            if price_rub is None:
                continue
            name = tariff["name_ru"] if language == "ru" else tariff["name_en"]
            if tariff.get("is_lifetime"):
                period = "Бессрочно" if language == "ru" else "Lifetime"
            else:
                period = (
                    f"{tariff['duration_days']} дн."
                    if language == "ru"
                    else f"{tariff['duration_days']} days"
                )
            button_text = f"{name} · {format_rubles(price_rub)} · {period}"
            button_text = _truncate_utf16(button_text, 64)
            custom_emoji_id = tariff.get(
                "custom_emoji_id_ru"
                if language == "ru"
                else "custom_emoji_id_en"
            )
            builder.add(
                InlineKeyboardButton(
                    text=button_text,
                    callback_data=f"tariff:buy:{tariff['tariff_id']}",
                    icon_custom_emoji_id=custom_emoji_id,
                    style="success",
                )
            )
    builder.adjust(1)
    return builder.as_markup()


def format_rubles(amount: int) -> str:
    return f"{amount:,}".replace(",", "\u202f") + " ₽"


def subscription_payment_keyboard(
    confirmation_url: str,
    language: str,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(
            text="Оплатить"
            if language == "ru"
            else "Pay on the YooKassa page",
            url=confirmation_url,
            style="success",
        )
    )
    return builder.as_markup()


def access_link_keyboard(link: str, language: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(
            text="Вступить в канал" if language == "ru" else "Join the channel",
            url=link,
            style="success",
        )
    )
    builder.adjust(1)
    return builder.as_markup()


def subscription_renewal_keyboard(language: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(
            text="Продлить подписку"
            if language == "ru"
            else "Renew subscription",
            callback_data="subscription:renew",
            style="success",
        )
    )
    return builder.as_markup()


def private_admin_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for label, callback in (
        ("Тарифы", "private_admin:tariffs"),
        ("Криптовалюта", "private_admin:crypto_currency"),
        ("Сеть криптовалюты", "private_admin:crypto_network"),
        ("Фото приветственного экрана", "private_admin:photo"),
        ("Активные подписки", "private_admin:subscriptions"),
        ("История платежей", "private_admin:payments"),
    ):
        builder.add(InlineKeyboardButton(text=label, callback_data=callback))
    builder.adjust(1)
    return builder.as_markup()


def private_admin_list_keyboard(
    section: str,
    page: int,
    has_next: bool,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    navigation = []
    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                text="◀️ Назад",
                callback_data=f"private_admin:{section}:{page - 1}",
            )
        )
    if has_next:
        navigation.append(
            InlineKeyboardButton(
                text="Дальше ▶️",
                callback_data=f"private_admin:{section}:{page + 1}",
            )
        )
    if navigation:
        builder.row(*navigation)
    builder.add(
        InlineKeyboardButton(
            text="◀️ В админку",
            callback_data="private_admin:home",
        )
    )
    return builder.as_markup()


def private_tariffs_keyboard(tariffs: list[dict]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for tariff in tariffs:
        marker = "✅" if tariff["is_active"] else "⏸"
        price = (
            format_rubles(tariff["price_rub"])
            if tariff.get("price_rub") is not None
            else "Цена не задана"
        )
        label = f"{marker} {tariff['name_ru']} · {price}"
        builder.add(
            InlineKeyboardButton(
                text=_truncate_utf16(label, 64),
                callback_data=f"private_admin:tariff:{tariff['tariff_id']}",
            )
        )
    builder.add(
        InlineKeyboardButton(
            text="➕ Создать тариф",
            callback_data="private_admin:tariff_add",
        )
    )
    builder.add(
        InlineKeyboardButton(
            text="◀️ В админку",
            callback_data="private_admin:home",
        )
    )
    builder.adjust(1)
    return builder.as_markup()


def private_tariff_editor_keyboard(tariff: dict) -> InlineKeyboardMarkup:
    tariff_id = tariff["tariff_id"]
    builder = InlineKeyboardBuilder()
    fields = (
        ("Название RU", "name_ru"),
        ("Название EN", "name_en"),
        ("Цена в ₽", "price_rub"),
        ("Цена в криптовалюте", "price_crypto"),
        ("Тип / длительность", "term"),
        ("Порядок отображения", "sort_order"),
    )
    for label, field in fields:
        builder.add(
            InlineKeyboardButton(
                text=f"Изменить: {label}",
                callback_data=f"private_admin:edit:{tariff_id}:{field}",
            )
        )
    builder.row(
        InlineKeyboardButton(
            text="⬆️",
            callback_data=f"private_admin:move:{tariff_id}:-1",
        ),
        InlineKeyboardButton(
            text="⬇️",
            callback_data=f"private_admin:move:{tariff_id}:1",
        ),
        InlineKeyboardButton(
            text="Отключить" if tariff["is_active"] else "Включить",
            callback_data=f"private_admin:toggle:{tariff_id}",
        ),
    )
    builder.add(
        InlineKeyboardButton(
            text="🗑 Удалить тариф",
            callback_data=f"private_admin:delete:{tariff_id}",
        )
    )
    builder.add(
        InlineKeyboardButton(
            text="◀️ К тарифам",
            callback_data="private_admin:tariffs",
        )
    )
    builder.adjust(1)
    return builder.as_markup()


def confirm_tariff_delete_keyboard(tariff_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(
            text="Удалить",
            callback_data=f"private_admin:delete_confirm:{tariff_id}",
            style="danger",
        )
    )
    builder.add(
        InlineKeyboardButton(
            text="Отмена",
            callback_data=f"private_admin:tariff:{tariff_id}",
        )
    )
    builder.adjust(1)
    return builder.as_markup()


def private_photo_keyboard(has_photo: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.add(
        InlineKeyboardButton(
            text="Загрузить / заменить фото",
            callback_data="private_admin:photo_upload",
        )
    )
    if has_photo:
        builder.add(
            InlineKeyboardButton(
                text="Удалить фото",
                callback_data="private_admin:photo_clear",
            )
        )
    builder.add(
        InlineKeyboardButton(
            text="◀️ В админку",
            callback_data="private_admin:home",
        )
    )
    builder.adjust(1)
    return builder.as_markup()


def _truncate_utf16(value: str, max_units: int) -> str:
    result = ""
    units = 0
    for char in value:
        char_units = len(char.encode("utf-16-le")) // 2
        if units + char_units > max_units:
            break
        result += char
        units += char_units
    return result


def payment_method_keyboard(language: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="СБП" if language == "ru" else "SBP", callback_data="method:rub")],
        [InlineKeyboardButton(text="Криптовалюта" if language == "ru" else "Cryptocurrency", callback_data="method:crypto")],
    ])


def crypto_tariff_keyboard(tariffs: list[dict], language: str, coin: str) -> InlineKeyboardMarkup:
    rows = []
    for tariff in tariffs:
        if not tariff.get("price_crypto"):
            continue
        name = tariff["name_" + language]
        period = ("Бессрочно" if language == "ru" else "Lifetime") if tariff["is_lifetime"] else f"{tariff['duration_days']} " + ("дн." if language == "ru" else "days")
        rows.append([InlineKeyboardButton(
            text=_truncate_utf16(f"{name} · {tariff['price_crypto']} {coin} · {period}", 64),
            callback_data=f"crypto:buy:{tariff['tariff_id']}", style="success",
            icon_custom_emoji_id=tariff.get("custom_emoji_id_" + language),
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def crypto_paid_keyboard(order_id: str, language: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
        text="Оплатил" if language == "ru" else "I've paid",
        callback_data=f"crypto:paid:{order_id}", style="success",
    )]])
