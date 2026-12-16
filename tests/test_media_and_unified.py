from __future__ import annotations

import asyncio
import base64
import datetime
from http.cookiejar import MozillaCookieJar
import os
import sqlite3
import time
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, InlineQuery, Message, Update, User
from PIL import Image
from yt_dlp.utils import DownloadError, GeoRestrictedError, UnavailableVideoError, UnsupportedError

from bot.config import LOCAL_API_MAX_BYTES, STANDARD_MAX_GETFILE_BYTES, STANDARD_MAX_UPLOAD_BYTES, Settings
from bot.database import Database
from bot.handlers.media_callbacks import _format_circle_error
from bot.handlers.media_common import format_downloader_error, recognize_media_with_fallback, split_lyrics_chunks
from bot.handlers.movies import MoviesFSM
from bot.handlers.profile import RegisterFSM
from bot.handlers.user import BuyFlowFSM
from bot.i18n import ALL_MENU_BUTTON_TEXTS, LOCALES, get_locale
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
    search_results_keyboard,
    shazam_result_keyboard,
    song_actions_keyboard,
    video_actions_keyboard,
    video_fallback_audio_keyboard,
)
from bot.keyboards.movie_kb import (
    MovieMoreCallback,
    MovieSelectCallback,
    MovieTrailerCallback,
    movie_details_keyboard,
    movie_results_keyboard,
    movies_prompt_inline_kb,
)
from bot.keyboards.user_kb import MENU_BUTTON_TEXTS, main_menu_kb
from bot.main import create_bot, create_dispatcher
from bot.media_utils import cleanup_expired_files, clear_directory, contains_any_url, extract_supported_url, make_temp_path
from bot.middlewares.throttling import ActiveTaskMiddleware
from bot.services.cover_service import CoverArtService, _trim_letterbox_bars
from bot.services.downloader import (
    DownloadedAudio,
    DownloaderError,
    DownloaderService,
    FileTooLargeError,
    GeoBlockedError,
    PrivateOrDeletedError,
    RateLimitOrAuthError,
    SearchResult,
    UnsupportedURLError,
    classify_ytdlp_error,
    format_duration,
    split_artist_and_title,
)
from bot.services.lyrics_service import LyricsService, clean_song_title_for_lyrics
from bot.services.media_cache import MediaCacheService
from bot.services.movie_service import MovieDetails, MovieService, MovieSummary
from bot.services.recognizer import RecognitionResult, RecognizerService, parse_shazam_response


def test_unified_settings_and_local_api(tmp_path: Path) -> None:
    s = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        temp_dir=tmp_path / "temp",
        db_path=tmp_path / "data" / "shop.db",
        media_cache_db_path=tmp_path / "data" / "media.db",
    )
    assert s.is_local_api is False
    assert s.max_upload_bytes == STANDARD_MAX_UPLOAD_BYTES
    assert s.max_getfile_bytes == STANDARD_MAX_GETFILE_BYTES
    assert s.yt_dlp_target_size_mb == 45
    assert s.default_lang == "ru"

    s_local = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        local_api_url="http://localhost:8081/",
        default_lang="uz",
    )
    assert s_local.is_local_api is True
    assert s_local.local_api_url == "http://localhost:8081"
    assert s_local.max_upload_bytes == LOCAL_API_MAX_BYTES
    assert s_local.max_getfile_bytes == LOCAL_API_MAX_BYTES
    assert s_local.default_lang == "uz"


@pytest.mark.asyncio
async def test_database_migrates_users_table_and_registration(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_users.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            full_name TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            last_seen_at INTEGER NOT NULL
        );
        INSERT INTO users (user_id, username, full_name, created_at, last_seen_at)
        VALUES (101, 'olduser', 'Old User', 1750000000, 1750000000);
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    try:
        profile = await db.get_user_profile(101)
        assert profile is not None
        assert profile.language == "ru"
        assert profile.is_registered is False

        await db.set_user_language(101, "uz", username="olduser", full_name="Old User")
        assert await db.get_user_language(101) == "uz"

        updated = await db.register_user_account(
            user_id=101,
            username="olduser",
            full_name="Old User",
            account_username="@olduser",
            phone="+998901234567",
        )
        assert updated.is_registered is True
        assert updated.account_username == "@olduser"
        assert updated.phone == "+998901234567"
        assert updated.language == "uz"
    finally:
        await db.close()


@pytest.mark.parametrize(
    ("text", "expected_platform", "expected_key"),
    [
        ("глянь https://www.tiktok.com/@user.name/video/7345678901234567890?is_from_webapp=1", "tiktok", "tt:7345678901234567890"),
        ("https://vm.tiktok.com/ZM6abcXYZ/", "tiktok", "tt_short:vm.tiktok.com/ZM6abcXYZ"),
        ("https://www.instagram.com/reel/C5xyz12345/?igsh=MzRlODBiNWFlZA==", "instagram", "ig:C5xyz12345"),
        ("https://instagram.com/some.creator/reels/AbC_123-xyz/", "instagram", "ig:AbC_123-xyz"),
        ("https://youtu.be/dQw4w9WgXcQ?si=tracking123", "youtube", "yt:dQw4w9WgXcQ"),
        ("https://www.youtube.com/shorts/abcdefghijk?feature=share", "youtube", "yt:abcdefghijk"),
        ("https://www.youtube.com/watch?list=PL123&v=dQw4w9WgXcQ&t=10", "youtube", "yt:dQw4w9WgXcQ"),
    ],
)
def test_url_parser_supported(text: str, expected_platform: str, expected_key: str) -> None:
    assert contains_any_url(text) is True
    parsed = extract_supported_url(text)
    assert parsed is not None
    assert parsed.platform == expected_platform
    assert parsed.cache_key == expected_key


def test_url_parser_unsupported_vs_plain_text() -> None:
    assert contains_any_url("https://vimeo.com/123456") is True
    assert extract_supported_url("https://vimeo.com/123456") is None
    assert contains_any_url("Daft Punk Get Lucky") is False


