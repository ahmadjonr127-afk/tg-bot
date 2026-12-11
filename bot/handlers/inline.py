from __future__ import annotations

import asyncio
import html
import logging
import re

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.types import (
    InlineQuery,
    InlineQueryResult,
    InlineQueryResultArticle,
    InlineQueryResultCachedAudio,
    InlineQueryResultsButton,
    InputTextMessageContent,
    LinkPreviewOptions,
    Message,
)

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_callbacks import deliver_search_track_to_chat
from bot.handlers.media_common import build_song_actions_keyboard, check_media_module_enabled
from bot.handlers.movies import (
    MoviesFSM,
    deliver_movie_details_to_chat,
    movie_summary_to_payload,
    payload_to_movie_summary,
)
from bot.i18n import LocaleBundle, get_locale
from bot.keyboards.media_kb import SearchCallback, inline_track_keyboard
from bot.keyboards.movie_kb import MovieSelectCallback, inline_movie_preview_keyboard
from bot.services.downloader import DownloaderService, SearchResult, format_duration
from bot.services.media_cache import CachedMedia, MediaCacheService
from bot.services.movie_service import MovieService, MovieSummary

logger = logging.getLogger(__name__)
router = Router(name="inline")

INLINE_MOVIE_PREFIX_RE = re.compile(r"^\s*(?:фильм|кино|сериал|movie|film|tv)\b[:\s]*(.*)$", re.IGNORECASE)
INLINE_PAGE_SIZE = 10
INLINE_MAX_OFFSET = 20


def _build_movie_inline_message_text(item: MovieSummary) -> str:
    year_part = f" ({html.escape(item.year)})" if item.year else ""
    lines = [f"🎬 <b>{html.escape(item.title)}</b>{year_part}"]
    meta: list[str] = []
    if item.rating:
        meta.append(f"⭐ {html.escape(item.rating)}")
    if item.kind:
        meta.append(html.escape(item.kind))
    if meta:
        lines.append(" • ".join(meta))
    if item.extra_cast:
        lines.append(f"👥 {html.escape(item.extra_cast)}")
    body = "\n".join(lines)
    if item.poster_url and item.poster_url.startswith(("http://", "https://")):
        return f'<a href="{html.escape(item.poster_url, quote=True)}">&#8203;</a>{body}'
    return body


async def _movie_summary_to_inline_article(
    item: MovieSummary,
    *,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
    show_trailer: bool,
    inline_query_text: str,
    title_prefix: str = "🎬 ",
) -> InlineQueryResultArticle:
    select_key = await media_cache.save_callback_payload(movie_summary_to_payload(item))
    year_suffix = f" {item.year}" if item.year else ""
    trailer_key = await media_cache.save_callback_payload(
        {
            "type": "movie_trl",
            "title": item.title,
            "query": f"{item.title}{year_suffix} trailer",
        }
    )

    desc_parts: list[str] = []
    if item.rating:
        desc_parts.append(f"★ {item.rating}")
    if item.kind:
        desc_parts.append(item.kind)
    if item.extra_cast:
        desc_parts.append(item.extra_cast)
    elif item.original_title:
        desc_parts.append(item.original_title)

    thumb = item.poster_url if item.poster_url and item.poster_url.startswith(("http://", "https://")) else None
    year_title = f" ({item.year})" if item.year else ""
    return InlineQueryResultArticle(
        id=f"mov:{item.source}:{item.movie_id}"[:64],
        title=f"{title_prefix}{item.title}{year_title}"[:120],
        description=" • ".join(desc_parts)[:150] or "Movie / TV",
        thumbnail_url=thumb,
        input_message_content=InputTextMessageContent(
            message_text=_build_movie_inline_message_text(item),
            link_preview_options=LinkPreviewOptions(show_above_text=True, prefer_large_media=True),
        ),
        reply_markup=inline_movie_preview_keyboard(
            select_key,
            trailer_key,
            loc,
            show_trailer=show_trailer,
            inline_query=inline_query_text,
        ),
    )


async def _cached_audio_to_inline_result(
    cache_key: str,
    cached: CachedMedia,
    *,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
) -> InlineQueryResultCachedAudio:
    markup = await build_song_actions_keyboard(
        media_cache,
        loc,
        artist=cached.performer,
        title=cached.title,
        cache_kind="audio",
        cache_key=cache_key,
        video_id=cache_key,
        source_url=f"https://www.youtube.com/watch?v={cache_key}",
        platform="youtube",
    )
    return InlineQueryResultCachedAudio(
        id=f"caud:{cache_key}"[:64],
        audio_file_id=cached.file_id,
        caption=loc.audio_caption.format(
            artist=html.escape(cached.performer),
            title=html.escape(cached.title),
        ),
        reply_markup=markup,
    )


