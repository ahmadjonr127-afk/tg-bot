from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import re
import subprocess
import time
from dataclasses import dataclass
from io import BytesIO
import json
from pathlib import Path
from typing import Any
from urllib.parse import quote
import urllib.request

import yt_dlp
from mutagen.id3 import APIC, ID3, TIT2, TPE1, ID3NoHeaderError
from PIL import Image
from yt_dlp.utils import DownloadError, GeoRestrictedError, UnavailableVideoError, UnsupportedError

from bot.config import Settings
from bot.media_utils import make_temp_dir, make_temp_path, safe_remove

try:
    import curl_cffi  # noqa: F401
    from yt_dlp.networking.impersonate import ImpersonateTarget

    _HAS_IMPERSONATE = True
except ImportError:
    ImpersonateTarget = None  # type: ignore[assignment]
    _HAS_IMPERSONATE = False

logger = logging.getLogger(__name__)


class DownloaderError(Exception):
    """Base domain exception for media downloading and conversion."""


class PrivateOrDeletedError(DownloaderError):
    """Content is private, removed, copyright-claimed, or requires login."""


class UnsupportedURLError(DownloaderError):
    """URL is not supported or contains no downloadable video."""


class GeoBlockedError(DownloaderError):
    """Content is blocked in the server region."""


class RateLimitOrAuthError(DownloaderError):
    """Platform rate-limited the request or requires cookies/captcha."""


class FileTooLargeError(DownloaderError):
    """Media exceeds Telegram Bot API file size limits."""


class DurationLimitError(DownloaderError):
    """Audio duration exceeds configured maximum duration."""


class DownloadTimeoutError(DownloaderError):
    """Download or ffmpeg operation timed out."""


class NoAudioStreamError(DownloaderError):
    """Media file has no extractable audio track."""


@dataclass(frozen=True, slots=True)
class DownloadedVideo:
    file_path: Path
    work_dir: Path
    title: str
    uploader: str
    duration: int | None
    width: int | None
    height: int | None
    canonical_id: str | None
    webpage_url: str | None


@dataclass(frozen=True, slots=True)
class DownloadedAudio:
    file_path: Path
    thumbnail_path: Path | None
    work_dir: Path
    video_id: str
    title: str
    performer: str
    duration: int | None


@dataclass(frozen=True, slots=True)
class DownloadedVideoNote:
    file_path: Path
    work_dir: Path
    duration: int
    length: int


@dataclass(frozen=True, slots=True)
class SearchResult:
    video_id: str
    title: str
    artist: str
    duration: int | None
    url: str
    thumbnail_url: str | None = None