def test_all_keyboards_and_callbacks_under_64_bytes() -> None:
    key = "a1b2c3d4e5"
    for lang_code in LOCALES:
        loc = get_locale(lang_code)
        kb_menu = main_menu_kb(is_admin=True, lang=lang_code)
        for row in kb_menu.keyboard:
            for btn in row:
                assert btn.text in MENU_BUTTON_TEXTS

        vid_kb = video_actions_keyboard(key, loc)
        for row in vid_kb.inline_keyboard:
            for btn in row:
                assert btn.callback_data and len(btn.callback_data.encode("utf-8")) <= 64
        assert VideoCallback.unpack(vid_kb.inline_keyboard[0][0].callback_data).action == "rec"

        shz_kb = shazam_result_keyboard(key, key, "https://www.shazam.com/track/123", loc)
        assert len(shz_kb.inline_keyboard[0][0].callback_data.encode("utf-8")) <= 64
        assert ShazamDownloadCallback.unpack(shz_kb.inline_keyboard[0][0].callback_data).key == key
        assert LyricsCallback.unpack(shz_kb.inline_keyboard[1][0].callback_data).key == key

        song_kb = song_actions_keyboard(key, loc, circle_key=key, similar_key=key)
        assert len(song_kb.inline_keyboard[0]) == 2
        assert LyricsCallback.unpack(song_kb.inline_keyboard[0][0].callback_data).key == key
        assert CircleCallback.unpack(song_kb.inline_keyboard[0][1].callback_data).key == key
        assert SimilarTracksCallback.unpack(song_kb.inline_keyboard[1][0].callback_data).key == key

        fb_kb = video_fallback_audio_keyboard(key, loc)
        assert VideoCallback.unpack(fb_kb.inline_keyboard[0][0].callback_data).action == "aud"

        style_kb = circle_style_keyboard(key, loc)
        assert len(style_kb.inline_keyboard[0]) == 2
        for btn in style_kb.inline_keyboard[0]:
            assert btn.callback_data and len(btn.callback_data.encode("utf-8")) <= 64
        assert CircleStyleCallback.unpack(style_kb.inline_keyboard[0][0].callback_data).style == "plain"
        assert CircleStyleCallback.unpack(style_kb.inline_keyboard[0][1].callback_data).style == "vinyl"

        long_item = SearchResult(
            video_id="dQw4w9WgXcQ",
            title="Very Long Song Name That Should Definitely Be Truncated Cleanly Without Losing Duration",
            artist="Extremely Long Artist Name Collaboration",
            duration=225,
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        search_kb = search_results_keyboard([(key, long_item)], lyrics_key=key, loc=loc)
        assert len(search_kb.inline_keyboard) == 2
        assert SearchCallback.unpack(search_kb.inline_keyboard[0][0].callback_data).key == key
        assert LyricsCallback.unpack(search_kb.inline_keyboard[1][0].callback_data).key == key
        assert search_kb.inline_keyboard[0][0].text.endswith("(3:45)")

        mov_summary = MovieSummary(
            source="imdb",
            movie_id="tt1375666",
            title="Inception",
            original_title=None,
            year="2010",
            kind="feature",
            rating="8.8",
            poster_url=None,
        )
        mov_res_kb = movie_results_keyboard([(key, mov_summary)], loc)
        assert MovieSelectCallback.unpack(mov_res_kb.inline_keyboard[0][0].callback_data).key == key

        mov_det = MovieDetails(
            source="imdb",
            movie_id="tt1375666",
            title="Inception",
            original_title=None,
            year="2010",
            rating_kp=None,
            rating_imdb="8.8",
            genres=["Sci-Fi"],
            countries=["USA"],
            duration_min=148,
            description="Dream heist",
            cast="Leonardo DiCaprio",
            poster_url=None,
            kp_url="https://www.kinopoisk.ru/index.php?kp_query=Inception",
            imdb_url="https://www.imdb.com/title/tt1375666/",
            trailer_query="Inception 2010 trailer",
            is_preview_provider=True,
        )
        det_kb = movie_details_keyboard(key, mov_det, loc)
        assert MovieTrailerCallback.unpack(det_kb.inline_keyboard[0][0].callback_data).key == key
        assert any(btn.callback_data == "mact:rand" for row in det_kb.inline_keyboard for btn in row)
        assert any(btn.callback_data == "mact:rand_genre" for row in det_kb.inline_keyboard for btn in row)

        prompt_kb = movies_prompt_inline_kb(loc)
        assert prompt_kb.inline_keyboard[0][0].callback_data == "mact:rand"
        assert prompt_kb.inline_keyboard[0][1].callback_data == "mact:rand_genre"


@pytest.mark.asyncio
async def test_media_cache_service_persistence_and_ttl(tmp_path: Path) -> None:
    db_path = tmp_path / "media_cache.db"
    cache = MediaCacheService(db_path=db_path, callback_ttl_seconds=60)
    await cache.init()

    await cache.set_file_id("video", "yt:abc", "FILE_ID_123", title="Test", performer="Author", duration=42)
    cached = await cache.get_file_id("video", "yt:abc")
    assert cached is not None
    assert cached.file_id == "FILE_ID_123"

    key = await cache.save_callback_payload({"url": "https://youtu.be/abc"}, ttl_seconds=60)
    assert await cache.get_callback_payload(key) == {"url": "https://youtu.be/abc"}

    expired_key = await cache.save_callback_payload({"url": "old"}, ttl_seconds=-1)
    assert await cache.get_callback_payload(expired_key) is None

    await cache.close()
    cache2 = MediaCacheService(db_path=db_path, callback_ttl_seconds=60)
    await cache2.init()
    reloaded = await cache2.get_file_id("video", "yt:abc")
    assert reloaded is not None and reloaded.file_id == "FILE_ID_123"
    await cache2.close()


def test_ytdlp_error_classification_shazam_and_lyrics_helpers() -> None:
    assert isinstance(classify_ytdlp_error(GeoRestrictedError("Blocked")), GeoBlockedError)
    assert isinstance(classify_ytdlp_error(UnavailableVideoError("This video is private")), PrivateOrDeletedError)
    assert isinstance(classify_ytdlp_error(UnsupportedError("Unsupported URL")), UnsupportedURLError)
    assert isinstance(classify_ytdlp_error(DownloadError("Sign in to confirm you're not a bot")), RateLimitOrAuthError)
    assert isinstance(classify_ytdlp_error(DownloadError("Aborted"), ["File is larger than max-filesize"]), FileTooLargeError)
    assert isinstance(classify_ytdlp_error(DownloadError("Network error")), DownloaderError)

    assert split_artist_and_title("Daft Punk - Get Lucky", "Uploader") == ("Daft Punk", "Get Lucky")
    assert format_duration(225) == "3:45"
    assert clean_song_title_for_lyrics("Get Lucky (Official Audio) [HD]") == "Get Lucky"

    chunks = split_lyrics_chunks("Header\n", ("Line of lyric text\n" * 300), limit=500)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)

    parsed = parse_shazam_response(
        {
            "matches": [{"id": "1"}],
            "track": {
                "key": "123456",
                "title": "Get Lucky",
                "subtitle": "Daft Punk",
                "images": {"coverarthq": "https://example.com/cover.jpg"},
                "sections": [
                    {"type": "SONG", "metadata": [{"title": "Album", "text": "RAM"}]},
                    {"type": "LYRICS", "text": ["Line 1", "Line 2"]},
                ],
            },
        }
    )
    assert parsed == RecognitionResult(
        title="Get Lucky",
        artist="Daft Punk",
        cover_url="https://example.com/cover.jpg",
        shazam_url="https://www.shazam.com/track/123456",
        album="RAM",
        track_key=123456,
        lyrics_text="Line 1\nLine 2",
    )


