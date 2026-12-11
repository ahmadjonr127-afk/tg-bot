from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

import aiohttp
from shazamio import Shazam

from bot.services.recognizer import extract_lyrics_from_sections

logger = logging.getLogger(__name__)

_SYNCED_TS_RE = re.compile(r"^\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*", re.MULTILINE)
_NOISE_SUFFIX_RE = re.compile(
    r"\s*[\(\[](?:official\s*(?:video|audio|music\s*video|lyric\s*video|hd|4k)|"
    r"lyrics?|audio|video|hd|mv|feat\.?[^\)\]]*|ft\.?[^\)\]]*)[\)\]]",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class LyricsResult:
    artist: str
    title: str
    text: str
    source: str


def clean_song_title_for_lyrics(title: str) -> str:
    """Strip common YouTube noise tags like (Official Video) before lyrics lookup."""
    cleaned = _NOISE_SUFFIX_RE.sub("", title).strip()
    return re.sub(r"\s{2,}", " ", cleaned) or title.strip()


def _clean_synced_lyrics(synced: str) -> str:
    return _SYNCED_TS_RE.sub("", synced).strip()


class LyricsService:
    """Fetches song lyrics from Shazam metadata and lrclib.net public API."""

    def __init__(self, proxy_url: str | None = None, timeout: int = 12) -> None:
        self._proxy_url = proxy_url
        self._timeout = timeout

    async def fetch_lyrics(
        self,
        *,
        artist: str,
        title: str,
        shazam_track_id: int | None = None,
        cached_lyrics: str | None = None,
    ) -> LyricsResult | None:
        """Look up lyrics via cached Shazam text, Shazam track_about, or lrclib.net."""
        clean_artist = artist.strip()
        clean_title = clean_song_title_for_lyrics(title)

        if cached_lyrics and cached_lyrics.strip():
            return LyricsResult(
                artist=clean_artist or "Unknown Artist",
                title=clean_title or title,
                text=cached_lyrics.strip(),
                source="Shazam",
            )

        if shazam_track_id is not None:
            shazam_lyrics = await self._fetch_from_shazam(shazam_track_id)
            if shazam_lyrics:
                return LyricsResult(
                    artist=clean_artist or "Unknown Artist",
                    title=clean_title or title,
                    text=shazam_lyrics,
                    source="Shazam",
                )

        lrc_text = await self._fetch_from_lrclib(artist=clean_artist, title=clean_title)
        if lrc_text:
            return LyricsResult(
                artist=clean_artist or "Unknown Artist",
                title=clean_title or title,
                text=lrc_text,
                source="LRCLIB",
            )

        return None

    async def _fetch_from_shazam(self, track_id: int) -> str | None:
        try:
            async with Shazam() as shazam:
                about = await asyncio.wait_for(
                    shazam.track_about(track_id, proxy=self._proxy_url),
                    timeout=self._timeout,
                )
            if isinstance(about, dict):
                return extract_lyrics_from_sections(about.get("sections"))
        except Exception as exc:
            logger.debug("Shazam track_about failed for %s: %s", track_id, exc)
        return None

    async def _fetch_from_lrclib(self, *, artist: str, title: str) -> str | None:
        timeout = aiohttp.ClientTimeout(total=self._timeout)
        params_list: list[dict[str, str]] = []
        if artist and artist.lower() != "unknown artist":
            params_list.append({"track_name": title, "artist_name": artist})
            params_list.append({"q": f"{artist} {title}"})
        else:
            params_list.append({"q": title})

        async with aiohttp.ClientSession(timeout=timeout) as session:
            for params in params_list:
                try:
                    async with session.get(
                        "https://lrclib.net/api/search",
                        params=params,
                        proxy=self._proxy_url if self._proxy_url and self._proxy_url.startswith("http") else None,
                    ) as resp:
                        if resp.status != 200:
                            continue
                        items = await resp.json()
                except Exception as exc:
                    logger.debug("LRCLIB request failed (%s): %s", params, exc)
                    continue

                if not isinstance(items, list):
                    continue

                for item in items:
                    if not isinstance(item, dict):
                        continue
                    plain = (item.get("plainLyrics") or "").strip()
                    if plain:
                        return plain
                    synced = (item.get("syncedLyrics") or "").strip()
                    if synced:
                        cleaned = _clean_synced_lyrics(synced)
                        if cleaned:
                            return cleaned
        return None
