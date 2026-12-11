from __future__ import annotations

import asyncio
import logging
import re
from io import BytesIO
from pathlib import Path
from typing import Any

import aiohttp
from mutagen.id3 import ID3
from PIL import Image, ImageDraw

from bot.services.lyrics_service import clean_song_title_for_lyrics

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)


def _tokenize(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text) if len(t) >= 2}


def _open_and_verify_image(raw: bytes) -> Image.Image | None:
    if not raw or len(raw) < 256:
        return None
    try:
        img = Image.open(BytesIO(raw))
        img.load()
        return img.convert("RGB")
    except Exception:
        return None


def _trim_letterbox_bars(img: Image.Image) -> Image.Image:
    """Remove near-black horizontal letterbox bars common in 4:3 YouTube thumbnails."""
    w, h = img.size
    if w <= 0 or h <= 0 or h < 80:
        return img
    gray = img.convert("L")
    px = gray.load()
    if px is None:
        return img

    sample_xs = [max(0, min(w - 1, int(w * f))) for f in (0.15, 0.35, 0.5, 0.65, 0.85)]

    def _is_dark_row(y: int) -> bool:
        return max(px[x, y] for x in sample_xs) < 16

    top = 0
    max_trim = int(h * 0.25)
    while top < max_trim and _is_dark_row(top):
        top += 1

    bottom = h - 1
    while (h - 1 - bottom) < max_trim and bottom > top + 20 and _is_dark_row(bottom):
        bottom -= 1

    if top > 2 or bottom < h - 3:
        cropped_h = bottom - top + 1
        if cropped_h >= int(h * 0.5):
            return img.crop((0, top, w, bottom + 1))
    return img


def _render_fallback_disc_cover(size: int) -> Image.Image:
    """Render a clean dark radial vinyl-style cover when no artwork is found."""
    img = Image.new("RGB", (size, size), (16, 20, 34))
    draw = ImageDraw.Draw(img)

    center = size // 2
    palette = [
        (0.96, (22, 28, 48)),
        (0.84, (28, 36, 62)),
        (0.72, (20, 25, 44)),
        (0.58, (35, 46, 82)),
        (0.32, (64, 88, 158)),
        (0.14, (235, 240, 255)),
        (0.05, (20, 24, 38)),
    ]
    for scale, color in palette:
        r = int(center * scale)
        draw.ellipse((center - r, center - r, center + r, center + r), fill=color)
    return img


def _prepare_square_cover_sync(raw_image_path: Path | None, output_path: Path, size: int) -> Path:
    img: Image.Image | None = None
    if raw_image_path is not None and raw_image_path.is_file():
        try:
            with Image.open(raw_image_path) as opened:
                opened.load()
                img = opened.convert("RGB")
        except Exception as exc:
            logger.debug("Could not open cover image %s: %s", raw_image_path, exc)
            img = None

    if img is None:
        img = _render_fallback_disc_cover(size)
    else:
        img = _trim_letterbox_bars(img)
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        if w != h:
            img = img.crop((left, top, left + side, top + side))
        if img.size != (size, size):
            img = img.resize((size, size), Image.Resampling.LANCZOS)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(output_path, format="JPEG", quality=95)
    return output_path


def _extract_embedded_mp3_cover_sync(audio_path: Path, dest_path: Path) -> Path | None:
    try:
        tags = ID3(audio_path)
    except Exception:
        return None
    for frame in tags.getall("APIC"):
        data = getattr(frame, "data", None)
        if not isinstance(data, (bytes, bytearray)):
            continue
        img = _open_and_verify_image(bytes(data))
        if img is not None:
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest_path, format="JPEG", quality=95)
            return dest_path
    return None


