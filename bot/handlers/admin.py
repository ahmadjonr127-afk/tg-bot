from __future__ import annotations

import html
import logging
from decimal import Decimal, InvalidOperation

from aiogram import F, Router
from aiogram.filters import BaseFilter, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, TelegramObject
from ton_core import Address

from bot.config import Settings, parse_cookies_raw
from bot.database import Database, OrderStatus
from bot.env_manager import mask_secret
from bot.keyboards.admin_kb import (
    admin_api_provider_kb,
    admin_cancel_kb,
    admin_hub_kb,
    admin_menu_kb,
    admin_orders_kb,
    admin_quick_confirm_kb,
    admin_receiver_kb,
    admin_send_ton_confirm_kb,
    admin_wallet_kb,
    admin_wallet_version_kb,
)
from bot.services.media_cache import MediaCacheService
from bot.services.movie_service import MovieService
from bot.keyboards.user_kb import BTN_ADMIN, MENU_BUTTON_TEXTS
from bot.services.fragment_service import (
    FragmentService,
    describe_fragment_error,
    normalize_ton_address,
    preview_wallet_address,
)
from bot.services.order_processor import OrderProcessor
from bot.services.pricing import format_decimal
from bot.services.ton_watcher import TonWatcher
from bot.utils import format_order_item, human_order_status, make_qr_png, normalize_tg_username

logger = logging.getLogger(__name__)


class IsAdminFilter(BaseFilter):
    """Allow access only to Telegram user IDs configured in ADMIN_IDS."""

    async def __call__(self, event: TelegramObject, settings: Settings) -> bool:
        user = getattr(event, "from_user", None)
        return user is not None and user.id in settings.admin_ids


router = Router(name="admin")
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminFilter())


class AdminFSM(StatesGroup):
    setting_markup = State()
    setting_cookies = State()
    setting_seed = State()
    setting_api_key = State()
    setting_receiver = State()
    send_ton_address = State()
    send_ton_amount = State()
    send_ton_comment = State()
    send_ton_confirm = State()
    quick_recipient = State()
    quick_amount = State()
    quick_confirm = State()


def _parse_cookies_input(raw: str) -> dict[str, str]:
    return parse_cookies_raw(raw)


async def _sync_watcher(watcher: TonWatcher, fragment: FragmentService, settings: Settings) -> None:
    await watcher.reconfigure(
        receiver_address=fragment.receiver_address,
        api_provider=settings.fragment_api_provider,
        api_key=settings.fragment_api_key,
    )


def _derive_preview_address(settings: Settings) -> str:
    if not settings.fragment_seed.strip():
        return ""
    try:
        addr, _ = preview_wallet_address(
            seed=settings.fragment_seed,
            wallet_version=settings.fragment_wallet_version,
            mnemonic_type=settings.resolve_mnemonic_type(),
        )
        return addr
    except Exception:
        return ""


async def _render_admin_home(db: Database, settings: Settings, fragment: FragmentService) -> tuple[str, object]:
    shop = await db.get_shop_settings()
    if fragment.is_ready:
        wallet_line = (
            f"• Кошелёк выкупа: <code>{settings.fragment_wallet_version}</code> "
            f"(<code>{fragment.wallet_address}</code>)\n"
            f"• Кошелёк приёма оплат: <code>{fragment.receiver_address}</code>\n"
        )
    elif fragment.init_error:
        wallet_line = f"🚨 <b>Ошибка кошелька:</b> {html.escape(fragment.init_error)}\n"
    else:
        missing = ", ".join(fragment.missing_items())
        wallet_line = f"⚠️ <b>Fragment не настроен!</b> Заполните в «Кошелёк и настройка» или в .env: <code>{html.escape(missing)}</code>\n"

    text = (
        f"🛠 <b>Админ-панель магазина Telegram Stars</b>\n\n"
        f"• Статус магазина: <b>{'🟢 Включён' if shop.shop_enabled else '🔴 Выключен'}</b>\n"
        f"• Наценка: <b>{format_decimal(shop.markup_percent, 2)}%</b>\n"
        f"{wallet_line}"
        f"• Валюта выкупа на Fragment: <b>{'TON (GRAM)' if shop.fragment_payment_method == 'ton' else 'USDT-TON'}</b>\n"
        f"• Диапазон заказа Stars: <b>{shop.min_stars:,} – {shop.max_stars:,} ⭐</b>"
    )
    return text, admin_menu_kb(shop)