class _YtdlpCaptureLogger:
    """Captures yt-dlp warnings/errors without polluting stdout."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg: str) -> None:
        if msg.startswith("[debug] "):
            return
        self.messages.append(msg)

    def info(self, msg: str) -> None:
        self.messages.append(msg)

    def warning(self, msg: str) -> None:
        self.messages.append(msg)
        logger.debug("yt-dlp warning: %s", msg)

    def error(self, msg: str) -> None:
        self.messages.append(msg)
        logger.debug("yt-dlp error: %s", msg)


def classify_ytdlp_error(exc: Exception, captured_logs: list[str] | None = None) -> DownloaderError:
    """Map yt-dlp exceptions and messages to typed user-friendly DownloaderError subclasses."""
    combined = f"{exc}\n" + "\n".join(captured_logs or [])
    lower = combined.lower()

    if isinstance(exc, GeoRestrictedError) or any(
        token in lower
        for token in (
            "geo-restricted",
            "not made this video available in your country",
            "blocked it in your country",
            "geo restricted",
            "unavailable in your country",
        )
    ):
        return GeoBlockedError(str(exc))

    if any(
        token in lower
        for token in (
            "file is larger than max-filesize",
            "larger than max-filesize",
            "max-filesize",
        )
    ):
        return FileTooLargeError(str(exc))

    if any(
        token in lower
        for token in (
            "sign in to confirm you're not a bot",
            "sign in to confirm you’re not a bot",
            "http error 429",
            "too many requests",
            "rate-limit",
            "rate limit",
            "checkpoint_required",
            "login_required",
            "empty media response",
            "cookies",
        )
    ):
        return RateLimitOrAuthError(str(exc))

    if isinstance(exc, UnavailableVideoError) or any(
        token in lower
        for token in (
            "private",
            "video unavailable",
            "this video has been removed",
            "has been deleted",
            "copyright",
            "members-only",
            "only available to",
            "requested content is not available",
            "http error 404",
            "not found",
            "account is private",
            "login required",
            "unable to extract video data",
            "there's an issue and the page could not be loaded",
        )
    ):
        return PrivateOrDeletedError(str(exc))

    if isinstance(exc, UnsupportedError) or any(
        token in lower
        for token in (
            "unsupported url",
            "no video formats found",
            "no formats found",
        )
    ):
        return UnsupportedURLError(str(exc))

    return DownloaderError(str(exc))


def split_artist_and_title(raw_title: str, fallback_artist: str = "") -> tuple[str, str]:
    """Extract clean (artist, title) from common YouTube track titles."""
    cleaned = raw_title.strip()
    for sep in (" — ", " – ", " - "):
        if sep in cleaned:
            artist, title = cleaned.split(sep, 1)
            artist = artist.strip()
            title = title.strip()
            if artist and title:
                return artist, title
    return (fallback_artist.strip() or "Unknown Artist", cleaned or "Unknown Track")


def format_duration(seconds: int | float | None) -> str:
    """Format duration in seconds to M:SS or H:MM:SS."""
    if seconds is None:
        return "?:??"
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def _sanitize_filename_stem(value: str, fallback: str = "media") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", value).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:80].strip() or fallback


class DownloaderService:
    """Asynchronous wrapper around yt-dlp and ffmpeg with concurrency and size controls."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_downloads)
        self._max_audio_duration_override: int | None = None
        self._search_cache: dict[str, tuple[float, list[SearchResult]]] = {}

    @property
    def max_audio_duration(self) -> int:
        if self._max_audio_duration_override is not None:
            return self._max_audio_duration_override
        return self._settings.max_audio_duration

    def set_max_audio_duration(self, seconds: int) -> None:
        self._max_audio_duration_override = max(30, int(seconds))

    def _base_ydl_opts(self, platform: str | None, ydl_logger: _YtdlpCaptureLogger) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "retries": 2,
            "fragment_retries": 2,
            "concurrent_fragment_downloads": 4,
            "js_runtimes": {"node": {}, "deno": {}},
            "logger": ydl_logger,
        }
        if self._settings.effective_proxy_url:
            opts["proxy"] = self._settings.effective_proxy_url
        if cookiefile := self._settings.resolve_cookie_file(platform):
            opts["cookiefile"] = str(cookiefile)
        if platform == "tiktok" and _HAS_IMPERSONATE and ImpersonateTarget is not None:
            opts["impersonate"] = ImpersonateTarget.from_str("chrome")
        return opts

    def _extract_with_ytdlp_fallback(
        self,
        url: str,
        platform: str | None,
        build_opts: Callable[[_YtdlpCaptureLogger], dict[str, Any]],
        *,
        download: bool,
        out_messages: list[str] | None = None,
    ) -> dict[str, Any]:
        """Run yt-dlp extraction and retry YouTube with alternate player clients on bot/403/format blocks."""
        ydl_logger = _YtdlpCaptureLogger()
        opts = build_opts(ydl_logger)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=download)
            if out_messages is not None:
                out_messages.extend(ydl_logger.messages)
            return info
        except (DownloadError, GeoRestrictedError, UnavailableVideoError, UnsupportedError) as exc:
            classified = classify_ytdlp_error(exc, ydl_logger.messages)
            should_retry = platform == "youtube" and (
                isinstance(classified, (RateLimitOrAuthError, UnsupportedURLError))
                or type(classified) is DownloaderError
            )
            if not should_retry:
                raise classified from exc

            has_cookies = "cookiefile" in opts
            logger.warning(
                "YouTube extraction failed (%s: %s) for %s (cookies=%s); trying fallback clients",
                type(classified).__name__,
                exc,
                url,
                has_cookies,
            )
            fallback_sets: tuple[tuple[bool, list[str]], ...] = (
                (
                    (True, ["tv_samsung", "tv", "web_safari"]),
                    (True, ["web_embedded", "mweb"]),
                    (False, ["android_vr"]),
                    (False, ["tv_simply"]),
                    (False, ["ios"]),
                )
                if has_cookies
                else (
                    (False, ["android_vr"]),
                    (False, ["tv_simply"]),
                    (False, ["web_embedded"]),
                    (False, ["ios"]),
                    (False, ["mweb"]),
                    (False, ["tv_downgraded"]),
                )
            )
            for use_cookies, clients in fallback_sets:
                retry_logger = _YtdlpCaptureLogger()
                retry_opts = build_opts(retry_logger)
                if not use_cookies:
                    retry_opts.pop("cookiefile", None)
                retry_opts["cachedir"] = False
                if _HAS_IMPERSONATE and ImpersonateTarget is not None and "impersonate" not in retry_opts:
                    retry_opts["impersonate"] = ImpersonateTarget.from_str("chrome")
                existing_args = dict(retry_opts.get("extractor_args") or {})
                yt_args = dict(existing_args.get("youtube") or {})
                yt_args["player_client"] = clients
                existing_args["youtube"] = yt_args
                retry_opts["extractor_args"] = existing_args
                try:
                    with yt_dlp.YoutubeDL(retry_opts) as ydl:
                        info = ydl.extract_info(url, download=download)
                    if info:
                        if out_messages is not None:
                            out_messages.extend(retry_logger.messages)
                        logger.info(
                            "YouTube fallback clients %s (cookies=%s) succeeded for %s",
                            clients,
                            use_cookies,
                            url,
                        )
                        return info
                except (DownloadError, GeoRestrictedError, UnavailableVideoError, UnsupportedError) as retry_exc:
                    logger.debug(
                        "YouTube fallback clients %s (cookies=%s) failed for %s: %s",
                        clients,
                        use_cookies,
                        url,
                        retry_exc,
                    )
                    continue
            raise classified from exc

    def _build_video_format_selector(self, platform: str) -> str:
        target_mb = self._settings.yt_dlp_target_size_mb
        audio_cap = max(10, target_mb // 4)
        if platform == "tiktok":
            no_wm = "[format_id!=download][format_note!=watermarked][format_note!=UNPLAYABLE]"
            return (
                f"b{no_wm}[filesize<{target_mb}M]/"
                f"b{no_wm}[filesize_approx<{target_mb}M]/"
                f"bv*{no_wm}[filesize<{target_mb}M]+ba/"
                f"bv*{no_wm}[filesize_approx<{target_mb}M]+ba/"
                f"b{no_wm}/"
                f"bv*{no_wm}+ba/"
                f"b"
            )
        return (
            f"bv*[height<=1080][filesize<{target_mb}M]+ba[filesize<{audio_cap}M]/"
            f"bv*[height<=1080][filesize_approx<{target_mb}M]+ba[filesize_approx<{audio_cap}M]/"
            f"bv*[height<=720][filesize<{target_mb}M]+ba[filesize<{audio_cap}M]/"
            f"bv*[height<=720][filesize_approx<{target_mb}M]+ba[filesize_approx<{audio_cap}M]/"
            f"bv*[height<=480][filesize<{target_mb}M]+ba[filesize<{audio_cap}M]/"
            f"bv*[height<=480][filesize_approx<{target_mb}M]+ba[filesize_approx<{audio_cap}M]/"
            f"b[filesize<{target_mb}M]/"
            f"b[filesize_approx<{target_mb}M]/"
            f"bv*[height<=720]+ba/bv*+ba/b"
        )

    def _download_video_sync(self, url: str, platform: str, work_dir: Path) -> DownloadedVideo:
        def _build(ydl_logger: _YtdlpCaptureLogger) -> dict[str, Any]:
            opts = self._base_ydl_opts(platform, ydl_logger)
            opts.update(
                {
                    "outtmpl": str(work_dir / "video.%(ext)s"),
                    "format": self._build_video_format_selector(platform),
                    "format_sort": ["res:1080", "vcodec:h264", "acodec:aac", "ext:mp4:m4a"],
                    "merge_output_format": "mp4",
                    "max_filesize": self._settings.max_upload_bytes,
                }
            )
            return opts

        ydl_messages: list[str] = []
        info = self._extract_with_ytdlp_fallback(url, platform, _build, download=True, out_messages=ydl_messages)

        if not info:
            raise UnsupportedURLError("Empty info returned by yt-dlp")

        if "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), None)
            if not info:
                raise PrivateOrDeletedError("Playlist/carousel entry unavailable")

        file_path = self._resolve_downloaded_file(info, work_dir, preferred_exts=(".mp4", ".mov", ".mkv", ".webm"))
        if file_path is None:
            joined = "\n".join(ydl_messages).lower()
            if "max-filesize" in joined or "larger than" in joined:
                raise FileTooLargeError("File exceeded Bot API upload size limit")
            raise DownloaderError("Video file was not produced after download")

        file_size = file_path.stat().st_size
        if file_size > self._settings.max_upload_bytes:
            raise FileTooLargeError(
                f"Downloaded video size ({file_size} bytes) exceeds limit ({self._settings.max_upload_bytes} bytes)"
            )

        duration_raw = info.get("duration")
        duration = int(round(duration_raw)) if isinstance(duration_raw, (int, float)) else None

        return DownloadedVideo(
            file_path=file_path,
            work_dir=work_dir,
            title=str(info.get("title") or "Video").strip()[:200],
            uploader=str(info.get("uploader") or info.get("channel") or "").strip(),
            duration=duration,
            width=info.get("width") if isinstance(info.get("width"), int) else None,
            height=info.get("height") if isinstance(info.get("height"), int) else None,
            canonical_id=str(info.get("id")) if info.get("id") else None,
            webpage_url=str(info.get("webpage_url")) if info.get("webpage_url") else None,
        )

    @staticmethod
    def _resolve_downloaded_file(
        info: dict[str, Any],
        work_dir: Path,
        preferred_exts: tuple[str, ...],
    ) -> Path | None:
        requested = info.get("requested_downloads") or []
        for item in requested:
            if isinstance(item, dict) and item.get("filepath"):
                candidate = Path(item["filepath"])
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate

        for ext in preferred_exts:
            for candidate in sorted(work_dir.glob(f"*{ext}")):
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return candidate

        for candidate in sorted(work_dir.iterdir()):
            if (
                candidate.is_file()
                and candidate.stat().st_size > 0
                and candidate.suffix.lower() not in {".part", ".ytdl", ".jpg", ".jpeg", ".png", ".webp"}
            ):
                return candidate
        return None

    async def download_video(self, url: str, platform: str) -> DownloadedVideo:
        """Download a social media video into an isolated temp directory."""
        work_dir = make_temp_dir(self._settings.temp_dir, prefix="vid_")
        try:
            async with self._semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._download_video_sync, url, platform, work_dir),
                    timeout=self._settings.download_timeout,
                )
        except asyncio.TimeoutError as exc:
            safe_remove(work_dir)
            raise DownloadTimeoutError(f"Video download timed out for {url}") from exc
        except Exception:
            safe_remove(work_dir)
            raise

    def _search_tracks_sync(self, query: str, limit: int) -> list[SearchResult]:
        ydl_logger = _YtdlpCaptureLogger()
        opts = self._base_ydl_opts("youtube", ydl_logger)
        opts.update(
            {
                "extract_flat": "in_playlist",
                "skip_download": True,
            }
        )
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        except (DownloadError, UnsupportedError) as exc:
            classified = classify_ytdlp_error(exc, ydl_logger.messages)
            if isinstance(classified, RateLimitOrAuthError):
                logger.warning("YouTube search blocked (%s); falling back to SoundCloud search", exc)
                sc_logger = _YtdlpCaptureLogger()
                sc_opts = self._base_ydl_opts("soundcloud", sc_logger)
                sc_opts.update({"extract_flat": "in_playlist", "skip_download": True})
                try:
                    with yt_dlp.YoutubeDL(sc_opts) as ydl:
                        info = ydl.extract_info(f"scsearch{limit}:{query}", download=False)
                except (DownloadError, UnsupportedError) as sc_exc:
                    raise classified from sc_exc
            else:
                raise classified from exc

        entries = (info or {}).get("entries") or []
        results: list[SearchResult] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            video_id = entry.get("id")
            raw_title = (entry.get("title") or "").strip()
            if not video_id or not raw_title:
                continue
            uploader = (entry.get("uploader") or entry.get("channel") or "").strip()
            artist, title = split_artist_and_title(raw_title, fallback_artist=uploader)
            duration_raw = entry.get("duration")
            duration = int(round(duration_raw)) if isinstance(duration_raw, (int, float)) else None
            url = entry.get("webpage_url") or entry.get("url") or f"https://www.youtube.com/watch?v={video_id}"
            thumb = entry.get("thumbnail")
            if not thumb and isinstance(entry.get("thumbnails"), list) and entry["thumbnails"]:
                last_t = entry["thumbnails"][-1]
                if isinstance(last_t, dict):
                    thumb = last_t.get("url")
            if not thumb:
                thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"
            results.append(
                SearchResult(
                    video_id=str(video_id),
                    title=title,
                    artist=artist,
                    duration=duration,
                    url=str(url),
                    thumbnail_url=str(thumb) if thumb else None,
                )
            )
        return results

    async def search_tracks(self, query: str, limit: int = 5) -> list[SearchResult]:
        """Search YouTube for top tracks using fast flat extraction with short TTL cache."""
        cache_key = query.strip().casefold()
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            expires_at, cached_items = cached
            if expires_at > now and len(cached_items) >= limit:
                return cached_items[:limit]

        try:
            results = await asyncio.wait_for(
                asyncio.to_thread(self._search_tracks_sync, query, limit),
                timeout=min(45, self._settings.download_timeout),
            )
            if results:
                if len(self._search_cache) >= 64:
                    oldest_key = min(self._search_cache, key=lambda k: self._search_cache[k][0])
                    self._search_cache.pop(oldest_key, None)
                self._search_cache[cache_key] = (now + 120.0, results)
            return results
        except asyncio.TimeoutError as exc:
            raise DownloadTimeoutError(f"Track search timed out for query={query!r}") from exc

    def _probe_audio_info_sync(self, target: str, platform: str | None) -> dict[str, Any]:
        def _build(ydl_logger: _YtdlpCaptureLogger) -> dict[str, Any]:
            opts = self._base_ydl_opts(platform, ydl_logger)
            opts.update({"skip_download": True})
            return opts

        info = self._extract_with_ytdlp_fallback(target, platform, _build, download=False)

        if not info:
            raise UnsupportedURLError("No media info returned")

        if "entries" in info:
            entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
            if not entries:
                raise UnsupportedURLError("No search results found")
            info = entries[0]

        return info

    @staticmethod
    def _tag_mp3_and_thumb_sync(
        mp3_path: Path,
        raw_thumb: Path | None,
        work_dir: Path,
        *,
        title: str,
        artist: str,
    ) -> Path | None:
        """Write ID3 title/artist/cover in-process via mutagen and produce <=320px JPEG thumb."""
        tg_thumb: Path | None = None
        cover_bytes: bytes | None = None

        if raw_thumb is not None and raw_thumb.is_file():
            try:
                with Image.open(raw_thumb) as img:
                    img.load()
                    rgb = img.convert("RGB")
                    # Prepare embedded cover (<=640px) and Telegram thumbnail (<=320px)
                    embed_img = rgb.copy()
                    embed_img.thumbnail((640, 640), Image.Resampling.LANCZOS)
                    buf = BytesIO()
                    embed_img.save(buf, format="JPEG", quality=90)
                    cover_bytes = buf.getvalue()

                    rgb.thumbnail((320, 320), Image.Resampling.LANCZOS)
                    tg_thumb = work_dir / "tg_thumb.jpg"
                    rgb.save(tg_thumb, format="JPEG", quality=88)
            except Exception as exc:
                logger.debug("Pillow thumbnail preparation failed for %s: %s", raw_thumb, exc)

        try:
            try:
                tags = ID3(mp3_path)
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("TIT2")
            tags.delall("TPE1")
            tags.add(TIT2(encoding=3, text=title))
            tags.add(TPE1(encoding=3, text=artist))
            if cover_bytes:
                tags.delall("APIC")
                tags.add(
                    APIC(
                        encoding=3,
                        mime="image/jpeg",
                        type=3,
                        desc="Cover",
                        data=cover_bytes,
                    )
                )
            tags.save(mp3_path, v2_version=3)
        except Exception as exc:
            logger.debug("Mutagen ID3 tagging failed for %s: %s", mp3_path, exc)

        return tg_thumb

    def _fetch_youtube_oembed_query(self, url: str) -> str | None:
        """Resolve title/author via YouTube oEmbed (works without cookies/bot-check) for audio fallback."""
        oembed_url = f"https://www.youtube.com/oembed?url={quote(url, safe='')}&format=json"
        try:
            req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0"})
            proxy = self._settings.effective_proxy_url
            if proxy and proxy.startswith(("http://", "https://")):
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                resp_ctx = opener.open(req, timeout=6)
            else:
                resp_ctx = urllib.request.urlopen(req, timeout=6)
            with resp_ctx as resp:
                if getattr(resp, "status", 200) != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        except Exception as exc:
            logger.debug("YouTube oEmbed lookup failed for %s: %s", url, exc)
            return None

        title = str(data.get("title") or "").strip()
        author = str(data.get("author_name") or "").strip()
        if not title:
            return None
        if author and author.casefold() not in title.casefold():
            return f"{author} - {title}"
        return title

    def _download_audio_from_soundcloud_fallback(
        self,
        query: str,
        build_opts: Callable[[_YtdlpCaptureLogger], dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Search SoundCloud via yt-dlp and download the best matching audio track when YouTube blocks IP."""
        cleaned = query.strip()
        if not cleaned:
            return None
        probe_logger = _YtdlpCaptureLogger()
        probe_opts = self._base_ydl_opts("soundcloud", probe_logger)
        probe_opts.update({"skip_download": True, "extract_flat": False})
        try:
            with yt_dlp.YoutubeDL(probe_opts) as ydl:
                probe_info = ydl.extract_info(f"scsearch3:{cleaned}", download=False)
        except Exception as exc:
            logger.debug("SoundCloud fallback search failed for %r: %s", cleaned, exc)
            return None

        entries = [e for e in ((probe_info or {}).get("entries") or []) if isinstance(e, dict)]
        chosen: dict[str, Any] | None = None
        for entry in entries:
            dur = entry.get("duration")
            if isinstance(dur, (int, float)) and dur > self.max_audio_duration:
                continue
            if entry.get("webpage_url") or entry.get("url"):
                chosen = entry
                break
        if chosen is None:
            return None

        target_url = str(chosen.get("webpage_url") or chosen.get("url"))
        dl_logger = _YtdlpCaptureLogger()
        dl_opts = build_opts(dl_logger)
        dl_opts.pop("cookiefile", None)
        dl_opts.pop("extractor_args", None)
        try:
            with yt_dlp.YoutubeDL(dl_opts) as ydl:
                info = ydl.extract_info(target_url, download=True)
            if info:
                logger.info("SoundCloud fallback succeeded for %r -> %s", cleaned, target_url)
            return info
        except Exception as exc:
            logger.debug("SoundCloud fallback download failed for %s: %s", target_url, exc)
            return None

    def _download_mp3_sync(
        self,
        url: str,
        platform: str | None,
        work_dir: Path,
        preferred_title: str | None,
        preferred_artist: str | None,
    ) -> DownloadedAudio:
        def _build(ydl_logger: _YtdlpCaptureLogger) -> dict[str, Any]:
            opts = self._base_ydl_opts(platform, ydl_logger)
            opts.update(
                {
                    "format": "bestaudio[ext=m4a]/bestaudio[ext=mp3]/bestaudio/best",
                    "outtmpl": str(work_dir / "track.%(ext)s"),
                    "writethumbnail": True,
                    "max_filesize": self._settings.max_upload_bytes * 2,
                }
            )
            return opts

        try:
            info = self._extract_with_ytdlp_fallback(url, platform, _build, download=True)
        except DownloaderError as exc:
            if platform == "youtube" and not isinstance(exc, DurationLimitError):
                fallback_query = (
                    f"{preferred_artist or ''} {preferred_title or ''}".strip()
                    if (preferred_artist or preferred_title)
                    else (self._fetch_youtube_oembed_query(url) or "")
                )
                if fallback_query:
                    logger.warning(
                        "YouTube MP3 failed (%s) for %s; trying SoundCloud fallback query=%r",
                        type(exc).__name__,
                        url,
                        fallback_query,
                    )
                    sc_info = self._download_audio_from_soundcloud_fallback(fallback_query, _build)
                    if sc_info:
                        info = sc_info
                    else:
                        raise
                else:
                    raise
            else:
                raise

        if not info:
            raise DownloaderError("Failed to download audio")
        if "entries" in info and info["entries"]:
            info = next((e for e in info["entries"] if e), info)

        duration_raw = info.get("duration")
        duration = int(round(duration_raw)) if isinstance(duration_raw, (int, float)) else None
        if duration is not None and duration > self.max_audio_duration:
            raise DurationLimitError(
                f"Audio duration ({duration}s) exceeds limit ({self.max_audio_duration}s)"
            )

        raw_audio = self._resolve_downloaded_file(
            info,
            work_dir,
            preferred_exts=(".mp3", ".m4a", ".webm", ".opus", ".ogg", ".wav", ".mp4"),
        )
        if raw_audio is None:
            raise DownloaderError("Audio stream was not produced after download")

        raw_title = str(info.get("track") or info.get("title") or "Track")
        raw_artist = str(info.get("artist") or info.get("uploader") or info.get("channel") or "")
        parsed_artist, parsed_title = split_artist_and_title(raw_title, fallback_artist=raw_artist)

        final_title = preferred_title or parsed_title
        final_artist = preferred_artist or parsed_artist

        clean_stem = _sanitize_filename_stem(f"{final_artist} - {final_title}", fallback="track")
        target_mp3 = work_dir / f"{clean_stem}.mp3"

        if raw_audio.suffix.lower() == ".mp3":
            if raw_audio != target_mp3:
                raw_audio.replace(target_mp3)
            mp3_path = target_mp3
        else:
            audio_bitrate = "256k" if (duration is None or duration <= 600) else "192k"
            cmd = [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(raw_audio),
                "-vn",
                "-c:a",
                "libmp3lame",
                "-b:a",
                audio_bitrate,
                "-threads",
                "0",
                str(target_mp3),
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=self._settings.ffmpeg_timeout,
                    check=False,
                )
            except FileNotFoundError as exc:
                raise DownloaderError("Binary not found in PATH: ffmpeg") from exc
            except subprocess.TimeoutExpired as exc:
                raise DownloadTimeoutError("Audio conversion timed out") from exc

            if proc.returncode != 0 or not target_mp3.is_file() or target_mp3.stat().st_size == 0:
                stderr = proc.stderr.decode("utf-8", errors="replace")
                if "does not contain any stream" in stderr.lower():
                    raise NoAudioStreamError("Media file contains no audio track")
                raise DownloaderError(f"MP3 conversion failed ({proc.returncode}): {stderr.strip()}")
            safe_remove(raw_audio)
            mp3_path = target_mp3

        if mp3_path.stat().st_size > self._settings.max_upload_bytes:
            raise FileTooLargeError("Converted MP3 exceeds Telegram Bot API upload limit")

        raw_thumb = None
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            found = list(work_dir.glob(f"*{ext}"))
            if found:
                raw_thumb = found[0]
                break

        tg_thumb = self._tag_mp3_and_thumb_sync(
            mp3_path,
            raw_thumb,
            work_dir,
            title=final_title,
            artist=final_artist,
        )

        return DownloadedAudio(
            file_path=mp3_path,
            thumbnail_path=tg_thumb,
            work_dir=work_dir,
            video_id=str(info.get("id") or ""),
            title=final_title,
            performer=final_artist,
            duration=duration,
        )

    async def probe_audio_metadata(self, target: str, platform: str | None = "youtube") -> SearchResult:
        """Probe audio URL or ytsearch1 query without downloading media."""
        try:
            info = await asyncio.wait_for(
                asyncio.to_thread(self._probe_audio_info_sync, target, platform),
                timeout=min(45, self._settings.download_timeout),
            )
        except asyncio.TimeoutError as exc:
            raise DownloadTimeoutError(f"Metadata probe timed out for {target}") from exc

        duration_raw = info.get("duration")
        duration = int(round(duration_raw)) if isinstance(duration_raw, (int, float)) else None
        limit_sec = self.max_audio_duration
        if duration is not None and duration > limit_sec:
            raise DurationLimitError(
                f"Audio duration ({duration}s) exceeds limit ({limit_sec}s)"
            )

        video_id = str(info.get("id") or "")
        raw_title = str(info.get("title") or "Track")
        uploader = str(info.get("uploader") or info.get("channel") or "")
        artist, title = split_artist_and_title(raw_title, fallback_artist=uploader)
        webpage_url = str(info.get("webpage_url") or info.get("url") or target)
        return SearchResult(
            video_id=video_id,
            title=title,
            artist=artist,
            duration=duration,
            url=webpage_url,
        )

    async def download_mp3(
        self,
        url: str,
        *,
        platform: str | None = "youtube",
        preferred_title: str | None = None,
        preferred_artist: str | None = None,
        skip_probe: bool = False,
    ) -> DownloadedAudio:
        """Download audio stream, convert to 192kbps MP3 with ID3 tags and thumbnail."""
        if not skip_probe:
            meta = await self.probe_audio_metadata(url, platform=platform)
            url = meta.url

        work_dir = make_temp_dir(self._settings.temp_dir, prefix="aud_")
        try:
            async with self._semaphore:
                audio = await asyncio.wait_for(
                    asyncio.to_thread(
                        self._download_mp3_sync,
                        url,
                        platform,
                        work_dir,
                        preferred_title,
                        preferred_artist,
                    ),
                    timeout=self._settings.download_timeout,
                )
            if audio.thumbnail_path is None:
                thumb_jpg = None
            elif audio.thumbnail_path.name == "tg_thumb.jpg":
                thumb_jpg = audio.thumbnail_path
            else:
                thumb_jpg = await self._prepare_telegram_thumbnail(audio.thumbnail_path, work_dir)
            if thumb_jpg != audio.thumbnail_path:
                return DownloadedAudio(
                    file_path=audio.file_path,
                    thumbnail_path=thumb_jpg,
                    work_dir=audio.work_dir,
                    video_id=audio.video_id,
                    title=audio.title,
                    performer=audio.performer,
                    duration=audio.duration,
                )
            return audio
        except asyncio.TimeoutError as exc:
            safe_remove(work_dir)
            raise DownloadTimeoutError(f"Audio download timed out for {url}") from exc
        except Exception:
            safe_remove(work_dir)
            raise

    async def _prepare_telegram_thumbnail(self, thumb_path: Path | None, work_dir: Path) -> Path | None:
        """Convert thumbnail to <= 320x320 JPEG required by Telegram send_audio."""
        if thumb_path is None or not thumb_path.is_file():
            return None
        out_jpg = work_dir / "tg_thumb.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            str(thumb_path),
            "-vf",
            "scale='min(320,iw)':'min(320,ih)':force_original_aspect_ratio=decrease",
            "-q:v",
            "4",
            str(out_jpg),
        ]
        try:
            await self._run_subprocess(cmd, timeout=15)
            if out_jpg.is_file() and out_jpg.stat().st_size > 0:
                return out_jpg
        except Exception as exc:
            logger.debug("Failed to convert Telegram thumbnail %s: %s", thumb_path, exc)
        return None

    async def download_audio_raw(self, url: str, platform: str | None) -> Path:
        """Download raw bestaudio into temp_dir for fallback Shazam recognition."""
        out_dir = make_temp_dir(self._settings.temp_dir, prefix="rawaud_")
        out_tmpl = str(out_dir / "source.%(ext)s")

        def _sync() -> Path:
            def _build(ydl_logger: _YtdlpCaptureLogger) -> dict[str, Any]:
                opts = self._base_ydl_opts(platform, ydl_logger)
                opts.update(
                    {
                        "format": "bestaudio/best",
                        "outtmpl": out_tmpl,
                        "max_filesize": self._settings.max_upload_bytes,
                    }
                )
                return opts

            try:
                info = self._extract_with_ytdlp_fallback(url, platform, _build, download=True)
            except DownloaderError as exc:
                if platform == "youtube" and not isinstance(exc, DurationLimitError):
                    fallback_query = self._fetch_youtube_oembed_query(url) or ""
                    sc_info = (
                        self._download_audio_from_soundcloud_fallback(fallback_query, _build)
                        if fallback_query
                        else None
                    )
                    if sc_info:
                        info = sc_info
                    else:
                        raise
                else:
                    raise

            resolved = self._resolve_downloaded_file(
                info or {},
                out_dir,
                preferred_exts=(".m4a", ".mp3", ".opus", ".ogg", ".webm", ".mp4"),
            )
            if resolved is None:
                raise NoAudioStreamError("No audio stream available for this URL")
            return resolved

        try:
            async with self._semaphore:
                return await asyncio.wait_for(
                    asyncio.to_thread(_sync),
                    timeout=self._settings.download_timeout,
                )
        except asyncio.TimeoutError as exc:
            safe_remove(out_dir)
            raise DownloadTimeoutError(f"Audio fetch timed out for {url}") from exc
        except Exception:
            safe_remove(out_dir)
            raise

    async def extract_audio_snippet(
        self,
        input_path: Path,
        output_path: Path | None = None,
        *,
        start_seconds: int = 0,
        duration_seconds: int | None = None,
    ) -> Path:
        """Extract an MP3 audio snippet using ffmpeg asynchronously."""
        dur = duration_seconds if duration_seconds is not None else self._settings.snippet_duration
        target = output_path or make_temp_path(self._settings.temp_dir, ext="mp3")
        target.parent.mkdir(parents=True, exist_ok=True)

        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            str(max(0, start_seconds)),
            "-t",
            str(max(1, dur)),
            "-i",
            str(input_path),
            "-vn",
            "-acodec",
            "libmp3lame",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            "128k",
            str(target),
        ]

        returncode, stderr = await self._run_subprocess(cmd, timeout=self._settings.ffmpeg_timeout)
        if returncode != 0 or not target.is_file() or target.stat().st_size == 0:
            safe_remove(target)
            lower = stderr.lower()
            if "does not contain any stream" in lower or "output file #0 does not contain" in lower:
                raise NoAudioStreamError("Media file contains no audio track")
            raise DownloaderError(f"ffmpeg failed ({returncode}): {stderr.strip()}")
        return target

    async def create_music_video_note(
        self,
        audio_path: Path,
        cover_path: Path,
        *,
        max_duration: int = 59,
        size: int = 480,
        start_seconds: int = 0,
        rotation_seconds: float = 15.0,
    ) -> DownloadedVideoNote:
        """Render a square H.264/AAC MP4 video note combining a rotating vinyl-style cover and audio."""
        work_dir = make_temp_dir(self._settings.temp_dir, prefix="vnote_")
        out_mp4 = work_dir / "video_note.mp4"
        try:
            total_duration = await self.get_media_duration(audio_path)
            safe_start = max(0, int(start_seconds))
            if total_duration is not None and total_duration > safe_start:
                remaining = max(1, int(round(total_duration - safe_start)))
                clip_dur = min(max_duration, remaining)
                is_truncated = (total_duration - safe_start) > max_duration
            else:
                clip_dur = max_duration
                is_truncated = True

            fps = 20
            video_note_limit = min(self._settings.max_upload_bytes, 12 * 1024 * 1024 - 128 * 1024)

            def _build_cmd(target_size: int, crf: int, maxrate_kbps: int) -> list[str]:
                vf_filters = [
                    f"scale={target_size}:{target_size}:force_original_aspect_ratio=increase",
                    f"crop={target_size}:{target_size}",
                    "setsar=1",
                ]
                if is_rotating:
                    # Positive angle in ffmpeg's rotate filter spins clockwise (vinyl platter feel).
                    vf_filters.append(
                        f"rotate=2*PI*t/{rotation_seconds:g}:ow={target_size}:oh={target_size}:fillcolor=black"
                    )

                command = [
                    "ffmpeg",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-loop",
                    "1",
                    "-framerate",
                    str(fps),
                    "-i",
                    str(cover_path),
                    "-ss",
                    str(safe_start),
                    "-t",
                    str(clip_dur),
                    "-i",
                    str(audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-vf",
                    ",".join(vf_filters),
                    "-c:v",
                    "libx264",
                ]
                if not is_rotating:
                    command.extend(["-tune", "stillimage"])
                command.extend([
                    "-preset",
                    "superfast",
                    "-crf",
                    str(crf),
                    "-maxrate",
                    f"{maxrate_kbps}k",
                    "-bufsize",
                    f"{maxrate_kbps * 2}k",
                    "-threads",
                    "2",
                    "-profile:v",
                    "high",
                    "-level",
                    "4.1",
                    "-pix_fmt",
                    "yuv420p",
                    "-g",
                    str(fps * 2),
                    "-r",
                    str(fps),
                    "-c:a",
                    "aac",
                    "-b:a",
                    "128k",
                    "-ar",
                    "44100",
                    "-ac",
                    "2",
                ])
                af_filters: list[str] = []
                if clip_dur >= 2:
                    af_filters.append("afade=t=in:st=0:d=0.35")
                if is_truncated and clip_dur >= 4:
                    fade_start = max(0.0, float(clip_dur) - 1.2)
                    af_filters.append(f"afade=t=out:st={fade_start:.2f}:d=1.2")
                if af_filters:
                    command.extend(["-af", ",".join(af_filters)])
                command.extend(["-t", str(clip_dur), "-shortest", "-movflags", "+faststart", str(out_mp4)])
                return command

            is_rotating = rotation_seconds > 0
            vnote_timeout = max(self._settings.ffmpeg_timeout, 120)
            final_length = size
            attempts = (
                (size, 23, 1150),
                (min(size, 480), 26, 850),
            )
            for idx, (attempt_size, attempt_crf, attempt_maxrate) in enumerate(attempts):
                cmd = _build_cmd(attempt_size, attempt_crf, attempt_maxrate)
                returncode, stderr = await self._run_subprocess(cmd, timeout=vnote_timeout)
                if returncode != 0 or not out_mp4.is_file() or out_mp4.stat().st_size == 0:
                    lower = stderr.lower()
                    if "does not contain any stream" in lower or "output file #0 does not contain" in lower:
                        raise NoAudioStreamError("Audio source has no valid stream")
                    raise DownloaderError(f"ffmpeg video_note failed ({returncode}): {stderr.strip()}")

                final_length = attempt_size
                if out_mp4.stat().st_size <= video_note_limit:
                    break
                if idx == len(attempts) - 1:
                    raise FileTooLargeError("Generated video note exceeds Telegram 12 MB video_note limit")
                logger.info(
                    "Video note size %d bytes exceeds %d limit; retrying at %dpx / %dkbps",
                    out_mp4.stat().st_size,
                    video_note_limit,
                    attempts[idx + 1][0],
                    attempts[idx + 1][2],
                )

            probed = await self.get_media_duration(out_mp4)
            final_dur = min(60, max(1, int(round(probed if probed is not None else clip_dur))))
            return DownloadedVideoNote(
                file_path=out_mp4,
                work_dir=work_dir,
                duration=final_dur,
                length=final_length,
            )
        except Exception:
            safe_remove(work_dir)
            raise

    async def get_media_duration(self, input_path: Path) -> float | None:
        """Probe media duration in seconds using ffprobe asynchronously."""
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(input_path),
        ]
        try:
            returncode, stdout_text = await self._run_subprocess_stdout(cmd, timeout=15)
            if returncode == 0 and stdout_text.strip():
                value = float(stdout_text.strip())
                if value > 0:
                    return value
        except Exception as exc:
            logger.debug("ffprobe failed for %s: %s", input_path, exc)
        return None

    async def _run_subprocess(self, cmd: list[str], *, timeout: int) -> tuple[int, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise DownloaderError(f"Binary not found in PATH: {cmd[0]}") from exc
        try:
            _, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise DownloadTimeoutError(f"Subprocess timed out: {cmd[0]}") from exc
        return proc.returncode or 0, stderr_bytes.decode("utf-8", errors="replace")

    async def _run_subprocess_stdout(self, cmd: list[str], *, timeout: int) -> tuple[int, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise DownloaderError(f"Binary not found in PATH: {cmd[0]}") from exc
        try:
            stdout_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise DownloadTimeoutError(f"Subprocess timed out: {cmd[0]}") from exc
        return proc.returncode or 0, stdout_bytes.decode("utf-8", errors="replace")