@pytest.mark.asyncio
async def test_lyrics_cached_and_movie_provider_selection() -> None:
    lyrics_svc = LyricsService()
    res = await lyrics_svc.fetch_lyrics(
        artist="Daft Punk",
        title="Get Lucky (Official Video)",
        cached_lyrics="Like the legend of the phoenix",
    )
    assert res is not None
    assert res.text == "Like the legend of the phoenix"
    assert res.source == "Shazam"

    s_default = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token")
    assert MovieService(s_default).active_provider_name == "imdb"

    s_kp = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", kinopoisk_api_key="kp_key")
    assert MovieService(s_kp).active_provider_name == "kinopoisk"

    s_tmdb = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", tmdb_api_key="tmdb_key")
    tmdb_svc = MovieService(s_tmdb)
    assert tmdb_svc.active_provider_name == "tmdb"
    assert tmdb_svc._tmdb_auth() == ({}, {"api_key": "tmdb_key"})

    s_tmdb_jwt = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", tmdb_api_key="eyJhbGciOiJIUzI1NiJ9.abc.def")
    assert MovieService(s_tmdb_jwt)._tmdb_auth() == ({"Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def"}, {})

    assert MovieService._parse_kp_rating_xml(
        '<rating><kp_rating num_vote="100">8.672</kp_rating><imdb_rating num_vote="200">8.8</imdb_rating></rating>'
    ) == ("8.7", "8.8")
    assert MovieService._extract_wiki_title("https://ru.wikipedia.org/wiki/%D0%9D%D0%B0%D1%87%D0%B0%D0%BB%D0%BE_(%D1%84%D0%B8%D0%BB%D1%8C%D0%BC,_2010)") == "Начало_(фильм,_2010)"

    rand_mov = await MovieService(s_default).get_random_movie(lang="ru")
    assert rand_mov.movie_id.startswith("tt")
    g_name, g_id, g_items = await MovieService(s_default).get_movies_by_random_genre(lang="ru", limit=3, exclude_genre_id=28)
    assert g_name and g_id != 28 and len(g_items) >= 1


@pytest.mark.asyncio
async def test_throttling_middleware_and_recognize_fallback(tmp_path: Path) -> None:
    mw = ActiveTaskMiddleware(default_lang="ru")
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_handler(event, data):
        started.set()
        await release.wait()
        return "ok"

    msg1 = MagicMock(spec=Message)
    msg1.from_user = SimpleNamespace(id=777)
    msg1.answer = AsyncMock()
    msg2 = MagicMock(spec=Message)
    msg2.from_user = SimpleNamespace(id=777)
    msg2.answer = AsyncMock()
    cb2 = MagicMock(spec=CallbackQuery)
    cb2.from_user = SimpleNamespace(id=777)
    cb2.answer = AsyncMock()

    task1 = asyncio.create_task(mw(slow_handler, msg1, {}))
    await started.wait()
    assert await mw(slow_handler, msg2, {}) is None
    assert await mw(slow_handler, cb2, {}) is None
    msg2.answer.assert_awaited_once()
    cb2.answer.assert_awaited_once()
    release.set()
    assert await task1 == "ok"
    assert 777 not in mw.active_users

    cfg = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", temp_dir=tmp_path / "temp")
    media_file = tmp_path / "voice.ogg"
    media_file.write_bytes(b"audio")
    clip1 = tmp_path / "clip1.mp3"
    clip2 = tmp_path / "clip2.mp3"
    clip1.write_bytes(b"1")
    clip2.write_bytes(b"2")

    downloader = MagicMock(spec=DownloaderService)
    downloader.get_media_duration = AsyncMock(return_value=60.0)
    downloader.extract_audio_snippet = AsyncMock(side_effect=[clip1, clip2])
    expected = RecognitionResult("Track", "Artist", None, "https://shazam.com/track/1")
    recognizer = MagicMock(spec=RecognizerService)
    recognizer.recognize_file = AsyncMock(side_effect=[None, expected])

    res = await recognize_media_with_fallback(media_file, downloader, recognizer, cfg)
    assert res == expected
    assert not clip1.exists() and not clip2.exists()


class _DummyBot:
    """Lightweight async Bot double capturing all outgoing Telegram API method calls."""

    def __init__(self, bot_id: int = 8303301051) -> None:
        self.id = bot_id
        self.sent_calls: list[tuple[str, dict]] = []

    async def send_chat_action(self, *args, **kwargs) -> bool:
        return True

    async def __call__(self, method, request_timeout=None):
        self.sent_calls.append((type(method).__name__, method.model_dump(exclude_none=True)))
        chat_id = getattr(method, "chat_id", None)
        if chat_id is None:
            return True
        return Message(
            message_id=101,
            date=datetime.datetime.now(datetime.timezone.utc),
            chat=Chat(id=int(chat_id), type="private"),
            text=getattr(method, "text", None) or "ok",
        ).as_(self)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_unified_routers_no_competition_across_fsm_and_idle(tmp_path: Path) -> None:
    """Verify Stars FSM, Movies FSM, Profile FSM, menu buttons, links, and music search never collide."""
    settings = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        temp_dir=tmp_path / "temp",
        db_path=tmp_path / "shop.db",
        media_cache_db_path=tmp_path / "media.db",
    )
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    media_cache = MediaCacheService(settings.media_cache_db_path)
    await media_cache.init()

    fragment = MagicMock()
    fragment.is_ready = True
    fragment.receiver_address = "UQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAJKZ"
    fragment.check_recipient = AsyncMock(return_value=SimpleNamespace(username="@durov", name="Pavel"))
    fragment.quote_stars = AsyncMock(
        return_value=SimpleNamespace(
            cost_ton=Decimal("1"),
            cost_usd=Decimal("3"),
            markup_percent=Decimal("10"),
            sell_ton=Decimal("1.1"),
            sell_usdt=Decimal("3.3"),
        )
    )

    downloader = MagicMock(spec=DownloaderService)
    downloader.search_tracks = AsyncMock(return_value=[])
    movie_service = MagicMock(spec=MovieService)
    movie_service.search_movies = AsyncMock(return_value=[])

    bot = _DummyBot(bot_id=123456)

    dp = create_dispatcher(
        settings=settings,
        db=db,
        fragment=fragment,
        watcher=MagicMock(),
        processor=MagicMock(),
        downloader=downloader,
        recognizer=MagicMock(),
        lyrics_service=MagicMock(),
        movie_service=movie_service,
        media_cache=media_cache,
    )

    chat = Chat(id=100, type="private")
    tg_user = User(id=100, is_bot=False, first_name="Tester", username="tester")
    now = datetime.datetime.now(datetime.timezone.utc)

    def make_update(msg_id: int, text: str) -> Update:
        msg = Message(message_id=msg_id, date=now, chat=chat, from_user=tg_user, text=text).as_(bot)  # type: ignore[arg-type]
        return Update(update_id=msg_id, message=msg)

    try:
        # 1. User in BuyFlowFSM entering recipient must NOT trigger music search
        fsm = FSMContext(storage=dp.storage, key=StorageKey(bot_id=bot.id, chat_id=100, user_id=100))
        await fsm.set_state(BuyFlowFSM.entering_recipient)
        await fsm.update_data(product_type="stars", stars_amount=100, premium_months=0)
        await dp.feed_update(bot, make_update(1, "durov"))  # type: ignore[arg-type]
        fragment.check_recipient.assert_awaited_once_with("@durov")
        downloader.search_tracks.assert_not_called()

        # 2. User in MoviesFSM waiting_query must NOT trigger music search
        await fsm.set_state(MoviesFSM.waiting_query)
        await dp.feed_update(bot, make_update(2, "Inception"))  # type: ignore[arg-type]
        movie_service.search_movies.assert_awaited_once()
        downloader.search_tracks.assert_not_called()

        # 3. User in RegisterFSM waiting_account must NOT trigger music search
        await fsm.set_state(RegisterFSM.waiting_account)
        await dp.feed_update(bot, make_update(3, "@registered_acc"))  # type: ignore[arg-type]
        prof = await db.get_user_profile(100)
        assert prof is not None and prof.account_username == "@registered_acc"
        downloader.search_tracks.assert_not_called()

        # 4. Idle user tapping a localized menu button must NOT trigger music search
        await fsm.clear()
        await dp.feed_update(bot, make_update(4, get_locale("uz").btn_language))  # type: ignore[arg-type]
        downloader.search_tracks.assert_not_called()

        # 5. Idle user typing plain song name MUST trigger music search
        await dp.feed_update(bot, make_update(5, "Daft Punk Get Lucky"))  # type: ignore[arg-type]
        downloader.search_tracks.assert_awaited_once_with("Daft Punk Get Lucky", limit=5)

        # 6. Idle user sending unsupported URL must NOT trigger music search
        downloader.search_tracks.reset_mock()
        await dp.feed_update(bot, make_update(6, "https://vimeo.com/123456"))  # type: ignore[arg-type]
        downloader.search_tracks.assert_not_called()
        assert any("не поддерживается" in c[1].get("text", "") for c in bot.sent_calls)
    finally:
        for r in dp.sub_routers:
            r._parent_router = None
        await media_cache.close()
        await db.close()


