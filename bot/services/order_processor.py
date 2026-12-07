from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from decimal import Decimal

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from pyfragment import TransferIntent

from bot.config import Settings
from bot.database import Database, Order, OrderStatus, ProductType
from bot.services.fragment_service import FragmentService, describe_fragment_error
from bot.services.pricing import format_decimal
from bot.services.ton_watcher import IncomingPayment, TonWatcher, match_payment_to_order
from bot.utils import format_order_item

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CheckResult:
    found: bool
    completed: bool
    message: str


class OrderProcessor:
    """Coordinates blockchain payment polling, order expiration, and Fragment fulfillment."""

    def __init__(
        self,
        *,
        bot: Bot,
        db: Database,
        settings: Settings,
        fragment: FragmentService,
        watcher: TonWatcher,
    ) -> None:
        self.bot = bot
        self.db = db
        self.settings = settings
        self.fragment = fragment
        self.watcher = watcher
        self._scan_lock = asyncio.Lock()

    async def recover_interrupted_orders(self) -> None:
        """Recover any orders left in ``fulfilling`` state after an unexpected restart."""
        recovered = await self.db.recover_interrupted_fulfilling()
        for order in recovered:
            await self._notify_admins_failed(order, order.error_message or "Перезапуск процесса во время выдачи.")

    async def run_polling_loop(self) -> None:
        """Continuously scan incoming TON/USDT payments and expire stale invoices."""
        interval = self.settings.poll_interval_seconds
        logger.info("Payment polling loop started (interval=%ss)", interval)
        while True:
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                logger.info("Payment polling loop cancelled")
                raise
            except Exception as exc:
                logger.exception("Error in payment polling loop: %s", exc)
            await asyncio.sleep(interval)

    async def scan_once(self) -> None:
        expired: list[Order] = []
        claimed_orders: list[tuple[Order, str]] = []

        async with self._scan_lock:
            expired = await self.db.expire_stale_orders()

            if self.fragment.is_ready:
                self.watcher.configure_receiver(self.fragment.receiver_address)
                pending = await self.db.list_pending_orders()
                if pending:
                    payments = await self.watcher.fetch_recent_payments(limit=100)
                    if payments:
                        claimed_orders, _ = await self._claim_matching_orders(payments, pending)

        for order in expired:
            await self._safe_clear_invoice_markup(order)
            await self._notify_user_expired(order)

        for order, payment_hash in claimed_orders:
            await self._safe_clear_invoice_markup(order)
            await self._execute_fragment_purchase(order, payment_hash=payment_hash)

    async def check_order_now(self, order_id: int) -> CheckResult:
        """Immediate user-triggered payment verification for a single order."""
        expired: list[Order] = []
        claimed_orders: list[tuple[Order, str]] = []
        target_matched: IncomingPayment | None = None

        async with self._scan_lock:
            order = await self.db.get_order(order_id)
            if order is None:
                return CheckResult(False, False, "Заказ не найден.")
            if order.status == OrderStatus.COMPLETED:
                return CheckResult(True, True, "Этот заказ уже оплачен и выполнен!")
            if order.status == OrderStatus.FULFILLING:
                return CheckResult(True, False, "Оплата найдена, сейчас отправляем заказ через Fragment...")
            if order.status == OrderStatus.PAID_FAILED:
                return CheckResult(
                    True,
                    False,
                    "Оплата получена, но возникла ошибка при отправке на Fragment. Администратор уже уведомлён.",
                )
            if order.status != OrderStatus.PENDING:
                return CheckResult(False, False, f"Заказ в статусе: {order.status}")

            expired = await self.db.expire_stale_orders()
            if any(o.id == order_id for o in expired):
                claimed_orders = []
            elif not self.fragment.is_ready:
                return CheckResult(False, False, "Сервисный кошелёк временно не подключён. Попробуйте позже.")
            else:
                self.watcher.configure_receiver(self.fragment.receiver_address)
                pending = await self.db.list_pending_orders()
                try:
                    payments = await self.watcher.fetch_recent_payments(limit=100)
                except Exception as exc:
                    logger.warning("Blockchain check failed for order %s: %s", order_id, exc)
                    return CheckResult(
                        False,
                        False,
                        "⚠️ Временная ошибка при обращении к блокчейну TON. Попробуйте через несколько секунд.",
                    )
                claimed_orders, target_matched = await self._claim_matching_orders(
                    payments,
                    pending,
                    target_order_id=order_id,
                )

        for exp_order in expired:
            await self._safe_clear_invoice_markup(exp_order)
            if exp_order.id != order_id:
                await self._notify_user_expired(exp_order)

        if any(o.id == order_id for o in expired):
            return CheckResult(False, False, "Время на оплату счёта истекло. Создайте новый заказ.")

        for claimed_order, payment_hash in claimed_orders:
            await self._safe_clear_invoice_markup(claimed_order)
            await self._execute_fragment_purchase(claimed_order, payment_hash=payment_hash)

        if target_matched is None:
            return CheckResult(
                False,
                False,
                "Транзакция пока не обнаружена в блокчейне. Если вы только что отправили перевод, подождите 10–20 секунд и нажмите ещё раз.",
            )

        refreshed = await self.db.get_order(order_id)
        if refreshed and refreshed.status == OrderStatus.COMPLETED:
            return CheckResult(True, True, "Оплата подтверждена! Заказ успешно выполнен.")
        return CheckResult(
            True,
            False,
            "Оплата подтверждена, но отправка через Fragment требует внимания администратора.",
        )

    async def _claim_matching_orders(
        self,
        payments: list[IncomingPayment],
        pending_orders: list[Order],
        target_order_id: int | None = None,
    ) -> tuple[list[tuple[Order, str]], IncomingPayment | None]:
        remaining = list(pending_orders)
        claimed_orders: list[tuple[Order, str]] = []
        target_matched: IncomingPayment | None = None

        for payment in payments:
            if not remaining:
                break
            if await self.db.is_tx_hash_processed(payment.tx_hash):
                continue

            matched = match_payment_to_order(payment, remaining)
            if matched is None:
                continue

            claimed = await self.db.claim_order_for_fulfillment(matched.id, payment.tx_hash)
            if not claimed:
                continue

            remaining = [o for o in remaining if o.id != matched.id]
            claimed_orders.append((matched, payment.tx_hash))
            if target_order_id == matched.id:
                target_matched = payment

        return claimed_orders, target_matched

    async def retry_failed_order(self, order_id: int) -> tuple[bool, str]:
        """Retry fulfillment for a paid order that previously failed on Fragment."""
        order = await self.db.get_order(order_id)
        if order is None:
            return False, "Заказ не найден."
        if order.status != OrderStatus.PAID_FAILED:
            return False, f"Повтор возможен только для paid_failed (текущий статус: {order.status})."

        claimed = await self.db.claim_failed_order_for_retry(order_id)
        if not claimed:
            return False, "Не удалось взять заказ в работу (возможно, уже выполняется)."

        ok, detail = await self._execute_fragment_purchase(order, payment_hash=order.incoming_tx_hash or "manual")
        return ok, detail

    async def process_admin_direct_order(
        self,
        *,
        admin_user_id: int,
        recipient_username: str,
        stars_amount: int,
        cost_ton: Decimal,
    ) -> tuple[bool, str]:
        """Create and immediately fulfill a direct admin Stars purchase via Fragment."""
        order = await self.db.create_order(
            user_id=admin_user_id,
            recipient_username=recipient_username,
            stars_amount=stars_amount,
            pay_currency="TON",
            pay_amount=Decimal("0"),
            cost_ton=cost_ton,
            markup_percent=Decimal("0"),
            ttl_minutes=10,
            is_admin_order=True,
            initial_status=OrderStatus.FULFILLING,
            product_type=ProductType.STARS,
            premium_months=0,
        )
        return await self._execute_fragment_purchase(order, payment_hash="admin_direct")

    async def _execute_fragment_purchase(self, order: Order, *, payment_hash: str) -> tuple[bool, str]:
        shop_settings = await self.db.get_shop_settings()
        item_label = format_order_item(order)

        async def _on_prepared(intent: TransferIntent) -> None:
            await self.db.update_order_fragment_tx(order.id, intent.msg_hash)

        try:
            if not order.is_admin_order:
                await self._safe_send_message(
                    order.user_id,
                    (
                        f"✅ Оплата по заказу <code>{order.order_uid}</code> получена!\n"
                        f"Отправляем <b>{html.escape(item_label)}</b> пользователю "
                        f"<b>{html.escape(order.recipient_username)}</b>..."
                    ),
                )

            if order.product_type == ProductType.PREMIUM:
                result = await self.fragment.purchase_premium(
                    username=order.recipient_username,
                    months=order.premium_months,
                    payment_method=shop_settings.fragment_payment_method,
                    on_prepared=_on_prepared,
                )
            else:
                result = await self.fragment.purchase_stars(
                    username=order.recipient_username,
                    amount=order.stars_amount,
                    payment_method=shop_settings.fragment_payment_method,
                    on_prepared=_on_prepared,
                )

            await self.db.mark_order_completed(
                order.id,
                fragment_tx_id=result.transaction_id,
                fragment_confirmed=result.confirmed,
            )

            if not order.is_admin_order:
                confirm_note = (
                    "Подтверждено Fragment."
                    if result.confirmed
                    else "Транзакция отправлена в сеть TON (подтверждение Fragment займёт пару секунд)."
                )
                await self._safe_send_message(
                    order.user_id,
                    (
                        f"🎉 <b>Готово! Заказ выполнен</b>\n\n"
                        f"📦 Заказ: <code>{order.order_uid}</code>\n"
                        f"🛍 Товар: <b>{html.escape(item_label)}</b>\n"
                        f"👤 Получатель: <b>{html.escape(order.recipient_username)}</b>\n"
                        f"🔗 TX: <code>{html.escape(result.transaction_id)}</code>\n"
                        f"ℹ️ {confirm_note}"
                    ),
                )
                await self._notify_admins_completed(order, result.transaction_id, payment_hash)

            return True, f"Отправлено {item_label} -> {order.recipient_username} (tx: {result.transaction_id})"

        except Exception as exc:
            err_text = describe_fragment_error(exc)
            logger.exception("Fragment purchase failed for order %s: %s", order.order_uid, exc)
            await self.db.mark_order_paid_failed(order.id, err_text)

            if not order.is_admin_order:
                await self._safe_send_message(
                    order.user_id,
                    (
                        f"⚠️ Оплата по заказу <code>{order.order_uid}</code> получена, "
                        f"но при автоотправке на Fragment произошла ошибка.\n"
                        f"Администратор уже получил уведомление и завершит выдачу вручную."
                    ),
                )
            await self._notify_admins_failed(order, err_text)
            return False, err_text

    async def _safe_clear_invoice_markup(self, order: Order) -> None:
        if order.invoice_chat_id is None or order.invoice_message_id is None:
            return
        try:
            await self.bot.edit_message_reply_markup(
                chat_id=order.invoice_chat_id,
                message_id=order.invoice_message_id,
                reply_markup=None,
            )
        except Exception:
            pass

    async def _notify_user_expired(self, order: Order) -> None:
        if order.is_admin_order:
            return
        item_label = format_order_item(order)
        await self._safe_send_message(
            order.user_id,
            (
                f"⌛ Срок оплаты заказа <code>{order.order_uid}</code> "
                f"({html.escape(item_label)} для {html.escape(order.recipient_username)}) истёк.\n"
                f"Если нужно — оформите новый заказ в меню."
            ),
        )

    async def _notify_admins_completed(self, order: Order, fragment_tx_id: str, payment_hash: str) -> None:
        item_label = format_order_item(order)
        text = (
            f"💰 <b>Новый выполненный заказ</b>\n\n"
            f"📦 Заказ: <code>{order.order_uid}</code>\n"
            f"👤 Покупатель ID: <code>{order.user_id}</code>\n"
            f"🎯 Получатель: <b>{html.escape(order.recipient_username)}</b>\n"
            f"🛍 Товар: <b>{html.escape(item_label)}</b>\n"
            f"💳 Оплачено: <b>{format_decimal(order.pay_amount, 4)} {order.pay_currency}</b> "
            f"(себест. ~{format_decimal(order.cost_ton, 4)} TON)\n"
            f"📥 Вход TX: <code>{html.escape(payment_hash[:24])}...</code>\n"
            f"📤 Fragment TX: <code>{html.escape(fragment_tx_id[:24])}...</code>"
        )
        for admin_id in self.settings.admin_ids:
            await self._safe_send_message(admin_id, text)

    async def _notify_admins_failed(self, order: Order, err_text: str) -> None:
        item_label = format_order_item(order)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🔄 Повторить выкуп на Fragment",
                        callback_data=f"admin:retry:{order.id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="✅ Отметить выполненным вручную",
                        callback_data=f"admin:mark_done:{order.id}",
                    )
                ],
            ]
        )
        text = (
            f"🚨 <b>Сбой автовыдачи оплаченного заказа!</b>\n\n"
            f"📦 Заказ: <code>{order.order_uid}</code>\n"
            f"👤 Покупатель ID: <code>{order.user_id}</code>\n"
            f"🎯 Получатель: <b>{html.escape(order.recipient_username)}</b>\n"
            f"🛍 Товар: <b>{html.escape(item_label)}</b>\n"
            f"💳 Оплачено: <b>{format_decimal(order.pay_amount, 4)} {order.pay_currency}</b>\n"
            f"❌ Ошибка: {html.escape(err_text)}"
        )
        for admin_id in self.settings.admin_ids:
            await self._safe_send_message(admin_id, text, reply_markup=kb)

    async def _safe_send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        try:
            await self.bot.send_message(chat_id=chat_id, text=text, reply_markup=reply_markup)
        except Exception as exc:
            logger.warning("Could not send Telegram message to %s: %s", chat_id, exc)
