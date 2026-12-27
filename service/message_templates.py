"""Persistent, validated user-facing message templates."""

import asyncio
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser
from string import Formatter
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

from config import (
    OFFER_URL,
    PERSONAL_DATA_CONSENT_URL,
    PRIVACY_POLICY_URL,
    PROTOCOL_DB_PATH,
)
from aiogram.utils.text_decorations import HtmlDecoration
from handlers.handlers_texts import (
    MESSAGE_TEMPLATE_DEFINITIONS,
    MONEY_EMOJI,
)
from service.protocol_storage import get_protocol_names


logger = logging.getLogger(__name__)
MAX_TEMPLATE_LENGTH = 4096
HTML_VARIABLES = frozenset(
    {"group_section", "price_section", "legal_block"}
)
_ALLOWED_TAGS = frozenset(
    {
        "a",
        "blockquote",
        "b",
        "code",
        "i",
        "pre",
        "s",
        "tg-emoji",
        "tg-spoiler",
        "u",
    }
)
_TEMPLATE_VARIABLE_IN_ATTRIBUTE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")
_PROTOCOL_REFERENCE_PATTERN = re.compile(
    r"\[\[protocol:(back|shoulders|arms|all)\]\]"
)
_LEGACY_PROTOCOL_NAMES = {
    "back": "BACK PROTOCOL",
    "shoulders": "DELTS PROTOCOL",
    "arms": "ARMS PROTOCOL",
    "all": "Купить всё",
}


class _SafeHtmlDecoration(HtmlDecoration):
    def link(self, value: str, link: str) -> str:
        return f'<a href="{escape(link, quote=True)}">{value}</a>'


def _transform_html_text(
    content_html: str,
    transform: Callable[[str], str],
) -> str:
    """Transform visible HTML text while preserving tags and attributes."""
    parts: list[str] = []
    segment_start = 0
    in_tag = False
    quote: str | None = None

    for index, character in enumerate(content_html):
        if not in_tag:
            if character == "<":
                parts.append(transform(content_html[segment_start:index]))
                segment_start = index
                in_tag = True
            continue

        if quote is not None:
            if character == quote:
                quote = None
        elif character in {"'", '"'}:
            quote = character
        elif character == ">":
            parts.append(content_html[segment_start:index + 1])
            segment_start = index + 1
            in_tag = False

    parts.append(transform(content_html[segment_start:]))
    return "".join(parts)


def _protocol_name_aliases(
    protocol_names: Mapping[str, str] | None,
) -> dict[str, str]:
    aliases: dict[str, str] = {}
    ambiguous: set[str] = set()
    candidates = list(_LEGACY_PROTOCOL_NAMES.items())
    if protocol_names is not None:
        candidates.extend(protocol_names.items())

    for code, name in candidates:
        if code not in _LEGACY_PROTOCOL_NAMES or not isinstance(name, str):
            continue
        for alias in {name, escape(name, quote=False)}:
            if not alias:
                continue
            existing = aliases.get(alias)
            if existing is not None and existing != code:
                ambiguous.add(alias)
            else:
                aliases[alias] = code

    return {
        alias: code
        for alias, code in aliases.items()
        if alias not in ambiguous
    }


def _replace_text_outside_protocol_references(
    text: str,
    transform: Callable[[str], str],
) -> str:
    parts: list[str] = []
    segment_start = 0
    for match in _PROTOCOL_REFERENCE_PATTERN.finditer(text):
        parts.append(transform(text[segment_start:match.start()]))
        parts.append(match.group(0))
        segment_start = match.end()
    parts.append(transform(text[segment_start:]))
    return "".join(parts)


def canonicalize_protocol_name_references(
    content_html: str,
    protocol_names: Mapping[str, str] | None = None,
) -> str:
    """Replace recognized product names without touching internal references."""
    aliases = _protocol_name_aliases(protocol_names)
    if not aliases:
        return content_html
    pattern = re.compile(
        "|".join(
            rf"(?<!\w){re.escape(alias)}(?!\w)"
            for alias in sorted(aliases, key=len, reverse=True)
        )
    )

    def replace_aliases(text: str) -> str:
        return pattern.sub(
            lambda match: f"[[protocol:{aliases[match.group(0)]}]]",
            text,
        )

    return _transform_html_text(
        content_html,
        lambda text: _replace_text_outside_protocol_references(
            text,
            replace_aliases,
        ),
    )


