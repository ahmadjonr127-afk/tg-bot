from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest
from ton_core import (
    Address,
    Builder,
    Cell,
    CurrencyCollection,
    InternalMsgInfo,
    MessageAny,
    OpCode,
    TextCommentBody,
)

from bot.database import Order, OrderStatus
from bot.services.ton_watcher import TonWatcher, extract_incoming_payment, match_payment_to_order

RECEIVER = Address("UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ")
OFFICIAL_USDT_JETTON_WALLET = Address("EQCxE6mUtQJKFnGfaROTKOt1lZbDiiX1kCixRv7Nw2Id_sDs")
ATTACKER_JETTON_WALLET = Address("0:" + "aa" * 32)
USER_SENDER = Address("0:" + "11" * 32)


def _make_tx(
    *,
    src: Address,
    value_nano: int,
    body: Cell,
    bounced: bool = False,
    aborted: bool = False,
    now: int = 1_750_000_100,
    lt: int = 500_000,
) -> SimpleNamespace:
    info = InternalMsgInfo(
        ihr_disabled=True,
        bounce=not bounced,
        bounced=bounced,
        src=src,
        dest=RECEIVER,
        value=CurrencyCollection(value_nano),
        ihr_fee=0,
        fwd_fee=0,
        created_lt=lt - 1,
        created_at=now - 1,
    )
    raw_msg = MessageAny(info=info, init=None, body=body).serialize()
    parsed_msg = MessageAny.deserialize(raw_msg.begin_parse())
    tx_cell = Builder().store_uint(lt, 64).store_ref(body).end_cell()
    return SimpleNamespace(
        in_msg=parsed_msg,
        description=SimpleNamespace(aborted=aborted),
        cell=tx_cell,
        lt=lt,
        now=now,
    )


def test_extract_native_ton_payment() -> None:
    body = TextCommentBody("STRAA11BB22").serialize()
    tx = _make_tx(src=USER_SENDER, value_nano=1_250_000_000, body=body)
    payment = extract_incoming_payment(
        tx,
        expected_usdt_jetton_wallet_raw=OFFICIAL_USDT_JETTON_WALLET.to_str(False, False),
    )
    assert payment is not None
    assert payment.currency == "TON"
    assert payment.amount == Decimal("1.250000000")
    assert payment.comment == "STRAA11BB22"


def test_extract_official_usdt_payment_inline_and_ref() -> None:
    comment_cell = TextCommentBody("STRUSDT001").serialize()

    # Inline forward_payload (either = 0)
    inline_body = (
        Builder()
        .store_uint(OpCode.JETTON_TRANSFER_NOTIFICATION, 32)
        .store_uint(42, 64)
        .store_coins(3_450_000)
        .store_address(USER_SENDER)
        .store_bit(0)
        .store_cell(comment_cell)
        .end_cell()
    )
    tx_inline = _make_tx(src=OFFICIAL_USDT_JETTON_WALLET, value_nano=50_000_000, body=inline_body)
    p1 = extract_incoming_payment(
        tx_inline,
        expected_usdt_jetton_wallet_raw=OFFICIAL_USDT_JETTON_WALLET.to_str(False, False),
    )
    assert p1 is not None
    assert p1.currency == "USDT"
    assert p1.amount == Decimal("3.450000")
    assert p1.comment == "STRUSDT001"

    # Ref forward_payload (either = 1)
    ref_body = (
        Builder()
        .store_uint(OpCode.JETTON_TRANSFER_NOTIFICATION, 32)
        .store_uint(43, 64)
        .store_coins(10_000_000)
        .store_address(USER_SENDER)
        .store_bit(1)
        .store_ref(comment_cell)
        .end_cell()
    )
    tx_ref = _make_tx(src=OFFICIAL_USDT_JETTON_WALLET, value_nano=50_000_000, body=ref_body)
    p2 = extract_incoming_payment(
        tx_ref,
        expected_usdt_jetton_wallet_raw=OFFICIAL_USDT_JETTON_WALLET.to_str(False, False),
    )
    assert p2 is not None
    assert p2.currency == "USDT"
    assert p2.amount == Decimal("10.000000")
    assert p2.comment == "STRUSDT001"


