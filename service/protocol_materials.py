import hashlib
import io
import json
import logging
from typing import Optional

from aiogram import Bot
from aiogram.types import Message, MessageEntity


SUPPORTED_MEDIA = (
    "document",
    "video",
    "photo",
    "audio",
    "voice",
    "animation",
    "video_note",
)


def serialize_entities(entities):
    return [
        entity.model_dump(mode="json", exclude_none=True)
        for entity in (entities or [])
    ]


def deserialize_entities(entities):
    return [
        MessageEntity.model_validate(entity)
        for entity in (entities or [])
    ]


def extract_material(message: Message) -> Optional[dict]:
    if message.text:
        return {
            "type": "text",
            "text": message.text,
            "entities": serialize_entities(message.entities),
        }

    for media_type in SUPPORTED_MEDIA:
        media = getattr(message, media_type, None)
        if not media:
            continue
        if media_type == "photo":
            media = media[-1]
        return {
            "type": media_type,
            "file_id": media.file_id,
            "file_unique_id": getattr(media, "file_unique_id", None),
            "caption": message.caption or "",
            "caption_entities": serialize_entities(message.caption_entities),
        }
    return None


def material_identity_tokens(material: dict) -> set[tuple[str, str]]:
    if material.get("type") not in SUPPORTED_MEDIA:
        return set()
    identities = set()
    file_unique_id = material.get("file_unique_id")
    if isinstance(file_unique_id, str) and file_unique_id:
        identities.add(("telegram", file_unique_id))
    file_sha256 = material.get("file_sha256")
    if isinstance(file_sha256, str) and file_sha256:
        identities.add(("sha256", file_sha256.lower()))
    file_id = material.get("file_id")
    if isinstance(file_id, str) and file_id:
        identities.add(("file_id", file_id))
    return identities


def deduplicate_bundle_items(items: list[dict]) -> list[dict]:
    unique_items = []
    seen_identities = set()
    seen_text = set()
    for item in items:
        material = item.get("material") if isinstance(item, dict) else None
        if not isinstance(material, dict):
            material = item if isinstance(item, dict) else {}
        identities = material_identity_tokens(material)
        if identities and seen_identities.intersection(identities):
            continue
        if material.get("type") == "text":
            identity = json.dumps(
                material,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            if identity in seen_text:
                continue
            seen_text.add(identity)
        seen_identities.update(identities)
        unique_items.append(item)
    return unique_items


def deduplicate_pending_bundle_items(
    items: list[dict],
    next_item: int,
) -> list[dict]:
    """Keep sent indices intact and deduplicate only the undelivered suffix."""
    sent_count = min(max(next_item, 0), len(items))
    sent_items = list(items[:sent_count])
    pending_items = []
    seen_identities = set()

    for item in sent_items:
        material = item.get("material") if isinstance(item, dict) else None
        if isinstance(material, dict):
            seen_identities.update(material_identity_tokens(material))

    for item in items[sent_count:]:
        material = item.get("material") if isinstance(item, dict) else None
        identities = (
            material_identity_tokens(material)
            if isinstance(material, dict)
            else set()
        )
        if identities and seen_identities.intersection(identities):
            continue
        seen_identities.update(identities)
        pending_items.append(item)

    return [*sent_items, *pending_items]


def _field(value, field_name: str):
    if isinstance(value, dict):
        return value.get(field_name)
    return getattr(value, field_name, None)


async def resolve_material_file_identities(
    bot: Optional[Bot],
    items: list[dict],
    identity_cache: Optional[dict[str, Optional[dict]]] = None,
) -> list[dict]:
    resolved_items = []
    resolved_by_file_id = identity_cache if identity_cache is not None else {}

    for original in items:
        if not isinstance(original, dict):
            resolved_items.append(original)
            continue

        item = dict(original)
        material = item.get("material")
        is_delivery_item = isinstance(material, dict)
        if is_delivery_item:
            material = dict(material)
            item["material"] = material
        else:
            material = item

        if material.get("type") not in SUPPORTED_MEDIA:
            resolved_items.append(item)
            continue
        if (
            material.get("file_unique_id")
            or material.get("file_sha256")
        ):
            resolved_items.append(item)
            continue

        file_id = material.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            resolved_items.append(item)
            continue
        if file_id not in resolved_by_file_id:
            identity = None
            if bot is not None:
                try:
                    telegram_file = await bot.get_file(file_id)
                    file_unique_id = _field(
                        telegram_file,
                        "file_unique_id",
                    )
                    if isinstance(file_unique_id, str) and file_unique_id:
                        identity = {"file_unique_id": file_unique_id}
                    else:
                        file_path = _field(telegram_file, "file_path")
                        if file_path:
                            destination = io.BytesIO()
                            await bot.download_file(
                                file_path,
                                destination=destination,
                            )
                            identity = {
                                "file_sha256": hashlib.sha256(
                                    destination.getvalue()
                                ).hexdigest()
                            }
                except Exception:
                    logging.warning(
                        "Could not determine a reliable identity for a "
                        "protocol file; keeping it in the delivery.",
                        exc_info=True,
                    )
            resolved_by_file_id[file_id] = identity

        identity = resolved_by_file_id[file_id]
        if identity:
            material.update(identity)
        resolved_items.append(item)

    return resolved_items


async def send_material(bot: Bot, chat_id: int, material: dict):
    media_type = material["type"]
    if media_type == "text":
        return await bot.send_message(
            chat_id=chat_id,
            text=material["text"],
            entities=deserialize_entities(material.get("entities")),
            parse_mode=None,
        )

    if media_type not in SUPPORTED_MEDIA:
        raise ValueError("Unsupported material type")
    if media_type == "video_note":
        return await bot.send_video_note(
            chat_id=chat_id,
            video_note=material["file_id"],
        )

    send_method = getattr(bot, f"send_{media_type}")
    return await send_method(
        chat_id=chat_id,
        **{media_type: material["file_id"]},
        caption=material.get("caption") or None,
        caption_entities=deserialize_entities(
            material.get("caption_entities")
        ),
        parse_mode=None,
    )
