from __future__ import annotations

import logging
import shutil

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.admin import IsAdminFilter
from bot.i18n import ALL_MENU_BUTTON_TEXTS
from bot.keyboards.admin_kb import admin_cancel_kb, admin_media_duration_kb, admin_media_kb
from bot.media_utils import clear_directory, ensure_dirs, get_temp_usage
from bot.services.downloader import DownloaderService
from bot.services.media_cache import MediaCacheService

logger = logging.getLogger(__name__)
router = Router(name="admin_media")
router.message.filter(IsAdminFilter())
router.callback_query.filter(IsAdminFilter())


class AdminMediaFSM(StatesGroup):
    setting_duration_minutes = State()


async def render_media_admin_home(
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> tuple[str, InlineKeyboardMarkup]:
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    cache_stats = await media_cache.get_stats()
    temp_files, temp_bytes = get_temp_usage(settings.temp_dir)
    temp_mb = temp_bytes / (1024 * 1024)

    ffmpeg_ok = shutil.which("ffmpeg") is not None
    ffprobe_ok = shutil.which("ffprobe") is not None
    ig_cookies = "✅" if settings.resolve_cookie_file("instagram") else "—"
    yt_cookies = "✅" if settings.resolve_cookie_file("youtube") else "—"
    tt_cookies = "✅" if settings.resolve_cookie_file("tiktok") else "—"
    proxy_status = "✅ задан" if settings.effective_proxy_url else "—"

    text = (
        f"🎵 <b>Админ-панель: Видео, Музыка и Shazam</b>\n\n"
        f"• Статус модуля: <b>{'🟢 Включён' if media_cfg.media_enabled else '🔴 Выключен'}</b>\n"
        f"• Лимит аудио: <b>{max(1, media_cfg.max_audio_duration // 60)} мин</b> "
        f"(<code>{media_cfg.max_audio_duration} сек</code>)\n"
        f"• Одновременных загрузок: <b>{settings.max_concurrent_downloads}</b>\n"
        f"• Лимит Bot API: <b>{settings.max_upload_bytes // (1024 * 1024)} МБ</b> "
        f"({'Local API' if settings.is_local_api else 'Standard API'})\n"
        f"• FFmpeg / FFprobe: <b>{'✅ OK' if (ffmpeg_ok and ffprobe_ok) else '⚠️ не найден в PATH'}</b>\n"
        f"• Cookies (IG / YT / TT): <code>{ig_cookies} / {yt_cookies} / {tt_cookies}</code> | Прокси: <code>{proxy_status}</code>\n\n"
        f"💾 <b>Кэш file_id (SQLite):</b>\n"
        f"• Видео: <b>{cache_stats.video_count}</b> | Аудио из видео: <b>{cache_stats.video_audio_count}</b>\n"
        f"• Треки MP3: <b>{cache_stats.audio_count}</b> | Кружки: <b>{cache_stats.video_note_count}</b> | Кнопки: <b>{cache_stats.callback_count}</b>\n"
        f"• Временная папка <code>temp/</code>: <b>{temp_files}</b> файл(ов), <b>{temp_mb:.2f} МБ</b>"
    )
    return text, admin_media_kb(media_cfg)


@router.message(Command("admin_media"))
async def cmd_admin_media(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> None:
    await state.clear()
    text, kb = await render_media_admin_home(db, settings, media_cache)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.in_({"admin:panel:media", "admin_media:home"}))
async def cb_admin_media_home(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> None:
    await state.clear()
    text, kb = await render_media_admin_home(db, settings, media_cache)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer()


@router.callback_query(F.data == "admin_media:toggle")
async def cb_admin_media_toggle(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> None:
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    new_val = "0" if media_cfg.media_enabled else "1"
    await db.set_setting("media_enabled", new_val)
    text, kb = await render_media_admin_home(db, settings, media_cache)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer("Музыка и Видео включены" if new_val == "1" else "Музыка и Видео на паузе")


@router.callback_query(F.data == "admin_media:duration")
async def cb_admin_media_duration(callback: CallbackQuery, db: Database, settings: Settings) -> None:
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    if callback.message:
        await callback.message.edit_text(
            f"⏱ <b>Максимальная длительность аудио для скачивания</b>\n\n"
            f"Сейчас: <b>{max(1, media_cfg.max_audio_duration // 60)} мин</b>.\n"
            f"Выберите пресет:",
            reply_markup=admin_media_duration_kb(media_cfg.max_audio_duration),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("admin_media:set_dur:"))
async def cb_admin_media_set_duration(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    assert callback.data is not None
    try:
        seconds = int(callback.data.removeprefix("admin_media:set_dur:"))
    except ValueError:
        await callback.answer("Некорректное значение", show_alert=True)
        return
    seconds = max(60, min(7200, seconds))
    await db.set_setting("media_max_audio_duration", str(seconds))
    downloader.set_max_audio_duration(seconds)
    text, kb = await render_media_admin_home(db, settings, media_cache)
    if callback.message:
        await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer(f"Лимит: {seconds // 60} мин")


@router.callback_query(F.data == "admin_media:dur_custom")
async def cb_admin_media_custom_duration(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminMediaFSM.setting_duration_minutes)
    if callback.message:
        await callback.message.edit_text(
            "✏️ Введите максимальную длительность аудио <b>в минутах</b> (от <code>1</code> до <code>120</code>):",
            reply_markup=admin_cancel_kb(back_callback="admin_media:home"),
        )
    await callback.answer()


@router.message(AdminMediaFSM.setting_duration_minutes, F.text, ~F.text.startswith("/"), ~F.text.in_(ALL_MENU_BUTTON_TEXTS))
async def msg_admin_media_custom_duration(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (1 <= int(raw) <= 120):
        await message.answer(
            "⚠️ Введите целое число минут от <code>1</code> до <code>120</code>:",
            reply_markup=admin_cancel_kb(back_callback="admin_media:home"),
        )
        return
    seconds = int(raw) * 60
    await db.set_setting("media_max_audio_duration", str(seconds))
    downloader.set_max_audio_duration(seconds)
    await state.clear()
    text, kb = await render_media_admin_home(db, settings, media_cache)
    await message.answer(f"✅ Лимит аудио обновлён: <b>{raw} мин</b>\n\n{text}", reply_markup=kb)


@router.callback_query(F.data == "admin_media:clear_temp")
async def cb_admin_media_clear_temp(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> None:
    removed = clear_directory(settings.temp_dir)
    ensure_dirs(settings.temp_dir, settings.snippet_cache_dir)
    text, kb = await render_media_admin_home(db, settings, media_cache)
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            pass
    await callback.answer(f"Удалено объектов из temp/: {removed}", show_alert=True)


@router.callback_query(F.data == "admin_media:clear_cache")
async def cb_admin_media_clear_cache(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    media_cache: MediaCacheService,
) -> None:
    deleted = await media_cache.clear_file_id_cache()
    text, kb = await render_media_admin_home(db, settings, media_cache)
    if callback.message:
        try:
            await callback.message.edit_text(text, reply_markup=kb)
        except Exception:
            pass
    await callback.answer(f"Сброшено записей file_id: {deleted}", show_alert=True)
