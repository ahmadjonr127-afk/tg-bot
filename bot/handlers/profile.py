from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from bot.config import Settings
from bot.database import Database
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LOCALES, LocaleBundle, get_locale
from bot.keyboards.media_kb import media_hub_inline_kb
from bot.keyboards.user_kb import (
    language_inline_kb,
    main_menu_kb,
    profile_inline_kb,
    registration_reply_kb,
)
from bot.utils import normalize_tg_username

logger = logging.getLogger(__name__)
router = Router(name="profile")

LANG_MENU_TEXTS = frozenset(loc.btn_language for loc in LOCALES.values())
PROFILE_MENU_TEXTS = frozenset(loc.btn_profile for loc in LOCALES.values())
MEDIA_HUB_TEXTS = frozenset(loc.btn_media_hub for loc in LOCALES.values())
BACK_MENU_TEXTS = frozenset(loc.btn_back_menu for loc in LOCALES.values())


class RegisterFSM(StatesGroup):
    waiting_account = State()


def _is_admin(user_id: int, settings: Settings) -> bool:
    return user_id in settings.admin_ids


async def _get_loc(db: Database, settings: Settings, user_id: int | None) -> tuple[str, LocaleBundle]:
    if user_id is None:
        return settings.default_lang, get_locale(settings.default_lang)
    lang = await db.get_user_language(user_id, default=settings.default_lang)
    return lang, get_locale(lang)


async def _render_profile_or_prompt(message: Message, db: Database, settings: Settings, state: FSMContext) -> None:
    if message.from_user is None:
        return
    user = message.from_user
    await db.upsert_user(user.id, user.username, user.full_name)
    lang, loc = await _get_loc(db, settings, user.id)
    profile = await db.get_user_profile(user.id)

    if profile and profile.is_registered:
        orders = await db.list_user_orders(user.id, limit=100)
        account_str = (
            profile.account_username
            or (f"@{profile.username}" if profile.username else f"ID {profile.user_id}")
        )
        phone_str = profile.phone or "—"
        lang_label = get_locale(profile.language).label
        await message.answer(
            loc.profile_registered_card.format(
                user_id=profile.user_id,
                full_name=html.escape(profile.full_name),
                account=html.escape(account_str),
                phone=html.escape(phone_str),
                lang_label=lang_label,
                orders_count=len(orders),
            ),
            reply_markup=profile_inline_kb(
                loc,
                is_registered=True,
                telegram_username=user.username,
            ),
        )
        return

    await state.set_state(RegisterFSM.waiting_account)
    await message.answer(
        loc.profile_unregistered_prompt,
        reply_markup=registration_reply_kb(lang),
    )
    if user.username:
        await message.answer(
            f"👇 <b>@{html.escape(user.username)}</b>",
            reply_markup=profile_inline_kb(
                loc,
                is_registered=False,
                telegram_username=user.username,
            ),
        )


