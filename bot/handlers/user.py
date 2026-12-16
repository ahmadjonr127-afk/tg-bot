from __future__ import annotations

from contextlib import suppress
import html
import logging
from decimal import Decimal

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, MenuButtonCommands, Message

from bot.config import Settings
from bot.database import Database, OrderStatus, ProductType
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LOCALES, get_locale
from bot.keyboards.media_kb import media_hub_inline_kb
from bot.keyboards.movie_kb import movies_prompt_inline_kb
from bot.keyboards.user_kb import (
    BTN_BUY_PREMIUM,
    BTN_BUY_STARS,
    PREMIUM_MONTHS,
    cancel_flow_kb,
    invoice_kb,
    main_menu_kb,
    payment_currency_kb,
    premium_months_kb,
    recipient_kb,
    stars_amount_kb,
    welcome_onboarding_kb,
)
from bot.services.fragment_service import FragmentService, describe_fragment_error
from bot.services.order_processor import OrderProcessor
from bot.services.pricing import PremiumQuote, StarsQuote, build_stars_quote, format_decimal
from bot.utils import (
    build_payment_urls,
    format_order_item,
    format_product_label,
    human_order_status,
    make_qr_png,
    normalize_tg_username,
)

logger = logging.getLogger(__name__)
router = Router(name="user")

BUY_STARS_TEXTS = frozenset(loc.btn_buy_stars for loc in LOCALES.values())
BUY_PREMIUM_TEXTS = frozenset(loc.btn_buy_premium for loc in LOCALES.values())
RATE_TEXTS = frozenset(loc.btn_rate for loc in LOCALES.values())
ORDERS_TEXTS = frozenset(loc.btn_orders for loc in LOCALES.values())
HELP_TEXTS = frozenset(loc.btn_help for loc in LOCALES.values())


class BuyFlowFSM(StatesGroup):
    choosing_amount = State()
    entering_custom_amount = State()
    choosing_premium_months = State()
    choosing_recipient = State()
    entering_recipient = State()
    choosing_currency = State()


def _is_admin(user_id: int, settings: Settings) -> bool:
    return user_id in settings.admin_ids


async def _register_user(db: Database, message: Message) -> None:
    if message.from_user is None:
        return
    await db.upsert_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        full_name=message.from_user.full_name,
    )


async def _get_preferred_self_username(db: Database, user_id: int | None, tg_username: str | None) -> str | None:
    if tg_username:
        return tg_username
    if user_id is None:
        return None
    profile = await db.get_user_profile(user_id)
    if profile and profile.account_username:
        return profile.account_username.lstrip("@")
    return None


async def _can_open_shop(
    message: Message,
    settings: Settings,
    db: Database,
    fragment: FragmentService,
) -> bool:
    if not fragment.is_ready:
        await message.answer("⚙️ Магазин настраивается: ещё не подключён кошелёк и сессия Fragment.")
        return False
    shop = await db.get_shop_settings()
    is_admin = message.from_user is not None and _is_admin(message.from_user.id, settings)
    if not shop.shop_enabled and not is_admin:
        await message.answer("🔴 Приём новых заказов временно приостановлен на техобслуживание. Попробуйте позже.")
        return False
    return True


