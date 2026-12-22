"""User-facing product cards and purchase reminder copy."""

PDF_EMOJI = '<tg-emoji emoji-id="5251558986443932784">📄</tg-emoji>'
FOOD_EMOJI = '<tg-emoji emoji-id="5224224418707820283">🥗</tg-emoji>'
LOCK_EMOJI = '<tg-emoji emoji-id="5197288608620360453">🔒</tg-emoji>'
MONEY_EMOJI = '<tg-emoji emoji-id="5366223171454278937">💰</tg-emoji>'


BACK_PRODUCT_DESCRIPTION = (
    "<b>🔙 BACK PROTOCOL</b>\n\n"
    "Авторский тренировочный протокол для развития широкой, мощной и "
    "рельефной спины.\n\n"
    "• Продуманная система тренировок.\n"
    "• Биомеханика и техника выполнения упражнений.\n"
    "• Прогрессия тренировочных нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию.\n\n"
    "{group_section}"
    f"{MONEY_EMOJI} <b>Стоимость: {{price}}</b>"
)

DELTS_PRODUCT_DESCRIPTION = (
    "<b>🔥 DELTS PROTOCOL</b>\n\n"
    "Авторская тренировочная программа для развития объёмных, округлых и "
    "выразительных плеч.\n\n"
    "• Акцент на развитие всех пучков дельтовидных мышц.\n"
    "• Продуманная биомеханика упражнений.\n"
    "• Системная прогрессия нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию.\n\n"
    "{group_section}"
    f"{MONEY_EMOJI} <b>Стоимость: {{price}}</b>"
)

ARMS_PRODUCT_DESCRIPTION = (
    "<b>💪 ARMS PROTOCOL</b>\n\n"
    "Авторский тренировочный протокол для развития объёмных и "
    "пропорциональных рук.\n\n"
    "• Акцент на развитие бицепса и трицепса.\n"
    "• Эффективная техника выполнения упражнений.\n"
    "• Продуманная прогрессия нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию.\n\n"
    "{group_section}"
    f"{MONEY_EMOJI} <b>Стоимость: {{price}}</b>"
)

BUNDLE_PRODUCT_DESCRIPTION = (
    "<b>💎 ПОЛНЫЙ КОМПЛЕКТ ПРОТОКОЛОВ</b>\n\n"
    "Комплексная система тренировок для развития мощного и "
    "пропорционального верха тела.\n\n"
    "<b>В комплект входят:</b>\n\n"
    "🔙 BACK PROTOCOL — спина.\n\n"
    "🔥 DELTS PROTOCOL — плечи.\n\n"
    "💪 ARMS PROTOCOL — руки.\n\n"
    f"{PDF_EMOJI} Все три тренировочные программы в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию.\n\n"
    "{group_section}"
    "{price_section}"
)

PRODUCT_DESCRIPTION_TEMPLATES = {
    "back": BACK_PRODUCT_DESCRIPTION,
    "shoulders": DELTS_PRODUCT_DESCRIPTION,
    "arms": ARMS_PRODUCT_DESCRIPTION,
    "all": BUNDLE_PRODUCT_DESCRIPTION,
}

PURCHASE_REMINDER_TEXT = (
    "<b>Уже сделал первый шаг к результату! 💪</b>\n\n"
    "Ты недавно интересовался программой <b>{product_name}</b>, но пока не "
    "завершил покупку.\n\n"
    "Хаотичные тренировки редко приводят к желаемому результату. Именно "
    "поэтому я создал готовые тренировочные протоколы, в которых уже "
    "продуманы упражнения, техника выполнения и прогрессия нагрузок.\n\n"
    "Тебе остаётся начать действовать.\n\n"
    "Если у тебя остались вопросы — напиши мне лично, с удовольствием помогу "
    "разобраться. 🤝"
)

PURCHASE_REMINDER_CONSENT_TEXT = (
    "Хочешь получать напоминания о незавершённых покупках и предложениях?"
)
