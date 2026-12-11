from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from bot.i18n import ALL_MENU_BUTTON_TEXTS, BTN_ADMIN, LOCALES, RU, LocaleBundle, get_locale
from bot.services.pricing import PremiumQuote, StarsQuote, format_decimal

STAR_PRESETS: tuple[int, ...] = (50, 100, 250, 500, 1000, 2500, 5000)
PREMIUM_MONTHS: tuple[int, ...] = (3, 6, 12)

BTN_BUY_STARS = RU.btn_buy_stars
BTN_BUY_PREMIUM = RU.btn_buy_premium
BTN_RATE = RU.btn_rate
BTN_ORDERS = RU.btn_orders
BTN_HELP = RU.btn_help

MENU_BUTTON_TEXTS: frozenset[str] = ALL_MENU_BUTTON_TEXTS


def main_menu_kb(*, is_admin: bool, lang: str = "ru") -> ReplyKeyboardMarkup:
    loc = get_locale(lang)
    rows = [
        [KeyboardButton(text=loc.btn_buy_stars), KeyboardButton(text=loc.btn_buy_premium)],
        [KeyboardButton(text=loc.btn_media_hub), KeyboardButton(text=loc.btn_movies)],
        [KeyboardButton(text=loc.btn_profile), KeyboardButton(text=loc.btn_language)],
        [KeyboardButton(text=loc.btn_rate), KeyboardButton(text=loc.btn_orders)],
        [KeyboardButton(text=loc.btn_help)],
    ]
    if is_admin:
        rows.append([KeyboardButton(text=BTN_ADMIN)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def registration_reply_kb(lang: str = "ru") -> ReplyKeyboardMarkup:
    loc = get_locale(lang)
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=loc.btn_share_contact, request_contact=True)],
            [KeyboardButton(text=loc.btn_back_menu)],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def language_inline_kb(current_lang: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=("✅ " if code == current_lang else "") + bundle.label,
            callback_data=f"lang:set:{code}",
        )
        for code, bundle in LOCALES.items()
    ]
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def profile_inline_kb(
    loc: LocaleBundle,
    *,
    is_registered: bool,
    telegram_username: str | None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if not is_registered and telegram_username:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_confirm_my_username.format(username=telegram_username),
                    callback_data="prof:confirm_self",
                )
            ]
        )
    if is_registered:
        rows.append([InlineKeyboardButton(text=loc.btn_update_account, callback_data="prof:edit")])
    rows.append([InlineKeyboardButton(text=loc.btn_language, callback_data="prof:lang")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def welcome_onboarding_kb(loc: LocaleBundle, *, is_registered: bool) -> InlineKeyboardMarkup | None:
    rows: list[list[InlineKeyboardButton]] = []
    row: list[InlineKeyboardButton] = [InlineKeyboardButton(text=loc.btn_language, callback_data="prof:lang")]
    if not is_registered:
        row.append(InlineKeyboardButton(text=loc.btn_profile, callback_data="prof:start"))
    rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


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
        clean = self_username.lstrip("@")
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"👤 Купить себе (@{clean})",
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