def resolve_protocol_name_references(
    content_html: str,
    protocol_names: Mapping[str, str] | None = None,
    *,
    html_context: bool = True,
) -> str:
    """Render stable product-code references with current SQLite names."""
    names = dict(_LEGACY_PROTOCOL_NAMES)
    if protocol_names is not None:
        names.update(protocol_names)

    def replace_text(text: str) -> str:
        return _PROTOCOL_REFERENCE_PATTERN.sub(
            lambda match: (
                escape(names[match.group(1)], quote=False)
                if html_context
                else names[match.group(1)]
            ),
            text,
        )

    return _transform_html_text(content_html, replace_text)


def _database_path() -> str:
    return os.path.abspath(os.getenv("PROTOCOL_DB_PATH", PROTOCOL_DB_PATH))


def _timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def _with_connection(operation):
    database_path = _database_path()
    os.makedirs(os.path.dirname(database_path), exist_ok=True)
    connection = sqlite3.connect(
        database_path,
        timeout=30,
        isolation_level=None,
    )
    connection.row_factory = sqlite3.Row
    try:
        return operation(connection)
    finally:
        connection.close()


class _HTMLTemplateValidator(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]):
        if tag not in _ALLOWED_TAGS:
            raise ValueError(f"Неподдерживаемый HTML-тег: <{tag}>.")

        attributes = dict(attrs)
        if len(attributes) != len(attrs):
            raise ValueError(f"Повторный атрибут в теге <{tag}>.")
        if any(
            value and _TEMPLATE_VARIABLE_IN_ATTRIBUTE.search(value)
            for _, value in attrs
        ):
            raise ValueError(
                "Переменные должны находиться в видимом тексте, "
                "а не в HTML-атрибутах."
            )

        if tag == "a":
            if set(attributes) != {"href"} or not attributes["href"]:
                raise ValueError("Для ссылки требуется единственный атрибут href.")
            if urlsplit(attributes["href"]).scheme.lower() not in {
                "http",
                "https",
                "mailto",
                "tel",
                "tg",
            }:
                raise ValueError("В ссылке используется недопустимая схема.")
        elif tag == "tg-emoji":
            emoji_id = attributes.get("emoji-id")
            if (
                set(attributes) != {"emoji-id"}
                or emoji_id is None
                or not re.fullmatch(r"[0-9]+", emoji_id)
            ):
                raise ValueError(
                    "Для Premium-эмодзи требуется корректный emoji-id."
                )
        elif tag == "blockquote":
            if attributes not in ({}, {"expandable": None}):
                raise ValueError(
                    "Для цитаты доступен только атрибут expandable."
                )
        elif tag == "code":
            if attributes:
                class_name = attributes.get("class")
                if (
                    set(attributes) != {"class"}
                    or class_name is None
                    or not re.fullmatch(r"language-[a-zA-Z0-9_+-]+", class_name)
                ):
                    raise ValueError(
                        "Для моноширинного текста недопустимы атрибуты."
                    )
        elif attributes:
            raise ValueError(f"У тега <{tag}> нет допустимых атрибутов.")

        self.stack.append(tag)

    def handle_data(self, data: str) -> None:
        self.text_parts.append(data)

    def handle_endtag(self, tag: str):
        if not self.stack or self.stack[-1] != tag:
            raise ValueError(f"Нарушена вложенность HTML-тега </{tag}>.")
        self.stack.pop()

    def handle_startendtag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ):
        raise ValueError(f"Самозакрывающийся тег <{tag}/> не поддерживается.")

    def finish(self) -> None:
        self.close()
        if self.stack:
            raise ValueError(
                f"Не закрыт HTML-тег <{self.stack[-1]}>."
            )


def _definition(template_key: str) -> dict[str, Any]:
    definition = MESSAGE_TEMPLATE_DEFINITIONS.get(template_key)
    if definition is None:
        raise ValueError("Неизвестный шаблон сообщения.")
    return definition


def _validate_html(content_html: str) -> int:
    parser = _HTMLTemplateValidator()
    try:
        parser.feed(content_html)
        parser.finish()
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("Не удалось разобрать HTML-разметку.") from error
    visible_text = "".join(parser.text_parts)
    return len(visible_text.encode("utf-16-le")) // 2