async def _search_result_to_inline_article(
    item: SearchResult,
    *,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
    inline_query_text: str,
) -> InlineQueryResultArticle:
    dl_key = await media_cache.save_callback_payload(
        {
            "type": "search",
            "video_id": item.video_id,
            "title": item.title,
            "artist": item.artist,
            "duration": item.duration,
            "url": item.url,
        }
    )
    lyrics_key = await media_cache.save_callback_payload(
        {
            "type": "lyrics",
            "artist": item.artist,
            "title": item.title,
        }
    )
    dur_str = format_duration(item.duration)
    thumb = item.thumbnail_url if item.thumbnail_url and item.thumbnail_url.startswith(("http://", "https://")) else None
    return InlineQueryResultArticle(
        id=f"yt:{item.video_id}"[:64],
        title=item.title[:120],
        description=f"{item.artist} • {dur_str}"[:150],
        thumbnail_url=thumb,
        input_message_content=InputTextMessageContent(
            message_text=f"🎵 <b>{html.escape(item.artist)} — {html.escape(item.title)}</b>\n⏱ {dur_str}",
        ),
        reply_markup=inline_track_keyboard(
            dl_key,
            lyrics_key,
            loc,
            inline_query=inline_query_text,
        ),
    )


@router.inline_query()
async def handle_inline_query(
    inline_query: InlineQuery,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    """Provide @Songes62bot-style inline catalog for both music tracks and movies."""
    user_id = inline_query.from_user.id if inline_query.from_user else 0
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)
    is_admin = user_id in settings.admin_ids

    media_cfg = await db.get_media_settings(settings.max_audio_duration)
    movie_cfg = await db.get_movie_settings()

    query = (inline_query.query or "").strip()
    offset = int(inline_query.offset) if (inline_query.offset or "").isdigit() else 0
    results: list[InlineQueryResult] = []
    seen_ids: set[str] = set()

    # 1. Empty or very short query -> recent cached songs + music/movie hints
    if len(query) < 2:
        if media_cfg.media_enabled or is_admin:
            recent = await media_cache.list_recent_audio(limit=8)
            for cache_key, cached in recent:
                item = await _cached_audio_to_inline_result(cache_key, cached, media_cache=media_cache, loc=loc)
                if item.id not in seen_ids:
                    seen_ids.add(item.id)
                    results.append(item)

        results.append(
            InlineQueryResultArticle(
                id="hint:music",
                title=loc.inline_music_hint_title,
                description=loc.inline_music_hint_desc,
                input_message_content=InputTextMessageContent(message_text=loc.media_hub_prompt),
            )
        )
        results.append(
            InlineQueryResultArticle(
                id="hint:movie",
                title=loc.inline_movie_hint_title,
                description=loc.inline_movie_hint_desc,
                input_message_content=InputTextMessageContent(message_text=loc.movies_prompt),
            )
        )
        await inline_query.answer(
            results[:50],
            cache_time=10,
            is_personal=True,
            button=InlineQueryResultsButton(text=loc.inline_movies_switch_btn, start_parameter="movies"),
        )
        return

    # 2. Explicit Movie Inline Search ("фильм ...", "кино ...", "movie ...", "film ...")
    movie_match = INLINE_MOVIE_PREFIX_RE.match(query)
    if movie_match:
        movie_query = movie_match.group(1).strip()
        if not movie_cfg.movies_enabled and not is_admin:
            await inline_query.answer(
                [
                    InlineQueryResultArticle(
                        id="movies:disabled",
                        title=loc.movies_disabled,
                        input_message_content=InputTextMessageContent(message_text=loc.movies_disabled),
                    )
                ],
                cache_time=5,
                is_personal=True,
            )
            return

        if len(movie_query) < 2:
            await inline_query.answer(
                [
                    InlineQueryResultArticle(
                        id="hint:movie_empty",
                        title=loc.inline_movie_hint_title,
                        description=loc.inline_movie_hint_desc,
                        input_message_content=InputTextMessageContent(message_text=loc.movies_prompt),
                    )
                ],
                cache_time=5,
                is_personal=True,
                button=InlineQueryResultsButton(text=loc.inline_music_switch_btn, start_parameter="music"),
            )
            return

        movies = await movie_service.search_movies(
            movie_query[:100],
            lang=lang,
            limit=10,
            provider_override=movie_cfg.movie_provider,
        )
        for m in movies:
            art = await _movie_summary_to_inline_article(
                m,
                media_cache=media_cache,
                loc=loc,
                show_trailer=movie_cfg.trailers_enabled,
                inline_query_text=f"фильм {movie_query[:45]}",
                title_prefix="",
            )
            if art.id not in seen_ids:
                seen_ids.add(art.id)
                results.append(art)

        await inline_query.answer(
            results[:50],
            cache_time=30,
            is_personal=True,
            button=InlineQueryResultsButton(text=loc.inline_music_switch_btn, start_parameter="music"),
        )
        return

    # 3. Music Inline Search (instant cached audio first + YouTube tracks + optional movie matches)
    if not media_cfg.media_enabled and not is_admin:
        await inline_query.answer(
            [
                InlineQueryResultArticle(
                    id="media:disabled",
                    title=loc.media_disabled,
                    input_message_content=InputTextMessageContent(message_text=loc.media_disabled),
                )
            ],
            cache_time=5,
            is_personal=True,
        )
        return

    cached_video_ids: set[str] = set()
    if offset == 0:
        cached_hits = await media_cache.search_cached_audio(query, limit=5)
        for cache_key, cached in cached_hits:
            cached_video_ids.add(cache_key)
            item = await _cached_audio_to_inline_result(cache_key, cached, media_cache=media_cache, loc=loc)
            if item.id not in seen_ids:
                seen_ids.add(item.id)
                results.append(item)

    fetch_limit = min(INLINE_MAX_OFFSET, offset + INLINE_PAGE_SIZE)
    track_task = downloader.search_tracks(query[:120], limit=fetch_limit)

    include_movies = offset == 0 and (movie_cfg.movies_enabled or is_admin)
    if include_movies:
        movie_task = asyncio.wait_for(
            movie_service.search_movies(
                query[:100],
                lang=lang,
                limit=2,
                provider_override=movie_cfg.movie_provider,
            ),
            timeout=2.5,
        )
        yt_res, mov_res = await asyncio.gather(track_task, movie_task, return_exceptions=True)
    else:
        (yt_res,) = await asyncio.gather(track_task, return_exceptions=True)
        mov_res = []

    yt_tracks: list[SearchResult] = yt_res if isinstance(yt_res, list) else []
    if isinstance(yt_res, Exception):
        logger.warning("Inline track search failed query=%r: %s", query[:60], yt_res)

    for track in yt_tracks[offset : offset + INLINE_PAGE_SIZE]:
        if track.video_id in cached_video_ids:
            continue
        art = await _search_result_to_inline_article(
            track,
            media_cache=media_cache,
            loc=loc,
            inline_query_text=query[:50],
        )
        if art.id not in seen_ids:
            seen_ids.add(art.id)
            results.append(art)

    if isinstance(mov_res, list):
        for m in mov_res:
            art = await _movie_summary_to_inline_article(
                m,
                media_cache=media_cache,
                loc=loc,
                show_trailer=movie_cfg.trailers_enabled,
                inline_query_text=f"фильм {query[:45]}",
                title_prefix="🎬 ",
            )
            if art.id not in seen_ids:
                seen_ids.add(art.id)
                results.append(art)

    next_offset = ""
    if len(yt_tracks) >= offset + INLINE_PAGE_SIZE and (offset + INLINE_PAGE_SIZE) < INLINE_MAX_OFFSET:
        next_offset = str(offset + INLINE_PAGE_SIZE)

    await inline_query.answer(
        results[:50],
        cache_time=15,
        is_personal=True,
        next_offset=next_offset,
        button=InlineQueryResultsButton(text=loc.inline_movies_switch_btn, start_parameter="movies"),
    )