class CoverArtService:
    """Resolves high-resolution square album cover art for music video notes."""

    def __init__(self, proxy_url: str | None = None, timeout: int = 8) -> None:
        self._proxy_url = proxy_url
        self._timeout = timeout

    def _http_proxy(self) -> str | None:
        if self._proxy_url and self._proxy_url.startswith(("http://", "https://")):
            return self._proxy_url
        return None

    async def _download_image(self, session: aiohttp.ClientSession, url: str, dest: Path) -> Path | None:
        try:
            async with session.get(url, proxy=self._http_proxy()) as resp:
                if resp.status != 200:
                    return None
                raw = await resp.read()
        except Exception as exc:
            logger.debug("Cover image download failed (%s): %s", url, exc)
            return None

        def _save() -> Path | None:
            img = _open_and_verify_image(raw)
            if img is None:
                return None
            dest.parent.mkdir(parents=True, exist_ok=True)
            img.save(dest, format="JPEG", quality=95)
            return dest

        return await asyncio.to_thread(_save)

    async def _find_itunes_cover_url(
        self,
        session: aiohttp.ClientSession,
        *,
        artist: str,
        title: str,
    ) -> str | None:
        query = f"{artist} {title}".strip() if artist else title
        if not query:
            return None
        try:
            async with session.get(
                "https://itunes.apple.com/search",
                params={"term": query, "media": "music", "entity": "song", "limit": 5},
                proxy=self._http_proxy(),
            ) as resp:
                if resp.status != 200:
                    return None
                payload: dict[str, Any] = await resp.json(content_type=None)
        except Exception as exc:
            logger.debug("iTunes cover lookup failed: %s", exc)
            return None

        target_tokens = _tokenize(f"{artist} {title}")
        best_url: str | None = None
        best_score = -1

        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            art = str(item.get("artworkUrl100") or "").strip()
            if not art:
                continue
            cand_tokens = _tokenize(f"{item.get('artistName', '')} {item.get('trackName', '')}")
            score = len(target_tokens & cand_tokens)
            if score > best_score:
                best_score = score
                best_url = art.replace("100x100bb", "600x600bb")

        if best_score == 0 and target_tokens:
            return None
        return best_url

    async def _find_deezer_cover_url(
        self,
        session: aiohttp.ClientSession,
        *,
        artist: str,
        title: str,
    ) -> str | None:
        query = f"{artist} {title}".strip() if artist else title
        if not query:
            return None
        try:
            async with session.get(
                "https://api.deezer.com/search",
                params={"q": query, "limit": 5},
                proxy=self._http_proxy(),
            ) as resp:
                if resp.status != 200:
                    return None
                payload: dict[str, Any] = await resp.json(content_type=None)
        except Exception as exc:
            logger.debug("Deezer cover lookup failed: %s", exc)
            return None

        target_tokens = _tokenize(f"{artist} {title}")
        best_url: str | None = None
        best_score = -1

        for item in payload.get("data") or []:
            if not isinstance(item, dict):
                continue
            album = item.get("album")
            if not isinstance(album, dict):
                continue
            art = str(album.get("cover_xl") or album.get("cover_big") or album.get("cover_medium") or "").strip()
            if not art:
                continue
            artist_obj = item.get("artist") if isinstance(item.get("artist"), dict) else {}
            cand_tokens = _tokenize(f"{artist_obj.get('name', '')} {item.get('title', '')}")
            score = len(target_tokens & cand_tokens)
            if score > best_score:
                best_score = score
                best_url = art

        if best_score == 0 and target_tokens:
            return None
        return best_url

    async def resolve_cover_image(
        self,
        work_dir: Path,
        *,
        artist: str,
        title: str,
        explicit_cover_url: str | None = None,
        video_id: str | None = None,
        audio_path: Path | None = None,
        size: int = 480,
    ) -> Path:
        """Find the best available artwork for the track and return a prepared square JPEG."""
        raw_dest = work_dir / "cover_raw.jpg"
        square_dest = work_dir / f"cover_{size}.jpg"
        clean_artist = "" if artist.strip().lower() in {"unknown artist", "unknown", ""} else artist.strip()
        clean_title = clean_song_title_for_lyrics(title)

        found_raw: Path | None = None
        timeout = aiohttp.ClientTimeout(total=self._timeout)

        async with aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": "Mozilla/5.0"}) as session:
            if explicit_cover_url:
                found_raw = await self._download_image(session, explicit_cover_url, raw_dest)

            if found_raw is None and clean_title:
                itunes_url = await self._find_itunes_cover_url(
                    session,
                    artist=clean_artist,
                    title=clean_title,
                )
                if itunes_url:
                    found_raw = await self._download_image(session, itunes_url, raw_dest)

            if found_raw is None and clean_title:
                deezer_url = await self._find_deezer_cover_url(
                    session,
                    artist=clean_artist,
                    title=clean_title,
                )
                if deezer_url:
                    found_raw = await self._download_image(session, deezer_url, raw_dest)

            if found_raw is None and audio_path is not None and audio_path.is_file():
                found_raw = await asyncio.to_thread(_extract_embedded_mp3_cover_sync, audio_path, raw_dest)

            if found_raw is None and video_id:
                for variant in ("maxresdefault.jpg", "sddefault.jpg", "hqdefault.jpg"):
                    yt_url = f"https://i.ytimg.com/vi/{video_id}/{variant}"
                    found_raw = await self._download_image(session, yt_url, raw_dest)
                    if found_raw is not None:
                        break

        return await asyncio.to_thread(_prepare_square_cover_sync, found_raw, square_dest, size)

    async def prepare_square_cover(self, raw_image_path: Path | None, output_path: Path, size: int = 480) -> Path:
        """Crop and resize any image to a crisp square JPEG (or render a fallback disc cover)."""
        return await asyncio.to_thread(_prepare_square_cover_sync, raw_image_path, output_path, size)
