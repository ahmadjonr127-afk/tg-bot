from __future__ import annotations

from contextlib import suppress
import html
import logging
import time
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery, FSInputFile, InputMediaAudio, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_common import (
    build_song_actions_keyboard,
    check_media_module_enabled,
    format_downloader_error,
    is_telegram_too_large_error,
    recognize_media_with_fallback,
    safe_delete_message,
    send_downloaded_audio,
    send_recognition_result,
    show_error_on_status,
    split_lyrics_chunks,
)
from bot.handlers.music_search import MAX_SEARCH_RESULTS, SEARCH_PAGE_SIZE, build_music_search_view
from bot.i18n import LocaleBundle, get_locale
from bot.keyboards.media_kb import (
    CircleCallback,
    CircleStyleCallback,
    LyricsCallback,
    SearchCallback,
    SearchMoreCallback,
    ShazamDownloadCallback,
    SimilarTracksCallback,
    VideoCallback,
    circle_style_keyboard,
)
from bot.media_utils import make_temp_dir, safe_remove
from bot.services.cover_service import CoverArtService
from bot.services.downloader import (
    DownloadTimeoutError,
    DownloaderError,
    DownloaderService,
    DownloadedAudio,
    DownloadedVideoNote,
    FileTooLargeError,
    NoAudioStreamError,
    RateLimitOrAuthError,
    UnsupportedURLError,
)
from bot.services.lyrics_service import LyricsService
from bot.services.media_cache import MediaCacheService
from bot.services.recognizer import RecognitionError, RecognizerService

logger = logging.getLogger(__name__)
router = Router(name="media_callbacks")


async def _get_loc(db: Database, settings: Settings, user_id: int | None) -> LocaleBundle:
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    return get_locale(lang)


def _format_circle_error(
    exc: Exception,
    settings: Settings,
    loc: LocaleBundle,
    *,
    user_id: int | None,
) -> str:
    """Format video-note failures cleanly for users while exposing diagnostics to admins."""
    if isinstance(exc, TelegramBadRequest) and "voice_messages_forbidden" in str(exc).lower():
        return loc.error_voice_messages_forbidden
    if isinstance(exc, (DownloadTimeoutError, RateLimitOrAuthError, FileTooLargeError, NoAudioStreamError)):
        return format_downloader_error(exc, settings, loc, user_id=user_id)

    msg = loc.error_circle_failed
    if user_id is not None and user_id in settings.admin_ids:
        detail = " ".join(str(exc).split())[:280]
        if detail:
            msg = f"{msg}\n\n<code>[{type(exc).__name__}] {html.escape(detail)}</code>"
    return msg


async def send_cached_audio_if_valid(
    target: Message,
    media_cache: MediaCacheService,
    cache_kind: str,
    cache_key: str,
    loc: LocaleBundle,
    *,
    video_id: str = "",
    source_url: str | None = None,
    platform: str | None = None,
    cover_url: str | None = None,
) -> bool:
    """Send cached Telegram audio with Lyrics + Video Note buttons underneath."""
    cached = await media_cache.get_file_id(cache_kind, cache_key)
    if cached is None:
        return False

    artist = cached.performer or "Unknown Artist"
    title = cached.title or "Track"
    effective_vid = video_id or (cache_key if cache_kind == "audio" else "")
    effective_url = source_url or (f"https://www.youtube.com/watch?v={effective_vid}" if effective_vid else None)

    reply_markup = await build_song_actions_keyboard(
        media_cache,
        loc,
        artist=artist,
        title=title,
        cache_kind=cache_kind,
        cache_key=cache_key,
        video_id=effective_vid,
        source_url=effective_url,
        platform=platform or "youtube",
        cover_url=cover_url,
    )
    caption = loc.audio_caption.format(
        artist=html.escape(artist),
        title=html.escape(title),
    )
    try:
        await target.answer_audio(
            audio=cached.file_id,
            caption=caption,
            title=cached.title or None,
            performer=cached.performer or None,
            duration=cached.duration,
            reply_markup=reply_markup,
        )
        return True
    except TelegramBadRequest as exc:
        logger.warning("Cached audio file_id invalid for %s/%s: %s", cache_kind, cache_key, exc)
        await media_cache.delete_file_id(cache_kind, cache_key)
        return False