@router.message(Command("lang"))
@router.message(F.text.in_(LANG_MENU_TEXTS))
async def cmd_language(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    if message.from_user is not None:
        await db.upsert_user(message.from_user.id, message.from_user.username, message.from_user.full_name)
    lang, loc = await _get_loc(db, settings, user_id)
    await message.answer(loc.choose_language_title, reply_markup=language_inline_kb(lang))


@router.callback_query(F.data == "prof:lang")
async def cb_open_language(callback: CallbackQuery, db: Database, settings: Settings) -> None:
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    await callback.answer()
    if callback.message:
        await callback.message.answer(loc.choose_language_title, reply_markup=language_inline_kb(lang))


@router.callback_query(F.data.startswith("lang:set:"))
async def cb_set_language(callback: CallbackQuery, db: Database, settings: Settings) -> None:
    if callback.from_user is None or callback.data is None:
        return
    code = callback.data.removeprefix("lang:set:").strip().lower()
    if code not in LOCALES:
        await callback.answer("Unknown language", show_alert=True)
        return

    user = callback.from_user
    await db.set_user_language(user.id, code, username=user.username, full_name=user.full_name)
    loc = get_locale(code)
    await callback.answer(loc.label)
    if callback.message:
        try:
            await callback.message.edit_reply_markup(reply_markup=language_inline_kb(code))
        except Exception:
            pass
        await callback.message.answer(
            loc.language_saved.format(label=loc.label),
            reply_markup=main_menu_kb(is_admin=_is_admin(user.id, settings), lang=code),
        )


@router.message(Command("profile"))
@router.message(Command("register"))
@router.message(F.text.in_(PROFILE_MENU_TEXTS))
async def cmd_profile(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    await _render_profile_or_prompt(message, db, settings, state)


@router.callback_query(F.data.in_({"prof:start", "prof:edit"}))
async def cb_start_registration(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    if callback.from_user is None:
        return
    user = callback.from_user
    lang, loc = await _get_loc(db, settings, user.id)
    await state.set_state(RegisterFSM.waiting_account)
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            loc.profile_unregistered_prompt,
            reply_markup=registration_reply_kb(lang),
        )
        if user.username:
            await callback.message.answer(
                f"👇 <b>@{html.escape(user.username)}</b>",
                reply_markup=profile_inline_kb(
                    loc,
                    is_registered=False,
                    telegram_username=user.username,
                ),
            )


@router.callback_query(F.data == "prof:confirm_self")
async def cb_confirm_self_registration(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    if callback.from_user is None:
        return
    user = callback.from_user
    if not user.username:
        await callback.answer("Telegram @username not set", show_alert=True)
        return
    await state.clear()
    lang, loc = await _get_loc(db, settings, user.id)
    profile = await db.register_user_account(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        account_username=f"@{user.username}",
    )
    await callback.answer("✅")
    if callback.message:
        await callback.message.answer(
            loc.registration_success.format(
                account=html.escape(profile.account_username or f"@{user.username}"),
                phone=html.escape(profile.phone or "—"),
            ),
            reply_markup=main_menu_kb(is_admin=_is_admin(user.id, settings), lang=lang),
        )


@router.message(F.text.in_(BACK_MENU_TEXTS))
async def msg_back_to_menu(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    is_admin = user_id is not None and _is_admin(user_id, settings)
    name = html.escape(message.from_user.first_name if message.from_user else "User")
    await message.answer(
        loc.welcome_text.format(name=name, reg_hint="", id_hint=""),
        reply_markup=main_menu_kb(is_admin=is_admin, lang=lang),
    )


@router.message(F.text.in_(MEDIA_HUB_TEXTS))
@router.message(Command("music"))
async def msg_media_hub(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    _, loc = await _get_loc(db, settings, user_id)
    await message.answer(
        loc.media_hub_prompt,
        reply_markup=media_hub_inline_kb(loc),
    )


@router.message(RegisterFSM.waiting_account, F.contact)
async def msg_register_contact(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    if message.from_user is None or message.contact is None:
        return
    user = message.from_user
    lang, loc = await _get_loc(db, settings, user.id)
    account = f"@{user.username}" if user.username else f"ID {user.id}"
    profile = await db.register_user_account(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        account_username=account,
        phone=message.contact.phone_number,
    )
    await state.clear()
    await message.answer(
        loc.registration_success.format(
            account=html.escape(profile.account_username or account),
            phone=html.escape(profile.phone or "—"),
        ),
        reply_markup=main_menu_kb(is_admin=_is_admin(user.id, settings), lang=lang),
    )


@router.message(RegisterFSM.waiting_account, F.forward_from)
async def msg_register_forwarded(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    if message.from_user is None or message.forward_from is None:
        return
    user = message.from_user
    fwd = message.forward_from
    lang, loc = await _get_loc(db, settings, user.id)
    acct = f"@{fwd.username}" if fwd.username else (f"@{user.username}" if user.username else f"ID {fwd.id}")
    profile = await db.register_user_account(
        user_id=user.id,
        username=user.username or fwd.username,
        full_name=user.full_name,
        account_username=acct,
    )
    await state.clear()
    await message.answer(
        loc.registration_success.format(
            account=html.escape(profile.account_username or acct),
            phone=html.escape(profile.phone or "—"),
        ),
        reply_markup=main_menu_kb(is_admin=_is_admin(user.id, settings), lang=lang),
    )


@router.message(RegisterFSM.waiting_account, F.text, ~F.text.startswith("/"), ~F.text.in_(ALL_MENU_BUTTON_TEXTS))
async def msg_register_username(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    if message.from_user is None:
        return
    user = message.from_user
    lang, loc = await _get_loc(db, settings, user.id)
    normalized = normalize_tg_username(message.text or "")
    if normalized is None:
        await message.answer(
            loc.registration_invalid_account,
            reply_markup=registration_reply_kb(lang),
        )
        return

    profile = await db.register_user_account(
        user_id=user.id,
        username=user.username,
        full_name=user.full_name,
        account_username=normalized,
    )
    await state.clear()
    await message.answer(
        loc.registration_success.format(
            account=html.escape(profile.account_username or normalized),
            phone=html.escape(profile.phone or "—"),
        ),
        reply_markup=main_menu_kb(is_admin=_is_admin(user.id, settings), lang=lang),
    )
