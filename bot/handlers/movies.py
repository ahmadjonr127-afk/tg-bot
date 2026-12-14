from __future__ import annotations

import html
import logging
import re
import time
from typing import Any

from aiogram import Bot, F, Router
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardMarkup, LinkPreviewOptions, Message

from bot.config import Settings
from bot.database import Database
from bot.handlers.media_common import is_telegram_too_large_error, safe_delete_message
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LOCALES, LocaleBundle, get_locale
from bot.keyboards.movie_kb import (
    MovieMoreCallback,
    MovieSelectCallback,
    MovieTrailerCallback,
    movie_details_keyboard,
    movie_results_keyboard,
    movies_prompt_inline_kb,
)
from bot.keyboards.user_kb import main_menu_kb
from bot.media_utils import safe_remove
from bot.services.downloader import DownloaderError, DownloaderService, DownloadedVideo
from bot.services.media_cache import MediaCacheService
from bot.services.movie_service import MovieDetails, MovieService, MovieSummary

logger = logging.getLogger(__name__)
router = Router(name="movies")

MOVIES_MENU_TEXTS = frozenset(loc.btn_movies for loc in LOCALES.values())
MOVIE_EXIT_TEXTS = frozenset(loc.btn_movie_exit for loc in LOCALES.values())
IDLE_MOVIE_PREFIX_RE = re.compile(r"^\s*(?:фильм|кино|сериал|movie|film)\s+(.{2,})$", re.IGNORECASE)
MAX_MOVIE_RESULTS = 15


class MoviesFSM(StatesGroup):
    waiting_query = State()


async def _get_loc(db: Database, settings: Settings, user_id: int | None) -> tuple[str, LocaleBundle]:
    lang = await db.get_user_language(user_id, default=settings.default_lang) if user_id else settings.default_lang
    return lang, get_locale(lang)


def format_movie_card(details: MovieDetails, loc: LocaleBundle) -> str:
    """Format rich HTML caption for a MovieDetails card."""
    orig_line = f" (<i>{html.escape(details.original_title)}</i>)" if details.original_title else ""
    year_line = f"📅 <b>{html.escape(details.year)}</b>" if details.year else ""
    if details.duration_min:
        year_line += f" • ⏱ {details.duration_min} min"
    if year_line:
        year_line += "\n"

    rating_parts: list[str] = []
    if details.rating_kp:
        rating_parts.append(f"КП: <b>{html.escape(details.rating_kp)}</b>")
    if details.rating_imdb:
        rating_parts.append(f"IMDb: <b>{html.escape(details.rating_imdb)}</b>")
    rating_line = f"⭐ {' | '.join(rating_parts)}\n" if rating_parts else ""

    genres_line = ""
    if details.genres or details.countries:
        parts = []
        if details.genres:
            parts.append(", ".join(html.escape(g) for g in details.genres[:4]))
        if details.countries:
            parts.append(", ".join(html.escape(c) for c in details.countries[:3]))
        genres_line = f"🎭 {' • '.join(parts)}\n"

    cast_line = f"👥 {html.escape(details.cast)}\n" if details.cast else ""

    desc_line = ""
    if details.description:
        desc = details.description.strip()
        if len(desc) > 550:
            desc = desc[:549].rstrip() + "…"
        desc_line = f"\n{html.escape(desc)}"

    prep_line = loc.movies_prep_note if details.is_preview_provider else ""
    return loc.movies_card_caption.format(
        title=html.escape(details.title),
        orig_line=orig_line,
        year_line=year_line,
        rating_line=rating_line,
        genres_line=genres_line,
        cast_line=cast_line,
        desc_line=desc_line,
        prep_line=prep_line,
    )


def movie_summary_to_payload(item: MovieSummary) -> dict[str, Any]:
    return {
        "type": "movie_sum",
        "source": item.source,
        "movie_id": item.movie_id,
        "title": item.title,
        "original_title": item.original_title,
        "year": item.year,
        "kind": item.kind,
        "rating": item.rating,
        "poster_url": item.poster_url,
        "extra_cast": item.extra_cast,
        "media_type": item.media_type,
    }