@router.message(CommandStart())
@router.message(Command("menu"))
async def cmd_start(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    command: CommandObject | None = None,
) -> None:
    await state.clear()
    await _register_user(db, message)
    if message.bot is not None and message.chat.type == "private":
        with suppress(Exception):
            await message.bot.set_chat_menu_button(
                chat_id=message.chat.id,
                menu_button=MenuButtonCommands(),
            )
    user = message.from_user
    is_admin = user is not None and _is_admin(user.id, settings)
    lang = await db.get_user_language(user.id, default=settings.default_lang) if user else settings.default_lang
    loc = get_locale(lang)

    deep_arg = (command.args or "").strip().lower() if command and command.args else ""
    if deep_arg == "movies":
        from bot.handlers.movies import MoviesFSM

        movie_cfg = await db.get_movie_settings()
        if not movie_cfg.movies_enabled and not is_admin:
            await message.answer(loc.movies_disabled, reply_markup=main_menu_kb(is_admin=is_admin, lang=lang))
            return
        await state.set_state(MoviesFSM.waiting_query)
        await message.answer(loc.movies_prompt, reply_markup=movies_prompt_inline_kb(loc))
        return
    if deep_arg == "music":
        await message.answer(loc.media_hub_prompt, reply_markup=media_hub_inline_kb(loc))
        return

    profile = await db.get_user_profile(user.id) if user else None
    is_registered = bool(profile and profile.is_registered)

    name = html.escape(user.first_name if user else "друг")
    reg_hint = ""
    if not is_registered:
        reg_hint = f"\n\n💡 <i>{loc.btn_profile}: /register | {loc.btn_language}: /lang</i>"

    id_hint = ""
    if not settings.admin_ids and user is not None:
        id_hint = (
            f"\n\n🆔 <b>Ваш Telegram ID:</b> <code>{user.id}</code>\n"
            f"<i>Добавьте его в ADMIN_IDS в .env, чтобы получить доступ к админ-панели.</i>"
        )

    await message.answer(
        loc.welcome_text.format(name=name, reg_hint=reg_hint, id_hint=id_hint),
        reply_markup=main_menu_kb(is_admin=is_admin, lang=lang),
    )
    if not is_registered:
        onboarding_kb = welcome_onboarding_kb(loc, is_registered=False)
        if onboarding_kb is not None:
            await message.answer(loc.choose_language_title, reply_markup=onboarding_kb)