async def deliver_search_track_to_chat(
    *,
    target: Message,
    bot: Bot,
    settings: Settings,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
    payload: dict[str, Any],
    user_id: int,
    loc: LocaleBundle,
    max_dur: int,
) -> None:
    """Download (or pull from cache) and deliver a search track MP3 to target chat."""
    started_at = time.perf_counter()
    video_id = str(payload["video_id"])
    url = str(payload["url"])
    title = str(payload["title"])
    artist = str(payload["artist"])
    duration = payload.get("duration")
    cover_url = payload.get("cover_url")

    if isinstance(duration, (int, float)) and duration > downloader.max_audio_duration:
        max_minutes = max(1, downloader.max_audio_duration // 60)
        await target.answer(loc.error_duration_limit.format(max_minutes=max_minutes))
        return

    if await send_cached_audio_if_valid(
        target,
        media_cache,
        "audio",
        video_id,
        loc,
        video_id=video_id,
        source_url=url,
        platform="youtube",
        cover_url=str(cover_url) if cover_url else None,
    ):
        return

    status_msg = await target.answer(loc.status_downloading_audio)
    audio: DownloadedAudio | None = None

    try:
        await bot.send_chat_action(chat_id=target.chat.id, action=ChatAction.UPLOAD_VOICE)
        audio = await downloader.download_mp3(
            url,
            platform="youtube",
            preferred_title=title,
            preferred_artist=artist,
            skip_probe=True,
        )
        await send_downloaded_audio(
            bot,
            target,
            audio,
            media_cache,
            "audio",
            video_id or audio.video_id,
            loc,
            source_url=url,
            platform="youtube",
            cover_url=str(cover_url) if cover_url else None,
        )
        await safe_delete_message(status_msg)
        logger.info(
            "Downloaded & sent search MP3 user_id=%s video_id=%s elapsed=%.2fs",
            user_id,
            video_id,
            time.perf_counter() - started_at,
        )
    except DownloaderError as exc:
        logger.warning("Search download failed user_id=%s video_id=%s err=%s", user_id, video_id, exc)
        await show_error_on_status(
            status_msg,
            target,
            format_downloader_error(exc, settings, loc, max_audio_duration_override=max_dur, user_id=user_id),
        )
    except Exception as exc:
        if is_telegram_too_large_error(exc):
            upload_mb = settings.max_upload_bytes // (1024 * 1024)
            await show_error_on_status(status_msg, target, loc.error_file_too_large.format(upload_mb=upload_mb))
        else:
            logger.exception("Unexpected error in search delivery user_id=%s", user_id)
            await show_error_on_status(status_msg, target, loc.error_unexpected)
    finally:
        if audio is not None:
            safe_remove(audio.work_dir)


@router.callback_query(VideoCallback.filter(F.action == "rec"))
async def cb_recognize_from_video(
    callback: CallbackQuery,
    callback_data: VideoCallback,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    recognizer: RecognizerService,
    media_cache: MediaCacheService,
) -> None:
    """Mode A: recognize music from cached video audio snippet (or re-fetch audio by URL)."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer()
    target = callback.message
    started_at = time.perf_counter()
    status_msg = await target.answer(loc.status_recognizing)

    url = str(payload["url"])
    platform = str(payload["platform"])
    snippet = media_cache.get_valid_snippet_path(payload.get("snippet_path"), settings.cache_ttl_seconds)

    try:
        result = await recognize_media_with_fallback(
            media_path=None,
            downloader=downloader,
            recognizer=recognizer,
            settings=settings,
            pre_extracted_snippet=snippet,
            url_fallback=(url, platform),
        )
        if result is None:
            await show_error_on_status(status_msg, target, loc.error_track_not_found)
            return

        await send_recognition_result(target, result, media_cache, loc)
        await safe_delete_message(status_msg)
        logger.info(
            "Recognized video track user_id=%s cached_snippet=%s match='%s - %s' elapsed=%.2fs",
            user_id,
            snippet is not None,
            result.artist,
            result.title,
            time.perf_counter() - started_at,
        )
    except DownloaderError as exc:
        logger.warning("Video audio fallback failed user_id=%s url=%s err=%s", user_id, url, exc)
        await show_error_on_status(status_msg, target, format_downloader_error(exc, settings, loc, user_id=user_id))
    except RecognitionError as exc:
        logger.warning("Shazam recognition failed user_id=%s: %s", user_id, exc)
        await show_error_on_status(status_msg, target, loc.error_recognition_failed)
    except Exception:
        logger.exception("Unexpected error in video recognize callback user_id=%s", user_id)
        await show_error_on_status(status_msg, target, loc.error_unexpected)


@router.callback_query(VideoCallback.filter(F.action == "aud"))
async def cb_download_audio_from_video(
    callback: CallbackQuery,
    callback_data: VideoCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Download only audio (MP3) for a previously downloaded social media video."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer()
    target = callback.message
    started_at = time.perf_counter()
    url = str(payload["url"])
    platform = str(payload["platform"])
    cache_key = str(payload.get("cache_key") or url)

    if await send_cached_audio_if_valid(
        target,
        media_cache,
        "video_audio",
        cache_key,
        loc,
        source_url=url,
        platform=platform,
    ):
        return

    status_msg = await target.answer(loc.status_extracting_audio)
    audio: DownloadedAudio | None = None

    try:
        await bot.send_chat_action(chat_id=target.chat.id, action=ChatAction.UPLOAD_VOICE)
        audio = await downloader.download_mp3(url, platform=platform)
        await send_downloaded_audio(
            bot,
            target,
            audio,
            media_cache,
            "video_audio",
            cache_key,
            loc,
            source_url=url,
            platform=platform,
        )
        await safe_delete_message(status_msg)
        logger.info(
            "Extracted & sent MP3 from video user_id=%s key=%s elapsed=%.2fs",
            user_id,
            cache_key,
            time.perf_counter() - started_at,
        )
    except DownloaderError as exc:
        logger.warning("Extract audio failed user_id=%s url=%s err=%s", user_id, url, exc)
        await show_error_on_status(status_msg, target, format_downloader_error(exc, settings, loc, user_id=user_id))
    except Exception as exc:
        if is_telegram_too_large_error(exc):
            upload_mb = settings.max_upload_bytes // (1024 * 1024)
            await show_error_on_status(status_msg, target, loc.error_file_too_large.format(upload_mb=upload_mb))
        else:
            logger.exception("Unexpected error in video audio callback user_id=%s", user_id)
            await show_error_on_status(status_msg, target, loc.error_unexpected)
    finally:
        if audio is not None:
            safe_remove(audio.work_dir)


@router.callback_query(SearchCallback.filter())
async def cb_download_search_track(
    callback: CallbackQuery,
    callback_data: SearchCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Download selected search track (chat button or inline message button)."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, max_dur = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    if isinstance(callback.message, Message):
        await callback.answer()
        await deliver_search_track_to_chat(
            target=callback.message,
            bot=bot,
            settings=settings,
            downloader=downloader,
            media_cache=media_cache,
            payload=payload,
            user_id=user_id,
            loc=loc,
            max_dur=max_dur,
        )
        return

    if not callback.inline_message_id:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer(loc.status_downloading_audio)
    video_id = str(payload["video_id"])
    url = str(payload["url"])
    title = str(payload["title"])
    artist = str(payload["artist"])
    duration = payload.get("duration")

    if isinstance(duration, (int, float)) and duration > downloader.max_audio_duration:
        max_minutes = max(1, downloader.max_audio_duration // 60)
        await bot.edit_message_text(
            inline_message_id=callback.inline_message_id,
            text=loc.error_duration_limit.format(max_minutes=max_minutes),
        )
        return

    markup = await build_song_actions_keyboard(
        media_cache,
        loc,
        artist=artist,
        title=title,
        cache_kind="audio",
        cache_key=video_id,
        video_id=video_id,
        source_url=url,
        platform="youtube",
    )
    caption = loc.audio_caption.format(artist=html.escape(artist), title=html.escape(title))

    cached = await media_cache.get_file_id("audio", video_id)
    if cached is not None:
        try:
            await bot.edit_message_media(
                inline_message_id=callback.inline_message_id,
                media=InputMediaAudio(
                    media=cached.file_id,
                    caption=caption,
                    title=cached.title or title,
                    performer=cached.performer or artist,
                    duration=cached.duration,
                ),
                reply_markup=markup,
            )
            return
        except TelegramBadRequest:
            await media_cache.delete_file_id("audio", video_id)

    audio: DownloadedAudio | None = None
    try:
        audio = await downloader.download_mp3(
            url,
            platform="youtube",
            preferred_title=title,
            preferred_artist=artist,
            skip_probe=True,
        )
        try:
            await bot.edit_message_media(
                inline_message_id=callback.inline_message_id,
                media=InputMediaAudio(
                    media=FSInputFile(audio.file_path),
                    caption=caption,
                    title=audio.title,
                    performer=audio.performer,
                    duration=audio.duration,
                    thumbnail=FSInputFile(audio.thumbnail_path) if audio.thumbnail_path else None,
                ),
                reply_markup=markup,
            )
        except TelegramBadRequest:
            # Fallback: upload to user's DM to acquire a reusable Telegram file_id, then edit inline message
            sent_dm = await bot.send_audio(
                chat_id=user_id,
                audio=FSInputFile(audio.file_path),
                caption=caption,
                title=audio.title,
                performer=audio.performer,
                duration=audio.duration,
                thumbnail=FSInputFile(audio.thumbnail_path) if audio.thumbnail_path else None,
                reply_markup=markup,
            )
            if sent_dm.audio:
                await media_cache.set_file_id(
                    "audio",
                    video_id or audio.video_id,
                    sent_dm.audio.file_id,
                    title=audio.title,
                    performer=audio.performer,
                    duration=audio.duration,
                )
                await bot.edit_message_media(
                    inline_message_id=callback.inline_message_id,
                    media=InputMediaAudio(
                        media=sent_dm.audio.file_id,
                        caption=caption,
                        title=audio.title,
                        performer=audio.performer,
                        duration=audio.duration,
                    ),
                    reply_markup=markup,
                )
    except DownloaderError as exc:
        await bot.edit_message_text(
            inline_message_id=callback.inline_message_id,
            text=format_downloader_error(exc, settings, loc, max_audio_duration_override=max_dur, user_id=user_id),
        )
    except Exception:
        logger.exception("Unexpected error in inline search track callback user_id=%s", user_id)
    finally:
        if audio is not None:
            safe_remove(audio.work_dir)


@router.callback_query(SearchMoreCallback.filter())
async def cb_search_more_tracks(
    callback: CallbackQuery,
    callback_data: SearchMoreCallback,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Load previous or next page of tracks in music search results."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    query = str(payload.get("query") or "").strip()
    offset = max(0, int(payload.get("offset") or 0))
    if not query or offset >= MAX_SEARCH_RESULTS:
        await callback.answer(loc.search_no_results)
        return

    await callback.answer()
    fetch_limit = min(MAX_SEARCH_RESULTS, offset + SEARCH_PAGE_SIZE)
    try:
        results = await downloader.search_tracks(query, limit=fetch_limit)
        if not results or len(results) <= offset:
            await callback.answer(loc.search_no_results, show_alert=False)
            return

        header, markup = await build_music_search_view(
            query=query,
            results=results,
            offset=offset,
            media_cache=media_cache,
            loc=loc,
        )
        await callback.message.edit_text(header, reply_markup=markup)
    except DownloaderError as exc:
        await callback.answer(format_downloader_error(exc, settings, loc), show_alert=True)
    except TelegramBadRequest:
        pass
    except Exception:
        logger.exception("Failed loading more music search results user_id=%s", user_id)


@router.callback_query(CircleCallback.filter())
async def cb_choose_circle_style(
    callback: CallbackQuery,
    callback_data: CircleCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Ask the user whether to render a plain spinning cover or a vinyl-styled circle."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    target_msg = callback.message if isinstance(callback.message, Message) else None
    is_inline = target_msg is None and bool(callback.inline_message_id)
    if target_msg is None and not is_inline:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    style_key = callback_data.key
    if target_msg is not None and target_msg.audio:
        enriched = dict(payload)
        enriched["tg_audio_file_id"] = target_msg.audio.file_id
        enriched["tg_audio_size"] = target_msg.audio.file_size
        style_key = await media_cache.save_callback_payload(enriched)

    if target_msg is not None:
        await callback.answer()
        await target_msg.answer(
            loc.circle_choose_style,
            reply_markup=circle_style_keyboard(style_key, loc),
        )
        return

    try:
        await bot.edit_message_reply_markup(
            inline_message_id=callback.inline_message_id,
            reply_markup=circle_style_keyboard(style_key, loc),
        )
    except TelegramBadRequest:
        pass
    await callback.answer(loc.circle_choose_style_inline)


@router.callback_query(CircleStyleCallback.filter())
async def cb_make_video_note(
    callback: CallbackQuery,
    callback_data: CircleStyleCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    cover_service: CoverArtService,
    media_cache: MediaCacheService,
) -> None:
    """Create and send a round Telegram video note (кружок) in the selected visual style."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    target_msg = callback.message if isinstance(callback.message, Message) else None
    is_inline = target_msg is None and bool(callback.inline_message_id)
    if target_msg is None and not is_inline:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    style = "plain" if callback_data.style == "plain" else "vinyl"
    artist = str(payload.get("artist") or "Unknown Artist")
    title = str(payload.get("title") or "Track")
    video_id = str(payload.get("video_id") or "")
    cache_kind = str(payload.get("cache_kind") or "audio")
    cache_key = str(payload.get("cache_key") or video_id)
    url = payload.get("url")
    platform = str(payload.get("platform") or "youtube")
    explicit_cover_url = payload.get("cover_url")

    base_note_key = (
        f"yt:{video_id}"
        if video_id
        else (f"{cache_kind}:{cache_key}" if cache_key else f"trk:{artist.lower()}:{title.lower()}")
    )
    note_cache_key = f"{base_note_key}:{style}"

    cached_note = await media_cache.get_file_id("video_note", note_cache_key)
    if cached_note is not None:
        try:
            if target_msg is not None:
                await callback.answer()
                await target_msg.answer_video_note(video_note=cached_note.file_id)
                await safe_delete_message(target_msg)
                return
            await bot.send_video_note(chat_id=user_id, video_note=cached_note.file_id)
            await callback.answer(loc.circle_sent_dm, show_alert=True)
            return
        except TelegramForbiddenError:
            await callback.answer(loc.circle_open_bot_hint, show_alert=True)
            return
        except TelegramBadRequest:
            await media_cache.delete_file_id("video_note", note_cache_key)

    status_msg: Message | None = None
    if is_inline:
        await callback.answer(loc.status_making_circle)
    else:
        await callback.answer()
        if target_msg is not None:
            status_msg = target_msg
            with suppress(TelegramBadRequest, Exception):
                await target_msg.edit_text(loc.status_making_circle)
    work_dir = make_temp_dir(settings.temp_dir, prefix="cir_")
    video_note: DownloadedVideoNote | None = None
    raw_audio_dir = None

    try:
        chat_id_for_action = target_msg.chat.id if target_msg is not None else user_id
        try:
            await bot.send_chat_action(chat_id=chat_id_for_action, action=ChatAction.RECORD_VIDEO_NOTE)
        except Exception:
            pass

        audio_path = None
        tg_audio_file_id: str | None = payload.get("tg_audio_file_id")
        tg_audio_size: int | None = payload.get("tg_audio_size")
        if not tg_audio_file_id and target_msg is not None and target_msg.audio:
            tg_audio_file_id = target_msg.audio.file_id
            tg_audio_size = target_msg.audio.file_size
        elif not tg_audio_file_id and cache_key:
            cached_audio = await media_cache.get_file_id(cache_kind, cache_key)
            if cached_audio is not None:
                tg_audio_file_id = cached_audio.file_id
        if not tg_audio_file_id and video_id and (cache_kind != "audio" or cache_key != video_id):
            cached_yt_audio = await media_cache.get_file_id("audio", video_id)
            if cached_yt_audio is not None:
                tg_audio_file_id = cached_yt_audio.file_id

        if tg_audio_file_id and (tg_audio_size is None or tg_audio_size <= settings.max_getfile_bytes):
            try:
                tg_file = await bot.get_file(tg_audio_file_id)
                if tg_file.file_path:
                    dl_target = work_dir / "source.mp3"
                    await bot.download_file(tg_file.file_path, destination=dl_target)
                    if dl_target.is_file() and dl_target.stat().st_size > 0:
                        audio_path = dl_target
            except Exception as exc:
                logger.warning("Fast Telegram audio fetch fallback to URL (%s): %s", note_cache_key, exc)

        if audio_path is None:
            fallback_url = str(url) if url else (f"https://www.youtube.com/watch?v={video_id}" if video_id else "")
            if not fallback_url:
                raise DownloaderError("No audio source available for video note")
            audio_path = await downloader.download_audio_raw(fallback_url, platform)
            raw_audio_dir = audio_path.parent

        cover_path = await cover_service.resolve_cover_image(
            work_dir,
            artist=artist,
            title=title,
            explicit_cover_url=str(explicit_cover_url) if explicit_cover_url else None,
            video_id=video_id or None,
            audio_path=audio_path,
            size=640,
            style=style,
        )
        video_note = await downloader.create_music_video_note(
            audio_path,
            cover_path,
            max_duration=59,
            size=640,
        )

        if target_msg is not None:
            await bot.send_chat_action(chat_id=target_msg.chat.id, action=ChatAction.UPLOAD_VIDEO_NOTE)
            sent = await target_msg.answer_video_note(
                video_note=FSInputFile(video_note.file_path),
                duration=video_note.duration,
                length=video_note.length,
            )
            await safe_delete_message(status_msg)
        else:
            sent = await bot.send_video_note(
                chat_id=user_id,
                video_note=FSInputFile(video_note.file_path),
                duration=video_note.duration,
                length=video_note.length,
            )

        if sent.video_note:
            await media_cache.set_file_id(
                "video_note",
                note_cache_key,
                sent.video_note.file_id,
                title=title,
                performer=artist,
                duration=video_note.duration,
            )
    except TelegramForbiddenError:
        await safe_delete_message(status_msg)
        if is_inline:
            try:
                await bot.send_message(chat_id=user_id, text=loc.circle_open_bot_hint)
            except Exception:
                pass
    except (DownloaderError, TelegramBadRequest) as exc:
        logger.warning("Video note creation failed user_id=%s key=%s err=%s", user_id, note_cache_key, exc)
        err_text = _format_circle_error(exc, settings, loc, user_id=user_id)
    except Exception as exc:
        logger.exception("Unexpected error creating video note user_id=%s", user_id)
        err_text = _format_circle_error(exc, settings, loc, user_id=user_id)
    else:
        err_text = None
    finally:
        safe_remove(work_dir, raw_audio_dir, video_note.work_dir if video_note else None)

    if err_text is not None:
        if target_msg is not None:
            await show_error_on_status(status_msg, target_msg, err_text)
        elif is_inline and user_id:
            with suppress(Exception):
                await bot.send_message(chat_id=user_id, text=err_text)


@router.callback_query(ShazamDownloadCallback.filter())
async def cb_download_shazam_track(
    callback: CallbackQuery,
    callback_data: ShazamDownloadCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Find and download the full MP3 version of a Shazam-recognized track."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, max_dur = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer()
    target = callback.message
    started_at = time.perf_counter()

    title = str(payload["title"])
    artist = str(payload["artist"])
    query = str(payload["query"])
    cover_url = payload.get("cover_url")

    # Fast path: check if this track is already cached in Telegram file_id store
    cached_hits = await media_cache.search_cached_audio(f"{artist} {title}", limit=1)
    if cached_hits:
        cached_vid, _ = cached_hits[0]
        if await send_cached_audio_if_valid(
            target,
            media_cache,
            "audio",
            cached_vid,
            loc,
            video_id=cached_vid,
            cover_url=str(cover_url) if cover_url else None,
        ):
            return

    status_msg = await target.answer(loc.status_downloading_audio)
    audio: DownloadedAudio | None = None

    try:
        try:
            meta = await downloader.probe_audio_metadata(f'ytsearch1:"{artist} - {title}"', platform="youtube")
        except UnsupportedURLError:
            meta = await downloader.probe_audio_metadata(f"ytsearch1:{artist} - {title}", platform="youtube")

        if meta.video_id and await send_cached_audio_if_valid(
            target,
            media_cache,
            "audio",
            meta.video_id,
            loc,
            video_id=meta.video_id,
            source_url=meta.url,
            platform="youtube",
            cover_url=str(cover_url) if cover_url else None,
        ):
            await safe_delete_message(status_msg)
            return

        await bot.send_chat_action(chat_id=target.chat.id, action=ChatAction.UPLOAD_VOICE)
        audio = await downloader.download_mp3(
            meta.url,
            platform="youtube",
            preferred_title=title,
            preferred_artist=artist,
            skip_probe=True,
        )
        await send_downloaded_audio(
            bot,
            target,
            audio,
            media_cache,
            "audio",
            meta.video_id or audio.video_id,
            loc,
            source_url=meta.url,
            platform="youtube",
            cover_url=str(cover_url) if cover_url else None,
        )
        await safe_delete_message(status_msg)
        logger.info(
            "Downloaded & sent Shazam MP3 user_id=%s query=%r elapsed=%.2fs",
            user_id,
            query,
            time.perf_counter() - started_at,
        )
    except DownloaderError as exc:
        logger.warning("Shazam MP3 download failed user_id=%s query=%r err=%s", user_id, query, exc)
        await show_error_on_status(
            status_msg,
            target,
            format_downloader_error(exc, settings, loc, max_audio_duration_override=max_dur, user_id=user_id),
        )
    except Exception as exc:
        if is_telegram_too_large_error(exc):
            upload_mb = settings.max_upload_bytes // (1024 * 1024)
            await show_error_on_status(status_msg, target, loc.error_file_too_large.format(upload_mb=upload_mb))
        else:
            logger.exception("Unexpected error in Shazam download callback user_id=%s", user_id)
            await show_error_on_status(status_msg, target, loc.error_unexpected)
    finally:
        if audio is not None:
            safe_remove(audio.work_dir)


@router.callback_query(LyricsCallback.filter())
async def cb_fetch_lyrics(
    callback: CallbackQuery,
    callback_data: LyricsCallback,
    bot: Bot,
    settings: Settings,
    db: Database,
    lyrics_service: LyricsService,
    media_cache: MediaCacheService,
) -> None:
    """Fetch and send song lyrics triggered by a Lyrics button underneath a song or search list."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    if not media_cfg.media_enabled and user_id not in settings.admin_ids:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    target = callback.message if isinstance(callback.message, Message) else None
    is_inline = target is None and bool(callback.inline_message_id)
    if target is None and not is_inline:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    artist = str(payload.get("artist") or "")
    title = str(payload.get("title") or "")
    shazam_track_id = payload.get("shazam_track_id")
    cached_lyrics = payload.get("cached_lyrics")

    if target is not None:
        await callback.answer()
        status_msg = await target.answer(loc.status_fetching_lyrics)
        try:
            cached_row = None if cached_lyrics else await media_cache.get_cached_lyrics(artist, title)
            if cached_row is not None:
                c_artist, c_title, c_text, _ = cached_row
                header = loc.lyrics_header.format(
                    artist=html.escape(c_artist),
                    title=html.escape(c_title),
                )
                chunks = split_lyrics_chunks(header, html.escape(c_text))
                await status_msg.edit_text(chunks[0])
                for extra in chunks[1:]:
                    await target.answer(extra)
                return

            res = await lyrics_service.fetch_lyrics(
                artist=artist,
                title=title,
                shazam_track_id=int(shazam_track_id) if shazam_track_id else None,
                cached_lyrics=str(cached_lyrics) if cached_lyrics else None,
            )
            if res is None:
                await show_error_on_status(status_msg, target, loc.lyrics_not_found)
                return

            await media_cache.set_cached_lyrics(
                artist=artist or res.artist,
                title=title or res.title,
                text=res.text,
                source=res.source,
            )
            header = loc.lyrics_header.format(
                artist=html.escape(res.artist),
                title=html.escape(res.title),
            )
            chunks = split_lyrics_chunks(header, html.escape(res.text))
            await status_msg.edit_text(chunks[0])
            for extra in chunks[1:]:
                await target.answer(extra)
        except Exception:
            logger.exception("Lyrics lookup error for user_id=%s artist=%r title=%r", user_id, artist, title)
            await show_error_on_status(status_msg, target, loc.error_unexpected)
        return

    # Inline message lyrics delivery
    assert callback.inline_message_id is not None
    await callback.answer(loc.status_fetching_lyrics)
    try:
        res = await lyrics_service.fetch_lyrics(
            artist=artist,
            title=title,
            shazam_track_id=int(shazam_track_id) if shazam_track_id else None,
            cached_lyrics=str(cached_lyrics) if cached_lyrics else None,
        )
        if res is None:
            await bot.edit_message_text(
                inline_message_id=callback.inline_message_id,
                text=loc.lyrics_not_found,
            )
            return

        await media_cache.set_cached_lyrics(
            artist=artist or res.artist,
            title=title or res.title,
            text=res.text,
            source=res.source,
        )
        header = loc.lyrics_header.format(
            artist=html.escape(res.artist),
            title=html.escape(res.title),
        )
        chunks = split_lyrics_chunks(header, html.escape(res.text))
        await bot.edit_message_text(
            inline_message_id=callback.inline_message_id,
            text=chunks[0],
        )
    except Exception:
        logger.exception("Inline lyrics lookup error for user_id=%s artist=%r title=%r", user_id, artist, title)


@router.callback_query(SimilarTracksCallback.filter())
async def cb_similar_tracks(
    callback: CallbackQuery,
    callback_data: SimilarTracksCallback,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Find similar tracks for the current song and display a clickable track list."""
    user_id = callback.from_user.id if callback.from_user else 0
    loc = await _get_loc(db, settings, user_id)
    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await callback.answer(loc.media_disabled, show_alert=True)
        return

    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    artist = str(payload.get("artist") or "").strip()
    title = str(payload.get("title") or "").strip()
    current_vid = str(payload.get("video_id") or "").strip()

    clean_artist = "" if artist.lower() in {"unknown artist", "unknown", ""} else artist
    search_query = f"{clean_artist} {title}".strip() if not clean_artist else f"{clean_artist} лучшие песни"

    await callback.answer()
    target = callback.message
    status_msg = await target.answer(loc.status_searching)
    try:
        raw_results = await downloader.search_tracks(search_query[:120], limit=SEARCH_PAGE_SIZE + 3)
        filtered = [
            item
            for item in raw_results
            if item.video_id != current_vid and item.title.casefold() != title.casefold()
        ]
        results = filtered[:SEARCH_PAGE_SIZE] or raw_results[:SEARCH_PAGE_SIZE]
        if not results:
            await show_error_on_status(status_msg, target, loc.search_no_results)
            return

        _, markup = await build_music_search_view(
            query=search_query,
            results=results,
            offset=0,
            media_cache=media_cache,
            loc=loc,
        )
        display_name = f"{clean_artist} — {title}".strip(" —") if clean_artist else title
        header = loc.similar_results_header.format(title=html.escape(display_name[:80]))
        await status_msg.edit_text(header, reply_markup=markup)
    except DownloaderError as exc:
        await show_error_on_status(status_msg, target, format_downloader_error(exc, settings, loc, user_id=user_id))
    except Exception:
        logger.exception("Similar tracks lookup error user_id=%s", user_id)
        await show_error_on_status(status_msg, target, loc.error_unexpected)