def test_format_circle_error_privacy_and_admin_diagnostics() -> None:
    cfg = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", admin_ids=[777])
    loc_ru = get_locale("ru")

    forbidden = TelegramBadRequest(method=MagicMock(), message="Bad Request: VOICE_MESSAGES_FORBIDDEN")
    assert _format_circle_error(forbidden, cfg, loc_ru, user_id=123) == loc_ru.error_voice_messages_forbidden

    generic = DownloaderError("ffmpeg failed (1): boom")
    assert _format_circle_error(generic, cfg, loc_ru, user_id=123) == loc_ru.error_circle_failed
    admin_msg = _format_circle_error(generic, cfg, loc_ru, user_id=777)
    assert loc_ru.error_circle_failed in admin_msg
    assert "[DownloaderError] ffmpeg failed (1): boom" in admin_msg


@pytest.mark.asyncio
async def test_temp_cleanup_and_create_bot_with_local_api(tmp_path: Path) -> None:
    temp_dir = tmp_path / "temp"
    cache_dir = temp_dir / "cache"
    cache_dir.mkdir(parents=True)

    old_file = cache_dir / "old.mp3"
    old_file.write_bytes(b"old")
    old_ts = time.time() - 7200
    os.utime(old_file, (old_ts, old_ts))

    fresh_file = make_temp_path(cache_dir, ext="mp3")
    fresh_file.write_bytes(b"fresh")

    assert await cleanup_expired_files(temp_dir, ttl_seconds=3600) == 1
    assert not old_file.exists()
    assert fresh_file.exists()
    assert clear_directory(temp_dir) >= 1

    s = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", local_api_url="http://localhost:8081")
    bot = create_bot(s)
    await bot.session.close()
    assert len(ALL_MENU_BUTTON_TEXTS) >= 20


@pytest.mark.asyncio
async def test_three_admin_panels_access_toggles_and_lyrics_callback(tmp_path: Path) -> None:
    """Verify 3 separate admin panels, access control for 7746688563, toggles, and lyrics callback."""
    admin_id = 7746688563
    regular_user_id = 999999

    settings = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        admin_ids=[admin_id],
        temp_dir=tmp_path / "temp",
        db_path=tmp_path / "shop.db",
        media_cache_db_path=tmp_path / "media.db",
    )
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    media_cache = MediaCacheService(settings.media_cache_db_path)
    await media_cache.init()

    fragment = MagicMock()
    fragment.is_ready = False
    fragment.init_error = None
    fragment.missing_items = MagicMock(return_value=["FRAGMENT_SEED"])
    fragment.wallet_address = ""
    fragment.receiver_address = ""

    downloader = DownloaderService(settings)
    downloader.search_tracks = AsyncMock(return_value=[])  # type: ignore[method-assign]
    lyrics_svc = MagicMock(spec=LyricsService)
    lyrics_svc.fetch_lyrics = AsyncMock(
        return_value=SimpleNamespace(artist="Daft Punk", title="Get Lucky", text="We're up all night to get lucky", source="LRCLIB")
    )
    movie_svc = MovieService(settings)
    movie_svc.search_movies = AsyncMock(return_value=[])  # type: ignore[method-assign]

    bot = _DummyBot(bot_id=8303301051)
    sent_calls = bot.sent_calls

    dp = create_dispatcher(
        settings=settings,
        db=db,
        fragment=fragment,
        watcher=MagicMock(),
        processor=MagicMock(),
        downloader=downloader,
        recognizer=MagicMock(),
        lyrics_service=lyrics_svc,
        movie_service=movie_svc,
        media_cache=media_cache,
    )

    now = datetime.datetime.now(datetime.timezone.utc)

    def make_msg_update(upd_id: int, uid: int, text: str) -> Update:
        chat = Chat(id=uid, type="private")
        usr = User(id=uid, is_bot=False, first_name="User", username=f"u{uid}")
        msg = Message(message_id=upd_id, date=now, chat=chat, from_user=usr, text=text).as_(bot)  # type: ignore[arg-type]
        return Update(update_id=upd_id, message=msg)

    def make_cb_update(upd_id: int, uid: int, data: str) -> Update:
        chat = Chat(id=uid, type="private")
        usr = User(id=uid, is_bot=False, first_name="User", username=f"u{uid}")
        msg = Message(message_id=50, date=now, chat=chat, from_user=usr, text="panel").as_(bot)  # type: ignore[arg-type]
        cb = CallbackQuery(id=f"cb{upd_id}", from_user=usr, chat_instance="ci", message=msg, data=data).as_(bot)  # type: ignore[arg-type]
        return Update(update_id=upd_id, callback_query=cb)

    try:
        # 1. Non-admin cannot access any of the 3 admin panels
        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(1, regular_user_id, "/admin"))  # type: ignore[arg-type]
        await dp.feed_update(bot, make_msg_update(2, regular_user_id, "/admin_media"))  # type: ignore[arg-type]
        await dp.feed_update(bot, make_msg_update(3, regular_user_id, "/admin_movies"))  # type: ignore[arg-type]
        assert sent_calls == []

        # 2. Admin 7746688563 opens Hub and all 3 separate panels
        await dp.feed_update(bot, make_msg_update(4, admin_id, "/admin"))  # type: ignore[arg-type]
        assert any("Центр управления ботом" in c[1].get("text", "") for c in sent_calls)

        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(5, admin_id, "/admin_stars"))  # type: ignore[arg-type]
        assert any("Админ-панель магазина Telegram Stars" in c[1].get("text", "") for c in sent_calls)

        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(6, admin_id, "/admin_media"))  # type: ignore[arg-type]
        assert any("Админ-панель: Видео, Музыка и Shazam" in c[1].get("text", "") for c in sent_calls)

        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(7, admin_id, "/admin_movies"))  # type: ignore[arg-type]
        assert any("Админ-панель: Поиск фильмов" in c[1].get("text", "") for c in sent_calls)

        # 3. Admin toggles Media module OFF -> regular user gets maintenance message, search_tracks not called
        await dp.feed_update(bot, make_cb_update(8, admin_id, "admin_media:toggle"))  # type: ignore[arg-type]
        media_cfg = await db.get_media_settings()
        assert media_cfg.media_enabled is False

        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(9, regular_user_id, "Daft Punk"))  # type: ignore[arg-type]
        downloader.search_tracks.assert_not_called()
        assert any("техобслуживании" in c[1].get("text", "") for c in sent_calls)

        # Admin updates audio duration limit -> synced to DownloaderService
        await dp.feed_update(bot, make_cb_update(10, admin_id, "admin_media:set_dur:300"))  # type: ignore[arg-type]
        assert downloader.max_audio_duration == 300

        # Admin sets and clears YouTube cookies via /admin_media
        await dp.feed_update(bot, make_cb_update(101, admin_id, "admin_media:yt_cookies"))  # type: ignore[arg-type]
        sent_calls.clear()
        raw_netscape = ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tSAPISID\tabc123xyz"
        await dp.feed_update(bot, make_msg_update(102, admin_id, raw_netscape))  # type: ignore[arg-type]
        assert any("YouTube Cookies сохранены" in c[1].get("text", "") for c in sent_calls)
        assert settings.resolve_cookie_file("youtube") is not None
        await dp.feed_update(bot, make_cb_update(103, admin_id, "admin_media:yt_cookies_clear"))  # type: ignore[arg-type]
        assert settings.resolve_cookie_file("youtube") is None

        # Turn Media back ON
        await dp.feed_update(bot, make_cb_update(11, admin_id, "admin_media:toggle"))  # type: ignore[arg-type]

        # 4. Admin toggles Movies module OFF & changes settings
        await dp.feed_update(bot, make_cb_update(12, admin_id, "admin_movies:toggle"))  # type: ignore[arg-type]
        await dp.feed_update(bot, make_cb_update(13, admin_id, "admin_movies:set_prov:imdb"))  # type: ignore[arg-type]
        await dp.feed_update(bot, make_cb_update(14, admin_id, "admin_movies:set_lim:5"))  # type: ignore[arg-type]
        await dp.feed_update(bot, make_cb_update(15, admin_id, "admin_movies:toggle_trailers"))  # type: ignore[arg-type]
        mov_cfg = await db.get_movie_settings()
        assert mov_cfg.movies_enabled is False
        assert mov_cfg.movie_provider == "imdb"
        assert mov_cfg.results_limit == 5
        assert mov_cfg.trailers_enabled is False

        sent_calls.clear()
        await dp.feed_update(bot, make_msg_update(16, regular_user_id, "/movies"))  # type: ignore[arg-type]
        assert any("техобслуживании" in c[1].get("text", "") for c in sent_calls)

        # 5. Lyrics callback works end-to-end
        lyr_key = await media_cache.save_callback_payload({"type": "lyrics", "artist": "Daft Punk", "title": "Get Lucky"})
        sent_calls.clear()
        await dp.feed_update(bot, make_cb_update(17, regular_user_id, LyricsCallback(key=lyr_key).pack()))  # type: ignore[arg-type]
        lyrics_svc.fetch_lyrics.assert_awaited_once()
        assert any("all night to get lucky" in c[1].get("text", "") for c in sent_calls)
    finally:
        for r in dp.sub_routers:
            r._parent_router = None
        await media_cache.close()
        await db.close()


