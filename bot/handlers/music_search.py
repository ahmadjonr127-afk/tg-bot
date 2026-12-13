from __future__ import annotations

import html
import logging
import time

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.types import InlineKeyboardMarkup, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_common import (
    build_search_keyboard_items,
    check_media_module_enabled,
    format_downloader_error,
    safe_delete_message,
    show_error_on_status,
)
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LocaleBundle, get_locale
from bot.keyboards.media_kb import search_results_keyboard
from bot.media_utils import contains_any_url
from bot.services.downloader import DownloaderError, DownloaderService, SearchResult, split_artist_and_title
from bot.services.media_cache import MediaCacheService

logger = logging.getLogger(__name__)
router = Router(name="music_search")

SEARCH_PAGE_SIZE = 5
MAX_SEARCH_RESULTS = 20


async def build_music_search_view(
    *,
    query: str,
    results: list[SearchResult],
    offset: int,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
) -> tuple[str, InlineKeyboardMarkup]:
    """Build localized header and paginated keyboard (with More + Inline Search) for music search."""
    page_items = results[offset : offset + SEARCH_PAGE_SIZE]
    keyboard_items = await build_search_keyboard_items(page_items, media_cache)

    parsed_artist, parsed_title = split_artist_and_title(query, fallback_artist="")
    anchor = page_items[0] if page_items else results[0]
    if parsed_artist == "Unknown Artist":
        lyrics_artist, lyrics_title = anchor.artist, anchor.title
    else:
        lyrics_artist, lyrics_title = parsed_artist, parsed_title

    bottom_lyrics_key = await media_cache.save_callback_payload(
        {
            "type": "lyrics",
            "artist": lyrics_artist,
            "title": lyrics_title,
        }
    )

    prev_key: str | None = None
    if offset >= SEARCH_PAGE_SIZE:
        prev_key = await media_cache.save_callback_payload(
            {
                "type": "search_more",
                "query": query[:120],
                "offset": max(0, offset - SEARCH_PAGE_SIZE),
            }
        )

    more_key: str | None = None
    next_offset = offset + SEARCH_PAGE_SIZE
    has_more = len(results) >= next_offset and next_offset < MAX_SEARCH_RESULTS
    if has_more:
        more_key = await media_cache.save_callback_payload(
            {
                "type": "search_more",
                "query": query[:120],
                "offset": next_offset,
            }
        )

    page_num = (offset // SEARCH_PAGE_SIZE) + 1
    header = loc.search_results_header.format(query=html.escape(query[:80]))
    if page_num > 1:
        header += f" <i>({page_num})</i>"

    markup = search_results_keyboard(
        keyboard_items,
        lyrics_key=bottom_lyrics_key,
        loc=loc,
        more_key=more_key,
        prev_key=prev_key,
        inline_query=query[:50],
    )
    return header, markup


@router.message(
    StateFilter(None),
    ~F.via_bot,
    F.text,
    ~F.text.startswith("/"),
    ~F.text.in_(ALL_MENU_BUTTON_TEXTS),
    ~F.text.func(contains_any_url),
)
async def handle_text_search(
    message: Message,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    """Search top-5 music tracks on YouTube when user is idle (not in Stars/Admin/Movie/Register FSM)."""
    user_id = message.from_user.id if message.from_user else 0
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)

    enabled, _ = await check_media_module_enabled(db, settings, downloader, user_id)
    if not enabled:
        await message.answer(loc.media_disabled)
        return

    query = (message.text or "").strip()
    if len(query) <= 2:
        await message.answer(loc.query_too_short)
        return

    started_at = time.perf_counter()
    status_msg = await message.answer(loc.status_searching)

    try:
        results = await downloader.search_tracks(query[:120], limit=SEARCH_PAGE_SIZE)
        if not results:
            await show_error_on_status(status_msg, message, loc.search_no_results)
            return

        header, markup = await build_music_search_view(
            query=query,
            results=results,
            offset=0,
            media_cache=media_cache,
            loc=loc,
        )
        await message.answer(header, reply_markup=markup)
        await safe_delete_message(status_msg)
        logger.info(
            "Music search user_id=%s query=%r results=%d elapsed=%.2fs",
            user_id,
            query[:60],
            len(results),
            time.perf_counter() - started_at,
        )
    except DownloaderError as exc:
        logger.warning("Music search failed user_id=%s query=%r err=%s", user_id, query[:60], exc)
        await show_error_on_status(status_msg, message, format_downloader_error(exc, settings, loc, user_id=user_id))
    except Exception:
        logger.exception("Unexpected error during music search user_id=%s", user_id)
        await show_error_on_status(status_msg, message, loc.error_unexpected)
