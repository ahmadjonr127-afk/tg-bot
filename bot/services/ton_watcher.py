from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Iterable

from pyfragment.constants.chain import GRAM_DECIMALS, USDT_DECIMALS, USDT_GRAM_MASTER_ADDRESS
from pyfragment.enums import ApiProvider
from ton_core import Address, NetworkGlobalID, OpCode, Transaction, to_amount
from tonutils.clients import TonapiClient, ToncenterClient
from tonutils.clients.protocol import ClientProtocol
from tonutils.contracts.jetton import get_wallet_address_get_method
from tonutils.exceptions import ProviderResponseError, RunGetMethodError
from tonutils.types import DEFAULT_HTTP_RETRY_POLICY

from bot.database import Order

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class IncomingPayment:
    """Normalized incoming TON or USDT-TON transfer parsed from chain transaction."""

    tx_hash: str
    lt: int
    timestamp: int
    currency: str  # "TON" or "USDT"
    amount: Decimal
    comment: str
    sender_raw: str


def normalize_raw_address(address: str) -> str:
    return str(Address(address).to_str(is_user_friendly=False))


def _read_text_comment(cs) -> str | None:
    if cs.remaining_bits < 32:
        return None
    opcode = cs.load_uint(32)
    if opcode != OpCode.TEXT_COMMENT:
        return None
    try:
        return str(cs.load_snake_string()).strip()
    except Exception:
        return None


def extract_incoming_payment(
    tx: Transaction,
    *,
    expected_usdt_jetton_wallet_raw: str | None,
) -> IncomingPayment | None:
    """Extract an incoming TON or verified USDT-TON transfer with text comment from a TON transaction."""
    if tx.in_msg is None or not tx.in_msg.is_internal:
        return None

    info = tx.in_msg.info
    if getattr(info, "bounced", False):
        return None
    if getattr(tx.description, "aborted", False):
        return None
    if info.src is None or tx.cell is None:
        return None

    tx_hash = tx.cell.hash.hex()
    sender_raw = info.src.to_str(is_user_friendly=False)

    try:
        cs = tx.in_msg.body.begin_parse()
    except Exception:
        return None

    if cs.remaining_bits < 32:
        return None

    opcode = cs.load_uint(32)

    # 1. Native TON transfer with plain text comment (0x00000000)
    if opcode == OpCode.TEXT_COMMENT:
        try:
            comment = str(cs.load_snake_string()).strip()
        except Exception:
            return None
        if not comment or info.value_coins <= 0:
            return None
        amount_ton = to_amount(int(info.value_coins), GRAM_DECIMALS, precision=GRAM_DECIMALS)
        return IncomingPayment(
            tx_hash=tx_hash,
            lt=int(tx.lt),
            timestamp=int(tx.now),
            currency="TON",
            amount=amount_ton,
            comment=comment,
            sender_raw=sender_raw,
        )

    # 2. TEP-74 Jetton transfer_notification (0x7362d09c) — strictly verify sender is official USDT jetton wallet
    if opcode == OpCode.JETTON_TRANSFER_NOTIFICATION and expected_usdt_jetton_wallet_raw:
        if sender_raw != expected_usdt_jetton_wallet_raw:
            return None
        try:
            _query_id = cs.load_uint(64)
            jetton_units = int(cs.load_coins())
            jetton_sender = cs.load_address()
            if jetton_units <= 0 or cs.remaining_bits < 1:
                return None
            is_ref = cs.load_bit()
            fp = cs.load_ref().begin_parse() if is_ref else cs
            comment = _read_text_comment(fp)
        except Exception:
            return None
        if not comment:
            return None
        amount_usdt = to_amount(jetton_units, USDT_DECIMALS, precision=USDT_DECIMALS)
        return IncomingPayment(
            tx_hash=tx_hash,
            lt=int(tx.lt),
            timestamp=int(tx.now),
            currency="USDT",
            amount=amount_usdt,
            comment=comment,
            sender_raw=jetton_sender.to_str(is_user_friendly=False) if jetton_sender else sender_raw,
        )

    return None