def test_format_circle_error_privacy_and_admin_diagnostics() -> None:
    cfg = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", admin_ids=[777])
    loc_ru = get_locale("ru")

    forbidden = TelegramBadRequest(method=MagicMock(), message="Bad Request: VOICE_MESSAGES_FORBIDDEN")
    assert _format_circle_error(forbidden, cfg, loc_ru, user_id=123) == loc_ru.error_voice_messages_forbidden

    generic = DownloaderError("ffmpeg failed (1): boom")
    assert _format_circle_error(generic, cfg, loc_ru, user_id=123) == loc_ru.error_circle_failed
    admin_msg = _format_circle_error(generic, cfg, loc_ru, user_id=777)
    assert loc_ru.error_circle_failed in admin_msg
    assert "[DownloaderError] ffmpeg failed (1): boom" in admin_msg


def test_youtube_cookies_normalization_and_player_client_fallback(tmp_path: Path) -> None:
    # 1. Raw Netscape cookies text (without magic header) and Cookie-Editor JSON both load cleanly in MozillaCookieJar
    raw_rows = ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tPREF\tf1=50000000"
    cfg_raw = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        media_cache_db_path=tmp_path / "data" / "media.db",
        youtube_cookies=raw_rows,
    )
    resolved = cfg_raw.resolve_cookie_file("youtube")
    assert resolved is not None and resolved.is_file()
    jar = MozillaCookieJar(str(resolved))
    jar.load(ignore_discard=True, ignore_expires=True)
    assert any(c.name == "PREF" and c.value == "f1=50000000" for c in jar)

    # Base64 Cookie-Editor JSON support
    json_payload = '[{"domain": ".youtube.com", "name": "SID", "value": "val99", "path": "/", "secure": true, "httpOnly": true, "expirationDate": 1893456000}]'
    b64_str = "base64:" + base64.b64encode(json_payload.encode("utf-8")).decode("ascii")
    cfg_b64 = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        media_cache_db_path=tmp_path / "data_b64" / "media.db",
        youtube_cookies=b64_str,
    )
    resolved_b64 = cfg_b64.resolve_cookie_file("youtube")
    assert resolved_b64 is not None and resolved_b64.is_file()
    jar_b64 = MozillaCookieJar(str(resolved_b64))
    jar_b64.load(ignore_discard=True, ignore_expires=True)
    assert any(c.name == "SID" and c.value == "val99" for c in jar_b64)

    # 2. DownloaderService enables node/deno JS runtimes and retries YouTube player_client on bot check
    dl = DownloaderService(cfg_raw)
    seen_opts: list[dict] = []

    class FakeYoutubeDL:
        def __init__(self, opts: dict) -> None:
            self.opts = opts
            seen_opts.append(opts)

        def __enter__(self) -> FakeYoutubeDL:
            return self

        def __exit__(self, *args) -> bool:
            return False

        def extract_info(self, url: str, download: bool = False) -> dict:
            if len(seen_opts) == 1:
                raise DownloadError("ERROR: [youtube] Sign in to confirm you're not a bot. Use --cookies")
            if len(seen_opts) <= 3:
                raise DownloadError("ERROR: [youtube] HTTP Error 403: Forbidden")
            return {"id": "KK2hUZK57Qc", "title": "Test"}

    with patch("bot.services.downloader.yt_dlp.YoutubeDL", FakeYoutubeDL):
        info = dl._probe_audio_info_sync("https://www.youtube.com/watch?v=KK2hUZK57Qc", "youtube")

    assert info["id"] == "KK2hUZK57Qc"
    assert len(seen_opts) == 4
    assert seen_opts[0]["js_runtimes"] == {"node": {}, "deno": {}}
    assert seen_opts[1]["extractor_args"]["youtube"]["player_client"] == ["tv_samsung", "tv", "web_safari"]
    assert "cookiefile" in seen_opts[1]
    assert seen_opts[3]["extractor_args"]["youtube"]["player_client"] == ["tv_simply", "tv_samsung", "visionos"]
    assert "cookiefile" not in seen_opts[3]

    # 3. Admin diagnostic detail is shown to admins only, never to regular users
    cfg_adm = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", admin_ids=[9001])
    loc_ru = get_locale("ru")
    err = DownloaderError("Binary not found in PATH: ffmpeg")
    assert "ffmpeg" not in format_downloader_error(err, cfg_adm, loc_ru, user_id=555)
    admin_msg = format_downloader_error(err, cfg_adm, loc_ru, user_id=9001)
    assert "[DownloaderError]" in admin_msg and "ffmpeg" in admin_msg