async def _render_wallet_screen(settings: Settings, fragment: FragmentService) -> tuple[str, object]:
    preview_addr = fragment.wallet_address or _derive_preview_address(settings)
    has_seed = bool(settings.fragment_seed.strip())
    mn_label = settings.resolve_mnemonic_type() or settings.fragment_mnemonic_type or "auto"
    api_mask = mask_secret(settings.fragment_api_key)
    custom_recv = settings.receiver_wallet_address.strip()
    recv_display = (
        custom_recv
        if custom_recv
        else (f"{preview_addr} (кошелёк бота)" if preview_addr else "будет совпадать с кошельком бота")
    )

    if not fragment.is_ready:
        missing = ", ".join(fragment.missing_items()) or "нет"
        err_block = f"\n🚨 <b>Ошибка инициализации:</b> {html.escape(fragment.init_error)}" if fragment.init_error else ""
        addr_line = f"\n• Вычисленный адрес: <code>{preview_addr}</code>" if preview_addr else ""
        text = (
            f"💰 <b>Настройка кошелька и Fragment</b>\n\n"
            f"• Тип кошелька: <code>{settings.fragment_wallet_version}</code> (мнемоника: <code>{mn_label}</code>)\n"
            f"• Сид-фраза: <b>{'✅ задана' if has_seed else '❌ не задана'}</b>{addr_line}\n"
            f"• Провайдер TON: <code>{settings.fragment_api_provider}</code> (ключ: <code>{html.escape(api_mask)}</code>)\n"
            f"• Приём оплат на: <code>{html.escape(recv_display)}</code>\n\n"
            f"⚠️ <b>Не заполнено:</b> <code>{html.escape(missing)}</code>{err_block}\n\n"
            f"<i>Используйте кнопки ниже, чтобы привязать кошелёк прямо из бота.</i>"
        )
        return text, admin_wallet_kb(is_ready=False, has_wallet_address=bool(preview_addr))

    try:
        health = await fragment.check_health()
        usdt_str = f"{format_decimal(health.usdt_balance, 2)} USDT" if health.usdt_balance is not None else "неизвестно"
        session_icon = "✅" if health.fragment_session_ok else "❌"
        text = (
            f"💰 <b>Кошелёк и состояние Fragment</b>\n\n"
            f"• Контракт: <code>{settings.fragment_wallet_version}</code> (мнемоника: <code>{mn_label}</code>)\n"
            f"• Провайдер: <code>{settings.fragment_api_provider}</code> (ключ: <code>{html.escape(api_mask)}</code>)\n"
            f"• Адрес кошелька: <code>{health.wallet_address}</code>\n"
            f"• Приём оплат на: <code>{fragment.receiver_address}</code>\n"
            f"• Состояние контракта: <code>{html.escape(health.wallet_state)}</code>\n"
            f"• Баланс TON: <b>{format_decimal(health.gram_balance, 4)} TON</b>\n"
            f"• Баланс USDT: <b>{usdt_str}</b>\n\n"
            f"{session_icon} <b>Сессия Fragment:</b> {html.escape(health.fragment_status_text)}"
        )
    except Exception as exc:
        text = (
            f"⚠️ <b>Ошибка проверки баланса кошелька:</b>\n"
            f"<code>{html.escape(describe_fragment_error(exc))}</code>\n\n"
            f"• Адрес кошелька: <code>{preview_addr}</code>"
        )
    return text, admin_wallet_kb(is_ready=True, has_wallet_address=bool(preview_addr))


async def _render_admin_hub(
    db: Database,
    settings: Settings,
    fragment: FragmentService,
    media_cache: MediaCacheService | None,
    movie_service: MovieService | None,
) -> tuple[str, object]:
    shop = await db.get_shop_settings()
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    movie_cfg = await db.get_movie_settings()
    total_users = await db.get_user_count()
    reg_users = await db.get_registered_user_count()
    lang_stats = await db.get_language_stats()
    lang_summary = ", ".join(f"{k}:{v}" for k, v in sorted(lang_stats.items())) or "—"

    stars_state = "🟢 ВКЛ" if shop.shop_enabled else "🔴 ВЫКЛ"
    frag_state = "✅ подключён" if fragment.is_ready else "⚙️ standby"
    media_state = "🟢 ВКЛ" if media_cfg.media_enabled else "🔴 ВЫКЛ"
    movie_state = "🟢 ВКЛ" if movie_cfg.movies_enabled else "🔴 ВЫКЛ"

    cache_line = ""
    if media_cache is not None:
        cs = await media_cache.get_stats()
        cache_line = f" (кэш: {cs.video_count} видео, {cs.audio_count} MP3)"

    movie_prov = movie_service.resolve_provider(movie_cfg.movie_provider).upper() if movie_service else "IMDB"

    text = (
        f"🛠 <b>Центр управления ботом (3 админ-панели)</b>\n\n"
        f"👥 Пользователей: <b>{total_users}</b> (зарег.: <b>{reg_users}</b>) | Языки: <code>{lang_summary}</code>\n\n"
        f"1️⃣ <b>Звёздный торговец:</b> {stars_state} | Fragment: {frag_state} | Наценка: <b>{format_decimal(shop.markup_percent, 2)}%</b>\n"
        f"2️⃣ <b>Музыка и Видео:</b> {media_state}{cache_line}\n"
        f"3️⃣ <b>Поиск фильмов:</b> {movie_state} (источник: <b>{movie_prov}</b>)\n\n"
        f"Выберите нужную админ-панель ниже 👇"
    )
    return text, admin_hub_kb()


