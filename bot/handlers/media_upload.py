from __future__ import annotations

import logging
import time
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import StateFilter
from aiogram.types import Document, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_common import (
    check_media_module_enabled,
    format_downloader_error,
    is_telegram_too_large_error,
    recognize_media_with_fallback,
    safe_delete_message,
    send_recognition_result,
    show_error_on_status,
)
from bot.i18n import get_locale
from bot.media_utils import make_temp_path, safe_remove
from bot.services.downloader import DownloaderError, DownloaderService
from bot.services.media_cache import MediaCacheService
from bot.services.recognizer import RecognitionError, RecognizerService

logger = logging.getLogger(__name__)
router = Router(name="media_upload")

MEDIA_DOC_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".ogg",
    ".oga",
    ".opus",
    ".m4a",
    ".aac",
    ".flac",
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".m4v",
}


def _is_media_document_obj(doc: Document | None) -> bool:
    if doc is None:
        return False
    mime = (doc.mime_type or "").lower()
    if mime.startswith(("audio/", "video/")):
        return True
    name = (doc.file_name or "").lower()
    return any(name.endswith(ext) for ext in MEDIA_DOC_EXTENSIONS)


def _extract_media_meta(message: Message) -> tuple[str, int | None, str, str] | None:
    if message.voice:
        return message.voice.file_id, message.voice.file_size, "ogg", "voice"
    if message.video_note:
        return message.video_note.file_id, message.video_note.file_size, "mp4", "video_note"
    if message.audio:
        ext = Path(message.audio.file_name or "audio.mp3").suffix.lstrip(".") or "mp3"
        return message.audio.file_id, message.audio.file_size, ext, "audio"
    if message.video:
        ext = Path(message.video.file_name or "video.mp4").suffix.lstrip(".") or "mp4"
        return message.video.file_id, message.video.file_size, ext, "video"
    if message.document and _is_media_document_obj(message.document):
        ext = Path(message.document.file_name or "media.bin").suffix.lstrip(".") or "bin"
        return message.document.file_id, message.document.file_size, ext, "document"
    return None


@router.message(
    StateFilter(None),
    ~F.via_bot,
    F.voice | F.video_note | F.audio | F.video | F.document.func(_is_media_document_obj),
)
async def handle_incoming_media(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    recognizer: RecognizerService,
    media_cache: MediaCacheService,
) -> None:
    """Recognize music from user-uploaded voice, video note, audio, video, or media document."""
    meta = _extract_media_meta(message)
    if meta is None:
        return

    user_id = message.from_user.id if message.from_user else 0
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)

    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await message.answer(loc.media_disabled)
        return

    file_id, file_size, ext, media_kind = meta
    getfile_mb = settings.max_getfile_bytes // (1024 * 1024)

    if file_size is not None and file_size > settings.max_getfile_bytes:
        logger.info("Rejected oversized media user_id=%s kind=%s size=%s", user_id, media_kind, file_size)
        await message.answer(loc.error_getfile_too_large.format(getfile_mb=getfile_mb))
        return

    started_at = time.perf_counter()
    status_msg = await message.answer(loc.status_recognizing)
    local_path: Path | None = None

    try:
        tg_file = await bot.get_file(file_id)
        if not tg_file.file_path:
            await show_error_on_status(status_msg, message, loc.error_download_failed)
            return

        local_path = make_temp_path(settings.temp_dir, ext=ext)
        await bot.download_file(tg_file.file_path, destination=local_path)

        result = await recognize_media_with_fallback(
            local_path,
            downloader,
            recognizer,
            settings,
        )
        if result is None:
            await show_error_on_status(status_msg, message, loc.error_track_not_found)
            return

        await send_recognition_result(message, result, media_cache, loc)
        await safe_delete_message(status_msg)
        logger.info(
            "Recognized media user_id=%s kind=%s match='%s - %s' elapsed=%.2fs",
            user_id,
            media_kind,
            result.artist,
            result.title,
            time.perf_counter() - started_at,
        )

    except TelegramBadRequest as exc:
        if is_telegram_too_large_error(exc):
            await show_error_on_status(
                status_msg,
                message,
                loc.error_getfile_too_large.format(getfile_mb=getfile_mb),
            )
        else:
            logger.warning("Telegram error fetching media user_id=%s: %s", user_id, exc)
            await show_error_on_status(status_msg, message, loc.error_download_failed)
    except DownloaderError as exc:
        logger.warning("FFmpeg/media processing failed user_id=%s: %s", user_id, exc)
        await show_error_on_status(status_msg, message, format_downloader_error(exc, settings, loc, user_id=user_id))
    except RecognitionError as exc:
        logger.warning("Shazam recognition failed user_id=%s: %s", user_id, exc)
        await show_error_on_status(status_msg, message, loc.error_recognition_failed)
    except Exception:
        logger.exception("Unexpected error in media handler user_id=%s", user_id)
        await show_error_on_status(status_msg, message, loc.error_unexpected)
    finally:
        safe_remove(local_path)
