from __future__ import annotations

import html
import logging
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.database import Database
from bot.env_manager import mask_secret, update_env_file
from bot.handlers.admin import IsAdminFilter
from bot.i18n import ALL_MENU_BUTTON_TEXTS
from bot.keyboards.admin_kb import (
    admin_cancel_kb,
    admin_movie_limit_kb,
    admin_movie_provider_kb,
    admin_movies_kb,
)
from bot.services.movie_service import MovieService

logger = logging.getLogger(__name__)
router = Router(name="admin_movies")
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminFilter())

_KEY_ENV_MAP = {
    "kinopoisk": ("KINOPOISK_API_KEY", "kinopoisk_api_key", "Kinopoisk Unofficial API"),
    "tmdb": ("TMDB_API_KEY", "tmdb_api_key", "TMDB API"),
    "omdb": ("OMDB_API_KEY", "omdb_api_key", "OMDb API"),
}


class AdminMoviesFSM(StatesGroup):
    setting_api_key = State()


async def render_movies_admin_home(
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> tuple[str, InlineKeyboardMarkup]:
    movie_cfg = await db.get_movie_settings()
    resolved = movie_service.resolve_provider(movie_cfg.movie_provider)

    kp_mask = mask_secret(settings.kinopoisk_api_key)
    tmdb_mask = mask_secret(settings.tmdb_api_key)
    omdb_mask = mask_secret(settings.omdb_api_key)

    text = (
        f"🎬 <b>Админ-панель: Поиск фильмов (КП / IMDb)</b>\n\n"
        f"• Статус модуля: <b>{'🟢 Включён' if movie_cfg.movies_enabled else '🔴 Выключен'}</b>\n"
        f"• Выбранный источник: <code>{movie_cfg.movie_provider}</code> "
        f"(фактически активен: <b>{resolved.upper()}</b>)\n"
        f"• Кнопка трейлеров YouTube: <b>{'🟢 ВКЛ' if movie_cfg.trailers_enabled else '🔴 ВЫКЛ'}</b>\n"
        f"• Лимит результатов: <b>{movie_cfg.results_limit}</b>\n\n"
        f"🔑 <b>Подключённые API-ключи:</b>\n"
        f"• <code>KINOPOISK_API_KEY</code>: <code>{html.escape(kp_mask)}</code>\n"
        f"• <code>TMDB_API_KEY</code>: <code>{html.escape(tmdb_mask)}</code>\n"
        f"• <code>OMDB_API_KEY</code>: <code>{html.escape(omdb_mask)}</code>\n\n"
        f"<i>Без ключей автоматически работает встроенный индекс IMDb + ссылки на Кинопоиск.</i>"
    )
    return text, admin_movies_kb(movie_cfg)


@router.message(Command("admin_movies"))
async def cmd_admin_movies(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    await state.clear()
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.in_({"admin:panel:movies", "admin_movies:home"}))
async def cb_admin_movies_home(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    await state.clear()
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "admin_movies:toggle")
async def cb_admin_movies_toggle(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    movie_cfg = await db.get_movie_settings()
    new_val = "0" if movie_cfg.movies_enabled else "1"
    await db.set_setting("movies_enabled", new_val)
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Поиск фильмов включён" if new_val == "1" else "Поиск фильмов на паузе")


@router.callback_query(F.data == "admin_movies:toggle_trailers")
async def cb_admin_movies_toggle_trailers(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    movie_cfg = await db.get_movie_settings()
    new_val = "0" if movie_cfg.trailers_enabled else "1"
    await db.set_setting("movies_trailers_enabled", new_val)
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Трейлеры включены" if new_val == "1" else "Трейлеры скрыты")


@router.callback_query(F.data == "admin_movies:provider")
async def cb_admin_movies_provider_menu(callback: CallbackQuery, db: Database) -> None:
    movie_cfg = await db.get_movie_settings()
    if callback.message:
        await callback.message.edit_text(
            "🎯 <b>Выберите источник данных для поиска фильмов:</b>\n\n"
            "• <b>Авто</b> использует лучший настроенный ключ (KP → TMDB → OMDb → IMDb).\n"
            "• Чтобы использовать <b>Kinopoisk</b>, <b>TMDB</b> или <b>OMDb</b>, задайте соответствующий API-ключ.",
            reply_markup=admin_movie_provider_kb(movie_cfg.movie_provider),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_movies:set_prov:"))
async def cb_admin_movies_set_provider(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    assert callback.data is not None
    prov = callback.data.removeprefix("admin_movies:set_prov:").strip().lower()
    if prov not in {"auto", "kinopoisk", "tmdb", "omdb", "imdb"}:
        await callback.answer("Неизвестный провайдер", show_alert=True)
        return
    await db.set_setting("movie_provider", prov)
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer(f"Источник: {prov}")


@router.callback_query(F.data == "admin_movies:limit")
async def cb_admin_movies_limit_menu(callback: CallbackQuery, db: Database) -> None:
    movie_cfg = await db.get_movie_settings()
    if callback.message:
        await callback.message.edit_text(
            "📊 <b>Выберите максимальное количество фильмов в выдаче:</b>",
            reply_markup=admin_movie_limit_kb(movie_cfg.results_limit),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_movies:set_lim:"))
async def cb_admin_movies_set_limit(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    assert callback.data is not None
    try:
        limit = int(callback.data.removeprefix("admin_movies:set_lim:"))
    except ValueError:
        await callback.answer("Некорректный лимит", show_alert=True)
        return
    limit = min(10, max(1, limit))
    await db.set_setting("movies_results_limit", str(limit))
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer(f"Лимит: {limit}")


@router.callback_query(F.data.startswith("admin_movies:key:"))
async def cb_admin_movies_prompt_key(callback: CallbackQuery, state: FSMContext) -> None:
    assert callback.data is not None
    kind = callback.data.removeprefix("admin_movies:key:").strip().lower()
    if kind not in _KEY_ENV_MAP:
        await callback.answer("Неизвестный ключ", show_alert=True)
        return
    env_key, _, label = _KEY_ENV_MAP[kind]
    await state.set_state(AdminMoviesFSM.setting_api_key)
    await state.update_data(movie_key_kind=kind)
    if callback.message:
        await callback.message.edit_text(
            f"🔑 <b>Настройка {label}</b>\n\n"
            f"Отправьте новый ключ для <code>{env_key}</code> "
            f"(или отправьте <code>-</code>, чтобы очистить ключ).\n\n"
            f"🔒 <i>Сообщение будет сразу удалено, а ключ сохранён в <code>.env</code>.</i>",
            reply_markup=admin_cancel_kb(back_callback="admin_movies:home"),
        )
    await callback.answer()


@router.message(AdminMoviesFSM.setting_api_key, F.text, ~F.text.startswith("/"), ~F.text.in_(ALL_MENU_BUTTON_TEXTS))
async def msg_admin_movies_save_key(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
) -> None:
    data = await state.get_data()
    kind = str(data.get("movie_key_kind") or "")
    if kind not in _KEY_ENV_MAP:
        await state.clear()
        return

    env_key, attr_name, label = _KEY_ENV_MAP[kind]
    raw = (message.text or "").strip()
    try:
        await message.delete()
    except Exception:
        pass

    new_val = "" if raw == "-" else raw
    setattr(settings, attr_name, new_val)

    env_path = Path(".env")
    tpl_path = Path(".env.example")
    update_env_file(env_path, {env_key: new_val}, template_path=tpl_path if tpl_path.exists() else None)

    await state.clear()
    text, kb = await render_movies_admin_home(db, settings, movie_service)
    status = "очищен" if not new_val else "сохранён"
    await message.answer(f"✅ Ключ <b>{label}</b> {status}!\n\n{text}", reply_markup=kb)
