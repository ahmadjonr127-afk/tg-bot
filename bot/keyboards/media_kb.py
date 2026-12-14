from __future__ import annotations

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.i18n import LocaleBundle
from bot.services.downloader import SearchResult, format_duration


class VideoCallback(CallbackData, prefix="vid"):
    """Callback payload reference for downloaded video actions (<= 18 bytes)."""

    action: str  # "rec" | "aud"
    key: str


class SearchCallback(CallbackData, prefix="trk"):
    """Callback payload reference for track search selection (<= 14 bytes)."""

    key: str


class ShazamDownloadCallback(CallbackData, prefix="shz"):
    """Callback payload reference for downloading a recognized track (<= 14 bytes)."""

    key: str


class LyricsCallback(CallbackData, prefix="lyr"):
    """Callback payload reference for fetching song lyrics (<= 14 bytes)."""

    key: str


class CircleCallback(CallbackData, prefix="cir"):
    """Callback payload reference for opening circle style selection (<= 14 bytes)."""

    key: str


class CircleStyleCallback(CallbackData, prefix="crs"):
    """Callback payload for rendering a video note in chosen style ('plain' | 'vinyl')."""

    style: str
    key: str


class SearchMoreCallback(CallbackData, prefix="mre"):
    """Callback payload reference for paginated music search results (<= 14 bytes)."""

    key: str


class SimilarTracksCallback(CallbackData, prefix="sim"):
    """Callback payload reference for finding similar tracks (<= 14 bytes)."""

    key: str


def video_actions_keyboard(key: str, loc: LocaleBundle) -> InlineKeyboardMarkup:
    """Build inline keyboard attached under downloaded videos."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=loc.btn_recognize_music,
                    callback_data=VideoCallback(action="rec", key=key).pack(),
                ),
            ],
            [
                InlineKeyboardButton(
                    text=loc.btn_download_audio_from_video,
                    callback_data=VideoCallback(action="aud", key=key).pack(),
                ),
            ],
        ]
    )


def video_fallback_audio_keyboard(key: str, loc: LocaleBundle) -> InlineKeyboardMarkup:
    """Build single-button fallback keyboard to extract MP3 when video exceeds upload limit."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=loc.btn_fallback_mp3,
                    callback_data=VideoCallback(action="aud", key=key).pack(),
                )
            ]
        ]
    )


def shazam_result_keyboard(
    dl_key: str,
    lyrics_key: str,
    shazam_url: str | None,
    loc: LocaleBundle,
) -> InlineKeyboardMarkup:
    """Build inline keyboard attached under Shazam recognition results."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=loc.btn_download_full_mp3,
                callback_data=ShazamDownloadCallback(key=dl_key).pack(),
            )
        ],
        [
            InlineKeyboardButton(
                text=loc.btn_lyrics,
                callback_data=LyricsCallback(key=lyrics_key).pack(),
            )
        ],
    ]
    if shazam_url:
        rows.append([InlineKeyboardButton(text=loc.btn_open_shazam, url=shazam_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def song_actions_keyboard(
    lyrics_key: str,
    loc: LocaleBundle,
    *,
    circle_key: str | None = None,
    similar_key: str | None = None,
) -> InlineKeyboardMarkup:
    """Build inline keyboard attached directly beneath downloaded MP3 audio tracks."""
    row: list[InlineKeyboardButton] = [
        InlineKeyboardButton(
            text=loc.btn_lyrics,
            callback_data=LyricsCallback(key=lyrics_key).pack(),
        )
    ]
    if circle_key:
        row.append(
            InlineKeyboardButton(
                text=loc.btn_make_circle,
                callback_data=CircleCallback(key=circle_key).pack(),
            )
        )
    rows: list[list[InlineKeyboardButton]] = [row]
    if similar_key:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_similar_tracks,
                    callback_data=SimilarTracksCallback(key=similar_key).pack(),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def circle_style_keyboard(circle_key: str, loc: LocaleBundle) -> InlineKeyboardMarkup:
    """Build the 2-button keyboard letting the user pick plain spinning cover vs vinyl record."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=loc.btn_circle_plain,
                    callback_data=CircleStyleCallback(style="plain", key=circle_key).pack(),
                ),
                InlineKeyboardButton(
                    text=loc.btn_circle_vinyl,
                    callback_data=CircleStyleCallback(style="vinyl", key=circle_key).pack(),
                ),
            ]
        ]
    )


def media_hub_inline_kb(loc: LocaleBundle) -> InlineKeyboardMarkup:
    """Quick inline-search launcher attached to the Media Hub prompt."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=loc.btn_inline_music,
                    switch_inline_query_current_chat="",
                )
            ]
        ]
    )


def inline_track_keyboard(
    dl_key: str,
    lyrics_key: str,
    loc: LocaleBundle,
    *,
    inline_query: str = "",
) -> InlineKeyboardMarkup:
    """Inline message keyboard for an uncached track selected via @bot inline search."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=loc.inline_btn_download_mp3,
                    callback_data=SearchCallback(key=dl_key).pack(),
                )
            ],
            [
                InlineKeyboardButton(
                    text=loc.btn_lyrics,
                    callback_data=LyricsCallback(key=lyrics_key).pack(),
                ),
                InlineKeyboardButton(
                    text=loc.btn_inline_search,
                    switch_inline_query_current_chat=inline_query,
                ),
            ],
        ]
    )


def _format_search_button_label(item: SearchResult, max_total_len: int = 58) -> str:
    dur = format_duration(item.duration)
    suffix = f" ({dur})"
    prefix = "🎵 "
    body = f"{item.artist} – {item.title}"
    budget = max_total_len - len(prefix) - len(suffix)
    if len(body) > budget:
        body = body[: max(8, budget - 1)].rstrip() + "…"
    return f"{prefix}{body}{suffix}"


def search_results_keyboard(
    items: list[tuple[str, SearchResult]],
    *,
    lyrics_key: str | None = None,
    loc: LocaleBundle | None = None,
    more_key: str | None = None,
    prev_key: str | None = None,
    inline_query: str | None = None,
) -> InlineKeyboardMarkup:
    """Build vertical inline keyboard of search matches with lyrics, pagination, and inline search."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=_format_search_button_label(item),
                callback_data=SearchCallback(key=key).pack(),
            )
        ]
        for key, item in items
    ]
    if lyrics_key and loc is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_search_lyrics_bottom,
                    callback_data=LyricsCallback(key=lyrics_key).pack(),
                )
            ]
        )
    if loc is not None and (prev_key or more_key):
        nav_row: list[InlineKeyboardButton] = []
        if prev_key:
            nav_row.append(
                InlineKeyboardButton(
                    text=loc.btn_prev_page,
                    callback_data=SearchMoreCallback(key=prev_key).pack(),
                )
            )
        if more_key:
            nav_row.append(
                InlineKeyboardButton(
                    text=loc.btn_more_tracks,
                    callback_data=SearchMoreCallback(key=more_key).pack(),
                )
            )
        rows.append(nav_row)
    if loc is not None and inline_query is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text=loc.btn_inline_search,
                    switch_inline_query_current_chat=inline_query,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)
