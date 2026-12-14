from __future__ import annotations

import html
import logging
from contextlib import suppress
from pathlib import Path

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramEntityTooLarge
from aiogram.types import FSInputFile, InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.database import Database
from bot.i18n import LocaleBundle
from bot.keyboards.media_kb import shazam_result_keyboard, song_actions_keyboard
from bot.media_utils import safe_remove
from bot.services.downloader import (
    DownloadTimeoutError,
    DownloadedAudio,
    DownloaderError,
    DownloaderService,
    DurationLimitError,
    FileTooLargeError,
    GeoBlockedError,
    NoAudioStreamError,
    PrivateOrDeletedError,
    RateLimitOrAuthError,
    SearchResult,
    UnsupportedURLError,
)
from bot.services.media_cache import MediaCacheService
from bot.services.recognizer import RecognitionResult, RecognizerService

logger = logging.getLogger(__name__)


async def safe_delete_message(msg: Message | None) -> None:
    """Delete a status message without raising if it was already removed."""
    if msg is None:
        return
    with suppress(TelegramBadRequest, Exception):
        await msg.delete()


async def show_error_on_status(
    status_msg: Message | None,
    fallback_target: Message,
    text: str,
) -> None:
    """Replace status message with error text or send a fresh reply if editing fails."""
    if status_msg is not None:
        try:
            await status_msg.edit_text(text)
            return
        except TelegramBadRequest:
            pass
    await fallback_target.answer(text)


async def check_media_module_enabled(
    db: Database,
    settings: Settings,
    downloader: DownloaderService,
    user_id: int | None,
) -> tuple[bool, int]:
    """Check runtime media toggle and sync max_audio_duration into DownloaderService."""
    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    downloader.set_max_audio_duration(media_cfg.max_audio_duration)
    is_admin = user_id is not None and user_id in settings.admin_ids
    return (media_cfg.media_enabled or is_admin), media_cfg.max_audio_duration


