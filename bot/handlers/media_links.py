from __future__ import annotations

import html
import logging
import time

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.types import FSInputFile, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_common import (
    check_media_module_enabled,
    format_downloader_error,
    is_telegram_too_large_error,
    safe_delete_message,
    show_error_on_status,
)
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LocaleBundle, get_locale
from bot.keyboards.media_kb import video_actions_keyboard, video_fallback_audio_keyboard
from bot.media_utils import contains_any_url, extract_supported_url, make_temp_path, safe_remove
from bot.services.downloader import DownloaderError, DownloaderService, DownloadedVideo, FileTooLargeError
from bot.services.media_cache import MediaCacheService

logger = logging.getLogger(__name__)
router = Router(name="media_links")


def _extract_message_text(message: Message) -> str:
    return (message.text or message.caption or "").strip()


async def _build_video_keyboard(
    media_cache: MediaCacheService,
    *,
    url: str,
    platform: str,
    cache_key: str,
    title: str,
    snippet_path: str | None,
    loc: LocaleBundle,
):
    key = await media_cache.save_callback_payload(
        {
            "type": "video",
            "url": url,
            "platform": platform,
            "cache_key": cache_key,
            "title": title,
            "snippet_path": snippet_path,
        }
    )
    return video_actions_keyboard(key, loc)


@router.message(
    StateFilter(None),
    ~F.via_bot,
    ~F.text.in_(ALL_MENU_BUTTON_TEXTS),
    F.text.func(contains_any_url) | F.caption.func(contains_any_url),
)
async def handle_video_link(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Download video from TikTok, Instagram Reels, or YouTube/Shorts links when idle."""
    user_id = message.from_user.id if message.from_user else 0
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)

    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await message.answer(loc.media_disabled)
        return

    raw_text = _extract_message_text(message)
    parsed = extract_supported_url(raw_text)

    if parsed is None:
        logger.info("Unsupported URL from user_id=%s: %s", user_id, raw_text[:120])
        await message.answer(loc.error_unsupported_url)
        return

    started_at = time.perf_counter()

    cached = await media_cache.get_file_id("video", parsed.cache_key)
    if cached is not None:
        title = cached.title or "Video"
        keyboard = await _build_video_keyboard(
            media_cache,
            url=parsed.normalized_url,
            platform=parsed.platform,
            cache_key=parsed.cache_key,
            title=title,
            snippet_path=None,
            loc=loc,
        )
        try:
            await message.answer_video(
                video=cached.file_id,
                caption=loc.video_caption.format(title=html.escape(title)),
                reply_markup=keyboard,
                supports_streaming=True,
            )
            logger.info(
                "Sent cached video user_id=%s platform=%s key=%s elapsed=%.2fs",
                user_id,
                parsed.platform,
                parsed.cache_key,
                time.perf_counter() - started_at,
            )
            return
        except TelegramBadRequest as exc:
            logger.warning("Cached video file_id invalid for %s, re-downloading: %s", parsed.cache_key, exc)
            await media_cache.delete_file_id("video", parsed.cache_key)

    status_msg = await message.answer(loc.status_downloading_video)
    downloaded: DownloadedVideo | None = None
    snippet_path_str: str | None = None

    try:
        await bot.send_chat_action(chat_id=message.chat.id, action=ChatAction.UPLOAD_VIDEO)
        downloaded = await downloader.download_video(parsed.normalized_url, parsed.platform)

        candidate_snippet = make_temp_path(settings.snippet_cache_dir, ext="mp3")
        try:
            extracted = await downloader.extract_audio_snippet(
                downloaded.file_path,
                output_path=candidate_snippet,
                start_seconds=0,
                duration_seconds=settings.snippet_duration,
            )
            snippet_path_str = str(extracted)
        except DownloaderError as exc:
            logger.info("No snippet extracted for %s (%s)", parsed.normalized_url, exc)
            safe_remove(candidate_snippet)

        keyboard = await _build_video_keyboard(
            media_cache,
            url=parsed.normalized_url,
            platform=parsed.platform,
            cache_key=parsed.cache_key,
            title=downloaded.title,
            snippet_path=snippet_path_str,
            loc=loc,
        )

        await bot.send_chat_action(chat_id=message.chat.id, action=ChatAction.UPLOAD_VIDEO)
        sent = await message.answer_video(
            video=FSInputFile(downloaded.file_path),
            caption=loc.video_caption.format(title=html.escape(downloaded.title)),
            width=downloaded.width,
            height=downloaded.height,
            duration=downloaded.duration,
            supports_streaming=True,
            reply_markup=keyboard,
        )

        if sent.video:
            await media_cache.set_file_id(
                "video",
                parsed.cache_key,
                sent.video.file_id,
                title=downloaded.title,
                performer=downloaded.uploader,
                duration=downloaded.duration,
            )
            if downloaded.canonical_id:
                canonical_key = f"{parsed.platform}:{downloaded.canonical_id}"
                if canonical_key != parsed.cache_key:
                    await media_cache.set_file_id(
                        "video",
                        canonical_key,
                        sent.video.file_id,
                        title=downloaded.title,
                        performer=downloaded.uploader,
                        duration=downloaded.duration,
                    )

        await safe_delete_message(status_msg)
        logger.info(
            "Downloaded & sent video user_id=%s platform=%s key=%s elapsed=%.2fs",
            user_id,
            parsed.platform,
            parsed.cache_key,
            time.perf_counter() - started_at,
        )

    except DownloaderError as exc:
        logger.warning("Video download failed user_id=%s url=%s err=%s", user_id, parsed.normalized_url, exc)
        err_text = format_downloader_error(exc, settings, loc, user_id=user_id)
        if isinstance(exc, FileTooLargeError):
            fb_key = await media_cache.save_callback_payload(
                {
                    "type": "video",
                    "url": parsed.normalized_url,
                    "platform": parsed.platform,
                    "cache_key": parsed.cache_key,
                    "title": "Video",
                }
            )
            try:
                await status_msg.edit_text(err_text, reply_markup=video_fallback_audio_keyboard(fb_key, loc))
            except TelegramBadRequest:
                await message.answer(err_text, reply_markup=video_fallback_audio_keyboard(fb_key, loc))
        else:
            await show_error_on_status(status_msg, message, err_text)
    except Exception as exc:
        if is_telegram_too_large_error(exc):
            upload_mb = settings.max_upload_bytes // (1024 * 1024)
            err_text = loc.error_file_too_large.format(upload_mb=upload_mb)
            fb_key = await media_cache.save_callback_payload(
                {
                    "type": "video",
                    "url": parsed.normalized_url,
                    "platform": parsed.platform,
                    "cache_key": parsed.cache_key,
                    "title": "Video",
                }
            )
            try:
                await status_msg.edit_text(err_text, reply_markup=video_fallback_audio_keyboard(fb_key, loc))
            except TelegramBadRequest:
                await message.answer(err_text, reply_markup=video_fallback_audio_keyboard(fb_key, loc))
        else:
            logger.exception("Unexpected error handling link user_id=%s url=%s", user_id, parsed.normalized_url)
            await show_error_on_status(status_msg, message, loc.error_unexpected)
    finally:
        if downloaded is not None:
            safe_remove(downloaded.work_dir)
