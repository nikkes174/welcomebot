"""Default user-facing message templates."""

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

BACK_PRODUCT_EDITABLE_DESCRIPTION = (
    "<b>🔙 [[protocol:back]]</b>\n\n"
    "Авторский тренировочный протокол для развития широкой, мощной и "
    "рельефной спины.\n\n"
    "• Продуманная система тренировок.\n"
    "• Биомеханика и техника выполнения упражнений.\n"
    "• Прогрессия тренировочных нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию."
)
DELTS_PRODUCT_EDITABLE_DESCRIPTION = (
    "<b>🔥 [[protocol:shoulders]]</b>\n\n"
    "Авторская тренировочная программа для развития объёмных, округлых и "
    "выразительных плеч.\n\n"
    "• Акцент на развитие всех пучков дельтовидных мышц.\n"
    "• Продуманная биомеханика упражнений.\n"
    "• Системная прогрессия нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию."
)
ARMS_PRODUCT_EDITABLE_DESCRIPTION = (
    "<b>💪 [[protocol:arms]]</b>\n\n"
    "Авторский тренировочный протокол для развития объёмных и "
    "пропорциональных рук.\n\n"
    "• Акцент на развитие бицепса и трицепса.\n"
    "• Эффективная техника выполнения упражнений.\n"
    "• Продуманная прогрессия нагрузок.\n\n"
    "<b>Что входит:</b>\n\n"
    f"{PDF_EMOJI} Тренировочная программа в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию."
)
BUNDLE_PRODUCT_EDITABLE_DESCRIPTION = (
    "<b>💎 [[protocol:all]]</b>\n\n"
    "Комплексная система тренировок для развития мощного и "
    "пропорционального верха тела.\n\n"
    "<b>В комплект входят:</b>\n\n"
    "🔙 [[protocol:back]] — спина.\n\n"
    "🔥 [[protocol:shoulders]] — плечи.\n\n"
    "💪 [[protocol:arms]] — руки.\n\n"
    f"{PDF_EMOJI} Все три тренировочные программы в PDF.\n\n"
    f"{FOOD_EMOJI} Рекомендации по питанию."
)

PRODUCT_DESCRIPTION_TEMPLATES = {
    "back": BACK_PRODUCT_DESCRIPTION.replace(
        "BACK PROTOCOL",
        "[[protocol:back]]",
    ),
    "shoulders": DELTS_PRODUCT_DESCRIPTION.replace(
        "DELTS PROTOCOL",
        "[[protocol:shoulders]]",
    ),
    "arms": ARMS_PRODUCT_DESCRIPTION.replace(
        "ARMS PROTOCOL",
        "[[protocol:arms]]",
    ),
    "all": (
        BUNDLE_PRODUCT_DESCRIPTION
        .replace(
            "ПОЛНЫЙ КОМПЛЕКТ ПРОТОКОЛОВ",
            "[[protocol:all]]",
        )
        .replace("BACK PROTOCOL", "[[protocol:back]]")
        .replace("DELTS PROTOCOL", "[[protocol:shoulders]]")
        .replace("ARMS PROTOCOL", "[[protocol:arms]]")
    ),
}

PURCHASE_REMINDER_TEXT = (
    "Ты недавно выбрал протокол {product_name}, "
    "но ещё не завершил покупку.\n\n"
    "Если хочешь продолжить оформление, нажми кнопку ниже."
)

START_MESSAGE = (
    "Добро пожаловать в <b>SHURA.FITS</b> 🔥\n\n"
    "Здесь ты можешь приобрести авторские тренировочные протоколы "
    "для развития:\n\n"
    "<b>[[protocol:back]] ✌🏻</b>\n"
    "<b>[[protocol:shoulders]] 🌰</b>\n"
    '<b>[[protocol:arms]] <tg-emoji emoji-id="5204160122502263825">'
    "💪</tg-emoji></b>\n\n"
    "Это полноценные системы тренировок с продуманной методикой, "
    "биомеханикой, техникой упражнений и прогрессией нагрузок.\n\n"
    "А ещё я подготовил для тебя подарок 🎁 — бесплатный гайд лично "
    "от меня!\n\n"
    "Чтобы его получить, подпишись на мой <b>ТГ - канал.</b>\n\n"
    "Рад видеть тебя здесь! Поехали строить тело, которым будешь "
    "гордиться 🫱🏾‍🫲🏻"
)