@pytest.mark.asyncio
async def test_cover_service_tagging_and_video_note_generation(tmp_path: Path) -> None:
    # 1. Letterbox trimming & square cover preparation + fallback cover
    img = Image.new("RGB", (480, 360), (0, 0, 0))
    for x in range(480):
        for y in range(60, 300):
            img.putpixel((x, y), (220, 80, 40))
    trimmed = _trim_letterbox_bars(img)
    assert trimmed.height < 300

    raw_cover = tmp_path / "raw_cover.jpg"
    img.save(raw_cover, format="JPEG")

    cover_svc = CoverArtService()
    out_sq = await cover_svc.prepare_square_cover(raw_cover, tmp_path / "sq.jpg", size=480)
    assert out_sq.is_file()
    with Image.open(out_sq) as sq:
        assert sq.size == (480, 480)
        # Full-bleed picture-disc vinyl overlays grooves & glossy sheen onto artwork plus metallic spindle hub
        center_px = sq.getpixel((240, 240))
        collar_px = sq.getpixel((240, 232))
        label_px = sq.getpixel((240, 170))
        rim_px = sq.getpixel((240, 50))
        assert min(center_px) > 120  # bright metallic center spindle pin
        assert max(collar_px) < 120  # recessed dark spindle collar ring
        assert label_px[0] > 170 and label_px[0] > label_px[2]  # warm orange-red label artwork
        assert rim_px[0] > rim_px[2]  # full-bleed artwork extends under outer vinyl grooves
        assert sq.tobytes() != sq.rotate(-90).tobytes()

    fallback_sq = await cover_svc.prepare_square_cover(None, tmp_path / "fallback.jpg", size=480)
    assert fallback_sq.is_file()
    with Image.open(fallback_sq) as fb:
        assert fb.size == (480, 480)
        assert fb.tobytes() != fb.rotate(-90).tobytes()

    plain_sq = await cover_svc.prepare_square_cover(raw_cover, tmp_path / "plain.jpg", size=480, style="plain")
    assert plain_sq.is_file()
    with Image.open(plain_sq) as pl:
        assert pl.size == (480, 480)
        # Plain style renders clean artwork at center without the metallic vinyl spindle hub
        pl_center = pl.getpixel((240, 240))
        assert pl_center[0] > 180 and pl_center[0] > pl_center[2]

    plain_fb = await cover_svc.prepare_square_cover(None, tmp_path / "plain_fb.jpg", size=480, style="plain")
    assert plain_fb.is_file()
    with Image.open(plain_fb) as pfb:
        assert pfb.size == (480, 480)
        assert pfb.tobytes() != pfb.rotate(-90).tobytes()

    # 2. In-process Mutagen ID3 + Pillow thumbnail tagging
    fake_mp3 = tmp_path / "song.mp3"
    fake_mp3.write_bytes(b"ID3" + b"\x00" * 64)
    tg_thumb = DownloaderService._tag_mp3_and_thumb_sync(
        fake_mp3,
        raw_cover,
        tmp_path,
        title="Без тебя",
        artist="Markul",
    )
    assert tg_thumb is not None and tg_thumb.is_file()
    with Image.open(tg_thumb) as th:
        assert max(th.size) <= 320

    # 3. Video note ffmpeg builder respects 59s cap, fade-out, and slow clockwise vinyl rotation
    cfg = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", temp_dir=tmp_path / "temp")
    dl = DownloaderService(cfg)
    dl.get_media_duration = AsyncMock(side_effect=[180.0, 59.0, 180.0, 59.0])  # type: ignore[method-assign]

    captured_cmds: list[list[str]] = []

    async def fake_subprocess(cmd: list[str], *, timeout: int) -> tuple[int, str]:
        captured_cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)
        return 0, ""

    dl._run_subprocess = fake_subprocess  # type: ignore[method-assign]
    vnote = await dl.create_music_video_note(fake_mp3, out_sq, max_duration=59, size=480)
    try:
        assert vnote.duration == 59
        assert vnote.length == 480
        assert vnote.file_path.is_file()
        assert len(captured_cmds) == 1
        joined = " ".join(captured_cmds[0])
        assert "scale=480:480" in joined
        assert "rotate=2*PI*t/15:ow=480:oh=480:fillcolor=black" in joined
        assert "-preset superfast" in joined
        assert "-threads 2" in joined
        assert "-t 59 -shortest" in joined
        assert "-tune stillimage" not in joined
        assert "afade=t=out" in joined
    finally:
        if vnote.work_dir.exists():
            clear_directory(vnote.work_dir)

    static_vnote = await dl.create_music_video_note(
        fake_mp3, out_sq, max_duration=59, size=480, rotation_seconds=0
    )
    try:
        assert len(captured_cmds) == 2
        static_joined = " ".join(captured_cmds[1])
        assert "rotate=" not in static_joined
        assert "-tune stillimage" in static_joined
    finally:
        if static_vnote.work_dir.exists():
            clear_directory(static_vnote.work_dir)