@router.message(Command("admin"))
@router.message(F.text == BTN_ADMIN)
async def cmd_admin(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
    media_cache: MediaCacheService | None = None,
    movie_service: MovieService | None = None,
) -> None:
    await state.clear()
    text, kb = await _render_admin_hub(db, settings, fragment, media_cache, movie_service)
    await message.answer(text, reply_markup=kb)


@router.message(Command("admin_stars"))
async def cmd_admin_stars(message: Message, state: FSMContext, db: Database, settings: Settings, fragment: FragmentService) -> None:
    await state.clear()
    text, kb = await _render_admin_home(db, settings, fragment)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "admin:hub")
async def cb_admin_hub(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
    media_cache: MediaCacheService | None = None,
    movie_service: MovieService | None = None,
) -> None:
    await state.clear()
    text, kb = await _render_admin_hub(db, settings, fragment, media_cache, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data.in_({"admin:menu", "admin:panel:stars"}))
async def cb_admin_menu(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    await state.clear()
    text, kb = await _render_admin_home(db, settings, fragment)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "admin:cancel_fsm")
async def cb_admin_cancel_fsm(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    await cb_admin_menu(callback, state, db, settings, fragment)


@router.callback_query(F.data == "admin:wallet")
async def cb_admin_wallet(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    await state.clear()
    await callback.answer("Проверяю кошелёк и Fragment...")
    text, kb = await _render_wallet_screen(settings, fragment)
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            await callback.message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "admin:wallet:version")
async def cb_wallet_version_menu(callback: CallbackQuery, settings: Settings) -> None:
    if callback.message:
        await callback.message.edit_text(
            (
                "👛 <b>Выберите тип кошелька и формат сид-фразы</b>\n\n"
                "• <b>V5R1</b> — Tonkeeper / MyTonWallet W5 / новый Walt (24 слова)\n"
                "• <b>TG</b> — Telegram Wallet / TON Space (12 или 24 multichain-слова)\n"
                "• <b>V4R2</b> — старые кошельки Tonkeeper / MyTonWallet"
            ),
            reply_markup=admin_wallet_version_kb(settings.fragment_wallet_version, settings.fragment_mnemonic_type),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:wallet:set_ver:"))
async def cb_set_wallet_version(
    callback: CallbackQuery,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    assert callback.data is not None
    version = callback.data.removeprefix("admin:wallet:set_ver:")
    try:
        await fragment.reconfigure_wallet(wallet_version=version)
        await _sync_watcher(watcher, fragment, settings)
        await callback.answer(f"Выбран контракт {version}")
    except Exception as exc:
        await callback.answer(f"Ошибка: {exc}", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=admin_wallet_version_kb(settings.fragment_wallet_version, settings.fragment_mnemonic_type)
        )


@router.callback_query(F.data.startswith("admin:wallet:set_mn:"))
async def cb_set_wallet_mnemonic(
    callback: CallbackQuery,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    assert callback.data is not None
    mode = callback.data.removeprefix("admin:wallet:set_mn:")
    new_mn = None if mode == "auto" else mode
    try:
        await fragment.reconfigure_wallet(mnemonic_type=new_mn)
        await _sync_watcher(watcher, fragment, settings)
        await callback.answer(f"Тип мнемоники: {mode}")
    except Exception as exc:
        await callback.answer(f"Ошибка: {exc}", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=admin_wallet_version_kb(settings.fragment_wallet_version, settings.fragment_mnemonic_type)
        )


@router.callback_query(F.data == "admin:wallet:seed")
async def cb_wallet_seed_prompt(callback: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.set_state(AdminFSM.setting_seed)
    if callback.message:
        await callback.message.edit_text(
            (
                f"🔑 <b>Привязка сид-фразы кошелька</b>\n\n"
                f"Текущий тип кошелька: <code>{settings.fragment_wallet_version}</code>.\n"
                f"Отправьте сид-фразу (12 или 24 слова через пробел).\n\n"
                f"🔒 <i>Бот сразу удалит ваше сообщение из чата и сохранит фразу локально в <code>.env</code>.</i>"
            ),
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
    await callback.answer()


@router.message(AdminFSM.setting_seed, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_wallet_seed(
    message: Message,
    state: FSMContext,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    raw = " ".join((message.text or "").strip().lower().split())
    try:
        await message.delete()
    except Exception:
        pass

    try:
        derived = await fragment.reconfigure_wallet(seed=raw)
        await _sync_watcher(watcher, fragment, settings)
    except Exception as exc:
        await message.answer(
            (
                f"⚠️ Не удалось привязать сид-фразу:\n<code>{html.escape(describe_fragment_error(exc))}</code>\n\n"
                f"Проверьте слова и выбранный тип кошелька (<code>{settings.fragment_wallet_version}</code>), и попробуйте снова."
            ),
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
        return

    await state.clear()
    text, kb = await _render_wallet_screen(settings, fragment)
    await message.answer(
        f"✅ Сид-фраза проверена и сохранена!\nАдрес кошелька: <code>{derived}</code>\n\n{text}",
        reply_markup=kb,
    )


@router.callback_query(F.data == "admin:wallet:api")
async def cb_wallet_api_menu(callback: CallbackQuery, settings: Settings) -> None:
    if callback.message:
        await callback.message.edit_text(
            (
                f"🔐 <b>Блокчейн-провайдер TON</b>\n\n"
                f"• Текущий провайдер: <code>{settings.fragment_api_provider}</code>\n"
                f"• Текущий ключ: <code>{html.escape(mask_secret(settings.fragment_api_key))}</code>\n\n"
                f"Выберите провайдера или введите новый API-ключ:"
            ),
            reply_markup=admin_api_provider_kb(settings.fragment_api_provider),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin:wallet:set_prov:"))
async def cb_wallet_set_provider(
    callback: CallbackQuery,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    assert callback.data is not None
    prov = callback.data.removeprefix("admin:wallet:set_prov:")
    await fragment.reconfigure_wallet(api_provider=prov)
    await _sync_watcher(watcher, fragment, settings)
    await callback.answer(f"Провайдер: {prov}")
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=admin_api_provider_kb(settings.fragment_api_provider))


@router.callback_query(F.data == "admin:wallet:enter_api_key")
async def cb_wallet_enter_api_key(callback: CallbackQuery, state: FSMContext, settings: Settings) -> None:
    await state.set_state(AdminFSM.setting_api_key)
    hint = "tonconsole.com" if settings.fragment_api_provider == "tonapi" else "@tonapibot"
    if callback.message:
        await callback.message.edit_text(
            f"🔑 Отправьте API-ключ для <code>{settings.fragment_api_provider}</code> ({hint}):",
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
    await callback.answer()


@router.message(AdminFSM.setting_api_key, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_wallet_api_key(
    message: Message,
    state: FSMContext,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    api_key = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass
    if len(api_key) < 8:
        await message.answer(
            "⚠️ API-ключ слишком короткий. Проверьте ключ и отправьте снова:",
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
        return
    await fragment.reconfigure_wallet(api_key=api_key)
    await _sync_watcher(watcher, fragment, settings)
    await state.clear()
    text, kb = await _render_wallet_screen(settings, fragment)
    await message.answer(f"✅ API-ключ сохранён!\n\n{text}", reply_markup=kb)


@router.callback_query(F.data == "admin:wallet:receiver")
async def cb_wallet_receiver_prompt(callback: CallbackQuery, state: FSMContext, fragment: FragmentService) -> None:
    await state.set_state(AdminFSM.setting_receiver)
    cur = fragment.receiver_address or "не задан"
    if callback.message:
        await callback.message.edit_text(
            (
                f"📥 <b>Адрес для приёма оплат от покупателей</b>\n\n"
                f"Сейчас оплаты приходят на: <code>{cur}</code>\n\n"
                f"Отправьте TON-адрес (<code>UQ...</code> или <code>EQ...</code>), на который покупатели будут переводить TON/USDT, "
                f"или нажмите кнопку сброса, чтобы использовать ваш основной кошелёк из сид-фразы:"
            ),
            reply_markup=admin_receiver_kb(),
        )
    await callback.answer()


@router.callback_query(F.data == "admin:wallet:receiver_reset")
async def cb_wallet_receiver_reset(
    callback: CallbackQuery,
    state: FSMContext,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    await fragment.reconfigure_wallet(receiver_wallet_address="")
    await _sync_watcher(watcher, fragment, settings)
    await state.clear()
    await callback.answer("Сброшено на основной кошелёк")
    text, kb = await _render_wallet_screen(settings, fragment)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)


@router.message(AdminFSM.setting_receiver, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_wallet_receiver(
    message: Message,
    state: FSMContext,
    settings: Settings,
    fragment: FragmentService,
    watcher: TonWatcher,
) -> None:
    raw = (message.text or "").strip()
    try:
        normalized = normalize_ton_address(raw)
        await fragment.reconfigure_wallet(receiver_wallet_address=normalized)
        await _sync_watcher(watcher, fragment, settings)
    except Exception:
        await message.answer(
            "⚠️ Некорректный адрес TON. Введите адрес формата <code>UQ...</code> или <code>EQ...</code>:",
            reply_markup=admin_receiver_kb(),
        )
        return
    await state.clear()
    text, kb = await _render_wallet_screen(settings, fragment)
    await message.answer(f"✅ Адрес приёма оплат обновлён: <code>{normalized}</code>\n\n{text}", reply_markup=kb)


@router.callback_query(F.data == "admin:wallet:link")
async def cb_wallet_link(callback: CallbackQuery, fragment: FragmentService) -> None:
    if not fragment.is_ready:
        await callback.answer("Сначала завершите настройку кошелька и cookies.", show_alert=True)
        return
    await callback.answer("Привязываю кошелёк к Fragment...")
    ok, msg = await fragment.link_wallet()
    if callback.message:
        await callback.message.answer(msg if ok else f"⚠️ Не удалось привязать кошелёк:\n{html.escape(msg)}")


@router.callback_query(F.data == "admin:wallet:topup_qr")
async def cb_wallet_topup_qr(callback: CallbackQuery, settings: Settings, fragment: FragmentService) -> None:
    addr = fragment.wallet_address or _derive_preview_address(settings)
    if not addr:
        await callback.answer("Сначала задайте сид-фразу кошелька.", show_alert=True)
        return
    qr = make_qr_png(f"ton://transfer/{addr}", filename="shop_wallet_qr.png")
    await callback.answer()
    if callback.message:
        await callback.message.answer_photo(
            photo=qr,
            caption=(
                f"📲 <b>Пополнение кошелька магазина</b>\n\n"
                f"• Адрес (сеть TON): <code>{addr}</code>\n"
                f"• Тип: <code>{settings.fragment_wallet_version}</code>\n\n"
                f"Отправьте сюда <b>TON</b> (или <b>USDT в сети TON</b> + немного TON на газ), "
                f"чтобы бот мог автоматически выкупать заказы на Fragment."
            ),
        )


@router.callback_query(F.data == "admin:wallet:send_ton")
async def cb_wallet_send_ton_start(callback: CallbackQuery, state: FSMContext, fragment: FragmentService) -> None:
    if not fragment.is_ready:
        await callback.answer("Сначала настройте кошелёк.", show_alert=True)
        return
    await state.set_state(AdminFSM.send_ton_address)
    if callback.message:
        await callback.message.edit_text(
            "💸 <b>Отправка TON с кошелька магазина</b>\n\nВведите TON-адрес получателя (<code>UQ...</code> или <code>EQ...</code>):",
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
    await callback.answer()


@router.message(AdminFSM.send_ton_address, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_send_ton_address(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").strip()
    try:
        addr = Address(raw)
        formatted = addr.to_str(is_user_friendly=True, is_bounceable=addr.is_bounceable)
    except Exception:
        await message.answer(
            "⚠️ Неверный TON-адрес. Введите корректный адрес (<code>UQ...</code> или <code>EQ...</code>):",
            reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
        )
        return
    await state.update_data(send_ton_dest=formatted)
    await state.set_state(AdminFSM.send_ton_amount)
    await message.answer(
        f"🎯 Получатель: <code>{formatted}</code>\n\nВведите сумму перевода в <b>TON</b> (например, <code>1.5</code>):",
        reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
    )


@router.message(AdminFSM.send_ton_amount, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_send_ton_amount(message: Message, state: FSMContext) -> None:
    raw = (message.text or "").replace(",", ".").strip()
    try:
        amount = Decimal(raw)
    except InvalidOperation:
        await message.answer("⚠️ Введите корректное число TON (например, <code>0.5</code>):", reply_markup=admin_cancel_kb(back_callback="admin:wallet"))
        return
    if amount <= 0 or amount > Decimal("1000000"):
        await message.answer("⚠️ Сумма должна быть больше 0.", reply_markup=admin_cancel_kb(back_callback="admin:wallet"))
        return
    await state.update_data(send_ton_amount=str(amount))
    await state.set_state(AdminFSM.send_ton_comment)
    await message.answer(
        "✏️ Введите комментарий к переводу (или отправьте <code>-</code>, чтобы отправить без комментария):",
        reply_markup=admin_cancel_kb(back_callback="admin:wallet"),
    )


@router.message(AdminFSM.send_ton_comment, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_send_ton_comment(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    if "send_ton_dest" not in data or "send_ton_amount" not in data:
        await state.clear()
        await message.answer("⚠️ Сессия перевода устарела. Откройте /admin заново.")
        return
    raw_comment = (message.text or "").strip()
    comment = "" if raw_comment == "-" else raw_comment[:200]
    await state.update_data(send_ton_comment=comment, send_ton_busy=False)
    await state.set_state(AdminFSM.send_ton_confirm)
    await message.answer(
        (
            f"💸 <b>Подтверждение перевода TON</b>\n\n"
            f"• Получатель: <code>{html.escape(str(data['send_ton_dest']))}</code>\n"
            f"• Сумма: <b>{html.escape(str(data['send_ton_amount']))} TON</b>\n"
            f"• Комментарий: <code>{html.escape(comment) if comment else 'без комментария'}</code>"
        ),
        reply_markup=admin_send_ton_confirm_kb(),
    )


@router.callback_query(AdminFSM.send_ton_confirm, F.data == "admin:wallet:send_ton_confirm")
async def cb_send_ton_confirm(callback: CallbackQuery, state: FSMContext, fragment: FragmentService) -> None:
    data = await state.get_data()
    if data.get("send_ton_busy"):
        await callback.answer("Перевод уже выполняется...", show_alert=False)
        return
    if "send_ton_dest" not in data or "send_ton_amount" not in data:
        await state.clear()
        await callback.answer("Сессия перевода устарела.", show_alert=True)
        return

    dest = str(data["send_ton_dest"])
    amount = Decimal(str(data["send_ton_amount"]))
    comment = str(data.get("send_ton_comment", ""))
    await state.update_data(send_ton_busy=True)
    await state.clear()
    await callback.answer("Отправляю TON...")
    if callback.message:
        await callback.message.edit_text(f"⏳ Отправляю {amount} TON на <code>{html.escape(dest)}</code>...")

    try:
        intent = await fragment.send_ton(destination=dest, amount_ton=amount, comment=comment)
        if callback.message:
            await callback.message.edit_text(
                f"✅ <b>Перевод отправлен в сеть TON!</b>\n\n"
                f"• Сумма: <b>{format_decimal(amount, 4)} TON</b>\n"
                f"• Получатель: <code>{html.escape(dest)}</code>\n"
                f"• TX hash: <code>{html.escape(intent.msg_hash)}</code>"
            )
    except Exception as exc:
        if callback.message:
            await callback.message.edit_text(f"❌ Ошибка отправки TON:\n<code>{html.escape(describe_fragment_error(exc))}</code>")


@router.callback_query(F.data == "admin:stats")
async def cb_admin_stats(callback: CallbackQuery, db: Database) -> None:
    shop = await db.get_shop_settings()
    stats = await db.get_stats()
    users = await db.get_user_count()
    text = (
        f"📈 <b>Статистика магазина</b>\n\n"
        f"👥 Пользователей в боте: <b>{users}</b>\n"
        f"✅ Выполнено заказов: <b>{stats.completed_orders}</b>\n"
        f"⏳ Ожидают оплаты: <b>{stats.pending_orders}</b>\n"
        f"🚨 Ошибки выдачи (paid_failed): <b>{stats.failed_orders}</b>\n\n"
        f"⭐ Продано/отправлено Stars: <b>{stats.total_stars_sold:,} ⭐</b>\n"
        f"👑 Подарено Premium: <b>{stats.total_premium_sold}</b>\n"
        f"💎 Выручка (TON): <b>{format_decimal(stats.revenue_ton, 4)} TON</b>\n"
        f"💵 Выручка (USDT): <b>{format_decimal(stats.revenue_usdt, 2)} USDT</b>\n"
        f"💸 Расход на Fragment: <b>~{format_decimal(stats.cost_ton, 4)} TON</b>"
    )
    if callback.message:
        await callback.message.edit_text(text, reply_markup=admin_menu_kb(shop))
    await callback.answer()


@router.callback_query(F.data == "admin:toggle_shop")
async def cb_toggle_shop(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    shop = await db.get_shop_settings()
    new_val = "0" if shop.shop_enabled else "1"
    await db.set_setting("shop_enabled", new_val)
    text, kb = await _render_admin_home(db, settings, fragment)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Магазин включён" if new_val == "1" else "Магазин поставлен на паузу")


@router.callback_query(F.data == "admin:toggle_frag_method")
async def cb_toggle_frag_method(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    shop = await db.get_shop_settings()
    new_method = "usdt_ton" if shop.fragment_payment_method == "ton" else "ton"
    await db.set_setting("fragment_payment_method", new_method)
    text, kb = await _render_admin_home(db, settings, fragment)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer(f"Выкуп на Fragment: {new_method}")


@router.callback_query(F.data == "admin:set_markup")
async def cb_set_markup(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminFSM.setting_markup)
    if callback.message:
        await callback.message.edit_text(
            "📊 Введите новую наценку в процентах (например <code>10</code> или <code>7.5</code>, минимум 0):",
            reply_markup=admin_cancel_kb(),
        )
    await callback.answer()


@router.message(AdminFSM.setting_markup, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_set_markup(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    raw = (message.text or "").replace(",", ".").replace("%", "").strip()
    try:
        value = Decimal(raw)
    except InvalidOperation:
        await message.answer("⚠️ Введите корректное число, например <code>12.5</code>:", reply_markup=admin_cancel_kb())
        return
    if value < 0 or value > 500:
        await message.answer("⚠️ Допустимая наценка: от 0 до 500%.", reply_markup=admin_cancel_kb())
        return

    await db.set_setting("markup_percent", str(value))
    await state.clear()
    text, kb = await _render_admin_home(db, settings, fragment)
    await message.answer(f"✅ Наценка обновлена: <b>{format_decimal(value, 2)}%</b>\n\n{text}", reply_markup=kb)


@router.callback_query(F.data == "admin:set_cookies")
async def cb_set_cookies(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminFSM.setting_cookies)
    if callback.message:
        await callback.message.edit_text(
            (
                "🍪 Отправьте новые cookies с <b>fragment.com</b> (сообщение будет автоматически удалено и сохранено в <code>.env</code>):\n\n"
                'Формат 1 (JSON): <code>{"stel_token": "...", "stel_ton_token": "..."}</code>\n'
                "Формат 2 (строка): <code>stel_token=...; stel_ton_token=...</code>"
            ),
            reply_markup=admin_cancel_kb(),
        )
    await callback.answer()


@router.message(AdminFSM.setting_cookies, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_set_cookies(
    message: Message,
    state: FSMContext,
    fragment: FragmentService,
    watcher: TonWatcher,
    db: Database,
    settings: Settings,
) -> None:
    raw = message.text or ""
    try:
        await message.delete()
    except Exception:
        pass

    try:
        cookies = _parse_cookies_input(raw)
        if settings.fragment_seed.strip() and settings.fragment_api_key.strip():
            await fragment.reload_cookies(cookies)
            await _sync_watcher(watcher, fragment, settings)
            health = await fragment.check_health()
            status_line = "✅ Сессия Fragment активна и сохранена в .env!" if health.fragment_session_ok else f"⚠️ {health.fragment_status_text}"
        else:
            await fragment.save_cookies_only(cookies)
            status_line = "✅ Cookies сохранены в .env! Осталось задать сид-фразу и API-ключ."
    except Exception as exc:
        await message.answer(
            f"⚠️ Не удалось применить cookies: {html.escape(str(exc))}\nПопробуйте ещё раз или нажмите Отмена.",
            reply_markup=admin_cancel_kb(),
        )
        return

    await state.clear()
    text, kb = await _render_admin_home(db, settings, fragment)
    await message.answer(f"🍪 {html.escape(status_line)}\n\n{text}", reply_markup=kb)


@router.callback_query(F.data == "admin:orders")
async def cb_admin_orders(callback: CallbackQuery, db: Database) -> None:
    orders = await db.list_orders_by_status(
        (OrderStatus.PAID_FAILED, OrderStatus.FULFILLING, OrderStatus.PENDING),
        limit=15,
    )
    if not orders:
        if callback.message:
            await callback.message.edit_text(
                "✅ Проблемных или активных заказов сейчас нет.",
                reply_markup=admin_orders_kb([], show_recent_btn=True),
            )
        await callback.answer()
        return

    lines = ["📋 <b>Активные и проблемные заказы:</b>\n"]
    for o in orders:
        err = f"\n   ⚠️ {html.escape(o.error_message[:120])}" if o.error_message else ""
        item_label = format_order_item(o)
        lines.append(
            f"• <code>{o.order_uid}</code> | <b>{html.escape(item_label)}</b> → {html.escape(o.recipient_username)}\n"
            f"   💳 {format_decimal(o.pay_amount, 4)} {o.pay_currency} | {human_order_status(o.status)}{err}"
        )

    if callback.message:
        await callback.message.edit_text("\n".join(lines), reply_markup=admin_orders_kb(orders, show_recent_btn=True))
    await callback.answer()


@router.callback_query(F.data == "admin:orders:recent")
async def cb_admin_recent_orders(callback: CallbackQuery, db: Database) -> None:
    orders = await db.list_recent_orders(limit=15)
    if not orders:
        shop = await db.get_shop_settings()
        if callback.message:
            await callback.message.edit_text("📭 Заказов пока ещё не было.", reply_markup=admin_menu_kb(shop))
        await callback.answer()
        return

    lines = ["🕒 <b>Последние 15 заказов:</b>\n"]
    for o in orders:
        item_label = format_order_item(o)
        tag = " [адм]" if o.is_admin_order else ""
        lines.append(
            f"• <code>{o.order_uid}</code>{tag} — <b>{html.escape(item_label)}</b> → {html.escape(o.recipient_username)}\n"
            f"   💳 {format_decimal(o.pay_amount, 4)} {o.pay_currency} | {human_order_status(o.status)}"
        )

    if callback.message:
        await callback.message.edit_text("\n".join(lines), reply_markup=admin_orders_kb(orders, show_recent_btn=False))
    await callback.answer()


@router.callback_query(F.data.startswith("admin:retry:"))
async def cb_admin_retry_order(callback: CallbackQuery, processor: OrderProcessor) -> None:
    assert callback.data is not None
    try:
        order_id = int(callback.data.removeprefix("admin:retry:"))
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return

    await callback.answer("Запускаю повторный выкуп на Fragment...")
    ok, detail = await processor.retry_failed_order(order_id)
    if callback.message:
        prefix = "✅ Повтор успешен!" if ok else "❌ Повтор не удался:"
        await callback.message.answer(f"{prefix}\n<code>{html.escape(detail)}</code>")


@router.callback_query(F.data.startswith("admin:mark_done:"))
async def cb_admin_mark_done(callback: CallbackQuery, db: Database) -> None:
    assert callback.data is not None
    try:
        order_id = int(callback.data.removeprefix("admin:mark_done:"))
    except ValueError:
        await callback.answer("Некорректный ID", show_alert=True)
        return

    done = await db.mark_order_manual_completed(order_id)
    if not done:
        await callback.answer("Можно завершить только заказ со статусом paid_failed.", show_alert=True)
        return
    await callback.answer("Отмечено как выполненное")
    if callback.message:
        await callback.message.answer(f"✅ Заказ #{order_id} отмечен выполненным вручную.")


@router.callback_query(F.data == "admin:quick_send")
async def cb_quick_send(callback: CallbackQuery, state: FSMContext, fragment: FragmentService) -> None:
    if not fragment.is_ready:
        await callback.answer("Сначала настройте кошелёк и cookies.", show_alert=True)
        return
    await state.set_state(AdminFSM.quick_recipient)
    if callback.message:
        await callback.message.edit_text(
            "⚡ <b>Быстрая отправка звёзд (через ваш кошелёк)</b>\n\nВведите <code>@username</code> получателя:",
            reply_markup=admin_cancel_kb(),
        )
    await callback.answer()


@router.message(AdminFSM.quick_recipient, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_quick_recipient(message: Message, state: FSMContext, fragment: FragmentService) -> None:
    normalized = normalize_tg_username(message.text or "")
    if normalized is None:
        await message.answer("⚠️ Введите корректный <code>@username</code>:", reply_markup=admin_cancel_kb())
        return
    try:
        recipient = await fragment.check_recipient(normalized)
    except Exception as exc:
        await message.answer(
            f"⚠️ {html.escape(describe_fragment_error(exc))}\nВведите другой <code>@username</code>:",
            reply_markup=admin_cancel_kb(),
        )
        return

    await state.update_data(
        quick_username=recipient.username,
        quick_name=recipient.name or recipient.username,
    )
    await state.set_state(AdminFSM.quick_amount)
    await message.answer(
        f"✅ Получатель: <b>{html.escape(recipient.name or recipient.username)}</b> (<code>{html.escape(recipient.username)}</code>)\n\n"
        f"Введите количество звёзд (от 50 до 10 000 000):",
        reply_markup=admin_cancel_kb(),
    )


@router.message(AdminFSM.quick_amount, F.text, ~F.text.startswith("/"), ~F.text.in_(MENU_BUTTON_TEXTS))
async def msg_quick_amount(message: Message, state: FSMContext, fragment: FragmentService, db: Database) -> None:
    data = await state.get_data()
    if "quick_username" not in data:
        await state.clear()
        await message.answer("⚠️ Сессия устарела. Откройте /admin заново.")
        return

    raw = (message.text or "").replace(" ", "").replace(",", "").strip()
    if not raw.isdigit():
        await message.answer("⚠️ Введите целое число звёзд:", reply_markup=admin_cancel_kb())
        return
    amount = int(raw)
    if not 50 <= amount <= 10_000_000:
        await message.answer("⚠️ Диапазон Fragment: от 50 до 10 000 000 ⭐.", reply_markup=admin_cancel_kb())
        return

    wait_msg = await message.answer("⏳ Проверяю стоимость и баланс кошелька...")
    try:
        shop = await db.get_shop_settings()
        quote = await fragment.quote_stars(amount, Decimal("0"))
        can_fulfill, reason = await fragment.ensure_wallet_can_fulfill(
            quote.cost_ton,
            quote.cost_usd,
            shop.fragment_payment_method,
        )
    except Exception as exc:
        await wait_msg.edit_text(
            f"⚠️ Ошибка: {html.escape(describe_fragment_error(exc))}",
            reply_markup=admin_cancel_kb(),
        )
        return

    if not can_fulfill:
        await wait_msg.edit_text(f"❌ {html.escape(reason)}", reply_markup=admin_cancel_kb())
        return

    await state.update_data(quick_amount=amount, quick_cost_ton=str(quote.cost_ton), quick_busy=False)
    await state.set_state(AdminFSM.quick_confirm)
    await wait_msg.edit_text(
        (
            f"⚡ <b>Подтверждение отправки</b>\n\n"
            f"🎯 Получатель: <b>{html.escape(str(data.get('quick_name', data['quick_username'])))}</b> "
            f"(<code>{html.escape(str(data['quick_username']))}</code>)\n"
            f"⭐ Количество: <b>{amount:,}</b>\n"
            f"💸 Себестоимость: <b>{format_decimal(quote.cost_ton, 4)} TON</b> (~${format_decimal(quote.cost_usd, 2)})\n"
            f"💳 Списание через: <code>{shop.fragment_payment_method}</code>"
        ),
        reply_markup=admin_quick_confirm_kb(),
    )


@router.callback_query(AdminFSM.quick_confirm, F.data == "admin:quick_confirm")
async def cb_quick_confirm(
    callback: CallbackQuery,
    state: FSMContext,
    processor: OrderProcessor,
) -> None:
    if callback.from_user is None:
        return
    data = await state.get_data()
    if data.get("quick_busy"):
        await callback.answer("Заказ уже отправляется...", show_alert=False)
        return
    if "quick_username" not in data or "quick_amount" not in data or "quick_cost_ton" not in data:
        await state.clear()
        await callback.answer("Сессия устарела. Начните заново.", show_alert=True)
        return

    username = str(data["quick_username"])
    amount = int(data["quick_amount"])
    cost_ton = Decimal(str(data["quick_cost_ton"]))
    await state.update_data(quick_busy=True)
    await state.clear()

    if callback.message:
        await callback.message.edit_text(f"⏳ Покупаю {amount:,} ⭐ для {html.escape(username)} на Fragment...")
    await callback.answer()

    ok, detail = await processor.process_admin_direct_order(
        admin_user_id=callback.from_user.id,
        recipient_username=username,
        stars_amount=amount,
        cost_ton=cost_ton,
    )
    if callback.message:
        prefix = "✅ Звёзды отправлены!" if ok else "❌ Ошибка отправки:"
        await callback.message.edit_text(f"{prefix}\n<code>{html.escape(detail)}</code>")