SUBSCRIPTION_REQUEST_TEXT = (
    "Чтобы получить бесплатный гайд, подпишись на мой Telegram-канал."
)

GUIDE_UPSELL_TEXT = (
    "Теперь у тебя есть всё, чтобы сделать первый шаг 🔥\n\n"
    "Но если ты хочешь системно прогрессировать,\n"
    "а не просто тренироваться наугад, я подготовил\n"
    "для тебя авторские тренировочные протоколы.\n\n"
    "В них уже продуманы упражнения, техника выполнения,\n"
    "биомеханика и прогрессия нагрузок.\n\n"
    "[[protocol:back]] · [[protocol:shoulders]] · [[protocol:arms]]\n\n"
    "Выбирай свой протокол и начинай двигаться\n"
    "к результату!"
)

PROTOCOL_SELECTION_TEXT = "Выбери интересующий протокол."

PAYMENT_PROMPT_TEXT = (
    "Протоколы: {product_name}\n"
    "Стоимость заказа: {amount}\n\n"
    "{legal_block}\n\n"
    "Нажми кнопку ниже, чтобы перейти к оплате. Материалы будут выданы "
    "после серверного подтверждения платежа."
)
PAYMENT_PROMPT_EDITABLE_TEXT = (
    "Нажми кнопку ниже, чтобы перейти к оплате. Материалы будут выданы "
    "после серверного подтверждения платежа."
)

PAYMENT_SUCCESS_TEXT = (
    "Оплата прошла успешно!\n\n"
    "К отправке готовы {product_name}."
)
PAYMENT_SUCCESS_EDITABLE_TEXT = "Оплата прошла успешно!"
PURCHASE_REMINDER_EDITABLE_TEXT = (
    "Если хочешь продолжить оформление, нажми кнопку ниже."
)

GROUP_ACCESS_MESSAGE = (
    "Вам открыт доступ к закрытой группе участников.\n"
    "Нажмите кнопку ниже, чтобы вступить."
)
GROUP_ACCESS_EDITABLE_MESSAGE = "Нажмите кнопку ниже, чтобы вступить."
GROUP_ACCESS_NO_ENTITLEMENT_TEXT = (
    "У вас пока нет доступа к закрытым группам.\n"
    "Приобретите тренировочный протокол, чтобы получить доступ."
)
GROUP_ACCESS_NOT_CONFIGURED_TEXT = (
    "Доступ к закрытым группам пока не настроен."
)
GROUP_ACCESS_INVITE_ERROR_TEXT = (
    "Не удалось подготовить ссылку для вступления. Попробуйте позже."
)
GROUP_ACCESS_CHECK_ERROR_TEXT = (
    "Не удалось проверить доступ. Попробуйте позже."
)


