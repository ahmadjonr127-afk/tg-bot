from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

logger = logging.getLogger(__name__)

# Generic URL detector to distinguish unsupported links from music search text
ANY_URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"']+|"
    r"\b(?:tiktok\.com|vm\.tiktok\.com|vt\.tiktok\.com|instagram\.com|instagr\.am|"
    r"youtube\.com|youtu\.be|music\.youtube\.com)/\S+",
    re.IGNORECASE,
)

TIKTOK_RE = re.compile(
    r"(?:https?://)?(?:(?:www|m|vm|vt)\.)?tiktok\.com/(?:@[^/?#\s]+/(?:video|photo)/(\d+)|(?:v|t)/([A-Za-z0-9]+)|([A-Za-z0-9]+))/?[^\s]*",
    re.IGNORECASE,
)

INSTAGRAM_RE = re.compile(
    r"(?:https?://)?(?:(?:www|m)\.)?(?:instagram\.com|instagr\.am)/(?:[A-Za-z0-9._]+/)?(reel|reels|p|tv)/([A-Za-z0-9_-]+)/?[^\s]*",
    re.IGNORECASE,
)

YOUTUBE_RE = re.compile(
    r"(?:https?://)?(?:(?:www|m|music)\.)?(?:"
    r"youtube\.com/(?:watch\?[^\s#]*\bv=([A-Za-z0-9_-]{11})[^\s]*|"
    r"(?:shorts|live|embed)/([A-Za-z0-9_-]{11})[^\s]*)|"
    r"youtu\.be/([A-Za-z0-9_-]{11})[^\s]*"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedMediaURL:
    """Normalized URL and stable cache key for supported video platforms."""

    platform: str  # "tiktok" | "instagram" | "youtube"
    raw_url: str
    normalized_url: str
    cache_key: str


def contains_any_url(text: str) -> bool:
    """Return True if text appears to contain a web link."""
    return bool(ANY_URL_RE.search(text))


def _ensure_https(url: str) -> str:
    stripped = url.strip().rstrip(".,!?;:)>]\"'")
    if not re.match(r"^https?://", stripped, re.IGNORECASE):
        return f"https://{stripped}"
    return stripped


def extract_supported_url(text: str) -> ParsedMediaURL | None:
    """Find and normalize the first supported TikTok, Instagram, or YouTube URL in text."""
    if not text:
        return None

    if match := YOUTUBE_RE.search(text):
        raw = _ensure_https(match.group(0))
        parsed = urlparse(raw)
        video_id = match.group(1) or match.group(2) or match.group(3)
        if not video_id and parsed.query:
            video_id = (parse_qs(parsed.query).get("v") or [None])[0]
        if video_id:
            if "/shorts/" in parsed.path.lower():
                norm = f"https://www.youtube.com/shorts/{video_id}"
            else:
                norm = f"https://www.youtube.com/watch?v={video_id}"
            return ParsedMediaURL(
                platform="youtube",
                raw_url=raw,
                normalized_url=norm,
                cache_key=f"yt:{video_id}",
            )

    if match := TIKTOK_RE.search(text):
        raw = _ensure_https(match.group(0))
        parsed = urlparse(raw)
        host = parsed.netloc.lower()
        clean_path = parsed.path.rstrip("/")

        if video_id := match.group(1):
            norm = f"https://{host}{clean_path}"
            cache_key = f"tt:{video_id}"
        else:
            norm = f"https://{host}{clean_path}/"
            cache_key = f"tt_short:{host}{clean_path}"

        return ParsedMediaURL(
            platform="tiktok",
            raw_url=raw,
            normalized_url=norm,
            cache_key=cache_key,
        )

    if match := INSTAGRAM_RE.search(text):
        raw = _ensure_https(match.group(0))
        kind = match.group(1).lower()
        if kind == "reels":
            kind = "reel"
        shortcode = match.group(2)
        norm = f"https://www.instagram.com/{kind}/{shortcode}/"
        return ParsedMediaURL(
            platform="instagram",
            raw_url=raw,
            normalized_url=norm,
            cache_key=f"ig:{shortcode}",
        )

    return None


def ensure_dirs(*dirs: Path) -> None:
    """Create directories if they do not exist."""
    for directory in dirs:
        directory.mkdir(parents=True, exist_ok=True)


def clear_directory(directory: Path) -> int:
    """Remove all files and subdirectories inside directory without deleting the root itself."""
    if not directory.exists():
        directory.mkdir(parents=True, exist_ok=True)
        return 0

    removed = 0
    for item in directory.iterdir():
        try:
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)
            removed += 1
        except OSError as exc:
            logger.warning("Failed to remove %s during cleanup: %s", item, exc)
    return removed


def make_temp_path(base_dir: Path, ext: str = "") -> Path:
    """Generate a collision-free temporary file path using uuid4."""
    base_dir.mkdir(parents=True, exist_ok=True)
    suffix = f".{ext.lstrip('.')}" if ext else ""
    return base_dir / f"{uuid.uuid4().hex}{suffix}"


def make_temp_dir(base_dir: Path, prefix: str = "job_") -> Path:
    """Create an isolated temporary working directory using uuid4."""
    path = base_dir / f"{prefix}{uuid.uuid4().hex}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_remove(*paths: Path | None) -> None:
    """Safely remove temporary files or directories in finally blocks."""
    for path in paths:
        if path is None:
            continue
        try:
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Failed to delete temp path %s: %s", path, exc)


def _cleanup_expired_sync(temp_dir: Path, ttl_seconds: int) -> int:
    if not temp_dir.exists():
        return 0

    cutoff = time.time() - ttl_seconds
    removed = 0

    for dirpath, dirnames, filenames in os.walk(temp_dir, topdown=False):
        root = Path(dirpath)
        for fname in filenames:
            fpath = root / fname
            try:
                if fpath.stat().st_mtime < cutoff:
                    fpath.unlink(missing_ok=True)
                    removed += 1
            except OSError as exc:
                logger.debug("Skipping file cleanup for %s: %s", fpath, exc)

        for dname in dirnames:
            dpath = root / dname
            if dpath.name == "cache" and dpath.parent == temp_dir:
                continue
            try:
                if not any(dpath.iterdir()) and dpath.stat().st_mtime < cutoff:
                    dpath.rmdir()
            except OSError:
                pass

    return removed


async def cleanup_expired_files(temp_dir: Path, ttl_seconds: int) -> int:
    """Asynchronously remove files older than ttl_seconds inside temp_dir."""
    return await asyncio.to_thread(_cleanup_expired_sync, temp_dir, ttl_seconds)


def get_temp_usage(temp_dir: Path) -> tuple[int, int]:
    """Return (file_count, total_bytes) inside temp_dir."""
    if not temp_dir.exists():
        return 0, 0
    count = 0
    total = 0
    for dirpath, _, filenames in os.walk(temp_dir):
        root = Path(dirpath)
        for fname in filenames:
            try:
                total += (root / fname).stat().st_size
                count += 1
            except OSError:
                pass
    return count, total