def payload_to_movie_summary(payload: dict[str, Any]) -> MovieSummary:
    return MovieSummary(
        source=str(payload["source"]),
        movie_id=str(payload["movie_id"]),
        title=str(payload["title"]),
        original_title=payload.get("original_title"),
        year=payload.get("year"),
        kind=payload.get("kind"),
        rating=payload.get("rating"),
        poster_url=payload.get("poster_url"),
        extra_cast=payload.get("extra_cast"),
        media_type=str(payload.get("media_type") or "movie"),
    )


async def build_movie_search_view(
    *,
    query: str,
    results: list[MovieSummary],
    offset: int,
    page_size: int,
    media_cache: MediaCacheService,
    loc: LocaleBundle,
) -> tuple[str, InlineKeyboardMarkup]:
    """Build paginated movie search header and inline keyboard."""
    page_items = results[offset : offset + page_size]
    keyboard_items: list[tuple[str, MovieSummary]] = []
    for item in page_items:
        key = await media_cache.save_callback_payload(movie_summary_to_payload(item))
        keyboard_items.append((key, item))

    prev_key: str | None = None
    if offset >= page_size:
        prev_key = await media_cache.save_callback_payload(
            {
                "type": "movie_more",
                "query": query[:100],
                "offset": max(0, offset - page_size),
            }
        )

    more_key: str | None = None
    next_offset = offset + page_size
    if len(results) > next_offset and next_offset < MAX_MOVIE_RESULTS:
        more_key = await media_cache.save_callback_payload(
            {
                "type": "movie_more",
                "query": query[:100],
                "offset": next_offset,
            }
        )

    page_num = (offset // max(1, page_size)) + 1
    header = loc.movies_results_header.format(query=html.escape(query[:60]))
    if page_num > 1:
        header += f" <i>({page_num})</i>"

    kb = movie_results_keyboard(
        keyboard_items,
        loc,
        more_key=more_key,
        prev_key=prev_key,
        inline_query=f"фильм {query[:45]}",
    )
    return header, kb


async def deliver_movie_details_to_chat(
    *,
    target: Message,
    lang: str,
    loc: LocaleBundle,
    db: Database,
    movie_service: MovieService,
    media_cache: MediaCacheService,
    summary: MovieSummary,
) -> None:
    """Fetch full movie details and send poster card to target chat."""
    details = await movie_service.get_movie_details(summary, lang=lang)
    trailer_key = await media_cache.save_callback_payload(
        {
            "type": "movie_trl",
            "title": details.title,
            "query": details.trailer_query,
        }
    )
    movie_cfg = await db.get_movie_settings()
    caption = format_movie_card(details, loc)
    kb = movie_details_keyboard(
        trailer_key,
        details,
        loc,
        show_trailer=movie_cfg.trailers_enabled,
        inline_query="фильм ",
    )

    if details.poster_url:
        try:
            await target.answer_photo(photo=details.poster_url, caption=caption, reply_markup=kb)
            return
        except TelegramBadRequest as exc:
            logger.debug("Failed to attach poster %s: %s", details.poster_url, exc)

    await target.answer(caption, reply_markup=kb)


async def _run_movie_search(
    message: Message,
    query: str,
    *,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    user_id = message.from_user.id if message.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    movie_cfg = await db.get_movie_settings()
    is_admin = user_id is not None and user_id in settings.admin_ids
    if not movie_cfg.movies_enabled and not is_admin:
        await message.answer(loc.movies_disabled)
        return

    status_msg = await message.answer(loc.movies_searching)

    try:
        fetch_limit = min(MAX_MOVIE_RESULTS + 1, movie_cfg.results_limit + 1)
        results = await movie_service.search_movies(
            query[:100],
            lang=lang,
            limit=fetch_limit,
            provider_override=movie_cfg.movie_provider,
        )
        if not results:
            await status_msg.edit_text(loc.movies_no_results.format(query=html.escape(query[:60])))
            return

        header, kb = await build_movie_search_view(
            query=query,
            results=results,
            offset=0,
            page_size=movie_cfg.results_limit,
            media_cache=media_cache,
            loc=loc,
        )
        await message.answer(header, reply_markup=kb)
        await safe_delete_message(status_msg)
    except Exception:
        logger.exception("Movie search failed for user_id=%s query=%r", user_id, query[:60])
        await status_msg.edit_text(loc.error_unexpected)


@router.message(Command("movies"))
@router.message(Command("film"))
@router.message(F.text.in_(MOVIES_MENU_TEXTS))
async def cmd_movies_mode(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    _, loc = await _get_loc(db, settings, user_id)
    movie_cfg = await db.get_movie_settings()
    is_admin = user_id is not None and user_id in settings.admin_ids
    if not movie_cfg.movies_enabled and not is_admin:
        await message.answer(loc.movies_disabled)
        return
    await state.set_state(MoviesFSM.waiting_query)
    await message.answer(loc.movies_prompt, reply_markup=movies_prompt_inline_kb(loc))


@router.message(MoviesFSM.waiting_query, F.text.in_(MOVIE_EXIT_TEXTS))
async def msg_exit_movies(message: Message, state: FSMContext, db: Database, settings: Settings) -> None:
    await state.clear()
    user_id = message.from_user.id if message.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    is_admin = user_id is not None and user_id in settings.admin_ids
    await message.answer(
        loc.media_hub_prompt,
        reply_markup=main_menu_kb(is_admin=is_admin, lang=lang),
    )


@router.message(
    MoviesFSM.waiting_query,
    ~F.via_bot,
    F.text,
    ~F.text.startswith("/"),
    ~F.text.in_(ALL_MENU_BUTTON_TEXTS),
)
async def msg_search_movies(
    message: Message,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    query = (message.text or "").strip()
    if len(query) < 2:
        return
    match = IDLE_MOVIE_PREFIX_RE.match(query)
    if match:
        query = match.group(1).strip()
    await _run_movie_search(
        message,
        query,
        db=db,
        settings=settings,
        movie_service=movie_service,
        media_cache=media_cache,
    )


@router.message(
    StateFilter(None),
    ~F.via_bot,
    F.text,
    ~F.text.startswith("/"),
    ~F.text.in_(ALL_MENU_BUTTON_TEXTS),
    F.text.regexp(IDLE_MOVIE_PREFIX_RE),
)
async def msg_idle_prefixed_movie_search(
    message: Message,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    """Allow instant movie search from idle chat using prefixes like 'фильм Интерстеллар'."""
    match = IDLE_MOVIE_PREFIX_RE.match(message.text or "")
    if not match:
        return
    query = match.group(1).strip()
    await _run_movie_search(
        message,
        query,
        db=db,
        settings=settings,
        movie_service=movie_service,
        media_cache=media_cache,
    )


@router.callback_query(MovieMoreCallback.filter())
async def cb_movie_more_results(
    callback: CallbackQuery,
    callback_data: MovieMoreCallback,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None or not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    query = str(payload.get("query") or "").strip()
    offset = max(0, int(payload.get("offset") or 0))
    movie_cfg = await db.get_movie_settings()
    fetch_limit = min(MAX_MOVIE_RESULTS + 1, offset + movie_cfg.results_limit + 1)

    await callback.answer()
    try:
        results = await movie_service.search_movies(
            query,
            lang=lang,
            limit=fetch_limit,
            provider_override=movie_cfg.movie_provider,
        )
        if not results or len(results) <= offset:
            return
        header, kb = await build_movie_search_view(
            query=query,
            results=results,
            offset=offset,
            page_size=movie_cfg.results_limit,
            media_cache=media_cache,
            loc=loc,
        )
        await callback.message.edit_text(header, reply_markup=kb)
    except TelegramBadRequest:
        pass
    except Exception:
        logger.exception("Movie pagination error user_id=%s", user_id)


@router.callback_query(F.data == "mact:new")
async def cb_movie_new_search(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.set_state(MoviesFSM.waiting_query)
    _, loc = await _get_loc(db, settings, callback.from_user.id if callback.from_user else None)
    await callback.answer()
    if callback.message:
        await callback.message.answer(loc.movies_prompt, reply_markup=movies_prompt_inline_kb(loc))


@router.callback_query(F.data == "mact:rand")
async def cb_random_movie(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    """Pick a random popular movie and deliver its full poster card."""
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    movie_cfg = await db.get_movie_settings()
    is_admin = user_id is not None and user_id in settings.admin_ids
    if not movie_cfg.movies_enabled and not is_admin:
        await callback.answer(loc.movies_disabled, show_alert=True)
        return

    if not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer()
    target = callback.message
    status_msg = await target.answer(loc.movies_random_searching)
    try:
        summary = await movie_service.get_random_movie(lang=lang)
        await deliver_movie_details_to_chat(
            target=target,
            lang=lang,
            loc=loc,
            db=db,
            movie_service=movie_service,
            media_cache=media_cache,
            summary=summary,
        )
        await safe_delete_message(status_msg)
    except Exception:
        logger.exception("Random movie error user_id=%s", user_id)
        await status_msg.edit_text(loc.error_unexpected)


@router.callback_query((F.data == "mact:rand_genre") | F.data.startswith("mact:rg:"))
async def cb_random_genre(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    """Pick a random movie genre and show curated movies in that genre."""
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    movie_cfg = await db.get_movie_settings()
    is_admin = user_id is not None and user_id in settings.admin_ids
    if not movie_cfg.movies_enabled and not is_admin:
        await callback.answer(loc.movies_disabled, show_alert=True)
        return

    if not isinstance(callback.message, Message):
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    exclude_id: int | None = None
    data_str = callback.data or ""
    if data_str.startswith("mact:rg:"):
        raw_id = data_str.removeprefix("mact:rg:")
        if raw_id.isdigit():
            exclude_id = int(raw_id)

    await callback.answer()
    target = callback.message
    status_msg = await target.answer(loc.movies_searching)
    try:
        genre_name, genre_id, results = await movie_service.get_movies_by_random_genre(
            lang=lang,
            limit=movie_cfg.results_limit,
            exclude_genre_id=exclude_id,
        )
        keyboard_items: list[tuple[str, MovieSummary]] = []
        for item in results:
            key = await media_cache.save_callback_payload(movie_summary_to_payload(item))
            keyboard_items.append((key, item))
        header = loc.movies_genre_header.format(genre=html.escape(genre_name))
        kb = movie_results_keyboard(
            keyboard_items,
            loc,
            inline_query="фильм ",
            genre_reroll_cb=f"mact:rg:{genre_id}",
        )
        await status_msg.edit_text(header, reply_markup=kb)
    except Exception:
        logger.exception("Random genre movies error user_id=%s", user_id)
        await status_msg.edit_text(loc.error_unexpected)


@router.callback_query(F.data == "mact:exit")
async def cb_movie_exit(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    is_admin = user_id is not None and user_id in settings.admin_ids
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            loc.media_hub_prompt,
            reply_markup=main_menu_kb(is_admin=is_admin, lang=lang),
        )


@router.callback_query(MovieSelectCallback.filter())
async def cb_movie_details(
    callback: CallbackQuery,
    callback_data: MovieSelectCallback,
    bot: Bot,
    db: Database,
    settings: Settings,
    movie_service: MovieService,
    media_cache: MediaCacheService,
) -> None:
    user_id = callback.from_user.id if callback.from_user else None
    lang, loc = await _get_loc(db, settings, user_id)
    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    summary = payload_to_movie_summary(payload)

    if isinstance(callback.message, Message):
        await callback.answer()
        await deliver_movie_details_to_chat(
            target=callback.message,
            lang=lang,
            loc=loc,
            db=db,
            movie_service=movie_service,
            media_cache=media_cache,
            summary=summary,
        )
        return

    if not callback.inline_message_id:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    await callback.answer()
    details = await movie_service.get_movie_details(summary, lang=lang)
    trailer_key = await media_cache.save_callback_payload(
        {
            "type": "movie_trl",
            "title": details.title,
            "query": details.trailer_query,
        }
    )
    movie_cfg = await db.get_movie_settings()
    caption = format_movie_card(details, loc)
    if details.poster_url:
        caption = f'<a href="{html.escape(details.poster_url, quote=True)}">&#8203;</a>' + caption
    kb = movie_details_keyboard(
        trailer_key,
        details,
        loc,
        show_trailer=movie_cfg.trailers_enabled,
        inline_query="фильм ",
    )
    try:
        await bot.edit_message_text(
            inline_message_id=callback.inline_message_id,
            text=caption,
            reply_markup=kb,
            link_preview_options=LinkPreviewOptions(show_above_text=True, prefer_large_media=True),
        )
    except TelegramBadRequest as exc:
        logger.debug("Inline movie details edit failed: %s", exc)


@router.callback_query(MovieTrailerCallback.filter())
async def cb_movie_trailer(
    callback: CallbackQuery,
    callback_data: MovieTrailerCallback,
    bot: Bot,
    db: Database,
    settings: Settings,
    downloader: DownloaderService,
    media_cache: MediaCacheService,
) -> None:
    user_id = callback.from_user.id if callback.from_user else 0
    _, loc = await _get_loc(db, settings, user_id)
    payload = await media_cache.get_callback_payload(callback_data.key)
    if payload is None:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    target = callback.message if isinstance(callback.message, Message) else None
    is_inline = target is None and bool(callback.inline_message_id)
    if target is None and not is_inline:
        await callback.answer(loc.callback_expired, show_alert=True)
        return

    query = str(payload["query"])
    title = str(payload["title"])

    if is_inline:
        try:
            results = await downloader.search_tracks(query, limit=1)
            if not results:
                await callback.answer(loc.movies_trailer_not_found, show_alert=True)
                return
            trailer = results[0]
            cached = await media_cache.get_file_id("video", f"yt:{trailer.video_id}")
            if cached is not None:
                await bot.send_video(
                    chat_id=user_id,
                    video=cached.file_id,
                    caption=f"🎥 <b>{html.escape(title)}</b>",
                    supports_streaming=True,
                )
            else:
                await bot.send_message(chat_id=user_id, text=f"🎥 <b>{html.escape(title)}</b>\n{trailer.url}")
            await callback.answer(loc.inline_sent_to_dm, show_alert=True)
        except TelegramForbiddenError:
            await callback.answer(loc.circle_open_bot_hint, show_alert=True)
        except Exception:
            logger.exception("Inline trailer error user_id=%s", user_id)
            try:
                await callback.answer(loc.error_unexpected, show_alert=True)
            except TelegramBadRequest:
                pass
        return

    assert target is not None
    await callback.answer()
    status_msg = await target.answer(loc.movies_trailer_searching)
    downloaded: DownloadedVideo | None = None
    started_at = time.perf_counter()

    try:
        results = await downloader.search_tracks(query, limit=1)
        if not results:
            await status_msg.edit_text(loc.movies_trailer_not_found)
            return

        trailer = results[0]
        cache_key = f"yt:{trailer.video_id}"
        cached = await media_cache.get_file_id("video", cache_key)
        if cached is not None:
            try:
                await target.answer_video(
                    video=cached.file_id,
                    caption=f"🎥 <b>{html.escape(title)}</b>",
                    supports_streaming=True,
                )
                await safe_delete_message(status_msg)
                return
            except TelegramBadRequest:
                await media_cache.delete_file_id("video", cache_key)

        await bot.send_chat_action(chat_id=target.chat.id, action=ChatAction.UPLOAD_VIDEO)
        downloaded = await downloader.download_video(trailer.url, "youtube")
        sent = await target.answer_video(
            video=FSInputFile(downloaded.file_path),
            caption=f"🎥 <b>{html.escape(title)}</b>",
            width=downloaded.width,
            height=downloaded.height,
            duration=downloaded.duration,
            supports_streaming=True,
        )
        if sent.video:
            await media_cache.set_file_id(
                "video",
                cache_key,
                sent.video.file_id,
                title=title,
                duration=downloaded.duration,
            )
        await safe_delete_message(status_msg)
        logger.info("Sent trailer user_id=%s query=%r elapsed=%.2fs", user_id, query, time.perf_counter() - started_at)
    except DownloaderError as exc:
        logger.info("Trailer download fallback to link (%s): %s", query, exc)
        results = await downloader.search_tracks(query, limit=1)
        if results:
            await status_msg.edit_text(f"🎥 <b>{html.escape(title)}</b>\n{results[0].url}")
        else:
            await status_msg.edit_text(loc.movies_trailer_not_found)
    except Exception as exc:
        if is_telegram_too_large_error(exc):
            await status_msg.edit_text(loc.movies_trailer_not_found)
        else:
            logger.exception("Unexpected error fetching trailer user_id=%s", user_id)
            await status_msg.edit_text(loc.error_unexpected)
    finally:
        if downloaded is not None:
            safe_remove(downloaded.work_dir)