MESSAGE_TEMPLATE_DEFINITIONS = {
    "start_message": {
        "label": "Стартовое сообщение",
        "default": START_MESSAGE,
        "variables": {},
        "section": "main",
    },
    "subscription_request": {
        "label": "Запрос подписки на канал",
        "default": SUBSCRIPTION_REQUEST_TEXT,
        "variables": {},
        "section": "main",
    },
    "guide_upsell": {
        "label": "Прогрев после получения гайда",
        "default": GUIDE_UPSELL_TEXT,
        "variables": {},
        "section": "main",
    },
    "protocol_selection": {
        "label": "Выбор протокола",
        "default": PROTOCOL_SELECTION_TEXT,
        "variables": {},
        "section": "main",
    },
    "product_back": {
        "label": "Описание [[protocol:back]]",
        "default": BACK_PRODUCT_EDITABLE_DESCRIPTION,
        "legacy_default": BACK_PRODUCT_DESCRIPTION,
        "variables": {
            "price": "Текущая цена протокола.",
            "group_section": "Название закрытой группы и информация о доступе.",
        },
        "section": "main",
    },
    "product_delts": {
        "label": "Описание [[protocol:shoulders]]",
        "default": DELTS_PRODUCT_EDITABLE_DESCRIPTION,
        "legacy_default": DELTS_PRODUCT_DESCRIPTION,
        "variables": {
            "price": "Текущая цена протокола.",
            "group_section": "Название закрытой группы и информация о доступе.",
        },
        "section": "main",
    },
    "product_arms": {
        "label": "Описание [[protocol:arms]]",
        "default": ARMS_PRODUCT_EDITABLE_DESCRIPTION,
        "legacy_default": ARMS_PRODUCT_DESCRIPTION,
        "variables": {
            "price": "Текущая цена протокола.",
            "group_section": "Название закрытой группы и информация о доступе.",
        },
        "section": "main",
    },
    "product_bundle": {
        "label": "Описание полного комплекта",
        "default": BUNDLE_PRODUCT_EDITABLE_DESCRIPTION,
        "legacy_default": BUNDLE_PRODUCT_DESCRIPTION,
        "variables": {
            "group_section": "Названия групп, доступных покупателю.",
            "price_section": "Динамические цены комплекта и экономия.",
        },
        "section": "main",
    },
    "payment_prompt": {
        "label": "Сообщение перед переходом к оплате",
        "default": PAYMENT_PROMPT_EDITABLE_TEXT,
        "legacy_default": PAYMENT_PROMPT_TEXT,
        "variables": {
            "product_name": "Название выбранного протокола.",
            "amount": "Сумма существующего заказа из payment_orders.",
            "legal_block": (
                "Обязательный юридический блок со ссылками из config.py."
            ),
        },
        "section": "main",
    },
    "purchase_reminder": {
        "label": "Напоминание о незавершённой покупке",
        "default": PURCHASE_REMINDER_EDITABLE_TEXT,
        "legacy_default": PURCHASE_REMINDER_TEXT,
        "variables": {
            "product_name": "Название выбранного протокола.",
        },
        "section": "main",
    },
    "payment_success": {
        "label": "Сообщение об успешной оплате",
        "default": PAYMENT_SUCCESS_EDITABLE_TEXT,
        "legacy_default": PAYMENT_SUCCESS_TEXT,
        "variables": {
            "product_name": (
                "Приобретённый протокол или список протоколов комплекта."
            ),
        },
        "section": "main",
    },
    "group_access_success": {
        "label": "Доступ к группам: ссылка на вступление",
        "default": GROUP_ACCESS_EDITABLE_MESSAGE,
        "legacy_default": GROUP_ACCESS_MESSAGE,
        "variables": {
            "group_name": (
                "Актуальное название группы или групп, доступных пользователю."
            ),
        },
        "section": "group_access",
    },
    "group_access_no_entitlement": {
        "label": "Доступ к группам: нет покупки",
        "default": GROUP_ACCESS_NO_ENTITLEMENT_TEXT,
        "variables": {},
        "section": "group_access",
    },
    "group_access_not_configured": {
        "label": "Доступ к группам: группы не настроены",
        "default": GROUP_ACCESS_NOT_CONFIGURED_TEXT,
        "variables": {},
        "section": "group_access",
    },
    "group_access_invite_error": {
        "label": "Доступ к группам: ошибка ссылки",
        "default": GROUP_ACCESS_INVITE_ERROR_TEXT,
        "variables": {},
        "section": "group_access",
    },
    "group_access_check_error": {
        "label": "Доступ к группам: ошибка проверки",
        "default": GROUP_ACCESS_CHECK_ERROR_TEXT,
        "variables": {},
        "section": "group_access",
    },
}
