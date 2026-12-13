from __future__ import annotations

import io
import re
from decimal import Decimal
from urllib.parse import urlencode

import qrcode
from aiogram.types import BufferedInputFile
from pyfragment.constants.chain import GRAM_DECIMALS, USDT_DECIMALS, USDT_GRAM_MASTER_ADDRESS
from qrcode.image.pil import PilImage

from bot.database import Order, OrderStatus, ProductType

_USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")


def normalize_tg_username(raw: str) -> str | None:
    """Normalize ``@user``, ``user``, or ``https://t.me/user`` to ``@user``; return ``None`` if invalid."""
    text = raw.strip()
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    text = text.lstrip("@").strip()
    if "/" in text or "?" in text:
        return None
    if not _USERNAME_RE.match(text):
        return None
    return f"@{text}"


def to_smallest_units(amount: Decimal, decimals: int) -> int:
    """Convert human-readable TON/USDT amount to smallest integer units."""
    scale = Decimal(10) ** decimals
    return int((amount * scale).to_integral_value())


def build_payment_urls(
    *,
    receiver_address: str,
    currency: str,
    amount: Decimal,
    memo: str,
) -> tuple[str, str]:
    """Return ``(ton_uri_for_qr, tonkeeper_https_url)`` for TON or USDT-TON transfer."""
    if currency == "USDT":
        units = to_smallest_units(amount, USDT_DECIMALS)
        query = urlencode({"amount": units, "jetton": USDT_GRAM_MASTER_ADDRESS, "text": memo})
    else:
        units = to_smallest_units(amount, GRAM_DECIMALS)
        query = urlencode({"amount": units, "text": memo})

    ton_uri = f"ton://transfer/{receiver_address}?{query}"
    tonkeeper_url = f"https://app.tonkeeper.com/transfer/{receiver_address}?{query}"
    return ton_uri, tonkeeper_url


def make_qr_png(payload: str, filename: str = "payment_qr.png") -> BufferedInputFile:
    """Generate an in-memory PNG QR code for a payment URI."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(payload)
    qr.make(fit=True)
    img = qr.make_image(image_factory=PilImage, fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return BufferedInputFile(buf.getvalue(), filename=filename)


def format_product_label(*, product_type: str, stars_amount: int, premium_months: int) -> str:
    """Return a concise human-readable product description (Stars or Premium)."""
    if product_type == ProductType.PREMIUM:
        return f"👑 Premium ({premium_months} мес.)"
    return f"{stars_amount:,} ⭐"


def format_order_item(order: Order) -> str:
    return format_product_label(
        product_type=order.product_type,
        stars_amount=order.stars_amount,
        premium_months=order.premium_months,
    )


def human_order_status(status: str) -> str:
    mapping = {
        OrderStatus.PENDING: "⏳ Ожидает оплаты",
        OrderStatus.FULFILLING: "⚙️ Отправка на Fragment",
        OrderStatus.COMPLETED: "✅ Выполнен",
        OrderStatus.PAID_FAILED: "🚨 Оплачен (ошибка выдачи)",
        OrderStatus.EXPIRED: "⌛ Просрочен",
        OrderStatus.CANCELLED: "❌ Отменён",
    }
    return mapping.get(status, status)