@router.message(Command("help"))
@router.message(F.text.in_(HELP_TEXTS))
async def cmd_help(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)

    support = (
        f"\n\n🆘 Support: {html.escape(settings.support_contact)}"
        if settings.support_contact.strip()
        else ""
    )
    await message.answer(
        loc.help_text.format(
            upload_mb=settings.max_upload_bytes // (1024 * 1024),
            getfile_mb=settings.max_getfile_bytes // (1024 * 1024),
            max_minutes=max(1, settings.max_audio_duration // 60),
            support=support,
        )
    )


@router.message(Command("rate"))
@router.message(F.text.in_(RATE_TEXTS))
async def cmd_rate(message: Message, state: FSMContext, db: Database, fragment: FragmentService) -> None:
    await state.clear()
    if not fragment.is_ready:
        await message.answer("⚙️ Кошелёк и сессия Fragment ещё не настроены администратором.")
        return
    shop = await db.get_shop_settings()
    wait_msg = await message.answer("⏳ Загружаю актуальный курс Fragment...")
    try:
        q100 = await fragment.quote_stars(100, shop.markup_percent)
        q1000 = build_stars_quote(
            stars_amount=1000,
            cost_ton=q100.cost_ton * Decimal("10"),
            ton_usd_rate=q100.ton_usd_rate,
            markup_percent=shop.markup_percent,
        )
        per_star_usd = q100.sell_usdt / Decimal("100")

        prem_lines = ""
        try:
            prem_pkgs = await fragment.get_premium_packages()
            if prem_pkgs:
                prem_items: list[str] = []
                for months in PREMIUM_MONTHS:
                    pkg = next((p for p in prem_pkgs if p.months == months), None)
                    if pkg is not None:
                        pq = await fragment.quote_premium(months, shop.markup_percent)
                        prem_items.append(
                            f"• <b>{months} мес.</b> = <code>{format_decimal(pq.sell_ton, 4)} TON</code> "
                            f"| <code>{format_decimal(pq.sell_usdt, 2)} USDT</code>"
                        )
                if prem_items:
                    prem_lines = "\n\n👑 <b>Telegram Premium:</b>\n" + "\n".join(prem_items)
        except Exception as exc:
            logger.debug("Could not include Premium rates in /rate: %s", exc)

        text = (
            f"📊 <b>Актуальный курс магазина</b>\n\n"
            f"⭐ <b>Telegram Stars:</b>\n"
            f"• <b>1 ⭐</b> ≈ <code>{format_decimal(per_star_usd, 4)} USDT</code>\n"
            f"• <b>100 ⭐</b> = <code>{format_decimal(q100.sell_ton, 4)} TON</code> "
            f"| <code>{format_decimal(q100.sell_usdt, 2)} USDT</code>\n"
            f"• <b>1 000 ⭐</b> = <code>{format_decimal(q1000.sell_ton, 4)} TON</code> "
            f"| <code>{format_decimal(q1000.sell_usdt, 2)} USDT</code>"
            f"{prem_lines}\n\n"
            f"💱 Курс TON/USD: <code>${format_decimal(q100.ton_usd_rate, 2)}</code>\n"
            f"Нажмите <b>{BTN_BUY_STARS}</b> или <b>{BTN_BUY_PREMIUM}</b>, чтобы оформить заказ!"
        )
        await wait_msg.edit_text(text)
    except Exception as exc:
        logger.warning("Failed to fetch rate: %s", exc)
        await wait_msg.edit_text(
            f"⚠️ Не удалось получить актуальный курс Fragment:\n{html.escape(describe_fragment_error(exc))}"
        )


@router.message(Command("orders"))
@router.message(F.text.in_(ORDERS_TEXTS))
async def cmd_my_orders(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    if message.from_user is None:
        return
    orders = await db.list_user_orders(message.from_user.id, limit=10)
    if not orders:
        await message.answer("📦 У вас пока нет заказов. Нажмите <b>⭐ Купить звёзды</b>, чтобы оформить первый!")
        return

    lines = ["📦 <b>Ваши последние заказы:</b>\n"]
    for o in orders:
        tx_part = f"\n   🔗 TX: <code>{html.escape(o.fragment_tx_id[:20])}...</code>" if o.fragment_tx_id else ""
        item_label = format_order_item(o)
        lines.append(
            f"• <code>{o.order_uid}</code> — <b>{html.escape(item_label)}</b> → {html.escape(o.recipient_username)}\n"
            f"   💳 {format_decimal(o.pay_amount, 4)} {o.pay_currency} | {human_order_status(o.status)}{tx_part}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("buy"))
@router.message(F.text.in_(BUY_STARS_TEXTS))
async def start_buy_stars_flow(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    await _register_user(db, message)
    if not await _can_open_shop(message, settings, db, fragment):
        return

    shop = await db.get_shop_settings()
    await state.clear()
    await state.update_data(product_type=ProductType.STARS)
    await state.set_state(BuyFlowFSM.choosing_amount)
    await message.answer(
        (
            f"⭐ <b>Покупка Telegram Stars</b>\n\n"
            f"Выберите количество звёзд или введите своё число "
            f"(от <b>{shop.min_stars:,}</b> до <b>{shop.max_stars:,}</b>):"
        ),
        reply_markup=stars_amount_kb(),
    )


@router.message(Command("premium"))
@router.message(F.text.in_(BUY_PREMIUM_TEXTS))
async def start_buy_premium_flow(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    await _register_user(db, message)
    if not await _can_open_shop(message, settings, db, fragment):
        return

    await state.clear()
    await state.update_data(product_type=ProductType.PREMIUM)
    await state.set_state(BuyFlowFSM.choosing_premium_months)
    await message.answer(
        "👑 <b>Покупка Telegram Premium</b>\n\nВыберите срок подписки:",
        reply_markup=premium_months_kb(),
    )


@router.callback_query(F.data == "buy:cancel")
async def cb_buy_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if callback.message:
        await callback.message.edit_text("❌ Оформление заказа отменено.")
    await callback.answer()


@router.callback_query(F.data == "buy:back:product")
async def cb_back_to_product(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    product_type = str(data.get("product_type", ProductType.STARS))
    if product_type == ProductType.PREMIUM:
        await state.set_state(BuyFlowFSM.choosing_premium_months)
        if callback.message:
            await callback.message.edit_text(
                "👑 <b>Покупка Telegram Premium</b>\n\nВыберите срок подписки:",
                reply_markup=premium_months_kb(),
            )
    else:
        shop = await db.get_shop_settings()
        await state.set_state(BuyFlowFSM.choosing_amount)
        if callback.message:
            await callback.message.edit_text(
                f"⭐ Выберите количество звёзд (от <b>{shop.min_stars:,}</b> до <b>{shop.max_stars:,}</b>):",
                reply_markup=stars_amount_kb(),
            )
    await callback.answer()


@router.callback_query(BuyFlowFSM.choosing_premium_months, F.data.startswith("buy:premium:"))
async def cb_choose_premium_months(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    assert callback.data is not None
    try:
        months = int(callback.data.removeprefix("buy:premium:"))
    except ValueError:
        await callback.answer("Некорректный срок", show_alert=True)
        return
    if months not in PREMIUM_MONTHS:
        await callback.answer("Выберите 3, 6 или 12 месяцев.", show_alert=True)
        return

    await state.update_data(product_type=ProductType.PREMIUM, premium_months=months, stars_amount=0)
    await state.set_state(BuyFlowFSM.choosing_recipient)
    uid = callback.from_user.id if callback.from_user else None
    tg_un = callback.from_user.username if callback.from_user else None
    self_username = await _get_preferred_self_username(db, uid, tg_un)
    if callback.message:
        await callback.message.edit_text(
            f"👑 Выбрано: <b>Telegram Premium ({months} мес.)</b>\n\nКому подарить подписку?",
            reply_markup=recipient_kb(self_username),
        )
    await callback.answer()


@router.callback_query(BuyFlowFSM.choosing_amount, F.data == "buy:amount:custom")
async def cb_custom_amount(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    shop = await db.get_shop_settings()
    await state.set_state(BuyFlowFSM.entering_custom_amount)
    if callback.message:
        await callback.message.edit_text(
            f"✏️ Введите целое количество звёзд от <b>{shop.min_stars:,}</b> до <b>{shop.max_stars:,}</b>:",
            reply_markup=cancel_flow_kb(),
        )
    await callback.answer()


@router.callback_query(BuyFlowFSM.choosing_amount, F.data.startswith("buy:amount:"))
async def cb_preset_amount(callback: CallbackQuery, state: FSMContext, db: Database) -> None:
    assert callback.data is not None
    raw_val = callback.data.removeprefix("buy:amount:")
    try:
        amount = int(raw_val)
    except ValueError:
        await callback.answer("Некорректное количество", show_alert=True)
        return

    shop = await db.get_shop_settings()
    if not shop.min_stars <= amount <= shop.max_stars:
        await callback.answer(
            f"Допустимый диапазон: от {shop.min_stars:,} до {shop.max_stars:,} ⭐",
            show_alert=True,
        )
        return

    await state.update_data(product_type=ProductType.STARS, stars_amount=amount, premium_months=0)
    await state.set_state(BuyFlowFSM.choosing_recipient)
    uid = callback.from_user.id if callback.from_user else None
    tg_un = callback.from_user.username if callback.from_user else None
    self_username = await _get_preferred_self_username(db, uid, tg_un)
    if callback.message:
        await callback.message.edit_text(
            f"⭐ Выбрано: <b>{amount:,} ⭐</b>\n\nКому отправить звёзды?",
            reply_markup=recipient_kb(self_username),
        )
    await callback.answer()


@router.message(BuyFlowFSM.entering_custom_amount, F.text, ~F.text.startswith("/"), ~F.text.in_(ALL_MENU_BUTTON_TEXTS))
async def msg_custom_amount(message: Message, state: FSMContext, db: Database) -> None:
    raw = (message.text or "").replace(" ", "").replace(",", "").strip()
    if not raw.isdigit():
        await message.answer("⚠️ Введите только целое число (например, <code>350</code>):", reply_markup=cancel_flow_kb())
        return

    amount = int(raw)
    shop = await db.get_shop_settings()
    if not shop.min_stars <= amount <= shop.max_stars:
        await message.answer(
            f"⚠️ Количество должно быть от <b>{shop.min_stars:,}</b> до <b>{shop.max_stars:,}</b> ⭐.",
            reply_markup=cancel_flow_kb(),
        )
        return

    await state.update_data(product_type=ProductType.STARS, stars_amount=amount, premium_months=0)
    await state.set_state(BuyFlowFSM.choosing_recipient)
    uid = message.from_user.id if message.from_user else None
    tg_un = message.from_user.username if message.from_user else None
    self_username = await _get_preferred_self_username(db, uid, tg_un)
    await message.answer(
        f"⭐ Выбрано: <b>{amount:,} ⭐</b>\n\nКому отправить звёзды?",
        reply_markup=recipient_kb(self_username),
    )


@router.callback_query(BuyFlowFSM.choosing_recipient, F.data == "buy:recipient:other")
async def cb_recipient_other(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(BuyFlowFSM.entering_recipient)
    if callback.message:
        await callback.message.edit_text(
            "✏️ Введите <code>@username</code> получателя (или ссылку <code>https://t.me/username</code>):",
            reply_markup=cancel_flow_kb(),
        )
    await callback.answer()


@router.callback_query(BuyFlowFSM.choosing_recipient, F.data == "buy:recipient:self")
async def cb_recipient_self(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    fragment: FragmentService,
) -> None:
    uid = callback.from_user.id if callback.from_user else None
    tg_un = callback.from_user.username if callback.from_user else None
    username = await _get_preferred_self_username(db, uid, tg_un)
    if not username:
        await callback.answer("У вашего аккаунта не задан @username в Telegram.", show_alert=True)
        return

    data = await state.get_data()
    if "product_type" not in data:
        await state.clear()
        await callback.answer("Сессия оформления устарела. Начните заново через меню.", show_alert=True)
        return

    await callback.answer("Проверяю аккаунт и цену...")
    if callback.message:
        await _prepare_currency_step(
            target_msg=callback.message,
            state=state,
            db=db,
            fragment=fragment,
            username=f"@{username.lstrip('@')}",
            edit=True,
        )


@router.message(BuyFlowFSM.entering_recipient, F.text, ~F.text.startswith("/"), ~F.text.in_(ALL_MENU_BUTTON_TEXTS))
async def msg_recipient_username(
    message: Message,
    state: FSMContext,
    db: Database,
    fragment: FragmentService,
) -> None:
    normalized = normalize_tg_username(message.text or "")
    if normalized is None:
        await message.answer(
            "⚠️ Неверный формат username. Введите например <code>@durov</code> или <code>https://t.me/durov</code>:",
            reply_markup=cancel_flow_kb(),
        )
        return

    data = await state.get_data()
    if "product_type" not in data:
        await state.clear()
        await message.answer("Сессия оформления устарела. Начните заново из меню.")
        return

    wait_msg = await message.answer("⏳ Проверяю получателя и рассчитываю стоимость на Fragment...")
    await _prepare_currency_step(
        target_msg=wait_msg,
        state=state,
        db=db,
        fragment=fragment,
        username=normalized,
        edit=True,
    )


async def _fetch_quote_for_state(
    data: dict[str, object],
    shop_markup: Decimal,
    fragment: FragmentService,
) -> StarsQuote | PremiumQuote:
    product_type = str(data.get("product_type", ProductType.STARS))
    if product_type == ProductType.PREMIUM:
        months = int(data["premium_months"])
        return await fragment.quote_premium(months, shop_markup)
    stars_amount = int(data["stars_amount"])
    return await fragment.quote_stars(stars_amount, shop_markup)


async def _prepare_currency_step(
    *,
    target_msg: Message,
    state: FSMContext,
    db: Database,
    fragment: FragmentService,
    username: str,
    edit: bool,
) -> None:
    data = await state.get_data()
    product_type = str(data.get("product_type", ProductType.STARS))
    stars_amount = int(data.get("stars_amount", 0))
    premium_months = int(data.get("premium_months", 0))

    try:
        if product_type == ProductType.PREMIUM:
            recipient = await fragment.check_premium_recipient(username, months=premium_months)
        else:
            recipient = await fragment.check_recipient(username)
        shop = await db.get_shop_settings()
        quote = await _fetch_quote_for_state(data, shop.markup_percent, fragment)
    except Exception as exc:
        err = describe_fragment_error(exc)
        text = f"⚠️ Не удалось проверить получателя/цену:\n<b>{html.escape(err)}</b>\n\nПопробуйте другой @username или нажмите Отмена."
        if edit:
            await target_msg.edit_text(text, reply_markup=cancel_flow_kb())
        else:
            await target_msg.answer(text, reply_markup=cancel_flow_kb())
        return

    await state.update_data(
        recipient_username=recipient.username,
        recipient_name=recipient.name or recipient.username,
        cost_ton=str(quote.cost_ton),
        cost_usd=str(quote.cost_usd),
        markup_percent=str(quote.markup_percent),
        sell_ton=str(quote.sell_ton),
        sell_usdt=str(quote.sell_usdt),
        creating_invoice=False,
    )
    await state.set_state(BuyFlowFSM.choosing_currency)

    display_name = html.escape(recipient.name or recipient.username)
    item_label = format_product_label(
        product_type=product_type,
        stars_amount=stars_amount,
        premium_months=premium_months,
    )
    text = (
        f"✅ <b>Получатель найден!</b>\n\n"
        f"👤 Аккаунт: <b>{display_name}</b> (<code>{html.escape(recipient.username)}</code>)\n"
        f"🛍 Товар: <b>{html.escape(item_label)}</b>\n\n"
        f"💰 <b>К оплате:</b>\n"
        f"• В TON: <code>{format_decimal(quote.sell_ton, 4)} TON</code>\n"
        f"• В USDT (TON): <code>{format_decimal(quote.sell_usdt, 2)} USDT</code>\n\n"
        f"Выберите удобный способ оплаты 👇"
    )
    kb = payment_currency_kb(quote)
    if edit:
        await target_msg.edit_text(text, reply_markup=kb)
    else:
        await target_msg.answer(text, reply_markup=kb)


@router.callback_query(BuyFlowFSM.choosing_currency, F.data.startswith("buy:pay:"))
async def cb_create_invoice(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    fragment: FragmentService,
) -> None:
    if callback.from_user is None or callback.data is None:
        return
    currency = callback.data.removeprefix("buy:pay:")
    if currency not in ("TON", "USDT"):
        await callback.answer("Неизвестная валюта", show_alert=True)
        return

    data = await state.get_data()
    if data.get("creating_invoice"):
        await callback.answer("Счёт уже формируется, подождите секунду...", show_alert=False)
        return
    if "recipient_username" not in data or "product_type" not in data:
        await state.clear()
        await callback.answer("Сессия оформления устарела. Начните заново из меню.", show_alert=True)
        return

    await state.update_data(creating_invoice=True)
    product_type = str(data["product_type"])
    stars_amount = int(data.get("stars_amount", 0))
    premium_months = int(data.get("premium_months", 0))
    recipient_username = str(data["recipient_username"])

    await callback.answer("Формирую счёт на оплату...")

    shop = await db.get_shop_settings()
    is_admin = _is_admin(callback.from_user.id, settings)
    if not shop.shop_enabled and not is_admin:
        if callback.message:
            await callback.message.edit_text("🔴 Магазин временно отключён. Попробуйте позже.")
        await state.clear()
        return

    try:
        quote = await _fetch_quote_for_state(data, shop.markup_percent, fragment)
        can_fulfill, reason = await fragment.ensure_wallet_can_fulfill(
            quote.cost_ton,
            quote.cost_usd,
            shop.fragment_payment_method,
        )
    except Exception as exc:
        err = describe_fragment_error(exc)
        if callback.message:
            await callback.message.edit_text(f"⚠️ Ошибка проверки кошелька/цены: {html.escape(err)}")
        await state.clear()
        return

    item_label = format_product_label(
        product_type=product_type,
        stars_amount=stars_amount,
        premium_months=premium_months,
    )
    if not can_fulfill:
        logger.warning("Low shop wallet balance for order (%s): %s", item_label, reason)
        if callback.message:
            await callback.message.edit_text(
                "⚠️ Сейчас на сервисном кошельке недостаточно ликвидности для моментальной отправки этого объёма.\n"
                "Попробуйте меньшее количество или повторите позже."
            )
        for admin_id in settings.admin_ids:
            try:
                await callback.bot.send_message(
                    admin_id,
                    f"⚠️ <b>Нехватка баланса при попытке заказа ({html.escape(item_label)})</b>\n{html.escape(reason)}",
                )
            except Exception:
                pass
        await state.clear()
        return

    pay_amount = quote.sell_ton if currency == "TON" else quote.sell_usdt
    order = await db.create_order(
        user_id=callback.from_user.id,
        recipient_username=recipient_username,
        stars_amount=stars_amount,
        product_type=product_type,
        premium_months=premium_months,
        pay_currency=currency,
        pay_amount=pay_amount,
        cost_ton=quote.cost_ton,
        markup_percent=quote.markup_percent,
        ttl_minutes=settings.order_ttl_minutes,
    )
    await state.clear()

    receiver = fragment.receiver_address
    ton_uri, tonkeeper_url = build_payment_urls(
        receiver_address=receiver,
        currency=currency,
        amount=pay_amount,
        memo=order.memo,
    )
    qr_file = make_qr_png(ton_uri, filename=f"{order.order_uid}.png")

    decimals = 4 if currency == "TON" else 2
    amount_str = format_decimal(pay_amount, decimals)
    network_note = "TON" if currency == "TON" else "USDT (сеть TON)"

    caption = (
        f"🧾 <b>Счёт на оплату</b> <code>{order.order_uid}</code>\n\n"
        f"🛍 Товар: <b>{html.escape(item_label)}</b>\n"
        f"🎯 Получатель: <b>{html.escape(recipient_username)}</b>\n"
        f"⏳ Срок действия: <b>{settings.order_ttl_minutes} мин.</b>\n\n"
        f"📤 <b>Переведите строго по реквизитам:</b>\n"
        f"• Сумма: <code>{amount_str}</code> <b>{network_note}</b>\n"
        f"• Адрес: <code>{receiver}</code>\n"
        f"• Комментарий (Memo): <code>{order.memo}</code>\n\n"
        f"❗️ <b>Обязательно укажите комментарий</b> <code>{order.memo}</code>, "
        f"иначе бот не сможет распознать ваш платёж.\n"
        f"<i>Оплата с Telegram Wallet / TON Space / Tonkeeper / MyTonWallet — через QR-код или по реквизитам выше.</i>\n"
        f"После перевода нажмите <b>🔄 Проверить оплату</b> (или дождитесь автопроверки)."
    )

    if callback.message:
        try:
            await callback.message.delete()
        except Exception:
            pass
        sent_msg = await callback.message.answer_photo(
            photo=qr_file,
            caption=caption,
            reply_markup=invoice_kb(order_id=order.id, tonkeeper_url=tonkeeper_url),
        )
        await db.set_order_invoice_message(order.id, sent_msg.chat.id, sent_msg.message_id)


@router.callback_query(F.data.startswith("order:check:"))
async def cb_check_order(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    processor: OrderProcessor,
) -> None:
    if callback.from_user is None or callback.data is None:
        return
    try:
        order_id = int(callback.data.removeprefix("order:check:"))
    except ValueError:
        await callback.answer("Некорректный ID заказа", show_alert=True)
        return

    order = await db.get_order(order_id)
    if order is None:
        await callback.answer("Заказ не найден.", show_alert=True)
        return
    if order.user_id != callback.from_user.id and not _is_admin(callback.from_user.id, settings):
        await callback.answer("Это не ваш заказ.", show_alert=True)
        return

    await callback.answer("Проверяю блокчейн TON...", show_alert=False)
    result = await processor.check_order_now(order_id)
    if callback.message and not result.completed:
        await callback.message.answer(result.message)
    elif callback.message and order.status == OrderStatus.COMPLETED:
        await callback.message.answer(result.message)


@router.callback_query(F.data.startswith("order:cancel:"))
async def cb_cancel_order(callback: CallbackQuery, db: Database) -> None:
    if callback.from_user is None or callback.data is None:
        return
    try:
        order_id = int(callback.data.removeprefix("order:cancel:"))
    except ValueError:
        await callback.answer("Некорректный ID заказа", show_alert=True)
        return

    cancelled = await db.cancel_order(order_id, callback.from_user.id)
    if not cancelled:
        await callback.answer("Заказ уже оплачен, выполнен или отменён.", show_alert=True)
        return

    await callback.answer("Заказ отменён")
    if callback.message:
        try:
            await callback.message.edit_caption(caption="❌ Заказ отменён пользователем.", reply_markup=None)
        except Exception:
            await callback.message.answer("❌ Заказ отменён.")