def match_payment_to_order(
    payment: IncomingPayment,
    orders: Iterable[Order],
    *,
    tolerance_ratio: Decimal = Decimal("0.999"),
) -> Order | None:
    """Match an incoming payment to a pending order by memo, currency, timestamp, and amount."""
    for order in orders:
        if payment.currency != order.pay_currency:
            continue
        if payment.comment.strip().upper() != order.memo.upper():
            continue
        # Allow a 2-minute clock skew window before order creation
        if payment.timestamp < order.created_at - 120:
            continue
        min_acceptable = order.pay_amount * tolerance_ratio
        if payment.amount < min_acceptable:
            logger.warning(
                "Underpaid transfer for order %s: got %s %s, expected %s %s (tx=%s)",
                order.order_uid,
                payment.amount,
                payment.currency,
                order.pay_amount,
                order.pay_currency,
                payment.tx_hash,
            )
            continue
        return order
    return None


class TonWatcher:
    """Monitors incoming TON & USDT-TON transfers on the receiver wallet using TonAPI or Toncenter."""

    def __init__(self, *, receiver_address: str, api_provider: str, api_key: str) -> None:
        self.receiver_address = receiver_address
        self.receiver_raw = normalize_raw_address(receiver_address) if receiver_address else ""
        self.api_provider = api_provider
        self.api_key = api_key
        self._client: ClientProtocol | None = None
        self._usdt_jetton_wallet_raw: str | None = None
        self._last_jetton_lookup: float = 0.0

    def configure_receiver(self, receiver_address: str) -> None:
        if receiver_address and receiver_address != self.receiver_address:
            self.receiver_address = receiver_address
            self.receiver_raw = normalize_raw_address(receiver_address)
            self._usdt_jetton_wallet_raw = None

    async def reconfigure(
        self,
        *,
        receiver_address: str,
        api_provider: str,
        api_key: str,
    ) -> None:
        """Apply updated receiver address or TON API provider settings without restarting."""
        provider_changed = api_provider != self.api_provider or api_key != self.api_key
        self.configure_receiver(receiver_address)
        if not receiver_address:
            self.receiver_address = ""
            self.receiver_raw = ""
            self._usdt_jetton_wallet_raw = None
        if provider_changed:
            self.api_provider = api_provider
            self.api_key = api_key
            await self.close()
        if self.receiver_raw and self.api_key and self._client is None:
            await self.start()

    async def start(self) -> None:
        if self._client is not None:
            return
        if not self.receiver_raw or not self.api_key:
            return
        cls = ToncenterClient if self.api_provider == ApiProvider.TONCENTER.value else TonapiClient
        self._client = cls(
            network=NetworkGlobalID.MAINNET,
            api_key=self.api_key,
            retry_policy=DEFAULT_HTTP_RETRY_POLICY,
        )
        await self._client.connect()
        await self._ensure_usdt_jetton_wallet()

    async def close(self) -> None:
        if self._client is not None:
            if self._client.connected:
                await self._client.close()
            self._client = None

    async def _ensure_usdt_jetton_wallet(self) -> str | None:
        now = time.monotonic()
        if self._usdt_jetton_wallet_raw is not None:
            return self._usdt_jetton_wallet_raw
        if now - self._last_jetton_lookup < 30:
            return None
        self._last_jetton_lookup = now
        if self._client is None:
            return None
        try:
            jetton_addr = await get_wallet_address_get_method(
                client=self._client,
                address=USDT_GRAM_MASTER_ADDRESS,
                owner_address=self.receiver_address,
            )
            self._usdt_jetton_wallet_raw = jetton_addr.to_str(is_user_friendly=False)
            logger.info("Derived official USDT Jetton wallet for receiver: %s", self._usdt_jetton_wallet_raw)
        except (ProviderResponseError, RunGetMethodError) as exc:
            logger.warning("Could not resolve USDT jetton wallet yet: %s", exc)
        except Exception as exc:
            logger.warning("Unexpected error resolving USDT jetton wallet: %s", exc)
        return self._usdt_jetton_wallet_raw

    async def fetch_recent_payments(self, limit: int = 100) -> list[IncomingPayment]:
        if not self.receiver_raw or not self.api_key:
            return []
        if self._client is None:
            await self.start()
        if self._client is None:
            return []
        if not self._client.connected:
            await self._client.connect()

        usdt_wallet_raw = await self._ensure_usdt_jetton_wallet()
        transactions = await self._client.get_transactions(self.receiver_raw, limit=limit)
        payments: list[IncomingPayment] = []
        for tx in transactions:
            parsed = extract_incoming_payment(tx, expected_usdt_jetton_wallet_raw=usdt_wallet_raw)
            if parsed is not None:
                payments.append(parsed)
        return payments
