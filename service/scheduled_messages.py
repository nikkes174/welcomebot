"""Single polling worker for persistent abandoned-purchase reminders."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Optional

from aiogram import Bot
from aiogram.types import InlineKeyboardMarkup, LinkPreviewOptions

from config import (
    MARKETING_CONSENT_URL,
    PURCHASE_REMINDER_CHECK_INTERVAL_SECONDS,
    PURCHASE_REMINDER_ENABLED,
)
from handlers.handlers_texts import PURCHASE_REMINDER_TEXT
from keyboards import purchase_reminder_keyboard
from service import payment_storage
from service.payment import payment_service
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    PROTOCOL_NAMES,
    get_protocol,
    get_protocol_materials,
)
from service.scheduled_messages_storage import (
    PURCHASE_REMINDER_MESSAGE_TYPE,
    cancel_purchase_reminders_after_purchase,
    claim_scheduled_message,
    defer_scheduled_message,
    get_due_scheduled_messages,
    get_marketing_consent,
    get_scheduled_message,
    initialize_scheduled_messages_storage,
    mark_scheduled_message_failed,
    mark_scheduled_message_sent,
    mark_scheduled_message_skipped,
    recover_processing_scheduled_messages,
    release_canceled_scheduled_message_claim,
)


logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _marketing_consent_is_configured() -> bool:
    return isinstance(MARKETING_CONSENT_URL, str) and bool(
        MARKETING_CONSENT_URL.strip()
    )


class ScheduledMessageProcessor:
    """Poll SQLite and deliver each claimed reminder at most once."""

    def __init__(
        self,
        bot: Optional[Bot] = None,
        *,
        interval_seconds: int = PURCHASE_REMINDER_CHECK_INTERVAL_SECONDS,
        sleep=asyncio.sleep,
    ):
        self.bot = bot
        self.interval_seconds = max(1, int(interval_seconds))
        self._sleep = sleep
        self._task: Optional[asyncio.Task] = None

    async def start(self, bot: Optional[Bot] = None) -> None:
        if bot is not None:
            self.bot = bot
        await initialize_scheduled_messages_storage()
        if not PURCHASE_REMINDER_ENABLED or self.bot is None:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(
            self._run(),
            name="purchase-reminder-processor",
        )

    async def _run(self) -> None:
        while True:
            try:
                await self.process_due()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduled-message processing failed")
            await self._sleep(self.interval_seconds)

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def process_due(self, now: Optional[datetime] = None) -> None:
        if not PURCHASE_REMINDER_ENABLED or self.bot is None:
            return
        if not _marketing_consent_is_configured():
            return

        current = now or _utc_now()
        recovered = await recover_processing_scheduled_messages(
            current - timedelta(minutes=5)
        )
        if recovered:
            logger.warning(
                "Marked %s stale purchase reminders failed after restart",
                recovered,
            )

        jobs = await get_due_scheduled_messages(current)
        for job in jobs:
            message_id = job["id"]
            if not await claim_scheduled_message(message_id, current):
                continue
            send_started = False
            try:
                prepared = await self._prepare_message(job, current)
                if prepared is None:
                    await release_canceled_scheduled_message_claim(message_id)
                    continue
                text, reply_markup = prepared
                current_job = await get_scheduled_message(message_id)
                if (
                    current_job is None
                    or current_job["status"] != "processing"
                ):
                    await release_canceled_scheduled_message_claim(message_id)
                    continue
                if not await get_marketing_consent(job["user_id"]):
                    await mark_scheduled_message_skipped(
                        message_id,
                        "Marketing consent is not granted",
                    )
                    continue
                if await payment_service.has_access(
                    job["user_id"],
                    job["protocol_code"],
                ):
                    await cancel_purchase_reminders_after_purchase(
                        job["user_id"],
                        job["protocol_code"],
                    )
                    await mark_scheduled_message_skipped(
                        message_id,
                        "Product was purchased before reminder",
                    )
                    continue

                current_job = await get_scheduled_message(message_id)
                if (
                    current_job is None
                    or current_job["status"] != "processing"
                ):
                    await release_canceled_scheduled_message_claim(message_id)
                    continue

                send_started = True
                await self.bot.send_message(
                    job["user_id"],
                    text,
                    reply_markup=reply_markup,
                    parse_mode="HTML",
                    link_preview_options=LinkPreviewOptions(is_disabled=True),
                )
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if not send_started and await release_canceled_scheduled_message_claim(
                    message_id
                ):
                    logger.info(
                        "Purchase reminder %s was canceled before delivery",
                        message_id,
                    )
                    continue
                # A Telegram error can have an unknown delivery outcome. Never
                # retry it automatically: duplicate advertising messages are
                # worse than a failed reminder.
                await mark_scheduled_message_failed(
                    message_id,
                    str(error),
                    cancel_user_active=True,
                    delivery_unknown=True,
                )
                logger.exception(
                    "Could not deliver purchase reminder %s; retry suppressed",
                    message_id,
                )
                continue

            if not await mark_scheduled_message_sent(message_id, current):
                logger.error(
                    "Could not persist purchase reminder %s after sending; "
                    "automatic retry suppressed",
                    message_id,
                )
            else:
                logger.info(
                    "Sent purchase reminder %s for user %s / %s",
                    message_id,
                    job["user_id"],
                    job["protocol_code"],
                )

    async def _prepare_message(
        self,
        job: dict,
        now: datetime,
    ) -> Optional[tuple[str, InlineKeyboardMarkup]]:
        message_id = job["id"]
        user_id = job["user_id"]
        protocol_code = job["protocol_code"]

        if job["message_type"] != PURCHASE_REMINDER_MESSAGE_TYPE:
            await mark_scheduled_message_failed(
                message_id,
                f"Unknown message type: {job['message_type']}",
            )
            return None

        if not await get_marketing_consent(user_id):
            await mark_scheduled_message_skipped(
                message_id,
                "Marketing consent is not granted",
            )
            return None

        if await payment_service.has_access(user_id, protocol_code):
            await cancel_purchase_reminders_after_purchase(
                user_id,
                protocol_code,
            )
            await mark_scheduled_message_skipped(
                message_id,
                "Product was purchased before reminder",
            )
            return None

        protocol = await get_protocol(protocol_code)
        if not protocol or not self._price_is_available(protocol.get("price_rub")):
            await mark_scheduled_message_skipped(
                message_id,
                "Product is unavailable or has no price",
            )
            return None

        material_codes = (
            INDIVIDUAL_PROTOCOL_CODES
            if protocol_code == "all"
            else (protocol_code,)
        )
        for code in material_codes:
            if not await get_protocol_materials(code):
                await mark_scheduled_message_skipped(
                    message_id,
                    "Product materials are unavailable",
                )
                return None

        payment_state = await self._check_related_payment(job, now)
        if payment_state == "paid":
            await cancel_purchase_reminders_after_purchase(
                user_id,
                protocol_code,
            )
            await mark_scheduled_message_skipped(
                message_id,
                "Related payment is already confirmed",
            )
            return None
        if payment_state == "unknown":
            await defer_scheduled_message(
                message_id,
                now + timedelta(seconds=self.interval_seconds),
                "Payment status is not known yet",
            )
            return None

        return (
            PURCHASE_REMINDER_TEXT.format(
                product_name=escape(PROTOCOL_NAMES[protocol_code]),
            ),
            purchase_reminder_keyboard(protocol_code),
        )

    @staticmethod
    def _price_is_available(price) -> bool:
        return type(price) is int and price > 0

    async def _check_related_payment(
        self,
        job: dict,
        now: datetime,
    ) -> str:
        del now  # Kept in the signature for the processor's time-aware API.

        linked_order_id = job.get("order_id")
        if linked_order_id:
            linked_order = await payment_storage.get_order(linked_order_id)
            if linked_order is None:
                return "unknown"
            linked_order = dict(linked_order)
            linked_order.setdefault("order_id", linked_order_id)
            linked_order.setdefault("protocol_code", job["protocol_code"])
            orders = [linked_order]
            related_orders = await payment_storage.get_related_orders(
                job["user_id"],
                job["protocol_code"],
            )
            known_ids = {linked_order["order_id"]}
            orders.extend(
                order
                for order in related_orders
                if order.get("order_id") not in known_ids
            )
        else:
            orders = await payment_storage.get_related_orders(
                job["user_id"],
                job["protocol_code"],
            )
        if not orders:
            return "ready"

        states: list[tuple[str, str]] = []
        for order in orders:
            order = dict(order)
            order_id = order.get("order_id")
            protocol_code = order.get("protocol_code", job["protocol_code"])
            local_status = order.get("status")
            if local_status in {"succeeded", "canceled"}:
                states.append((protocol_code, local_status))
                continue
            if local_status == "pending":
                if not order_id:
                    states.append((protocol_code, "unknown"))
                    continue
                try:
                    status = await payment_service.refresh_order_status(
                        order_id
                    )
                except Exception:
                    logger.exception(
                        "Could not refresh payment %s before purchase reminder",
                        order_id,
                    )
                    status = "unknown"
                if status not in {
                    "pending",
                    "succeeded",
                    "canceled",
                    "waiting_for_capture",
                    "creating",
                    "review",
                    "unknown",
                }:
                    status = "unknown"
                states.append((protocol_code, status))
                continue
            if local_status in {
                "waiting_for_capture",
                "creating",
                "review",
            }:
                states.append((protocol_code, local_status))
            else:
                states.append((protocol_code, "unknown"))

        deferred_states = {
            "waiting_for_capture",
            "creating",
            "review",
            "unknown",
        }
        if any(state in deferred_states for _, state in states):
            return "unknown"

        requested = job["protocol_code"]
        if requested == "all":
            if any(
                code == "all" and state == "succeeded"
                for code, state in states
            ):
                return "paid"
            if all(
                any(code == individual and state == "succeeded" for code, state in states)
                for individual in INDIVIDUAL_PROTOCOL_CODES
            ):
                return "paid"
        elif any(
            code in {requested, "all"} and state == "succeeded"
            for code, state in states
        ):
            return "paid"

        # pending is intentionally considered unfinished and therefore still
        # eligible for a reminder; canceled orders are eligible as well.
        return "ready"


scheduled_message_processor = ScheduledMessageProcessor()
