import asyncio
import inspect
import logging
import os
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)

from service import payment_storage
from service.group_access import send_group_access_message
from service.message_templates import render_default_template, render_template
from service.protocol_materials import (
    deduplicate_pending_bundle_items,
    resolve_bundle_materials,
    resolve_material_file_identities,
    send_material,
)
from service.protocol_storage import (
    INDIVIDUAL_PROTOCOL_CODES,
    PROTOCOL_CODES,
    get_protocol,
    get_protocol_name,
    get_protocol_names,
    get_protocol_materials,
    persist_material_file_identities,
)
from service.scheduled_messages_storage import (
    cancel_purchase_reminders_after_purchase,
)


ACTIVE_PROVIDER_STATUSES = ("pending", "waiting_for_capture")
IDEMPOTENCY_KEY_TTL = timedelta(hours=23)
PAYMENT_CHECK_INTERVAL = 15
RECOVERY_INTERVAL = 30


def _is_template_parse_error(error: TelegramBadRequest) -> bool:
    message = str(error).casefold()
    return any(
        marker in message
        for marker in (
            "can't parse entities",
            "can't find end of the entity",
            "can't find end tag",
            "unsupported start tag",
            "unexpected end tag",
        )
    )


async def _delivery_success_values(protocol_code: str) -> dict[str, str]:
    protocol_names = await get_protocol_names()
    if protocol_code == "all":
        return {
            "product_name": (
                f"Протоколы {protocol_names['back']}, "
                f"{protocol_names['shoulders']} и {protocol_names['arms']}"
            )
        }
    return {
        "product_name": (
            f"материалы Протоколыа «{protocol_names[protocol_code]}»"
        )
    }


async def delivery_success_text(protocol_code: str) -> str:
    return await render_template(
        "payment_success",
        await _delivery_success_values(protocol_code),
    )


class PaymentAlreadyPurchased(Exception):
    """The user already owns the requested protocol."""


class PaymentUnavailable(Exception):
    """The price or materials required for the purchase are unavailable."""


class PaymentNeedsReview(RuntimeError):
    """Payment cannot be safely reconciled yet."""


