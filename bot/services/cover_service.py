from __future__ import annotations

import asyncio
import colorsys
import logging
import math
import re
from io import BytesIO
from pathlib import Path
from typing import Any

import aiohttp
from mutagen.id3 import ID3
from PIL import Image, ImageChops, ImageDraw, ImageFilter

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


def _hsv_to_rgb255(h: float, s: float, v: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (int(round(r * 255)), int(round(g * 255)), int(round(b * 255)))


def _extract_vinyl_palette(
    cover: Image.Image,
) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    """Extract rich primary, secondary, and outer-edge RGB colors for the colored vinyl disc."""
    sample = cover.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    num_bins = 12
    bin_weights = [0.0] * num_bins
    bin_h_sin = [0.0] * num_bins
    bin_h_cos = [0.0] * num_bins
    bin_s = [0.0] * num_bins
    bin_v = [0.0] * num_bins

    px = sample.load()
    if px is not None:
        for y in range(sample.height):
            for x in range(sample.width):
                r, g, b = px[x, y]
                h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                if s < 0.16 or v < 0.12 or v > 0.97:
                    continue
                weight = (s ** 1.2) * (0.35 + 0.65 * v)
                idx = int(h * num_bins) % num_bins
                angle = h * 2.0 * math.pi
                bin_weights[idx] += weight
                bin_h_cos[idx] += math.cos(angle) * weight
                bin_h_sin[idx] += math.sin(angle) * weight
                bin_s[idx] += s * weight
                bin_v[idx] += v * weight

    best_idx = max(range(num_bins), key=lambda i: bin_weights[i])
    if bin_weights[best_idx] <= 0.5:
        # Monochrome / very dark or white cover fallback: stylish sapphire-violet vinyl
        primary = (64, 96, 196)
        secondary = (138, 68, 188)
        edge = (18, 22, 40)
        return primary, secondary, edge

    def _bin_hsv(idx: int) -> tuple[float, float, float]:
        w = bin_weights[idx]
        ang = math.atan2(bin_h_sin[idx], bin_h_cos[idx])
        h = (ang / (2.0 * math.pi)) % 1.0
        s = bin_s[idx] / w
        v = bin_v[idx] / w
        return h, s, v

    h1, s1, v1 = _bin_hsv(best_idx)
    primary = _hsv_to_rgb255(h1, max(0.62, min(0.88, s1 * 1.15)), max(0.54, min(0.76, v1 * 0.95 + 0.12)))

    # Pick a distinct secondary bin >= 60 deg away if present; otherwise analogous hue shift
    sec_candidates = [
        i
        for i in range(num_bins)
        if min((i - best_idx) % num_bins, (best_idx - i) % num_bins) >= 2 and bin_weights[i] > 0
    ]
    if sec_candidates:
        sec_idx = max(sec_candidates, key=lambda i: bin_weights[i])
        if bin_weights[sec_idx] >= bin_weights[best_idx] * 0.18:
            h2, s2, _ = _bin_hsv(sec_idx)
            secondary = _hsv_to_rgb255(h2, max(0.65, min(0.92, s2 * 1.15)), 0.62)
        else:
            secondary = _hsv_to_rgb255(h1 + 0.11, 0.78, 0.50)
    else:
        secondary = _hsv_to_rgb255(h1 + 0.11, 0.78, 0.50)

    edge = _hsv_to_rgb255(h1, 0.55, 0.18)
    return primary, secondary, edge


def _compose_vinyl_record_cover(
    label_cover: Image.Image,
    size: int,
    *,
    palette_override: tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]] | None = None,
) -> Image.Image:
    """Render a colorful spinning vinyl record with circular cover artwork placed cleanly on top."""
    hi = max(128, size * 2)
    c = hi // 2
    r_disc = c

    primary_rgb, secondary_rgb, edge_rgb = (
        palette_override if palette_override is not None else _extract_vinyl_palette(label_cover)
    )
    h1, s1, v1 = colorsys.rgb_to_hsv(*(ch / 255.0 for ch in primary_rgb))
    highlight_rgb = _hsv_to_rgb255(h1, max(0.35, s1 * 0.65), min(0.95, v1 + 0.24))
    deep_rgb = _hsv_to_rgb255(h1, min(0.95, s1 * 1.05), max(0.24, v1 * 0.48))

    # 1. Marbled / two-tone colored vinyl surface clipped cleanly to the outer disc
    vinyl_tex = Image.new("RGBA", (hi, hi), (*primary_rgb, 255))
    tex_draw = ImageDraw.Draw(vinyl_tex)
    tex_draw.pieslice((0, 0, hi, hi), start=-25, end=85, fill=(*secondary_rgb, 255))
    tex_draw.pieslice((0, 0, hi, hi), start=155, end=265, fill=(*secondary_rgb, 255))
    tex_draw.pieslice(
        (int(hi * 0.08), int(hi * 0.08), int(hi * 0.92), int(hi * 0.92)),
        start=50,
        end=135,
        fill=(*highlight_rgb, 200),
    )
    tex_draw.pieslice(
        (int(hi * 0.08), int(hi * 0.08), int(hi * 0.92), int(hi * 0.92)),
        start=230,
        end=315,
        fill=(*deep_rgb, 210),
    )
    vinyl_tex = vinyl_tex.filter(ImageFilter.GaussianBlur(radius=max(6, hi * 0.085)))

    disc_mask = Image.new("L", (hi, hi), 0)
    ImageDraw.Draw(disc_mask).ellipse((0, 0, hi - 1, hi - 1), fill=255)

    canvas = Image.new("RGBA", (hi, hi), (*edge_rgb, 255))
    canvas.paste(vinyl_tex, (0, 0), disc_mask)

    # 2. Concentric vinyl grooves & track-gap bands on the colored disc
    groove_layer = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    groove_draw = ImageDraw.Draw(groove_layer)
    r_inner_vinyl = int(r_disc * 0.585)
    r_outer_vinyl = int(r_disc * 0.965)
    step = max(5, hi // 155)
    for idx, r in enumerate(range(r_inner_vinyl, r_outer_vinyl, step)):
        is_dark = idx % 2 == 0
        color = (0, 0, 0, 48) if is_dark else (255, 255, 255, 28)
        groove_draw.ellipse((c - r, c - r, c + r, c + r), outline=color, width=2)

    for band in (0.71, 0.84):
        rb = int(r_disc * band)
        groove_draw.ellipse((c - rb, c - rb, c + rb, c + rb), outline=(0, 0, 0, 74), width=4)

    # Dark outer vinyl lip + subtle bright bevel ring
    groove_draw.ellipse((0, 0, hi - 1, hi - 1), outline=(10, 12, 18, 195), width=max(4, hi // 60))
    r_bevel = int(r_disc * 0.968)
    groove_draw.ellipse(
        (c - r_bevel, c - r_bevel, c + r_bevel, c + r_bevel),
        outline=(255, 255, 255, 58),
        width=2,
    )
    canvas = Image.alpha_composite(canvas, groove_layer)

    # 3. Glossy specular reflections across the vinyl groove band so spin reads clearly
    sheen = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    sheen_draw = ImageDraw.Draw(sheen)
    outer_box = (c - r_outer_vinyl, c - r_outer_vinyl, c + r_outer_vinyl, c + r_outer_vinyl)
    sheen_draw.pieslice(outer_box, start=20, end=60, fill=(255, 255, 255, 42))
    sheen_draw.pieslice(outer_box, start=200, end=240, fill=(255, 255, 255, 42))
    sheen_draw.pieslice(outer_box, start=34, end=46, fill=(255, 255, 255, 52))
    sheen_draw.pieslice(outer_box, start=214, end=226, fill=(255, 255, 255, 52))
    sheen = sheen.filter(ImageFilter.GaussianBlur(radius=max(3, hi * 0.014)))

    ring_mask = Image.new("L", (hi, hi), 0)
    ring_draw = ImageDraw.Draw(ring_mask)
    ring_draw.ellipse(outer_box, fill=255)
    ring_draw.ellipse(
        (c - r_inner_vinyl, c - r_inner_vinyl, c + r_inner_vinyl, c + r_inner_vinyl),
        fill=0,
    )
    sheen_alpha = ImageChops.multiply(sheen.getchannel("A"), ring_mask)
    sheen.putalpha(sheen_alpha)
    canvas = Image.alpha_composite(canvas, sheen)

    # 4. Drop shadow + circular cover artwork mounted cleanly on top of the vinyl
    r_label = int(r_disc * 0.58)
    shadow = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    r_shadow = r_label + max(4, hi // 70)
    ImageDraw.Draw(shadow).ellipse(
        (c - r_shadow, c - r_shadow, c + r_shadow, c + r_shadow),
        fill=(0, 0, 0, 150),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=max(4, hi * 0.012)))
    canvas = Image.alpha_composite(canvas, shadow)

    label_diam = r_label * 2
    label_resized = label_cover.convert("RGBA").resize((label_diam, label_diam), Image.Resampling.LANCZOS)
    label_mask = Image.new("L", (label_diam, label_diam), 0)
    ImageDraw.Draw(label_mask).ellipse((0, 0, label_diam - 1, label_diam - 1), fill=255)
    canvas.paste(label_resized, (c - r_label, c - r_label), label_mask)

    rim_layer = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    rim_draw = ImageDraw.Draw(rim_layer)
    rim_draw.ellipse(
        (c - r_label, c - r_label, c + r_label, c + r_label),
        outline=(255, 255, 255, 135),
        width=3,
    )
    r_rim_in = r_label - 2
    rim_draw.ellipse(
        (c - r_rim_in, c - r_rim_in, c + r_rim_in, c + r_rim_in),
        outline=(0, 0, 0, 90),
        width=2,
    )

    # 5. Subtle center vinyl spindle hole
    r_collar = max(4, int(r_disc * 0.044))
    r_hole = max(2, int(r_disc * 0.028))
    rim_draw.ellipse(
        (c - r_collar, c - r_collar, c + r_collar, c + r_collar),
        fill=(235, 240, 255, 175),
        outline=(0, 0, 0, 95),
        width=2,
    )
    rim_draw.ellipse(
        (c - r_hole, c - r_hole, c + r_hole, c + r_hole),
        fill=(14, 16, 24, 255),
    )
    canvas = Image.alpha_composite(canvas, rim_layer)

    return canvas.resize((size, size), Image.Resampling.LANCZOS).convert("RGB")


def _render_fallback_disc_cover(size: int) -> Image.Image:
    """Render a vibrant colored vinyl disc cover with asymmetric sheen when no artwork is found."""
    hi = max(64, size * 2)
    c = hi // 2
    label = Image.new("RGBA", (hi, hi), (58, 82, 152, 255))
    draw = ImageDraw.Draw(label)
    draw.pieslice((0, 0, hi, hi), start=-40, end=140, fill=(92, 128, 224, 255))
    marker_r = max(4, int(c * 0.055))
    marker_dist = int(c * 0.44)
    mx = c + int(marker_dist * 0.707)
    my = c - int(marker_dist * 0.707)
    draw.ellipse((mx - marker_r, my - marker_r, mx + marker_r, my + marker_r), fill=(235, 240, 255, 255))
    r_ring = int(c * 0.24)
    draw.ellipse((c - r_ring, c - r_ring, c + r_ring, c + r_ring), fill=(235, 240, 255, 230))
    return _compose_vinyl_record_cover(
        label.convert("RGB"),
        size,
        palette_override=((62, 98, 204), (146, 72, 198), (16, 20, 36)),
    )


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
        final_img = _render_fallback_disc_cover(size)
    else:
        img = _trim_letterbox_bars(img)
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        if w != h:
            img = img.crop((left, top, left + side, top + side))
        final_img = _compose_vinyl_record_cover(img, size)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(output_path, format="JPEG", quality=95)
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
