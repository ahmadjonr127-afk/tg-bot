from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.i18n import LocaleBundle
from bot.services.movie_service import MovieDetails, MovieSummary


class MovieSelectCallback(CallbackData, prefix="mov"):
    """Callback payload reference for selecting a movie search result (<= 14 bytes)."""

    key: str


class MovieTrailerCallback(CallbackData, prefix="mtr"):
    """Callback payload reference for fetching/searching a movie trailer (<= 14 bytes)."""

    key: str


class MovieMoreCallback(CallbackData, prefix="mvm"):
    """Callback payload reference for paginated movie search results (<= 14 bytes)."""

    key: str


def _format_movie_button_label(item: MovieSummary, max_len: int = 58) -> str:
    year_part = f" ({item.year})" if item.year else ""
    rating_part = f" ★{item.rating}" if item.rating else ""
    suffix = f"{year_part}{rating_part}"
    prefix = "🎬 "
    budget = max_len - len(prefix) - len(suffix)
    title = item.title
    if len(title) > budget:
        title = title[: max(8, budget - 1)].rstrip() + "…"
    return f"{prefix}{title}{suffix}"


def movie_results_keyboard(
    items: list[tuple[str, MovieSummary]],
    loc: LocaleBundle,
    *,
    more_key: str | None = None,
    prev_key: str | None = None,
    inline_query: str | None = None,
    genre_reroll_cb: str | None = None,
) -> InlineKeyboardMarkup:
    """Build inline keyboard of movie search results with pagination and inline search."""
    rows = [
        [
            InlineKeyboardButton(
                text=_format_movie_button_label(item),
                callback_data=MovieSelectCallback(key=key).pack(),
            )
        ]
        for key, item in items
    ]
    if prev_key or more_key:
        nav_row: list[InlineKeyboardButton] = []
        if prev_key:
            nav_row.append(
                InlineKeyboardButton(
                    text=loc.btn_prev_page,
                    callback_data=MovieMoreCallback(key=prev_key).pack(),
                )
            )
        if more_key:
            nav_row.append(
                InlineKeyboardButton(
                    text=loc.btn_more_movies,
                    callback_data=MovieMoreCallback(key=more_key).pack(),
                )
            )
        rows.append(nav_row)
    if genre_reroll_cb:
        rows.append(
            [
                InlineKeyboardButton(text=loc.btn_random_movie, callback_data="mact:rand"),
                InlineKeyboardButton(text=loc.btn_random_genre, callback_data=genre_reroll_cb),
            ]
        )
    if inline_query is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_inline_search,
                    switch_inline_query_current_chat=inline_query,
                )
            ]
        )
    rows.append([InlineKeyboardButton(text=loc.btn_movie_exit, callback_data="mact:exit")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movies_prompt_inline_kb(loc: LocaleBundle) -> InlineKeyboardMarkup:
    """Quick random movie, random genre, and inline-search launcher attached to the Movies prompt."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=loc.btn_random_movie, callback_data="mact:rand"),
                InlineKeyboardButton(text=loc.btn_random_genre, callback_data="mact:rand_genre"),
            ],
            [
                InlineKeyboardButton(
                    text=loc.btn_inline_movies,
                    switch_inline_query_current_chat="фильм ",
                )
            ],
        ]
    )


def inline_movie_preview_keyboard(
    select_key: str,
    trailer_key: str,
    loc: LocaleBundle,
    *,
    show_trailer: bool = True,
    inline_query: str = "фильм ",
) -> InlineKeyboardMarkup:
    """Inline message keyboard for a movie selected via @bot inline search."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=loc.inline_btn_movie_details,
                callback_data=MovieSelectCallback(key=select_key).pack(),
            )
        ]
    ]
    action_row: list[InlineKeyboardButton] = []
    if show_trailer:
        action_row.append(
            InlineKeyboardButton(
                text=loc.btn_movie_trailer,
                callback_data=MovieTrailerCallback(key=trailer_key).pack(),
            )
        )
    action_row.append(
        InlineKeyboardButton(
            text=loc.btn_inline_search,
            switch_inline_query_current_chat=inline_query,
        )
    )
    rows.append(action_row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def movie_details_keyboard(
    trailer_key: str,
    details: MovieDetails,
    loc: LocaleBundle,
    *,
    show_trailer: bool = True,
    inline_query: str | None = None,
) -> InlineKeyboardMarkup:
    """Build inline keyboard attached under a movie details card."""
    rows: list[list[InlineKeyboardButton]] = []
    if show_trailer:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_movie_trailer,
                    callback_data=MovieTrailerCallback(key=trailer_key).pack(),
                )
            ]
        )
    link_row: list[InlineKeyboardButton] = []
    if details.kp_url:
        link_row.append(InlineKeyboardButton(text="🔗 Кинопоиск", url=details.kp_url))
    if details.imdb_url:
        link_row.append(InlineKeyboardButton(text="🔗 IMDb", url=details.imdb_url))
    if link_row:
        rows.append(link_row)

    if inline_query is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_inline_search,
                    switch_inline_query_current_chat=inline_query,
                )
            ]
        )

    rows.append(
        [
            InlineKeyboardButton(text=loc.btn_random_movie, callback_data="mact:rand"),
            InlineKeyboardButton(text=loc.btn_random_genre, callback_data="mact:rand_genre"),
        ]
    )

    rows.append(
        [
            InlineKeyboardButton(text=loc.btn_movie_new_search, callback_data="mact:new"),
            InlineKeyboardButton(text=loc.btn_movie_exit, callback_data="mact:exit"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)
