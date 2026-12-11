from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shazamio import Shazam

logger = logging.getLogger(__name__)


class RecognitionError(Exception):
    """Raised when Shazam API communication or decoding fails."""


@dataclass(frozen=True, slots=True)
class RecognitionResult:
    """Normalized metadata for a recognized track."""

    title: str
    artist: str
    cover_url: str | None
    shazam_url: str | None
    album: str | None = None
    track_key: int | None = None
    lyrics_text: str | None = None


def extract_lyrics_from_sections(sections: list[Any] | None) -> str | None:
    """Extract joined lyrics lines from Shazam track sections if present."""
    for section in sections or []:
        if isinstance(section, dict) and section.get("type") == "LYRICS":
            lines = section.get("text")
            if isinstance(lines, list):
                joined = "\n".join(str(line) for line in lines).strip()
                if joined:
                    return joined
    return None


def parse_shazam_response(raw: dict[str, Any]) -> RecognitionResult | None:
    """Parse raw shazamio dictionary into RecognitionResult, returning None if no match."""
    if not isinstance(raw, dict):
        return None

    track = raw.get("track")
    if not isinstance(track, dict):
        return None

    title = str(track.get("title") or "").strip()
    artist = str(track.get("subtitle") or "").strip()
    if not title or not artist:
        return None

    images = track.get("images") if isinstance(track.get("images"), dict) else {}
    cover_url = images.get("coverarthq") or images.get("coverart") or None

    raw_key = track.get("key")
    track_key: int | None = None
    if raw_key is not None:
        try:
            track_key = int(raw_key)
        except (TypeError, ValueError):
            track_key = None

    shazam_url = track.get("url") or (f"https://www.shazam.com/track/{raw_key}" if raw_key else None)

    album: str | None = None
    sections = track.get("sections") or []
    for section in sections:
        if isinstance(section, dict) and section.get("type") == "SONG":
            for meta in section.get("metadata") or []:
                if isinstance(meta, dict) and str(meta.get("title", "")).lower() == "album":
                    text = str(meta.get("text") or "").strip()
                    if text:
                        album = text
                        break
        if album:
            break

    lyrics_text = extract_lyrics_from_sections(sections)

    return RecognitionResult(
        title=title,
        artist=artist,
        cover_url=str(cover_url) if cover_url else None,
        shazam_url=str(shazam_url) if shazam_url else None,
        album=album,
        track_key=track_key,
        lyrics_text=lyrics_text,
    )


class RecognizerService:
    """Asynchronous music recognition service powered by shazamio."""

    def __init__(self, proxy_url: str | None = None, timeout: int = 30) -> None:
        self._proxy_url = proxy_url
        self._timeout = timeout

    async def recognize_file(self, audio_path: Path) -> RecognitionResult | None:
        """Recognize a single audio clip using Shazam().recognize(path)."""
        if not audio_path.is_file() or audio_path.stat().st_size == 0:
            return None

        try:
            async with Shazam(segment_duration_seconds=12) as shazam:
                raw = await asyncio.wait_for(
                    shazam.recognize(audio_path, proxy=self._proxy_url),
                    timeout=self._timeout,
                )
        except asyncio.TimeoutError as exc:
            raise RecognitionError("Shazam request timed out") from exc
        except Exception as exc:
            logger.warning("Shazam recognition failed for %s: %s", audio_path, exc)
            raise RecognitionError(f"Shazam recognition error: {exc}") from exc

        return parse_shazam_response(raw)