def format_downloader_error(
    exc: DownloaderError,
    settings: Settings,
    loc: LocaleBundle,
    *,
    max_audio_duration_override: int | None = None,
    user_id: int | None = None,
) -> str:
    """Map typed DownloaderError exceptions to localized user-friendly strings."""
    upload_mb = settings.max_upload_bytes // (1024 * 1024)
    effective_dur = max_audio_duration_override or settings.max_audio_duration
    max_minutes = max(1, effective_dur // 60)

    if isinstance(exc, PrivateOrDeletedError):
        msg = loc.error_private_or_deleted
    elif isinstance(exc, UnsupportedURLError):
        msg = loc.error_unsupported_url
    elif isinstance(exc, FileTooLargeError):
        msg = loc.error_file_too_large.format(upload_mb=upload_mb)
    elif isinstance(exc, GeoBlockedError):
        msg = loc.error_geo_blocked
    elif isinstance(exc, RateLimitOrAuthError):
        msg = loc.error_rate_limit_or_auth
    elif isinstance(exc, DurationLimitError):
        msg = loc.error_duration_limit.format(max_minutes=max_minutes)
    elif isinstance(exc, DownloadTimeoutError):
        msg = loc.error_timeout
    elif isinstance(exc, NoAudioStreamError):
        msg = loc.error_no_audio_in_video
    else:
        msg = loc.error_download_failed

    if user_id is not None and user_id in settings.admin_ids and (
        type(exc) in (DownloaderError, RateLimitOrAuthError, UnsupportedURLError, NoAudioStreamError)
    ):
        detail = " ".join(str(exc).split())[:280]
        if detail:
            msg = f"{msg}\n\n<code>[{type(exc).__name__}] {html.escape(detail)}</code>"
        if isinstance(exc, RateLimitOrAuthError) and "youtube" in detail.lower():
            msg += "\n\n<i>💡 Совет админу: YouTube блокирует IP сервера. Загрузите cookies через /admin_media → 🍪 YouTube Cookies или задайте PROXY_URL.</i>"
    return msg


def is_telegram_too_large_error(exc: Exception) -> bool:
    """Detect Telegram Bot API file-size rejection errors."""
    if isinstance(exc, TelegramEntityTooLarge):
        return True
    msg = str(exc).lower()
    return "file is too big" in msg or "request entity too large" in msg


async def recognize_media_with_fallback(
    media_path: Path | None,
    downloader: DownloaderService,
    recognizer: RecognizerService,
    settings: Settings,
    *,
    pre_extracted_snippet: Path | None = None,
    url_fallback: tuple[str, str] | None = None,
) -> RecognitionResult | None:
    """Recognize music using an initial 0-20s window and a middle-of-track fallback."""
    snippet_1: Path | None = None
    snippet_2: Path | None = None
    raw_downloaded_audio: Path | None = None

    try:
        if pre_extracted_snippet is not None:
            result = await recognizer.recognize_file(pre_extracted_snippet)
            if result is not None:
                return result

        if media_path is None and url_fallback is not None:
            url, platform = url_fallback
            raw_downloaded_audio = await downloader.download_audio_raw(url, platform)
            media_path = raw_downloaded_audio

        if media_path is None:
            return None

        total_duration = await downloader.get_media_duration(media_path)

        if pre_extracted_snippet is None:
            snippet_1 = await downloader.extract_audio_snippet(
                media_path,
                start_seconds=0,
                duration_seconds=settings.snippet_duration,
            )
            result = await recognizer.recognize_file(snippet_1)
            if result is not None:
                return result

        if total_duration is None or total_duration > settings.snippet_duration + 5:
            effective_dur = total_duration if total_duration is not None else float(settings.snippet_duration * 2)
            mid_start = max(
                settings.snippet_duration // 2,
                int(effective_dur / 2 - settings.snippet_duration / 2),
            )
            if mid_start > 0:
                snippet_2 = await downloader.extract_audio_snippet(
                    media_path,
                    start_seconds=mid_start,
                    duration_seconds=settings.snippet_duration,
                )
                return await recognizer.recognize_file(snippet_2)

        return None
    finally:
        safe_remove(
            snippet_1,
            snippet_2,
            raw_downloaded_audio.parent if raw_downloaded_audio else None,
        )


async def send_recognition_result(
    target: Message,
    result: RecognitionResult,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
) -> None:
    """Send Shazam match card with MP3 download button and Lyrics button underneath."""
    dl_key = await media_cache.save_callback_payload(
        {
            "type": "shz_dl",
            "title": result.title,
            "artist": result.artist,
            "query": f"{result.artist} - {result.title}",
            "cover_url": result.cover_url,
        }
    )
    lyrics_key = await media_cache.save_callback_payload(
        {
            "type": "lyrics",
            "artist": result.artist,
            "title": result.title,
            "shazam_track_id": result.track_key,
            "cached_lyrics": result.lyrics_text,
        }
    )
    album_line = f"\n💿 <b>Альбом:</b> {html.escape(result.album)}" if result.album else ""
    caption = loc.shazam_result_caption.format(
        title=html.escape(result.title),
        artist=html.escape(result.artist),
        album_line=album_line,
    )
    markup = shazam_result_keyboard(dl_key, lyrics_key, result.shazam_url, loc)

    if result.cover_url:
        try:
            await target.answer_photo(
                photo=result.cover_url,
                caption=caption,
                reply_markup=markup,
            )
            return
        except TelegramBadRequest as exc:
            logger.debug("Telegram failed to fetch Shazam cover URL %s: %s", result.cover_url, exc)

    await target.answer(text=caption, reply_markup=markup)


async def build_song_actions_keyboard(
    media_cache: MediaCacheService,
    loc: LocaleBundle,
    *,
    artist: str,
    title: str,
    cache_kind: str,
    cache_key: str,
    video_id: str = "",
    source_url: str | None = None,
    platform: str | None = None,
    cover_url: str | None = None,
) -> InlineKeyboardMarkup:
    """Build the 2-button keyboard (Lyrics + Make Video Note) for any delivered track."""
    lyrics_key = await media_cache.save_callback_payload(
        {
            "type": "lyrics",
            "artist": artist,
            "title": title,
        }
    )
    circle_key = await media_cache.save_callback_payload(
        {
            "type": "circle",
            "artist": artist,
            "title": title,
            "video_id": video_id,
            "cache_kind": cache_kind,
            "cache_key": cache_key,
            "url": source_url,
            "platform": platform or "youtube",
            "cover_url": cover_url,
        }
    )
    similar_key = await media_cache.save_callback_payload(
        {
            "type": "similar",
            "artist": artist,
            "title": title,
            "video_id": video_id,
        }
    )
    return song_actions_keyboard(lyrics_key, loc, circle_key=circle_key, similar_key=similar_key)


async def build_search_keyboard_items(
    results: list[SearchResult],
    media_cache: MediaCacheService,
) -> list[tuple[str, SearchResult]]:
    """Persist callback payloads for a page of music search results."""
    keyboard_items: list[tuple[str, SearchResult]] = []
    for item in results:
        key = await media_cache.save_callback_payload(
            {
                "type": "search",
                "video_id": item.video_id,
                "title": item.title,
                "artist": item.artist,
                "duration": item.duration,
                "url": item.url,
                "cover_url": item.thumbnail_url,
            }
        )
        keyboard_items.append((key, item))
    return keyboard_items


async def send_downloaded_audio(
    bot: Bot,
    target: Message,
    audio: DownloadedAudio,
    media_cache: MediaCacheService,
    cache_kind: str,
    cache_key: str,
    loc: LocaleBundle,
    *,
    source_url: str | None = None,
    platform: str | None = None,
    cover_url: str | None = None,
) -> Message:
    """Upload MP3 audio with tags, thumbnail, Lyrics button, and Video Note button underneath."""
    await bot.send_chat_action(chat_id=target.chat.id, action=ChatAction.UPLOAD_VOICE)
    reply_markup = await build_song_actions_keyboard(
        media_cache,
        loc,
        artist=audio.performer,
        title=audio.title,
        cache_kind=cache_kind,
        cache_key=cache_key,
        video_id=audio.video_id,
        source_url=source_url,
        platform=platform,
        cover_url=cover_url,
    )
    caption = loc.audio_caption.format(
        artist=html.escape(audio.performer),
        title=html.escape(audio.title),
    )
    audio_input = FSInputFile(audio.file_path)
    thumb_input = FSInputFile(audio.thumbnail_path) if audio.thumbnail_path else None

    try:
        sent = await target.answer_audio(
            audio=audio_input,
            caption=caption,
            title=audio.title,
            performer=audio.performer,
            duration=audio.duration,
            thumbnail=thumb_input,
            reply_markup=reply_markup,
        )
    except TelegramBadRequest as exc:
        if thumb_input is None:
            raise
        logger.debug("Retrying send_audio without thumbnail after error: %s", exc)
        sent = await target.answer_audio(
            audio=audio_input,
            caption=caption,
            title=audio.title,
            performer=audio.performer,
            duration=audio.duration,
            reply_markup=reply_markup,
        )

    if sent.audio and cache_key:
        await media_cache.set_file_id(
            cache_kind,
            cache_key,
            sent.audio.file_id,
            title=audio.title,
            performer=audio.performer,
            duration=audio.duration,
        )
    return sent


def split_lyrics_chunks(header: str, body: str, limit: int = 3900) -> list[str]:
    """Split long lyrics text cleanly at line boundaries within Telegram message limits."""
    full = header + body
    if len(full) <= limit:
        return [full]

    chunks: list[str] = []
    current = header
    for line in body.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current.strip():
                chunks.append(current.rstrip())
            current = line
        else:
            current += line
    if current.strip():
        chunks.append(current.rstrip())
    return chunks
