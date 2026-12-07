from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from pyfragment import PremiumResult, SessionExpiredError, StarsResult, TransferIntent
from pyfragment.enums import PaymentMethod

from bot.config import Settings
from bot.database import Database, OrderStatus, ProductType
from bot.services.order_processor import OrderProcessor
from bot.services.ton_watcher import IncomingPayment


@dataclass
class FakeBot:
    sent: list[tuple[int, str]]
    cleared_markups: list[tuple[int, int]]

    def __init__(self) -> None:
        self.sent = []
        self.cleared_markups = []

    async def send_message(self, chat_id: int, text: str, reply_markup=None) -> None:
        self.sent.append((chat_id, text))

    async def edit_message_reply_markup(self, chat_id: int, message_id: int, reply_markup=None) -> None:
        self.cleared_markups.append((chat_id, message_id))


def _test_settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        admin_ids=[999],
        fragment_seed=" ".join(["abandon"] * 12),
        fragment_api_key="test_key",
        stel_token="t1",
        stel_ton_token="t2",
        db_path=tmp_path / "shop.db",
    )


@pytest.mark.asyncio
async def test_database_atomic_claim_and_replay_protection(tmp_path: Path) -> None:
    db = Database(tmp_path / "db.sqlite")
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    try:
        o1 = await db.create_order(
            user_id=10,
            recipient_username="@alice",
            stars_amount=100,
            pay_currency="TON",
            pay_amount=Decimal("0.55"),
            cost_ton=Decimal("0.50"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
        )
        o2 = await db.create_order(
            user_id=11,
            recipient_username="@bob",
            stars_amount=100,
            pay_currency="TON",
            pay_amount=Decimal("0.55"),
            cost_ton=Decimal("0.50"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
        )

        # First claim succeeds, second claim for same order fails
        assert await db.claim_order_for_fulfillment(o1.id, "tx_hash_unique_1") is True
        assert await db.claim_order_for_fulfillment(o1.id, "tx_hash_unique_2") is False
        # Replaying the exact same tx_hash on another order fails due to UNIQUE constraint
        assert await db.claim_order_for_fulfillment(o2.id, "tx_hash_unique_1") is False

        # Expiration ignores fulfilling orders and expires old pending ones
        expired = await db.expire_stale_orders(now_ts=int(time.time()) + 3600)
        assert [o.id for o in expired] == [o2.id]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_database_migrates_legacy_orders_table(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_uid TEXT NOT NULL UNIQUE,
            user_id INTEGER NOT NULL,
            recipient_username TEXT NOT NULL,
            stars_amount INTEGER NOT NULL,
            pay_currency TEXT NOT NULL,
            pay_amount TEXT NOT NULL,
            cost_ton TEXT NOT NULL,
            markup_percent TEXT NOT NULL,
            memo TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL,
            incoming_tx_hash TEXT UNIQUE,
            fragment_tx_id TEXT,
            fragment_confirmed INTEGER NOT NULL DEFAULT 0,
            error_message TEXT,
            created_at INTEGER NOT NULL,
            expires_at INTEGER NOT NULL,
            paid_at INTEGER,
            completed_at INTEGER,
            is_admin_order INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO orders (
            order_uid, user_id, recipient_username, stars_amount,
            pay_currency, pay_amount, cost_ton, markup_percent,
            memo, status, created_at, expires_at
        ) VALUES (
            'ORD-OLD123', 42, '@legacy', 100,
            'TON', '0.55', '0.50', '10',
            'STROLD123', 'fulfilling', 1750000000, 1750001200
        );
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    try:
        legacy = await db.get_order_by_uid("ORD-OLD123")
        assert legacy is not None
        assert legacy.product_type == ProductType.STARS
        assert legacy.premium_months == 0

        recovered = await db.recover_interrupted_fulfilling()
        assert len(recovered) == 1
        assert recovered[0].status == OrderStatus.PAID_FAILED
        assert "перезапущен" in (recovered[0].error_message or "")

        assert await db.mark_order_manual_completed(legacy.id) is True
        done = await db.get_order(legacy.id)
        assert done is not None
        assert done.status == OrderStatus.COMPLETED
        assert done.fragment_tx_id == "manual_admin"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_recover_interrupted_fulfilling_warns_about_signed_tx(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=settings.default_markup_percent,
        default_min_stars=settings.min_stars,
        default_max_stars=settings.max_stars,
        default_fragment_payment_method=settings.fragment_payment_method,
    )
    try:
        o = await db.create_order(
            user_id=55,
            recipient_username="@signed",
            stars_amount=100,
            pay_currency="TON",
            pay_amount=Decimal("0.55"),
            cost_ton=Decimal("0.50"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
            initial_status=OrderStatus.FULFILLING,
        )
        await db.update_order_fragment_tx(o.id, "signed_hash_abc")

        bot = FakeBot()
        processor = OrderProcessor(
            bot=bot,  # type: ignore[arg-type]
            db=db,
            settings=settings,
            fragment=AsyncMock(),
            watcher=AsyncMock(),
        )
        await processor.recover_interrupted_orders()

        recovered = await db.get_order(o.id)
        assert recovered is not None
        assert recovered.status == OrderStatus.PAID_FAILED
        assert "signed_hash_abc" in (recovered.error_message or "")
        assert any(cid == 999 and "signed_hash_abc" in txt for cid, txt in bot.sent)
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_order_processor_fulfill_and_retry_flow(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=settings.default_markup_percent,
        default_min_stars=settings.min_stars,
        default_max_stars=settings.max_stars,
        default_fragment_payment_method=settings.fragment_payment_method,
    )
    try:
        order = await db.create_order(
            user_id=777,
            recipient_username="@buyer",
            stars_amount=250,
            pay_currency="TON",
            pay_amount=Decimal("1.10"),
            cost_ton=Decimal("1.00"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
        )
        await db.set_order_invoice_message(order.id, 777, 1001)

        bot = FakeBot()
        fragment = AsyncMock()
        fragment.is_ready = True
        fragment.receiver_address = "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ"
        watcher = AsyncMock()
        watcher.configure_receiver = Mock()

        async def _purchase_ok(*, username: str, amount: int, payment_method: str, on_prepared=None):
            if on_prepared is not None:
                await on_prepared(
                    TransferIntent(
                        msg_hash="prepared_msg_hash_123",
                        boc="boc_b64",
                        destination="EQ...",
                        amount_nano=1_000_000_000,
                        comment="250 Stars",
                        payment_method=PaymentMethod.GRAM,
                        req_id="req1",
                        valid_until=9999999999,
                    )
                )
            return StarsResult(
                transaction_id="final_tx_123",
                confirmed=True,
                comment="250 Stars",
                boc="boc_b64",
                username=username,
                amount=amount,
            )

        # 1. Simulate transient Fragment session error first
        fragment.purchase_stars.side_effect = SessionExpiredError("cookie expired")
        watcher.fetch_recent_payments.return_value = [
            IncomingPayment(
                tx_hash="chain_tx_001",
                lt=100,
                timestamp=int(time.time()),
                currency="TON",
                amount=Decimal("1.10"),
                comment=order.memo,
                sender_raw="0:1111",
            )
        ]

        processor = OrderProcessor(
            bot=bot,  # type: ignore[arg-type]
            db=db,
            settings=settings,
            fragment=fragment,
            watcher=watcher,
        )

        res1 = await processor.check_order_now(order.id)
        assert res1.found is True
        assert res1.completed is False
        assert (777, 1001) in bot.cleared_markups
        failed_order = await db.get_order(order.id)
        assert failed_order is not None
        assert failed_order.status == OrderStatus.PAID_FAILED
        assert any(cid == 999 and "Сбой" in txt for cid, txt in bot.sent)

        # 2. Admin retries after refreshing cookies -> succeeds
        fragment.purchase_stars.side_effect = _purchase_ok
        ok, _detail = await processor.retry_failed_order(order.id)
        assert ok is True

        done_order = await db.get_order(order.id)
        assert done_order is not None
        assert done_order.status == OrderStatus.COMPLETED
        assert done_order.fragment_tx_id == "final_tx_123"
        assert done_order.fragment_confirmed is True
        assert any(cid == 777 and "Готово" in txt for cid, txt in bot.sent)

        # 3. Premium order fulfillment
        prem_order = await db.create_order(
            user_id=888,
            recipient_username="@premuser",
            stars_amount=0,
            product_type=ProductType.PREMIUM,
            premium_months=6,
            pay_currency="USDT",
            pay_amount=Decimal("17.60"),
            cost_ton=Decimal("5.00"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
        )
        fragment.purchase_premium.return_value = PremiumResult(
            transaction_id="prem_tx_999",
            confirmed=True,
            comment="Premium 6m",
            boc="boc_prem",
            username="@premuser",
            amount=6,
        )
        watcher.fetch_recent_payments.return_value = [
            IncomingPayment(
                tx_hash="chain_tx_002",
                lt=101,
                timestamp=int(time.time()),
                currency="USDT",
                amount=Decimal("17.60"),
                comment=prem_order.memo.lower(),
                sender_raw="0:2222",
            )
        ]
        res_prem = await processor.check_order_now(prem_order.id)
        assert res_prem.found is True
        assert res_prem.completed is True

        # 4. Direct admin order
        ok_admin, _ = await processor.process_admin_direct_order(
            admin_user_id=999,
            recipient_username="@vip",
            stars_amount=500,
            cost_ton=Decimal("2.00"),
        )
        assert ok_admin is True
        stats = await db.get_stats()
        assert stats.completed_orders == 3
        assert stats.total_stars_sold == 750
        assert stats.total_premium_sold == 1
        assert stats.revenue_ton == Decimal("1.10")
        assert stats.revenue_usdt == Decimal("17.60")
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_check_order_now_handles_provider_error_gracefully(tmp_path: Path) -> None:
    settings = _test_settings(tmp_path)
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=settings.default_markup_percent,
        default_min_stars=settings.min_stars,
        default_max_stars=settings.max_stars,
        default_fragment_payment_method=settings.fragment_payment_method,
    )
    try:
        order = await db.create_order(
            user_id=123,
            recipient_username="@alice",
            stars_amount=100,
            pay_currency="TON",
            pay_amount=Decimal("0.55"),
            cost_ton=Decimal("0.50"),
            markup_percent=Decimal("10"),
            ttl_minutes=20,
        )
        fragment = AsyncMock()
        fragment.is_ready = True
        fragment.receiver_address = "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ"
        watcher = AsyncMock()
        watcher.configure_receiver = Mock()
        watcher.fetch_recent_payments.side_effect = RuntimeError("tonapi 502")

        processor = OrderProcessor(
            bot=FakeBot(),  # type: ignore[arg-type]
            db=db,
            settings=settings,
            fragment=fragment,
            watcher=watcher,
        )
        res = await processor.check_order_now(order.id)
        assert res.found is False
        assert res.completed is False
        assert "Временная ошибка" in res.message
    finally:
        await db.close()