@router.message(StateFilter(None, MoviesFSM.waiting_query), F.via_bot)
async def handle_via_bot_selection(
    message: Message,
    bot: Bot,
    settings: Settings,
    db: Database,
    downloader: DownloaderService,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    """Auto-deliver full MP3 or full Movie Card when a user picks an inline result inside the bot chat."""
    if message.via_bot is None or message.via_bot.id != bot.id:
        return
    if message.audio is not None:
        # Cached audio from InlineQueryResultCachedAudio already plays directly with action buttons
        return
    if message.reply_markup is None:
        return

    user_id = message.from_user.id if message.from_user else 0
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    loc = get_locale(lang)

    for row in message.reply_markup.inline_keyboard:
        for btn in row:
            cb_data = btn.callback_data or ""
            if cb_data.startswith("trk:"):
                enabled, max_dur = await check_media_module_enabled(db, settings, downloader, user_id)
                if not enabled:
                    await message.answer(loc.media_disabled)
                    return
                parsed = SearchCallback.unpack(cb_data)
                payload = await media_cache.get_callback_payload(parsed.key)
                if payload is None:
                    await message.answer(loc.callback_expired)
                    return
                await deliver_search_track_to_chat(
                    target=message,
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

            if cb_data.startswith("mov:"):
                movie_cfg = await db.get_movie_settings()
                if not movie_cfg.movies_enabled and user_id not in settings.admin_ids:
                    await message.answer(loc.movies_disabled)
                    return
                parsed = MovieSelectCallback.unpack(cb_data)
                payload = await media_cache.get_callback_payload(parsed.key)
                if payload is None:
                    await message.answer(loc.callback_expired)
                    return
                await deliver_movie_details_to_chat(
                    target=message,
                    lang=lang,
                    loc=loc,
                    db=db,
                    movie_service=movie_service,
                    media_cache=media_cache,
                    summary=payload_to_movie_summary(payload),
                )
                return