def validate_template(template_key: str, content_html: str) -> set[str]:
    definition = _definition(template_key)
    if not isinstance(content_html, str) or not content_html.strip():
        raise ValueError("Текст шаблона не должен быть пустым.")
    if len(content_html) > MAX_TEMPLATE_LENGTH:
        raise ValueError(
            f"Текст шаблона не должен превышать {MAX_TEMPLATE_LENGTH} символов."
        )

    allowed_variables = definition["variables"]
    found_variables: set[str] = set()
    try:
        parsed_fields = Formatter().parse(content_html)
        for _, field_name, format_spec, conversion in parsed_fields:
            if field_name is None:
                continue
            if (
                not field_name
                or field_name not in allowed_variables
                or "." in field_name
                or "[" in field_name
                or "]" in field_name
            ):
                raise ValueError(
                    f"Неизвестная переменная {{{field_name}}}."
                )
            if format_spec or conversion:
                raise ValueError(
                    f"Для переменной {{{field_name}}} нельзя задавать "
                    "формат или преобразование."
                )
            found_variables.add(field_name)
    except ValueError:
        raise
    except (IndexError, KeyError) as error:
        raise ValueError("Некорректные фигурные скобки в шаблоне.") from error

    if _validate_html(content_html) > MAX_TEMPLATE_LENGTH:
        raise ValueError(
            "Исходный текст превышает лимит Telegram после разбора HTML."
        )
    return found_variables


def validate_editable_template(
    template_key: str,
    content_html: str,
    *,
    protocol_names: Mapping[str, str] | None = None,
) -> None:
    """Validate the part admins edit, without allowing runtime placeholders."""
    if not isinstance(content_html, str):
        raise ValueError("Текст не должен быть пустым.")
    content_to_validate = canonicalize_protocol_name_references(
        content_html,
        protocol_names,
    )
    try:
        parsed_fields = Formatter().parse(content_to_validate)
        has_fields = any(
            field_name is not None
            for _, field_name, _, _ in parsed_fields
        )
    except (IndexError, KeyError, ValueError) as error:
        raise ValueError(
            "Отправь обычный текст без фигурных скобок."
        ) from error
    if has_fields:
        raise ValueError("Отправь только редактируемую часть сообщения.")
    validate_template(template_key, content_to_validate)


def _editable_content_from_legacy(
    template_key: str,
    content_html: str,
) -> str:
    definition = _definition(template_key)
    if content_html == definition.get("legacy_default"):
        return definition["default"]

    editable = content_html
    for variable in definition["variables"]:
        editable = editable.replace(f"{{{variable}}}", "")

    cleaned_lines = [line.rstrip() for line in editable.splitlines()]
    editable = "\n".join(cleaned_lines)
    editable = re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+", "\n\n", editable)
    return editable.strip()


def message_to_html(message: Any) -> str:
    """Convert Telegram text entities to HTML, preserving UTF-16 offsets."""
    text = getattr(message, "text", None)
    if not isinstance(text, str):
        raise ValueError("Отправь новое содержимое обычным текстовым сообщением.")

    entities = getattr(message, "entities", None)
    if entities:
        return _SafeHtmlDecoration().unparse(text, entities)

    html_text = getattr(message, "html_text", None)
    if isinstance(html_text, str):
        return html_text

    # Lightweight test doubles and pre-3.25 Message objects may not expose
    # html_text. Keep plain text safe rather than treating it as trusted HTML.
    return escape(text, quote=False)


def legal_notice_html() -> str:
    return (
        'Нажимая кнопку „Перейти к оплате“, вы принимаете условия '
        f'<a href="{escape(OFFER_URL, quote=True)}">публичной оферты</a> '
        "и подтверждаете, что ознакомились с "
        f'<a href="{escape(PERSONAL_DATA_CONSENT_URL, quote=True)}">'
        "уведомлением об обработке персональных данных в Telegram</a> "
        "и "
        f'<a href="{escape(PRIVACY_POLICY_URL, quote=True)}">'
        "политикой конфиденциальности и обработки персональных данных</a>."
    )


