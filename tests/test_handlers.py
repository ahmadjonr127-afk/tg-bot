from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage

from bot.config import Settings
from bot.database import Database, ProductType
from bot.handlers.admin import _parse_cookies_input, router as admin_router
from bot.handlers.user import BuyFlowFSM, cb_create_invoice, router as user_router
from bot.main import run_bot


def test_routers_and_entrypoint_import_cleanly() -> None:
    assert admin_router.name == "admin"
    assert user_router.name == "user"
    assert callable(run_bot)


def test_admin_parse_cookies_formats() -> None:
    assert _parse_cookies_input('{"stel_token": "a", "stel_ton_token": "b"}') == {
        "stel_token": "a",
        "stel_ton_token": "b",
    }
    assert _parse_cookies_input(
        '[{"name": "stel_token", "value": "x1"}, {"name": "stel_ton_token", "value": "x2"}]'
    ) == {
        "stel_token": "x1",
        "stel_ton_token": "x2",
    }
    assert _parse_cookies_input("stel_token=a; stel_ton_token=b; stel_ssid=c") == {
        "stel_token": "a",
        "stel_ton_token": "b",
        "stel_ssid": "c",
    }
    with pytest.raises(ValueError):
        _parse_cookies_input('["not", "a", "dict"]')


@pytest.mark.asyncio
async def test_cb_create_invoice_blocks_double_click_and_stale_state(tmp_path) -> None:
    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=100, user_id=100))

    settings = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        admin_ids=[999],
        db_path=tmp_path / "shop.db",
    )
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    fragment = AsyncMock()
    fragment.receiver_address = "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ"

    try:
        # 1. Stale state (no recipient_username)
        cb_stale = MagicMock()
        cb_stale.from_user = SimpleNamespace(id=100)
        cb_stale.data = "buy:pay:TON"
        cb_stale.answer = AsyncMock()
        await cb_create_invoice(cb_stale, state, db, settings, fragment)
        cb_stale.answer.assert_awaited_once()
        assert "устарела" in cb_stale.answer.call_args.args[0]

        # 2. Double click while creating_invoice=True
        await state.set_state(BuyFlowFSM.choosing_currency)
        await state.update_data(
            product_type=ProductType.STARS,
            stars_amount=100,
            recipient_username="@alice",
            creating_invoice=True,
        )
        cb_dup = MagicMock()
        cb_dup.from_user = SimpleNamespace(id=100)
        cb_dup.data = "buy:pay:TON"
        cb_dup.answer = AsyncMock()
        await cb_create_invoice(cb_dup, state, db, settings, fragment)
        cb_dup.answer.assert_awaited_once()
        assert "уже формируется" in cb_dup.answer.call_args.args[0]
        fragment.quote_stars.assert_not_called()
    finally:
        await db.close()