@pytest.mark.asyncio
async def test_song_two_buttons_pagination_inline_mode_and_circle_flow(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        bot_token="123456:ABCDEF_valid_token",
        temp_dir=tmp_path / "temp",
        db_path=tmp_path / "shop.db",
        media_cache_db_path=tmp_path / "media.db",
    )
    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=Decimal("10"),
        default_min_stars=50,
        default_max_stars=100_000,
        default_fragment_payment_method="ton",
    )
    media_cache = MediaCacheService(settings.media_cache_db_path)
    await media_cache.init()

    # 1. Verify Unicode Cyrillic audio cache search + 2-button song keyboard
    await media_cache.set_file_id(
        "audio",
        "vid_cached_1",
        "AUDIO_FILE_ID_CACHED",
        title="Без тебя",
        performer="Markul",
        duration=192,
    )
    hits = await media_cache.search_cached_audio("без тебя", limit=5)
    assert len(hits) == 1 and hits[0][0] == "vid_cached_1"

    loc_ru = get_locale("ru")
    two_btn_kb = song_actions_keyboard("lyr1234567", loc_ru, circle_key="cir1234567")
    assert len(two_btn_kb.inline_keyboard[0]) == 2
    assert LyricsCallback.unpack(two_btn_kb.inline_keyboard[0][0].callback_data).key == "lyr1234567"
    assert CircleCallback.unpack(two_btn_kb.inline_keyboard[0][1].callback_data).key == "cir1234567"

    paginated_kb = search_results_keyboard(
        [("trk1", SearchResult("v1", "Track 1", "Artist", 180, "https://youtu.be/v1"))],
        lyrics_key="lyr1",
        loc=loc_ru,
        more_key="more1",
        inline_query="Artist",
    )
    assert SearchMoreCallback.unpack(paginated_kb.inline_keyboard[2][0].callback_data).key == "more1"
    assert paginated_kb.inline_keyboard[3][0].switch_inline_query_current_chat == "Artist"

    mov_pag_kb = movie_results_keyboard(
        [("m1", MovieSummary("imdb", "tt1375666", "Inception", None, "2010", "Movie", "8.8", None))],
        loc_ru,
        more_key="mm1",
        inline_query="фильм Inception",
    )
    assert MovieMoreCallback.unpack(mov_pag_kb.inline_keyboard[1][0].callback_data).key == "mm1"
    assert mov_pag_kb.inline_keyboard[2][0].switch_inline_query_current_chat == "фильм Inception"

    # 2. Setup full dispatcher with mocked Downloader, CoverArtService, MovieService
    yt_tracks = [
        SearchResult(
            video_id=f"yt_{i}",
            title=f"Без тебя {i}",
            artist="Basta" if i % 2 == 0 else "Ken Dala",
            duration=200 + i,
            url=f"https://www.youtube.com/watch?v=yt_{i}",
            thumbnail_url=f"https://i.ytimg.com/vi/yt_{i}/hqdefault.jpg",
        )
        for i in range(1, 9)
    ]

    downloader = MagicMock(spec=DownloaderService)
    downloader.max_audio_duration = 900
    downloader.search_tracks = AsyncMock(side_effect=lambda q, limit=5: yt_tracks[:limit])

    aud_dir = tmp_path / "aud_work"
    aud_dir.mkdir(parents=True)
    mp3_file = aud_dir / "Basta - Track.mp3"
    mp3_file.write_bytes(b"ID3" + b"\x00" * 64)
    downloader.download_mp3 = AsyncMock(
        return_value=DownloadedAudio(
            file_path=mp3_file,
            thumbnail_path=None,
            work_dir=aud_dir,
            video_id="yt_1",
            title="Без тебя 1",
            performer="Ken Dala",
            duration=201,
        )
    )
    raw_dir = tmp_path / "raw_aud"
    raw_dir.mkdir()
    raw_audio = raw_dir / "source.m4a"
    raw_audio.write_bytes(b"raw")
    downloader.download_audio_raw = AsyncMock(return_value=raw_audio)

    vnote_dir = tmp_path / "vnote_work"
    vnote_dir.mkdir()
    vnote_file = vnote_dir / "video_note.mp4"
    vnote_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 64)
    downloader.create_music_video_note = AsyncMock(
        return_value=SimpleNamespace(file_path=vnote_file, work_dir=vnote_dir, duration=45, length=480)
    )

    cover_path = tmp_path / "cov.jpg"
    Image.new("RGB", (480, 480), (20, 30, 50)).save(cover_path, format="JPEG")
    cover_service = MagicMock(spec=CoverArtService)
    cover_service.resolve_cover_image = AsyncMock(return_value=cover_path)

    movie_service = MagicMock(spec=MovieService)
    movie_service.search_movies = AsyncMock(
        return_value=[
            MovieSummary(
                source="imdb",
                movie_id="tt0816692",
                title="Interstellar",
                original_title=None,
                year="2014",
                kind="feature",
                rating="8.7",
                poster_url="https://example.com/interstellar.jpg",
                extra_cast="Matthew McConaughey",
            )
        ]
    )
    movie_service.get_movie_details = AsyncMock(
        return_value=MovieDetails(
            source="imdb",
            movie_id="tt0816692",
            title="Interstellar",
            original_title=None,
            year="2014",
            rating_kp=None,
            rating_imdb="8.7",
            genres=["Sci-Fi"],
            countries=["USA"],
            duration_min=169,
            description="Space travel",
            cast="Matthew McConaughey",
            poster_url=None,
            kp_url="https://www.kinopoisk.ru/index.php?kp_query=Interstellar",
            imdb_url="https://www.imdb.com/title/tt0816692/",
            trailer_query="Interstellar 2014 trailer",
            is_preview_provider=True,
        )
    )

    bot = _DummyBot(bot_id=8303301051)
    dp = create_dispatcher(
        settings=settings,
        db=db,
        fragment=MagicMock(),
        watcher=MagicMock(),
        processor=MagicMock(),
        downloader=downloader,
        recognizer=MagicMock(),
        lyrics_service=MagicMock(),
        movie_service=movie_service,
        media_cache=media_cache,
        cover_service=cover_service,
    )

    tg_user = User(id=555, is_bot=False, first_name="Tester", username="tester")
    chat = Chat(id=555, type="private")
    now = datetime.datetime.now(datetime.timezone.utc)

    try:
        # A. Music search returns 5 tracks + More button + Inline Search button
        bot.sent_calls.clear()
        msg_search = Message(message_id=1, date=now, chat=chat, from_user=tg_user, text="без тебя").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=1, message=msg_search))  # type: ignore[arg-type]
        send_msg = next(c for c in bot.sent_calls if c[0] == "SendMessage" and "Результаты поиска" in c[1].get("text", ""))
        kb_rows = send_msg[1]["reply_markup"]["inline_keyboard"]
        assert any("Больше треков" in btn["text"] for row in kb_rows for btn in row)
        assert any(btn.get("switch_inline_query_current_chat") == "без тебя" for row in kb_rows for btn in row)

        # B. Clicking "➕ Больше треков" edits message with page 2
        more_cb_data = next(
            btn["callback_data"]
            for row in kb_rows
            for btn in row
            if "Больше треков" in btn["text"]
        )
        bot.sent_calls.clear()
        cb_msg = Message(message_id=2, date=now, chat=chat, from_user=tg_user, text="search").as_(bot)  # type: ignore[arg-type]
        cb_more = CallbackQuery(id="cb_m", from_user=tg_user, chat_instance="ci", message=cb_msg, data=more_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=2, callback_query=cb_more))  # type: ignore[arg-type]
        assert any(c[0] == "EditMessageText" and "(2)" in c[1].get("text", "") for c in bot.sent_calls)

        # C. Selecting track delivers MP3 with skip_probe=True and BOTH buttons (Lyrics + Make Circle)
        trk_cb_data = kb_rows[0][0]["callback_data"]
        bot.sent_calls.clear()
        cb_trk = CallbackQuery(id="cb_t", from_user=tg_user, chat_instance="ci", message=cb_msg, data=trk_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=3, callback_query=cb_trk))  # type: ignore[arg-type]
        downloader.download_mp3.assert_awaited_once()
        assert downloader.download_mp3.call_args.kwargs["skip_probe"] is True
        audio_call = next(c for c in bot.sent_calls if c[0] == "SendAudio")
        audio_kb = audio_call[1]["reply_markup"]["inline_keyboard"][0]
        assert len(audio_kb) == 2
        assert "Текст" in audio_kb[0]["text"]
        assert "кружок" in audio_kb[1]["text"]

        # D. Clicking "⭕ Сделать кружок" asks user to pick between 2 styles (plain vs vinyl), then renders chosen style
        circle_cb_data = audio_kb[1]["callback_data"]
        bot.sent_calls.clear()
        cb_cir = CallbackQuery(id="cb_c", from_user=tg_user, chat_instance="ci", message=cb_msg, data=circle_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=4, callback_query=cb_cir))  # type: ignore[arg-type]
        cover_service.resolve_cover_image.assert_not_called()
        downloader.create_music_video_note.assert_not_called()

        style_prompt = next(c for c in bot.sent_calls if c[0] == "SendMessage" and "Выберите стиль" in c[1].get("text", ""))
        style_btns = style_prompt[1]["reply_markup"]["inline_keyboard"][0]
        assert len(style_btns) == 2
        plain_cb_data = style_btns[0]["callback_data"]
        vinyl_cb_data = style_btns[1]["callback_data"]

        # D1. Pick plain spinning cover
        bot.sent_calls.clear()
        style_msg = Message(message_id=99, date=now, chat=chat, from_user=tg_user, text="Выберите стиль").as_(bot)  # type: ignore[arg-type]
        cb_plain = CallbackQuery(id="cb_cp", from_user=tg_user, chat_instance="ci", message=style_msg, data=plain_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=41, callback_query=cb_plain))  # type: ignore[arg-type]
        assert cover_service.resolve_cover_image.call_args.kwargs["style"] == "plain"
        downloader.create_music_video_note.assert_awaited_once()
        assert any(c[0] == "SendVideoNote" for c in bot.sent_calls)

        # D2. Pick vinyl record style
        cover_service.resolve_cover_image.reset_mock()
        downloader.create_music_video_note.reset_mock()
        bot.sent_calls.clear()
        cb_vinyl = CallbackQuery(id="cb_cv", from_user=tg_user, chat_instance="ci", message=style_msg, data=vinyl_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=42, callback_query=cb_vinyl))  # type: ignore[arg-type]
        assert cover_service.resolve_cover_image.call_args.kwargs["style"] == "vinyl"
        downloader.create_music_video_note.assert_awaited_once()
        assert any(c[0] == "SendVideoNote" for c in bot.sent_calls)

        # E. Inline Mode music query returns cached audio FIRST + YouTube articles
        bot.sent_calls.clear()
        iq_music = InlineQuery(id="iq1", from_user=tg_user, query="без тебя", offset="").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=5, inline_query=iq_music))  # type: ignore[arg-type]
        ans_music = next(c for c in bot.sent_calls if c[0] == "AnswerInlineQuery")
        iq_results = ans_music[1]["results"]
        assert iq_results[0]["type"] == "audio"
        assert iq_results[0]["audio_file_id"] == "AUDIO_FILE_ID_CACHED"
        assert any(r["type"] == "article" and r["id"].startswith("yt:") for r in iq_results)

        # F. Inline Mode movie query ("фильм Интерстеллар") returns movie card results
        bot.sent_calls.clear()
        iq_movie = InlineQuery(id="iq2", from_user=tg_user, query="фильм Интерстеллар", offset="").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=6, inline_query=iq_movie))  # type: ignore[arg-type]
        ans_movie = next(c for c in bot.sent_calls if c[0] == "AnswerInlineQuery")
        mov_results = ans_movie[1]["results"]
        assert len(mov_results) == 1
        assert mov_results[0]["id"].startswith("mov:")
        assert "Interstellar" in mov_results[0]["title"]

        # G. Idle prefixed movie search ("фильм Интерстеллар") searches movies without music search
        downloader.search_tracks.reset_mock()
        movie_service.search_movies.reset_mock()
        msg_mov = Message(message_id=10, date=now, chat=chat, from_user=tg_user, text="фильм Интерстеллар").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=7, message=msg_mov))  # type: ignore[arg-type]
        movie_service.search_movies.assert_awaited_once()
        downloader.search_tracks.assert_not_called()

        # H. Empty inline query shows recent cached audio + hints
        bot.sent_calls.clear()
        iq_empty = InlineQuery(id="iq_empty", from_user=tg_user, query="", offset="").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=8, inline_query=iq_empty))  # type: ignore[arg-type]
        ans_empty = next(c for c in bot.sent_calls if c[0] == "AnswerInlineQuery")
        assert any(r["type"] == "audio" for r in ans_empty[1]["results"])
        assert ans_empty[1]["button"]["start_parameter"] == "movies"

        # I. Second click on vinyl style hits cached video_note file_id without re-rendering
        await media_cache.set_file_id("video_note", "yt:yt_1:vinyl", "CACHED_VNOTE_ID", title="Без тебя 1", performer="Ken Dala", duration=45)
        cover_service.resolve_cover_image.reset_mock()
        downloader.create_music_video_note.reset_mock()
        bot.sent_calls.clear()
        cb_cir_2 = CallbackQuery(id="cb_c2", from_user=tg_user, chat_instance="ci", message=style_msg, data=vinyl_cb_data).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=9, callback_query=cb_cir_2))  # type: ignore[arg-type]
        cover_service.resolve_cover_image.assert_not_called()
        downloader.create_music_video_note.assert_not_called()
        assert any(c[0] == "SendVideoNote" and c[1].get("video_note") == "CACHED_VNOTE_ID" for c in bot.sent_calls)

        # J. Deep link /start movies activates MoviesFSM
        bot.sent_calls.clear()
        msg_deep = Message(message_id=11, date=now, chat=chat, from_user=tg_user, text="/start movies").as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=10, message=msg_deep))  # type: ignore[arg-type]
        assert any("Поиск фильмов" in c[1].get("text", "") for c in bot.sent_calls)

        # K. Selecting an inline movie via_bot delivers full movie card
        bot.sent_calls.clear()
        via_user = User(id=bot.id, is_bot=True, first_name="Bot", username="test_bot")
        mov_inline_kb = ans_movie[1]["results"][0]["reply_markup"]
        msg_via = Message(
            message_id=12,
            date=now,
            chat=chat,
            from_user=tg_user,
            via_bot=via_user,
            text="🎬 Interstellar (2014)",
            reply_markup=mov_inline_kb,
        ).as_(bot)  # type: ignore[arg-type]
        await dp.feed_update(bot, Update(update_id=11, message=msg_via))  # type: ignore[arg-type]
        movie_service.get_movie_details.assert_awaited_once()
        assert any("Interstellar" in c[1].get("text", "") for c in bot.sent_calls)
    finally:
        for r in dp.sub_routers:
            r._parent_router = None
        await media_cache.close()
        await db.close()


def test_format_circle_error_privacy_and_admin_diagnostics() -> None:
    cfg = Settings(_env_file=None, bot_token="123456:ABCDEF_valid_token", admin_ids=[777])
    loc_ru = get_locale("ru")

    forbidden = TelegramBadRequest(method=MagicMock(), message="Bad Request: VOICE_MESSAGES_FORBIDDEN")
    assert _format_circle_error(forbidden, cfg, loc_ru, user_id=123) == loc_ru.error_voice_messages_forbidden

    generic = DownloaderError("ffmpeg failed (1): boom")
    assert _format_circle_error(generic, cfg, loc_ru, user_id=123) == loc_ru.error_circle_failed
    admin_msg = _format_circle_error(generic, cfg, loc_ru, user_id=777)
    assert loc_ru.error_circle_failed in admin_msg
    assert "[DownloaderError] ffmpeg failed (1): boom" in admin_msg

