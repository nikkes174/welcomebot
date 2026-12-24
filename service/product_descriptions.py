"""Build protocol cards from editable copy and current product data."""

from html import escape

from handlers.handlers_texts import LOCK_EMOJI, MONEY_EMOJI
from service.message_templates import (
    render_editable_template_content,
    render_template,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    get_protocol_names,
)


_TEMPLATE_KEYS = {
    "back": "product_back",
    "shoulders": "product_delts",
    "arms": "product_arms",
}


def _format_amount(value: int | None) -> str:
    if type(value) is int and value > 0:
        return f"{value:,}".replace(",", " ") + " ₽"
    return "не установлена"


async def product_description(
    protocol_code: str,
    price_rub: int | None,
    group_titles: dict[str, str],
    individual_prices: dict[str, int | None] | None = None,
    *,
    content_html: str | None = None,
) -> str:
    """Render a product card with dynamic prices and configured group names."""
    values: dict[str, str] = {}
    if protocol_code == "all":
        configured_titles = [
            escape(group_titles[code], quote=True)
            for code in INDIVIDUAL_PROTOCOL_CODES
            if group_titles.get(code)
        ]
        if configured_titles:
            heading = (
                f"{LOCK_EMOJI} Доступ ко всем трём закрытым группам:"
                if len(configured_titles) == len(INDIVIDUAL_PROTOCOL_CODES)
                else f"{LOCK_EMOJI} Доступ к закрытым группам:"
            )
            values["group_section"] = (
                f"{heading}\n\n"
                + "\n".join(f"• {title}" for title in configured_titles)
            )

        prices = individual_prices or {}
        individual_values = [prices.get(code) for code in INDIVIDUAL_PROTOCOL_CODES]
        all_individual_prices = all(
            type(value) is int and value > 0
            for value in individual_values
        )
        savings = (
            sum(individual_values) - price_rub
            if all_individual_prices
            and type(price_rub) is int
            and price_rub > 0
            else None
        )
        if savings is not None and savings > 0:
            ordinary_price = f"{sum(individual_values):,}".replace(",", " ")
            savings_text = f"{savings:,}".replace(",", " ")
            values["price_section"] = (
                f"Обычная стоимость: <s>{ordinary_price} ₽</s>\n\n"
                f"{MONEY_EMOJI} <b>Стоимость комплекта: "
                f"{_format_amount(price_rub)}</b>\n\n"
                f"<b>🔥 Твоя экономия: {savings_text} ₽</b>"
            )
        else:
            values["price_section"] = (
                f"{MONEY_EMOJI} <b>Стоимость комплекта: "
                f"{_format_amount(price_rub)}</b>"
            )
        template_key = "product_bundle"
    else:
        if group_titles.get(protocol_code):
            values["group_section"] = (
                f"{LOCK_EMOJI} Доступ к закрытой группе "
                f"«{escape(group_titles[protocol_code], quote=True)}»."
            )
        values["price"] = _format_amount(price_rub)
        template_key = _TEMPLATE_KEYS[protocol_code]

    if content_html is None:
        return await render_template(template_key, values)
    protocol_names = await get_protocol_names()
    return render_editable_template_content(
        template_key,
        content_html,
        values,
        protocol_names=protocol_names,
    )
