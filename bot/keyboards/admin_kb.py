from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.database import MediaRuntimeSettings, MovieRuntimeSettings, Order, OrderStatus, ShopSettings
from bot.services.pricing import format_decimal
from bot.utils import format_order_item


def admin_hub_kb() -> InlineKeyboardMarkup:
    """Top-level Admin Hub choosing between the 3 independent admin panels."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⭐ Админка: Звёздный торговец", callback_data="admin:panel:stars")],
            [InlineKeyboardButton(text="🎵 Админка: Музыка и Видео", callback_data="admin:panel:media")],
            [InlineKeyboardButton(text="🎬 Админка: Поиск фильмов", callback_data="admin:panel:movies")],
            [InlineKeyboardButton(text="🔄 Обновить сводку", callback_data="admin:hub")],
        ]
    )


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
            [InlineKeyboardButton(text="⬅️ Выбор админки (3 раздела)", callback_data="admin:hub")],
        ]
    )


def admin_media_kb(
    media_settings: MediaRuntimeSettings,
    *,
    has_youtube_cookies: bool = False,
) -> InlineKeyboardMarkup:
    toggle_text = (
        "🟢 Модуль Музыки/Видео: ВКЛ"
        if media_settings.media_enabled
        else "🔴 Модуль Музыки/Видео: ВЫКЛ"
    )
    max_min = max(1, media_settings.max_audio_duration // 60)
    yt_cookie_btn = "🍪 YouTube Cookies ✅" if has_youtube_cookies else "🍪 YouTube Cookies"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=toggle_text, callback_data="admin_media:toggle")],
            [
                InlineKeyboardButton(text=f"⏱ Лимит аудио: {max_min} мин", callback_data="admin_media:duration"),
                InlineKeyboardButton(text=yt_cookie_btn, callback_data="admin_media:yt_cookies"),
            ],
            [
                InlineKeyboardButton(text="🧹 Очистить temp/", callback_data="admin_media:clear_temp"),
                InlineKeyboardButton(text="🗑 Сбросить file_id кэш", callback_data="admin_media:clear_cache"),
            ],
            [InlineKeyboardButton(text="🔄 Обновить статистику", callback_data="admin_media:home")],
            [InlineKeyboardButton(text="⬅️ Выбор админки (3 раздела)", callback_data="admin:hub")],
        ]
    )


def admin_media_yt_cookies_kb(*, has_youtube_cookies: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if has_youtube_cookies:
        rows.append([InlineKeyboardButton(text="🗑 Удалить YouTube Cookies", callback_data="admin_media:yt_cookies_clear")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data="admin_media:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_media_duration_kb(current_seconds: int) -> InlineKeyboardMarkup:
    presets = (5, 10, 15, 30, 60)
    row = [
        InlineKeyboardButton(
            text=("✅ " if current_seconds == m * 60 else "") + f"{m} мин",
            callback_data=f"admin_media:set_dur:{m * 60}",
        )
        for m in presets
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            row[:3],
            row[3:],
            [InlineKeyboardButton(text="✏️ Ввести своё (в минутах)", callback_data="admin_media:dur_custom")],
            [InlineKeyboardButton(text="⬅️ Назад в админку Музыки", callback_data="admin_media:home")],
        ]
    )


def admin_movies_kb(movie_settings: MovieRuntimeSettings) -> InlineKeyboardMarkup:
    toggle_text = (
        "🟢 Поиск фильмов: ВКЛ"
        if movie_settings.movies_enabled
        else "🔴 Поиск фильмов: ВЫКЛ"
    )
    trailers_text = (
        "🎥 Трейлеры: ВКЛ"
        if movie_settings.trailers_enabled
        else "🎥 Трейлеры: ВЫКЛ"
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=toggle_text, callback_data="admin_movies:toggle")],
            [
                InlineKeyboardButton(
                    text=f"🎯 Источник: {movie_settings.movie_provider.upper()}",
                    callback_data="admin_movies:provider",
                ),
                InlineKeyboardButton(
                    text=trailers_text,
                    callback_data="admin_movies:toggle_trailers",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"📊 Результатов в поиске: {movie_settings.results_limit}",
                    callback_data="admin_movies:limit",
                )
            ],
            [
                InlineKeyboardButton(text="🔑 KINOPOISK_API_KEY", callback_data="admin_movies:key:kinopoisk"),
                InlineKeyboardButton(text="🔑 TMDB_API_KEY", callback_data="admin_movies:key:tmdb"),
            ],
            [InlineKeyboardButton(text="🔑 OMDB_API_KEY", callback_data="admin_movies:key:omdb")],
            [InlineKeyboardButton(text="🔄 Обновить", callback_data="admin_movies:home")],
            [InlineKeyboardButton(text="⬅️ Выбор админки (3 раздела)", callback_data="admin:hub")],
        ]
    )


def admin_movie_provider_kb(current: str) -> InlineKeyboardMarkup:
    providers = [
        ("🤖 Авто (лучший доступный)", "auto"),
        ("🇷🇺 Kinopoisk Unofficial API", "kinopoisk"),
        ("🌍 TMDB API", "tmdb"),
        ("🎬 OMDb API", "omdb"),
        ("🆓 IMDb Public (без ключа)", "imdb"),
    ]
    rows = [
        [
            InlineKeyboardButton(
                text=("✅ " if current == code else "") + label,
                callback_data=f"admin_movies:set_prov:{code}",
            )
        ]
        for label, code in providers
    ]
    rows.append([InlineKeyboardButton(text="⬅️ Назад в админку Фильмов", callback_data="admin_movies:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_movie_limit_kb(current: int) -> InlineKeyboardMarkup:
    row = [
        InlineKeyboardButton(
            text=("✅ " if current == n else "") + str(n),
            callback_data=f"admin_movies:set_lim:{n}",
        )
        for n in (3, 5, 6, 8, 10)
    ]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            row,
            [InlineKeyboardButton(text="⬅️ Назад в админку Фильмов", callback_data="admin_movies:home")],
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