class PaymentService:
    def __init__(
        self,
        provider=None,
        *,
        payment_check_interval: int = PAYMENT_CHECK_INTERVAL,
        recovery_interval: int = RECOVERY_INTERVAL,
        retry_delay: int = 30,
        sleep=asyncio.sleep,
    ):
        self.provider = provider
        self.payment_check_interval = payment_check_interval
        self.recovery_interval = recovery_interval
        self.retry_delay = retry_delay
        self._sleep = sleep
        self._tasks = {}
        self._order_locks = defaultdict(asyncio.Lock)
        self._delivery_locks = defaultdict(asyncio.Lock)
        self._active_bot = None
        self._bot_return_url = None

    async def has_access(self, user_id: int, protocol_code: str) -> bool:
        return await payment_storage.has_protocol_access(
            user_id,
            protocol_code,
        )

    async def refresh_order_status(self, order_id: str) -> str:
        """Refresh an existing order without creating a new payment."""
        order = await payment_storage.get_order(order_id)
        if order is None:
            return "unknown"
        if order["status"] in ("succeeded", "canceled"):
            return order["status"]
        return await self._check_order_once(order)

    async def _material_snapshot(
        self,
        protocol_code: str,
        bot: Optional[Bot] = None,
    ) -> tuple[int, dict[str, list[dict]], Optional[list[dict]]]:
        if protocol_code == "all":
            protocol = await get_protocol("all")
            codes = INDIVIDUAL_PROTOCOL_CODES
        else:
            protocol = await get_protocol(protocol_code)
            codes = (protocol_code,)

        if protocol is None or type(protocol["price_rub"]) is not int:
            raise PaymentUnavailable("Для протокола не установлена цена.")
        if protocol["price_rub"] <= 0:
            raise PaymentUnavailable("Для протокола не установлена цена.")

        raw_snapshot = {}
        protocol_names = await get_protocol_names()
        for code in codes:
            materials = await get_protocol_materials(code)
            if not materials:
                raise PaymentUnavailable(
                    f"Материалы протокола «{protocol_names[code]}» "
                    "пока недоступны."
                )
            raw_snapshot[code] = materials

        if protocol_code == "all":
            snapshot, delivery_materials = await resolve_bundle_materials(
                bot,
                raw_snapshot,
                INDIVIDUAL_PROTOCOL_CODES,
            )
        else:
            code = codes[0]
            snapshot = {
                code: await resolve_material_file_identities(
                    bot,
                    raw_snapshot[code],
                )
            }
            delivery_materials = None

        if bot is not None:
            for code, materials in snapshot.items():
                await persist_material_file_identities(code, materials)
        return protocol["price_rub"], snapshot, delivery_materials

    def _request_payload(
        self,
        order_id: str,
        user_id: int,
        protocol_code: str,
        amount_rub: int,
        protocol_name: str,
    ) -> dict:
        return {
            "amount": {
                "value": f"{Decimal(amount_rub):.2f}",
                "currency": "RUB",
            },
            "payment_method_data": {"type": "sbp"},
            "confirmation": {
                "type": "redirect",
                "return_url": self._return_url(),
            },
            "capture": True,
            "description": f"Протокол «{protocol_name}»",
            "metadata": {
                "order_id": order_id,
                "user_id": str(user_id),
                "protocol_code": protocol_code,
            },
        }

    def _return_url(self) -> str:
        configured = os.getenv("YOOKASSA_RETURN_URL", "").strip()
        if configured and configured.rstrip("/") != "https://t.me":
            return configured
        if self._bot_return_url:
            return self._bot_return_url
        raise PaymentUnavailable("Не настроена ссылка возврата после оплаты.")

    async def _configure_return_url(self, bot: Bot) -> None:
        configured = os.getenv("YOOKASSA_RETURN_URL", "").strip()
        if configured and configured.rstrip("/") != "https://t.me":
            return
        if self._bot_return_url is None:
            me = await bot.get_me()
            if not me.username:
                raise RuntimeError("Telegram bot has no username")
            self._bot_return_url = f"https://t.me/{me.username}"

    async def _create_new_order(
        self,
        user_id: int,
        protocol_code: str,
        bot: Optional[Bot] = None,
    ) -> dict:
        amount_rub, materials, delivery_materials = (
            await self._material_snapshot(protocol_code, bot)
        )
        protocol_name = await get_protocol_name(protocol_code)
        order_id = uuid.uuid4().hex
        try:
            return await payment_storage.create_order(
                order_id=order_id,
                user_id=user_id,
                protocol_code=protocol_code,
                amount_rub=amount_rub,
                materials=materials,
                idempotency_key=uuid.uuid4().hex,
                request_payload=self._request_payload(
                    order_id,
                    user_id,
                    protocol_code,
                    amount_rub,
                    protocol_name,
                ),
                delivery_materials=delivery_materials,
            )
        except payment_storage.OverlappingActiveOrder:
            raise PaymentUnavailable(
                "У тебя уже есть неоплаченный заказ на комплект или "
                "отдельный протокол, входящий в него. "
                "Сначала заверши предыдущую оплату или дождись её отмены."
            ) from None
        except payment_storage.OrderAlreadyPurchased:
            raise PaymentAlreadyPurchased from None

    async def create_payment(
        self,
        user_id: int,
        protocol_code: str,
        bot: Optional[Bot] = None,
    ) -> dict:
        if protocol_code not in PROTOCOL_CODES:
            raise ValueError("Unknown protocol")
        if bot is not None:
            self._active_bot = bot

        async with self._order_locks[(user_id, protocol_code)]:
            if await self.has_access(user_id, protocol_code):
                raise PaymentAlreadyPurchased

            order = await payment_storage.get_active_order(
                user_id,
                protocol_code,
            )
            if order is None:
                if bot is not None:
                    await self._configure_return_url(bot)
                order = await self._create_new_order(
                    user_id,
                    protocol_code,
                    bot,
                )

            order = await self._continue_order(order, bot)
            if order is None:
                if bot is not None:
                    await self._configure_return_url(bot)
                order = await self._create_new_order(
                    user_id,
                    protocol_code,
                    bot,
                )
                order = await self._continue_order(order, bot)
            if order is None:
                raise PaymentNeedsReview(
                    "Платёж был отменён платёжной системой. "
                    "Попробуй оформить его ещё раз."
                )
            return order

    async def _continue_order(self, order: dict, bot: Optional[Bot]):
        if order["status"] == "succeeded":
            raise PaymentAlreadyPurchased
        if order["status"] == "canceled":
            return None

        if not order["payment_id"]:
            if self._attempt_expired(order):
                await payment_storage.update_order_status(
                    order["order_id"],
                    "review",
                    "Idempotency window expired before payment result was known",
                )
                raise PaymentNeedsReview(
                    "Платёж требует сверки; новый платёж не создан."
                )
            try:
                order = await self._submit_order(order)
            except Exception:
                refreshed = await payment_storage.get_order(order["order_id"])
                if refreshed and refreshed.get("payment_id"):
                    self._start_monitor(refreshed, bot)
                    if refreshed.get("confirmation_url"):
                        return refreshed
                elif refreshed and refreshed["status"] == "creating":
                    self._start_task(
                        f"create:{order['order_id']}",
                        self._resume_creation_loop(order["order_id"]),
                        f"payment-create-recovery-{order['order_id']}",
                    )
                raise
            if order["status"] == "canceled":
                return None
            if order["status"] == "review":
                raise PaymentNeedsReview(
                    "Не удалось безопасно проверить платёж. "
                    "Повторное списание не создавалось."
                )
            if order["status"] == "succeeded":
                raise PaymentAlreadyPurchased
            self._start_monitor(order, bot)
            return order

        try:
            await self._check_order_once(order)
        except Exception:
            logging.exception(
                "Could not refresh existing payment order %s",
                order["order_id"],
            )
            refreshed = await payment_storage.get_order(order["order_id"])
            if refreshed and refreshed.get("confirmation_url"):
                self._start_monitor(refreshed, bot)
                return refreshed
            raise PaymentNeedsReview(
                "Не удалось обновить статус платежа. "
                "Повторный платёж не создан."
            )

        refreshed = await payment_storage.get_order(order["order_id"])
        if refreshed is None or refreshed["status"] == "canceled":
            return None
        if refreshed["status"] == "succeeded":
            raise PaymentAlreadyPurchased
        if refreshed["status"] == "review":
            raise PaymentNeedsReview(
                "Платёж требует сверки. Повторный платёж не создан."
            )
        self._start_monitor(refreshed, bot)
        return refreshed

    @staticmethod
    def _attempt_expired(order: dict) -> bool:
        try:
            created = datetime.fromisoformat(order["created_at"])
        except (TypeError, ValueError):
            return True
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        else:
            created = created.astimezone(timezone.utc)
        return datetime.now(timezone.utc) - created >= IDEMPOTENCY_KEY_TTL

    async def _provider_call(self, method_name: str, *args):
        if self.provider is not None:
            method = getattr(self.provider, method_name)
            result = method(*args)
            if inspect.isawaitable(result):
                return await result
            return result

        shop_id = os.getenv("YOOKASSA_SHOP_ID")
        secret_key = os.getenv("YOOKASSA_SECRET_KEY")
        if not shop_id or not secret_key:
            raise RuntimeError(
                "YOOKASSA_SHOP_ID and YOOKASSA_SECRET_KEY must be configured"
            )

        def call_sdk():
            from yookassa import Configuration
            from service.yookassa_client import TimedPayment

            Configuration.account_id = shop_id
            Configuration.secret_key = secret_key
            sdk_method = {
                "create_payment": "create",
                "find_payment": "find_one",
                "cancel_payment": "cancel",
            }[method_name]
            return getattr(TimedPayment, sdk_method)(*args)

        return await asyncio.to_thread(call_sdk)

    async def prepare_return_url(self, bot: Bot) -> None:
        """Configure the shared YooKassa redirect URL for another product flow."""
        await self._configure_return_url(bot)

    def get_return_url(self) -> str:
        return self._return_url()

    async def create_provider_payment(
        self,
        payload: dict,
        idempotency_key: str,
    ):
        return await self._provider_call(
            "create_payment",
            payload,
            idempotency_key,
        )

    async def get_provider_payment(self, payment_id: str):
        return await self._provider_call("find_payment", payment_id)

    async def cancel_provider_payment(
        self,
        payment_id: str,
        idempotency_key: str,
    ):
        return await self._provider_call(
            "cancel_payment",
            payment_id,
            idempotency_key,
        )

    @staticmethod
    def provider_field(value, name: str, default=None):
        return PaymentService._field(value, name, default)

    async def _submit_order(self, order: dict) -> dict:
        if order["status"] != "creating" or order["payment_id"]:
            raise PaymentNeedsReview("Order is no longer awaiting creation")

        payment = await self._provider_call(
            "create_payment",
            order["request_payload"],
            order["idempotency_key"],
        )
        payment_id = self._field(payment, "id")
        if not payment_id:
            raise PaymentNeedsReview(
                "ЮKassa не вернула ID созданного платежа."
            )
        provider_status = self._field(payment, "status", "pending")
        confirmation = self._field(payment, "confirmation")
        confirmation_url = self._field(
            confirmation,
            "confirmation_url",
        )
        if provider_status == "canceled":
            status = "canceled"
        elif provider_status in ACTIVE_PROVIDER_STATUSES:
            status = provider_status
        elif provider_status == "succeeded":
            # A create response is never enough to grant access. The order is
            # checked again through Payment.find_one below.
            status = "pending"
        else:
            status = "review"

        order = await payment_storage.bind_provider_payment(
            order["order_id"],
            str(payment_id),
            confirmation_url,
            status,
        )
        if status == "review":
            await payment_storage.update_order_status(
                order["order_id"],
                "review",
                f"Unknown provider status: {provider_status!r}",
            )
        if provider_status == "succeeded":
            await self._check_order_once(order)
            order = await payment_storage.get_order(order["order_id"])
        return order

    @staticmethod
    def _field(value, name: str, default=None):
        if value is None:
            return default
        if isinstance(value, dict):
            return value.get(name, default)
        return getattr(value, name, default)

    @classmethod
    def _identity_matches(cls, payment, order: dict) -> bool:
        metadata = cls._field(payment, "metadata", {}) or {}
        amount = cls._field(payment, "amount")
        amount_value = cls._field(amount, "value")
        currency = cls._field(amount, "currency")
        try:
            actual_amount = Decimal(str(amount_value))
            expected_amount = Decimal(str(order["amount_rub"]))
            valid_amount = (
                actual_amount.is_finite()
                and actual_amount == expected_amount
            )
        except (InvalidOperation, ValueError, TypeError):
            valid_amount = False

        return bool(
            str(cls._field(payment, "id", "")) == str(order["payment_id"])
            and str(cls._field(metadata, "order_id", ""))
            == str(order["order_id"])
            and str(cls._field(metadata, "user_id", ""))
            == str(order["user_id"])
            and str(cls._field(metadata, "protocol_code", ""))
            == str(order["protocol_code"])
            and currency == order["currency"]
            and valid_amount
        )

    @classmethod
    def _is_verified_success(cls, payment, order: dict) -> bool:
        return bool(
            cls._field(payment, "status") == "succeeded"
            and cls._field(payment, "paid") is True
            and cls._identity_matches(payment, order)
        )

    async def _bundle_delivery_snapshot(
        self,
        order: dict,
    ) -> Optional[list[dict]]:
        if order["protocol_code"] != "all":
            return None
        stored_delivery = order.get("delivery_materials")
        if stored_delivery:
            return stored_delivery

        materials_by_protocol, delivery_materials = (
            await resolve_bundle_materials(
                self._active_bot,
                order["materials"],
                INDIVIDUAL_PROTOCOL_CODES,
            )
        )
        for code, materials in materials_by_protocol.items():
            if self._active_bot is not None:
                try:
                    await persist_material_file_identities(code, materials)
                except Exception:
                    logging.exception(
                        "Could not persist file identities for protocol %s",
                        code,
                    )

        try:
            await payment_storage.update_order_materials_snapshot(
                order["order_id"],
                materials_by_protocol,
                delivery_materials,
            )
        except Exception:
            logging.exception(
                "Could not persist the deduplicated delivery snapshot for "
                "order %s",
                order["order_id"],
            )
        order["materials"] = materials_by_protocol
        order["delivery_materials"] = delivery_materials
        return delivery_materials

    async def _persist_bundle_material_identities(
        self,
        user_id: int,
        items: list[dict],
    ) -> None:
        if self._active_bot is None:
            return

        materials_by_code = {
            code: [] for code in INDIVIDUAL_PROTOCOL_CODES
        }
        for item in items:
            if not isinstance(item, dict):
                continue
            code = item.get("protocol_code")
            material = item.get("material")
            if code in materials_by_code and isinstance(material, dict):
                materials_by_code[code].append(material)

        for code in INDIVIDUAL_PROTOCOL_CODES:
            try:
                await payment_storage.update_protocol_purchase_material_identities(
                    user_id,
                    code,
                    materials_by_code[code],
                )
            except Exception:
                logging.exception(
                    "Could not persist purchased file identities "
                    "for protocol %s",
                    code,
                )

            if materials_by_code[code]:
                try:
                    await persist_material_file_identities(
                        code,
                        materials_by_code[code],
                    )
                except Exception:
                    logging.exception(
                        "Could not persist file identities for protocol %s",
                        code,
                    )

    async def _check_order_once(self, order: dict) -> str:
        payment_id = order.get("payment_id")
        if not payment_id:
            return "creating"

        payment = await self._provider_call("find_payment", payment_id)
        status = self._field(payment, "status")
        if not self._identity_matches(payment, order):
            await payment_storage.update_order_status(
                order["order_id"],
                "review",
                "Payment ID, amount, currency, order or buyer did not match",
            )
            return "review"

        if status in ACTIVE_PROVIDER_STATUSES:
            confirmation = self._field(payment, "confirmation")
            confirmation_url = self._field(
                confirmation,
                "confirmation_url",
            ) or order.get("confirmation_url")
            await payment_storage.bind_provider_payment(
                order["order_id"],
                payment_id,
                confirmation_url,
                status,
            )
            return status

        if status == "canceled":
            await payment_storage.update_order_status(
                order["order_id"],
                "canceled",
            )
            return "canceled"

        if status == "succeeded":
            if not self._is_verified_success(payment, order):
                await payment_storage.update_order_status(
                    order["order_id"],
                    "review",
                    "Succeeded payment was not paid or did not match order",
                )
                return "review"
            delivery_materials = await self._bundle_delivery_snapshot(order)
            delivery = await payment_storage.mark_order_paid(
                order["order_id"],
                payment_id,
                delivery_materials_snapshot=delivery_materials,
            )
            try:
                await cancel_purchase_reminders_after_purchase(
                    order["user_id"],
                    order["protocol_code"],
                )
            except Exception:
                logging.exception(
                    "Could not cancel purchase reminders for paid order %s",
                    order["order_id"],
                )
            if delivery is not None:
                self._start_delivery(delivery)
            return "succeeded"

        await payment_storage.update_order_status(
            order["order_id"],
            "review",
            f"Unknown provider status: {status!r}",
        )
        return "review"

    async def _resume_creation_loop(self, order_id: str) -> None:
        while True:
            order = await payment_storage.get_order(order_id)
            if order is None or order["status"] != "creating":
                return
            if self._attempt_expired(order):
                await payment_storage.update_order_status(
                    order_id,
                    "review",
                    "Idempotency window expired while creation was unresolved",
                )
                return
            try:
                order = await self._submit_order(order)
            except Exception:
                logging.exception(
                    "Could not recover payment creation for order %s",
                    order_id,
                )
                await self._sleep(self.recovery_interval)
                continue
            if order["status"] in ACTIVE_PROVIDER_STATUSES:
                self._start_monitor(order, self._active_bot)
            return

    def _start_task(self, key: str, coroutine, name: str) -> None:
        existing = self._tasks.get(key)
        if existing is not None and not existing.done():
            coroutine.close()
            return
        task = asyncio.create_task(coroutine, name=name)
        self._tasks[key] = task

        def remove_finished(finished_task):
            if self._tasks.get(key) is finished_task:
                self._tasks.pop(key, None)
            if finished_task.cancelled():
                return
            error = finished_task.exception()
            if error is not None:
                logging.error(
                    "Payment task failed: %s",
                    key,
                    exc_info=(type(error), error, error.__traceback__),
                )

        task.add_done_callback(remove_finished)

    def _start_monitor(self, order: dict, bot: Optional[Bot]) -> None:
        if bot is not None:
            self._active_bot = bot
        if self._active_bot is None or not order.get("payment_id"):
            return
        order_id = order["order_id"]
        self._start_task(
            f"monitor:{order_id}",
            self._watch_order(order_id, self._active_bot),
            f"payment-monitor-{order_id}",
        )

    async def _watch_order(self, order_id: str, bot: Bot) -> None:
        while True:
            order = await payment_storage.get_order(order_id)
            if order is None or order["status"] in ("succeeded", "canceled"):
                return
            try:
                status = await self._check_order_once(order)
            except Exception:
                logging.exception(
                    "Failed to check YooKassa order %s",
                    order_id,
                )
                status = "retry"
            if status in ("succeeded", "canceled"):
                return
            await self._sleep(self.payment_check_interval)

    async def request_redelivery(
        self,
        user_id: int,
        protocol_code: str,
        bot: Bot,
    ) -> Optional[dict]:
        self._active_bot = bot
        if protocol_code == "all":
            try:
                purchases = (
                    await payment_storage.get_protocol_purchase_materials(
                        user_id,
                        INDIVIDUAL_PROTOCOL_CODES,
                    )
                )
                identity_cache = {}
                resolved_items = []
                for code in INDIVIDUAL_PROTOCOL_CODES:
                    materials = await resolve_material_file_identities(
                        bot,
                        purchases.get(code, []),
                        identity_cache,
                    )
                    if code in purchases:
                        await payment_storage.update_protocol_purchase_material_identities(
                            user_id,
                            code,
                            materials,
                        )
                    resolved_items.extend(
                        {
                            "protocol_code": code,
                            "material": material,
                        }
                        for material in materials
                    )
                await self._persist_bundle_material_identities(
                    user_id,
                    resolved_items,
                )
            except Exception:
                logging.exception(
                    "Could not resolve legacy bundle materials before "
                    "redelivery; unidentified files will be retained"
                )
        delivery = await payment_storage.create_redelivery(
            user_id,
            protocol_code,
        )
        if delivery is not None:
            self._start_delivery(delivery)
        return delivery

    def _start_delivery(self, delivery: dict) -> None:
        if self._active_bot is None:
            return
        self._start_task(
            f"delivery:{delivery['delivery_id']}",
            self._run_delivery(delivery["delivery_id"]),
            f"material-delivery-{delivery['delivery_id']}",
        )

    async def _run_delivery(self, delivery_id: str) -> None:
        if self._active_bot is None:
            return
        async with self._delivery_locks[delivery_id]:
            delivery = await payment_storage.mark_delivery_started(
                delivery_id
            )
            if delivery is None or delivery["status"] == "completed":
                return

            try:
                if not delivery["notice_sent"]:
                    success_values = await _delivery_success_values(
                        delivery["protocol_code"]
                    )
                    default_text = render_default_template(
                        "payment_success",
                        success_values,
                    )
                    try:
                        success_text = await delivery_success_text(
                            delivery["protocol_code"]
                        )
                    except Exception:
                        logging.exception(
                            "Could not render payment-success template; "
                            "using the default message"
                        )
                        success_text = default_text

                    async def send_success_notice(text: str) -> None:
                        await self._send_with_retries(
                            lambda: self._active_bot.send_message(
                                delivery["user_id"],
                                text,
                                parse_mode="HTML",
                            )
                        )

                    try:
                        await send_success_notice(success_text)
                    except TelegramBadRequest as error:
                        if (
                            success_text == default_text
                            or not _is_template_parse_error(error)
                        ):
                            raise
                        logging.warning(
                            "Telegram rejected the customized "
                            "payment-success template; retrying the default"
                        )
                        await send_success_notice(default_text)

                    await payment_storage.mark_delivery_notice_sent(
                        delivery_id
                    )
                    delivery["notice_sent"] = True

                materials = delivery["materials"]
                if delivery["protocol_code"] == "all":
                    resolved_materials = (
                        await resolve_material_file_identities(
                            self._active_bot,
                            materials,
                        )
                    )
                    await self._persist_bundle_material_identities(
                        delivery["user_id"],
                        resolved_materials,
                    )
                    materials = deduplicate_pending_bundle_items(
                        resolved_materials,
                        delivery["next_item"],
                    )
                    if materials != delivery["materials"]:
                        await payment_storage.update_delivery_materials(
                            delivery_id,
                            materials,
                        )
                        delivery["materials"] = materials

                while delivery["next_item"] < len(materials):
                    index = delivery["next_item"]
                    item = materials[index]
                    await self._send_with_retries(
                        lambda item=item: send_material(
                            self._active_bot,
                            delivery["user_id"],
                            item["material"],
                        )
                    )
                    await payment_storage.advance_delivery(
                        delivery_id,
                        index + 1,
                    )
                    delivery["next_item"] = index + 1

                await payment_storage.complete_delivery(delivery_id)
                try:
                    await send_group_access_message(
                        self._active_bot,
                        delivery["user_id"],
                    )
                except Exception:
                    logging.exception(
                        "Could not send optional group access links for "
                        "delivery %s",
                        delivery_id,
                    )
            except Exception as error:
                retry_after = getattr(error, "retry_after", None)
                delay = (
                    max(self.retry_delay, int(float(retry_after)))
                    if retry_after is not None
                    else self.retry_delay
                )
                logging.exception(
                    "Could not deliver materials for job %s",
                    delivery_id,
                )
                await payment_storage.fail_delivery(
                    delivery_id,
                    str(error),
                    delay,
                )

    async def _send_with_retries(self, send):
        for attempt in range(3):
            try:
                return await send()
            except TelegramRetryAfter as error:
                if attempt == 2:
                    raise
                await self._sleep(max(0, float(error.retry_after)))
            except TelegramNetworkError:
                if attempt == 2:
                    raise
                await self._sleep(min(2 ** attempt, 8))

    async def recover_pending_payments(self, bot: Bot) -> None:
        self._active_bot = bot
        for order in await payment_storage.get_open_orders():
            if order["status"] == "creating" and not order["payment_id"]:
                self._start_task(
                    f"create:{order['order_id']}",
                    self._resume_creation_loop(order["order_id"]),
                    f"payment-create-recovery-{order['order_id']}",
                )
            else:
                self._start_monitor(order, bot)
        for delivery in await payment_storage.get_pending_deliveries():
            self._start_delivery(delivery)

    async def _recovery_loop(self, bot: Bot) -> None:
        while True:
            try:
                await self.recover_pending_payments(bot)
            except Exception:
                logging.exception("Payment recovery cycle failed")
            await self._sleep(self.recovery_interval)

    async def start(self, bot: Bot) -> None:
        self._active_bot = bot
        await self._configure_return_url(bot)
        await payment_storage.initialize_payment_storage()
        await self.recover_pending_payments(bot)
        self._start_task(
            "recovery-loop",
            self._recovery_loop(bot),
            "payment-recovery-loop",
        )

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()


payment_service = PaymentService()
