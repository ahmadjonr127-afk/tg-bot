from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.database import Order, OrderStatus, ShopSettings
from bot.services.pricing import format_decimal
from bot.utils import format_order_item


def admin_menu_kb(shop_settings: ShopSettings) -> InlineKeyboardMarkup:
    toggle_text = (
        "🟢 Магазин: ВКЛ (нажмите чтобы выкл)"
        if shop_settings.shop_enabled
        else "🔴 Магазин: ВЫКЛ (нажмите чтобы вкл)"
    )
    pay_method_label = "TON (GRAM)" if shop_settings.fragment_payment_method == "ton" else "USDT-TON"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="💰 Кошелёк и настройка", callback_data="admin:wallet"),
                InlineKeyboardButton(text="📈 Статистика", callback_data="admin:stats"),
            ],
            [InlineKeyboardButton(text="⚡ Быстрая отправка звёзд", callback_data="admin:quick_send")],
            [InlineKeyboardButton(text="📋 Заказы / Проблемные", callback_data="admin:orders")],
            [
                InlineKeyboardButton(
                    text=f"📊 Наценка: {format_decimal(shop_settings.markup_percent, 2)}%",
                    callback_data="admin:set_markup",
                ),
                InlineKeyboardButton(
                    text=f"💳 Выкуп: {pay_method_label}",
                    callback_data="admin:toggle_frag_method",
                ),
            ],
            [InlineKeyboardButton(text="🍪 Обновить cookies Fragment", callback_data="admin:set_cookies")],
            [InlineKeyboardButton(text=toggle_text, callback_data="admin:toggle_shop")],
        ]
    )


def admin_wallet_kb(*, is_ready: bool, has_wallet_address: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="🔑 Задать Seed-фразу", callback_data="admin:wallet:seed"),
            InlineKeyboardButton(text="👛 Тип кошелька", callback_data="admin:wallet:version"),
        ],
        [
            InlineKeyboardButton(text="🔐 API провайдер / ключ", callback_data="admin:wallet:api"),
            InlineKeyboardButton(text="📥 Адрес приёма оплат", callback_data="admin:wallet:receiver"),
        ],
        [InlineKeyboardButton(text="🍪 Обновить cookies Fragment", callback_data="admin:set_cookies")],
    ]
    if is_ready:
        rows.append([InlineKeyboardButton(text="🔗 Привязать кошелёк к Fragment", callback_data="admin:wallet:link")])
        rows.append(
            [
                InlineKeyboardButton(text="📲 QR пополнения", callback_data="admin:wallet:topup_qr"),
                InlineKeyboardButton(text="💸 Отправить TON", callback_data="admin:wallet:send_ton"),
            ]
        )
    elif has_wallet_address:
        rows.append([InlineKeyboardButton(text="📲 QR пополнения", callback_data="admin:wallet:topup_qr")])
    rows.append(
        [
            InlineKeyboardButton(text="🔄 Обновить статус", callback_data="admin:wallet"),
            InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="admin:menu"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_wallet_version_kb(current_version: str, current_mnemonic: str | None) -> InlineKeyboardMarkup:
    versions = [
        ("V5R1 (Tonkeeper / новый Walt 24 слова)", "V5R1"),
        ("TG (старый TON Space 12/24 multichain)", "TG"),
        ("V4R2 (Tonkeeper / MyTonWallet v4r2)", "V4R2"),
        ("HighloadV2", "HighloadV2"),
        ("HighloadV3R1", "HighloadV3R1"),
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for label, code in versions:
        prefix = "✅ " if current_version == code else ""
        rows.append([InlineKeyboardButton(text=f"{prefix}{label}", callback_data=f"admin:wallet:set_ver:{code}")])

    mn_modes = [
        ("Авто (рекомендуется)", "auto"),
        ("TON (24 слова)", "ton"),
        ("Multichain BIP-39 (12/24)", "multichain"),
    ]
    mn_row: list[InlineKeyboardButton] = []
    cur_mn = current_mnemonic or "auto"
    for label, code in mn_modes:
        prefix = "✅ " if cur_mn == code else ""
        mn_row.append(InlineKeyboardButton(text=f"{prefix}{label}", callback_data=f"admin:wallet:set_mn:{code}"))
    rows.append(mn_row)
    rows.append([InlineKeyboardButton(text="⬅️ К кошельку", callback_data="admin:wallet")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_api_provider_kb(current_provider: str) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                text=("✅ " if current_provider == "tonapi" else "") + "TonAPI (tonconsole.com)",
                callback_data="admin:wallet:set_prov:tonapi",
            ),
            InlineKeyboardButton(
                text=("✅ " if current_provider == "toncenter" else "") + "Toncenter (@tonapibot)",
                callback_data="admin:wallet:set_prov:toncenter",
            ),
        ],
        [InlineKeyboardButton(text="🔑 Ввести новый API-ключ", callback_data="admin:wallet:enter_api_key")],
        [InlineKeyboardButton(text="⬅️ К кошельку", callback_data="admin:wallet")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_receiver_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔄 Использовать кошелёк бота (по умолчанию)",
                    callback_data="admin:wallet:receiver_reset",
                )
            ],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:wallet")],
        ]
    )


def admin_orders_kb(orders: list[Order], *, show_recent_btn: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for order in orders:
        if order.status == OrderStatus.PAID_FAILED:
            label = format_order_item(order)
            rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🔄 Повтор {order.order_uid} ({label})",
                        callback_data=f"admin:retry:{order.id}",
                    ),
                    InlineKeyboardButton(
                        text="✅ Готово",
                        callback_data=f"admin:mark_done:{order.id}",
                    ),
                ]
            )
    if show_recent_btn:
        rows.append([InlineKeyboardButton(text="🕒 История последних заказов", callback_data="admin:orders:recent")])
    rows.append([InlineKeyboardButton(text="🔄 Обновить список", callback_data="admin:orders")])
    rows.append([InlineKeyboardButton(text="⬅️ В админ-меню", callback_data="admin:menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_quick_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Отправить звёзды сейчас", callback_data="admin:quick_confirm")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:cancel_fsm")],
        ]
    )


def admin_send_ton_confirm_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ Подтвердить отправку TON", callback_data="admin:wallet:send_ton_confirm")],
            [InlineKeyboardButton(text="❌ Отмена", callback_data="admin:wallet")],
        ]
    )


def admin_cancel_kb(*, back_callback: str = "admin:cancel_fsm") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data=back_callback)]]
    )
