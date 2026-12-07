from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from bot.services.pricing import PremiumQuote, StarsQuote, format_decimal

STAR_PRESETS: tuple[int, ...] = (50, 100, 250, 500, 1000, 2500, 5000)
PREMIUM_MONTHS: tuple[int, ...] = (3, 6, 12)

BTN_BUY_STARS = "⭐ Купить звёзды"
BTN_BUY_PREMIUM = "👑 Купить Premium"
BTN_RATE = "📊 Курс и расчёт"
BTN_ORDERS = "📦 Мои заказы"
BTN_HELP = "ℹ️ Помощь"
BTN_ADMIN = "🛠 Админ-панель"

MENU_BUTTON_TEXTS: frozenset[str] = frozenset(
    {
        BTN_BUY_STARS,
        BTN_BUY_PREMIUM,
        BTN_RATE,
        BTN_ORDERS,
        BTN_HELP,
        BTN_ADMIN,
    }
)


def main_menu_kb(*, is_admin: bool) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text=BTN_BUY_STARS), KeyboardButton(text=BTN_BUY_PREMIUM)],
        [KeyboardButton(text=BTN_RATE), KeyboardButton(text=BTN_ORDERS)],
        [KeyboardButton(text=BTN_HELP)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def stars_amount_kb() -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = []
    for amount in STAR_PRESETS:
        row.append(InlineKeyboardButton(text=f"{amount:,} ⭐", callback_data=f"buy:amount:{amount}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(text="✏️ Ввести своё количество", callback_data="buy:amount:custom")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="buy:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def premium_months_kb() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text=f"👑 {months} мес.", callback_data=f"buy:premium:{months}")
            for months in PREMIUM_MONTHS
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data="buy:cancel")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def recipient_kb(self_username: str | None, *, back_callback: str = "buy:back:product") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if self_username:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"👤 Купить себе (@{self_username})",
                    callback_data="buy:recipient:self",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="🎁 Указать другой @username", callback_data="buy:recipient:other")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=back_callback)])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="buy:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def payment_currency_kb(quote: StarsQuote | PremiumQuote) -> InlineKeyboardMarkup:
    ton_text = f"💎 Оплатить {format_decimal(quote.sell_ton, 4)} TON"
    usdt_text = f"💵 Оплатить {format_decimal(quote.sell_usdt, 2)} USDT (TON)"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=ton_text, callback_data="buy:pay:TON")],
            [InlineKeyboardButton(text=usdt_text, callback_data="buy:pay:USDT")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="buy:cancel")],
        ]
    )


def invoice_kb(*, order_id: int, tonkeeper_url: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💎 Оплатить в Tonkeeper", url=tonkeeper_url)],
            [InlineKeyboardButton(text="🔄 Проверить оплату", callback_data=f"order:check:{order_id}")],
            [InlineKeyboardButton(text="❌ Отменить заказ", callback_data=f"order:cancel:{order_id}")],
        ]
    )


def cancel_flow_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="buy:cancel")]]
    )
