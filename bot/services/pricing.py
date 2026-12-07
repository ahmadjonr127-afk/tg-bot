from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING


@dataclass(frozen=True, slots=True)
class StarsQuote:
    """Calculated customer and Fragment prices for a Stars order."""

    stars_amount: int
    cost_ton: Decimal
    cost_usd: Decimal
    ton_usd_rate: Decimal
    markup_percent: Decimal
    sell_ton: Decimal
    sell_usdt: Decimal


@dataclass(frozen=True, slots=True)
class PremiumQuote:
    """Calculated customer and Fragment prices for a Telegram Premium gift order."""

    months: int
    cost_ton: Decimal
    cost_usd: Decimal
    ton_usd_rate: Decimal
    markup_percent: Decimal
    sell_ton: Decimal
    sell_usdt: Decimal


def round_up(value: Decimal, decimals: int) -> Decimal:
    """Round a Decimal upward to ``decimals`` decimal places."""
    quantum = Decimal(10) ** -decimals
    return value.quantize(quantum, rounding=ROUND_CEILING)


def format_decimal(value: Decimal, max_decimals: int = 4) -> str:
    """Format Decimal cleanly without trailing zeroes."""
    quantized = value.quantize(Decimal(10) ** -max_decimals)
    text = format(quantized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _compute_marked_up_prices(
    *,
    cost_ton: Decimal,
    ton_usd_rate: Decimal,
    markup_percent: Decimal,
    base_cost_usd: Decimal | None = None,
) -> tuple[Decimal, Decimal, Decimal]:
    if cost_ton <= 0:
        raise ValueError("cost_ton must be positive")
    if ton_usd_rate <= 0:
        raise ValueError("ton_usd_rate must be positive")
    if markup_percent < 0:
        raise ValueError("markup_percent cannot be negative")

    multiplier = Decimal("1") + (markup_percent / Decimal("100"))
    cost_usd = round_up(base_cost_usd if base_cost_usd and base_cost_usd > 0 else cost_ton * ton_usd_rate, 2)
    sell_ton = round_up(cost_ton * multiplier, 4)
    sell_usdt = round_up(cost_usd * multiplier if base_cost_usd and base_cost_usd > 0 else cost_ton * ton_usd_rate * multiplier, 2)
    return cost_usd, sell_ton, sell_usdt


def build_stars_quote(
    *,
    stars_amount: int,
    cost_ton: Decimal,
    ton_usd_rate: Decimal,
    markup_percent: Decimal,
) -> StarsQuote:
    """Compute Fragment cost and marked-up TON / USDT customer prices for Stars."""
    if stars_amount <= 0:
        raise ValueError("stars_amount must be positive")
    cost_usd, sell_ton, sell_usdt = _compute_marked_up_prices(
        cost_ton=cost_ton,
        ton_usd_rate=ton_usd_rate,
        markup_percent=markup_percent,
    )
    return StarsQuote(
        stars_amount=stars_amount,
        cost_ton=cost_ton,
        cost_usd=cost_usd,
        ton_usd_rate=ton_usd_rate,
        markup_percent=markup_percent,
        sell_ton=sell_ton,
        sell_usdt=sell_usdt,
    )


def build_premium_quote(
    *,
    months: int,
    cost_ton: Decimal,
    ton_usd_rate: Decimal,
    markup_percent: Decimal,
    cost_usd: Decimal | None = None,
) -> PremiumQuote:
    """Compute Fragment cost and marked-up TON / USDT customer prices for Telegram Premium."""
    if months not in (3, 6, 12):
        raise ValueError("months must be 3, 6, or 12")
    resolved_cost_usd, sell_ton, sell_usdt = _compute_marked_up_prices(
        cost_ton=cost_ton,
        ton_usd_rate=ton_usd_rate,
        markup_percent=markup_percent,
        base_cost_usd=cost_usd,
    )
    return PremiumQuote(
        months=months,
        cost_ton=cost_ton,
        cost_usd=resolved_cost_usd,
        ton_usd_rate=ton_usd_rate,
        markup_percent=markup_percent,
        sell_ton=sell_ton,
        sell_usdt=sell_usdt,
    )