async def initialize_message_templates_storage() -> None:
    for template_key, definition in MESSAGE_TEMPLATE_DEFINITIONS.items():
        validate_editable_template(template_key, definition["default"])

    def operation(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS message_templates (
                template_key TEXT PRIMARY KEY,
                content_html TEXT NOT NULL,
                editable_content_html TEXT,
                updated_at TEXT NOT NULL,
                updated_by INTEGER
            )
            """
        )
        columns = {
            row["name"]
            for row in connection.execute(
                "PRAGMA table_info(message_templates)"
            ).fetchall()
        }
        if "editable_content_html" not in columns:
            connection.execute(
                "ALTER TABLE message_templates "
                "ADD COLUMN editable_content_html TEXT"
            )
        connection.execute("BEGIN IMMEDIATE")
        try:
            now = _timestamp()
            for template_key, definition in MESSAGE_TEMPLATE_DEFINITIONS.items():
                connection.execute(
                    """
                    INSERT OR IGNORE INTO message_templates (
                        template_key, content_html, editable_content_html,
                        updated_at, updated_by
                    )
                    VALUES (?, ?, ?, ?, NULL)
                    """,
                    (
                        template_key,
                        definition["default"],
                        definition["default"],
                        now,
                    ),
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise

    await asyncio.to_thread(_with_connection, operation)


def _row_to_template(row: sqlite3.Row | None, template_key: str) -> dict[str, Any]:
    definition = _definition(template_key)
    if row is None:
        return {
            "template_key": template_key,
            "content_html": definition["default"],
            "updated_at": None,
            "updated_by": None,
            "is_custom": False,
            "has_legacy_content": False,
            "legacy_content_html": None,
        }

    row_columns = set(row.keys())
    legacy_content_html = row["content_html"]
    stored_editable = (
        row["editable_content_html"]
        if "editable_content_html" in row_columns
        else None
    )
    has_legacy_content = stored_editable is None
    content_html = (
        _editable_content_from_legacy(template_key, legacy_content_html)
        if has_legacy_content
        else stored_editable
    )
    try:
        validate_editable_template(template_key, content_html)
    except ValueError:
        logger.warning(
            "Ignoring invalid saved message template %s",
            template_key,
        )
        content_html = definition["default"]
        return {
            "template_key": template_key,
            "content_html": content_html,
            "updated_at": None,
            "updated_by": None,
            "is_custom": False,
            "has_legacy_content": False,
            "legacy_content_html": None,
        }

    return {
        "template_key": template_key,
        "content_html": content_html,
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
        "is_custom": content_html != definition["default"],
        "has_legacy_content": has_legacy_content,
        "legacy_content_html": (
            legacy_content_html if has_legacy_content else None
        ),
    }


def _resolve_template_metadata(
    template: dict[str, Any],
    protocol_names: Mapping[str, str],
) -> dict[str, Any]:
    result = dict(template)
    template_key = result["template_key"]
    definition = _definition(template_key)
    canonical_content = canonicalize_protocol_name_references(
        result["content_html"],
        protocol_names,
    )
    result["content_html"] = resolve_protocol_name_references(
        canonical_content,
        protocol_names,
    )
    result["is_custom"] = canonical_content != definition["default"]

    for key in ("label", "default", "legacy_default"):
        value = result.get(key)
        if isinstance(value, str):
            result[key] = resolve_protocol_name_references(
                canonicalize_protocol_name_references(
                    value,
                    protocol_names,
                ),
                protocol_names,
                html_context=key != "label",
            )
    return result


async def _get_template_info(template_key: str) -> dict[str, Any]:
    _definition(template_key)

    def operation(connection: sqlite3.Connection):
        row = connection.execute(
            """
            SELECT template_key, content_html, editable_content_html,
                   updated_at, updated_by
            FROM message_templates
            WHERE template_key = ?
            """,
            (template_key,),
        ).fetchone()
        return _row_to_template(row, template_key)

    try:
        info = await asyncio.to_thread(_with_connection, operation)
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error).lower():
            raise
        return _row_to_template(None, template_key)
    return info


async def get_template_info(template_key: str) -> dict[str, Any]:
    return _resolve_template_metadata(
        await _get_template_info(template_key),
        await get_protocol_names(),
    )


async def get_template(template_key: str) -> str:
    info = await _get_template_info(template_key)
    return canonicalize_protocol_name_references(
        info["content_html"],
        await get_protocol_names(),
    )


async def list_templates() -> list[dict[str, Any]]:
    def operation(connection: sqlite3.Connection):
        rows = connection.execute(
            """
            SELECT template_key, content_html, editable_content_html,
                   updated_at, updated_by
            FROM message_templates
            """
        ).fetchall()
        rows_by_key = {row["template_key"]: row for row in rows}
        return [
            {
                **definition,
                **_row_to_template(
                    rows_by_key.get(template_key),
                    template_key,
                ),
            }
            for template_key, definition in MESSAGE_TEMPLATE_DEFINITIONS.items()
        ]

    try:
        templates = await asyncio.to_thread(_with_connection, operation)
    except sqlite3.OperationalError as error:
        if "no such table" not in str(error).lower():
            raise
        templates = [
            {
                **definition,
                **_row_to_template(None, template_key),
            }
            for template_key, definition in MESSAGE_TEMPLATE_DEFINITIONS.items()
        ]
    protocol_names = await get_protocol_names()
    return [
        _resolve_template_metadata(template, protocol_names)
        for template in templates
    ]


async def save_template(
    template_key: str,
    content_html: str,
    updated_by: int,
) -> dict[str, Any]:
    if type(updated_by) is not int or updated_by <= 0:
        raise ValueError("Некорректный Telegram ID администратора.")
    protocol_names = await get_protocol_names()
    validate_editable_template(
        template_key,
        content_html,
        protocol_names=protocol_names,
    )
    content_html = canonicalize_protocol_name_references(
        content_html,
        protocol_names,
    )

    def operation(connection: sqlite3.Connection) -> dict[str, Any]:
        connection.execute("BEGIN IMMEDIATE")
        try:
            connection.execute(
                """
                INSERT INTO message_templates (
                    template_key, content_html, editable_content_html,
                    updated_at, updated_by
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(template_key) DO UPDATE SET
                    editable_content_html = excluded.editable_content_html,
                    updated_at = excluded.updated_at,
                    updated_by = excluded.updated_by
                """,
                (
                    template_key,
                    _definition(template_key)["default"],
                    content_html,
                    _timestamp(),
                    updated_by,
                ),
            )
            row = connection.execute(
                """
                SELECT template_key, content_html, editable_content_html,
                       updated_at, updated_by
                FROM message_templates
                WHERE template_key = ?
                """,
                (template_key,),
            ).fetchone()
            connection.commit()
            return _row_to_template(row, template_key)
        except Exception:
            connection.rollback()
            raise

    info = await asyncio.to_thread(_with_connection, operation)
    return _resolve_template_metadata(info, await get_protocol_names())


async def restore_default_template(
    template_key: str,
    updated_by: int,
) -> dict[str, Any]:
    definition = _definition(template_key)
    return await save_template(
        template_key,
        definition["default"],
        updated_by,
    )


def sample_template_values(template_key: str) -> dict[str, str]:
    definition = _definition(template_key)
    samples = {
        "price": "1 590 ₽",
        "group_section": (
            "🔒 Доступ к закрытой группе «BACK Club».\n\n"
        ),
        "price_section": (
            "Обычная стоимость: <s>3 000 ₽</s>\n\n"
            "💰 <b>Стоимость комплекта: 2 500 ₽</b>\n\n"
            "<b>🔥 Твоя экономия: 500 ₽</b>"
        ),
        "product_name": "Название протокола",
        "amount": "1 590 ₽",
        "group_name": "Название группы",
        "legal_block": legal_notice_html(),
    }
    return {
        name: samples[name]
        for name in definition["variables"]
    }


def render_template_content(
    template_key: str,
    content_html: str,
    values: Mapping[str, object] | None = None,
    *,
    protocol_names: Mapping[str, str] | None = None,
) -> str:
    found_variables = validate_template(template_key, content_html)
    template_html = resolve_protocol_name_references(
        canonicalize_protocol_name_references(
            content_html,
            protocol_names,
        ),
        protocol_names,
    )
    definition = _definition(template_key)
    values = dict(values or {})
    unexpected = set(values) - set(definition["variables"])
    if unexpected:
        raise ValueError(
            f"Переменная не поддерживается шаблоном: "
            f"{', '.join(sorted(unexpected))}."
        )
    missing = found_variables - set(values)
    if missing:
        raise ValueError(
            f"Не передано значение переменной: "
            f"{', '.join(sorted(missing))}."
        )

    escaped_values = {
        name: (
            str(value)
            if name in HTML_VARIABLES
            else escape(str(value), quote=True)
        )
        for name, value in values.items()
    }
    try:
        rendered = template_html.format_map(escaped_values)
    except (KeyError, ValueError) as error:
        raise ValueError("Не удалось подставить данные в шаблон.") from error
    visible_length = _validate_html(rendered)
    if visible_length > MAX_TEMPLATE_LENGTH:
        raise ValueError(
            "После подстановки данных сообщение превышает лимит Telegram."
        )
    return rendered


def render_editable_template_content(
    template_key: str,
    content_html: str,
    values: Mapping[str, object] | None = None,
    *,
    protocol_names: Mapping[str, str] | None = None,
) -> str:
    content_html = canonicalize_protocol_name_references(
        content_html,
        protocol_names,
    )
    validate_editable_template(
        template_key,
        content_html,
        protocol_names=protocol_names,
    )
    content_html = resolve_protocol_name_references(
        content_html,
        protocol_names,
    )
    definition = _definition(template_key)
    values = dict(values or {})
    unexpected = set(values) - set(definition["variables"])
    if unexpected:
        raise ValueError(
            "Не удалось подготовить сообщение."
        )

    body = content_html.strip()
    rendered_values = {
        name: escape(str(value), quote=True)
        for name, value in values.items()
        if value is not None
    }
    blocks: list[str] = []

    if template_key in {
        "product_back",
        "product_delts",
        "product_arms",
    }:
        group_section = values.get("group_section")
        if group_section:
            blocks.append(str(group_section).strip())
        if values.get("price") is not None:
            blocks.append(
                f"{MONEY_EMOJI} <b>Стоимость: "
                f"{escape(str(values['price']), quote=True)}</b>"
            )
    elif template_key == "product_bundle":
        group_section = values.get("group_section")
        price_section = values.get("price_section")
        if group_section:
            blocks.append(str(group_section).strip())
        if price_section:
            blocks.append(str(price_section).strip())
    elif template_key == "payment_prompt":
        heading_lines = []
        if "product_name" in rendered_values:
            heading_lines.append(
                f"Протоколы: {rendered_values['product_name']}"
            )
        if "amount" in rendered_values:
            heading_lines.append(
                f"Стоимость заказа: {rendered_values['amount']}"
            )
        if heading_lines:
            blocks.append("\n".join(heading_lines))
        legal_block = values.get("legal_block")
        if legal_block:
            blocks.append(str(legal_block).strip())
        if body:
            blocks.append(body)
        body = ""
    elif template_key == "purchase_reminder":
        product_name = rendered_values.get("product_name")
        if product_name:
            blocks.append(
                "Ты недавно выбрал протокол "
                f"{product_name}, но ещё не завершил покупку."
            )
    elif template_key == "payment_success":
        product_name = rendered_values.get("product_name")
        if product_name:
            blocks.append(f"К отправке готовы {product_name}.")
    elif template_key == "group_access_success":
        group_name = rendered_values.get("group_name")
        if group_name:
            blocks.append(
                "Вам открыт доступ к закрытым группам:\n"
                f"<b>{group_name}</b>"
            )

    ordered_parts = (
        [*blocks, body]
        if template_key in {"purchase_reminder", "group_access_success"}
        else [body, *blocks]
    )
    rendered = "\n\n".join(part for part in ordered_parts if part)
    visible_length = _validate_html(rendered)
    if visible_length > MAX_TEMPLATE_LENGTH:
        raise ValueError(
            "После подстановки данных сообщение превышает лимит Telegram."
        )
    return rendered


def render_default_template(
    template_key: str,
    values: Mapping[str, object] | None = None,
    *,
    protocol_names: Mapping[str, str] | None = None,
) -> str:
    definition = _definition(template_key)
    return render_editable_template_content(
        template_key,
        definition["default"],
        values,
        protocol_names=protocol_names,
    )


async def render_template(
    template_key: str,
    values: Mapping[str, object] | None = None,
) -> str:
    _definition(template_key)
    protocol_names = await get_protocol_names()
    try:
        info = await _get_template_info(template_key)
        if info["has_legacy_content"]:
            definition = _definition(template_key)
            if info["legacy_content_html"] == definition.get("legacy_default"):
                return render_editable_template_content(
                    template_key,
                    definition["default"],
                    values,
                    protocol_names=protocol_names,
                )
            return render_template_content(
                template_key,
                info["legacy_content_html"],
                values,
                protocol_names=protocol_names,
            )
        return render_editable_template_content(
            template_key,
            info["content_html"],
            values,
            protocol_names=protocol_names,
        )
    except Exception:
        logger.exception(
            "Could not render editable message template %s; using default",
            template_key,
        )
        return render_default_template(
            template_key,
            values,
            protocol_names=protocol_names,
        )