def test_reject_spoofed_jetton_and_bounced_aborted() -> None:
    comment_cell = TextCommentBody("STRFAKE123").serialize()
    spoofed_body = (
        Builder()
        .store_uint(OpCode.JETTON_TRANSFER_NOTIFICATION, 32)
        .store_uint(1, 64)
        .store_coins(999_000_000)
        .store_address(USER_SENDER)
        .store_bit(1)
        .store_ref(comment_cell)
        .end_cell()
    )
    tx_spoof = _make_tx(src=ATTACKER_JETTON_WALLET, value_nano=50_000_000, body=spoofed_body)
    assert (
        extract_incoming_payment(
            tx_spoof,
            expected_usdt_jetton_wallet_raw=OFFICIAL_USDT_JETTON_WALLET.to_str(False, False),
        )
        is None
    )

    ton_body = TextCommentBody("STRBOUNCE1").serialize()
    tx_bounced = _make_tx(src=USER_SENDER, value_nano=1_000_000_000, body=ton_body, bounced=True)
    assert extract_incoming_payment(tx_bounced, expected_usdt_jetton_wallet_raw=None) is None

    tx_aborted = _make_tx(src=USER_SENDER, value_nano=1_000_000_000, body=ton_body, aborted=True)
    assert extract_incoming_payment(tx_aborted, expected_usdt_jetton_wallet_raw=None) is None


def test_match_payment_to_order_checks() -> None:
    order = Order(
        id=1,
        order_uid="ORD-AA11BB22",
        user_id=123,
        recipient_username="@alice",
        stars_amount=100,
        pay_currency="TON",
        pay_amount=Decimal("0.5500"),
        cost_ton=Decimal("0.5000"),
        markup_percent=Decimal("10"),
        memo="STRAA11BB22",
        status=OrderStatus.PENDING,
        incoming_tx_hash=None,
        fragment_tx_id=None,
        fragment_confirmed=False,
        error_message=None,
        created_at=1_750_000_000,
        expires_at=1_750_001_200,
        paid_at=None,
        completed_at=None,
        is_admin_order=False,
    )
    body = TextCommentBody("STRAA11BB22").serialize()
    exact = extract_incoming_payment(
        _make_tx(src=USER_SENDER, value_nano=550_000_000, body=body, now=1_750_000_050),
        expected_usdt_jetton_wallet_raw=None,
    )
    assert exact is not None
    assert match_payment_to_order(exact, [order]) == order

    underpaid = extract_incoming_payment(
        _make_tx(src=USER_SENDER, value_nano=400_000_000, body=body, now=1_750_000_050),
        expected_usdt_jetton_wallet_raw=None,
    )
    assert underpaid is not None
    assert match_payment_to_order(underpaid, [order]) is None

    too_old = extract_incoming_payment(
        _make_tx(src=USER_SENDER, value_nano=550_000_000, body=body, now=1_749_999_000),
        expected_usdt_jetton_wallet_raw=None,
    )
    assert too_old is not None
    assert match_payment_to_order(too_old, [order]) is None

    lowercase_body = TextCommentBody("straa11bb22").serialize()
    lowercase_payment = extract_incoming_payment(
        _make_tx(src=USER_SENDER, value_nano=550_000_000, body=lowercase_body, now=1_750_000_050),
        expected_usdt_jetton_wallet_raw=None,
    )
    assert lowercase_payment is not None
    assert match_payment_to_order(lowercase_payment, [order]) == order


@pytest.mark.asyncio
async def test_ton_watcher_reconfigure_updates_receiver_and_provider() -> None:
    watcher = TonWatcher(receiver_address="", api_provider="tonapi", api_key="")
    assert watcher.receiver_raw == ""
    await watcher.reconfigure(
        receiver_address=RECEIVER.to_str(True, False),
        api_provider="toncenter",
        api_key="new_key_123",
    )
    try:
        assert watcher.api_provider == "toncenter"
        assert watcher.api_key == "new_key_123"
        assert watcher.receiver_raw == RECEIVER.to_str(False, False)
    finally:
        await watcher.close()
