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


def _extract_vinyl_accent(cover: Image.Image) -> tuple[int, int, int] | None:
    """Return a subtle vibrant accent RGB from the cover (or None for monochrome covers)."""
    sample = cover.convert("RGB").resize((48, 48), Image.Resampling.BILINEAR)
    num_bins = 12
    bin_weights = [0.0] * num_bins
    bin_h_sin = [0.0] * num_bins
    bin_h_cos = [0.0] * num_bins
    bin_s = [0.0] * num_bins

    px = sample.load()
    if px is not None:
        for y in range(sample.height):
            for x in range(sample.width):
                r, g, b = px[x, y]
                h, s, v = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
                if s < 0.22 or v < 0.15 or v > 0.96:
                    continue
                weight = (s ** 1.2) * (0.4 + 0.6 * v)
                idx = int(h * num_bins) % num_bins
                angle = h * 2.0 * math.pi
                bin_weights[idx] += weight
                bin_h_cos[idx] += math.cos(angle) * weight
                bin_h_sin[idx] += math.sin(angle) * weight
                bin_s[idx] += s * weight

    best_idx = max(range(num_bins), key=lambda i: bin_weights[i])
    if bin_weights[best_idx] <= 1.0:
        return None

    w = bin_weights[best_idx]
    ang = math.atan2(bin_h_sin[best_idx], bin_h_cos[best_idx])
    h = (ang / (2.0 * math.pi)) % 1.0
    s = min(0.75, max(0.35, bin_s[best_idx] / w))
    return _hsv_to_rgb255(h, s, 0.96)


def _compose_vinyl_record_cover(label_cover: Image.Image, size: int) -> Image.Image:
    """Overlay realistic translucent vinyl grooves, diagonal gloss, and 3D spindle onto full-bleed cover art."""
    hi = max(128, size * 2)
    c = hi // 2
    r_disc = c
    r_label = int(r_disc * 0.365)

    # 1. Full-bleed cover artwork filling 100% of the circle
    canvas = label_cover.convert("RGBA").resize((hi, hi), Image.Resampling.LANCZOS)
    accent = _extract_vinyl_accent(label_cover)

    # 2. Subtle dark vignette over the grooved outer vinyl ring so grooves & label boundary read naturally
    groove_zone = Image.new("L", (hi, hi), 255)
    ImageDraw.Draw(groove_zone).ellipse(
        (c - r_label, c - r_label, c + r_label, c + r_label),
        fill=0,
    )
    groove_zone = groove_zone.filter(ImageFilter.GaussianBlur(radius=max(2, hi * 0.008)))

    shade = Image.new("RGBA", (hi, hi), (0, 0, 0, 42))
    shade.putalpha(ImageChops.multiply(shade.getchannel("A"), groove_zone))
    canvas = Image.alpha_composite(canvas, shade)

    # 3. Fine concentric vinyl grooves across r_label..r_disc
    grooves_dark = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    gd_draw = ImageDraw.Draw(grooves_dark)
    grooves_light = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    gl_draw = ImageDraw.Draw(grooves_light)

    step = max(3, hi // 240)  # ~4px at 960 -> crisp 2px vinyl grooves at 480
    for idx, r in enumerate(range(r_label + 2, r_disc, step)):
        if idx % 2 == 0:
            gd_draw.ellipse((c - r, c - r, c + r, c + r), outline=(0, 0, 0, 52), width=1)
        else:
            gl_draw.ellipse((c - r, c - r, c + r, c + r), outline=(255, 255, 255, 34), width=1)

    # Subtle LP track-break grooves + inner label boundary + outer record rim
    for band in (0.58, 0.79):
        rb = int(r_disc * band)
        gd_draw.ellipse((c - rb, c - rb, c + rb, c + rb), outline=(0, 0, 0, 88), width=3)
    gd_draw.ellipse((c - r_label, c - r_label, c + r_label, c + r_label), outline=(0, 0, 0, 120), width=3)
    gl_draw.ellipse(
        (c - (r_label - 2), c - (r_label - 2), c + (r_label - 2), c + (r_label - 2)),
        outline=(255, 255, 255, 45),
        width=2,
    )
    gd_draw.ellipse((0, 0, hi - 1, hi - 1), outline=(8, 10, 14, 165), width=max(4, hi // 75))

    canvas = Image.alpha_composite(canvas, grooves_dark)

    # 4. Realistic diagonal vinyl light reflection (two opposite cones on outer grooved zone)
    sheen_rgb = accent if accent is not None else (255, 255, 255)
    outer_box = (0, 0, hi - 1, hi - 1)

    wide_cone = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    wc_draw = ImageDraw.Draw(wide_cone)
    wc_draw.pieslice(outer_box, start=202, end=260, fill=(*sheen_rgb, 62))
    wc_draw.pieslice(outer_box, start=22, end=80, fill=(*sheen_rgb, 62))
    wc_draw.pieslice(outer_box, start=218, end=246, fill=(255, 255, 255, 86))
    wc_draw.pieslice(outer_box, start=38, end=66, fill=(255, 255, 255, 86))
    wide_cone = wide_cone.filter(ImageFilter.GaussianBlur(radius=max(10, hi * 0.045)))

    # Restrict sheen strictly to the grooved outer ring (not over the inner label circle)
    cone_alpha = ImageChops.multiply(wide_cone.getchannel("A"), groove_zone)
    wide_cone.putalpha(cone_alpha)
    canvas = Image.alpha_composite(canvas, wide_cone)

    # Boost light groove rings specifically inside the glossy reflection cones for crisp vinyl shine
    lit_grooves = Image.new("RGBA", (hi, hi), (255, 255, 255, 0))
    lg_mask = ImageChops.multiply(grooves_light.getchannel("A"), cone_alpha)
    # Amplify groove highlight contrast inside the light cone
    lg_mask = lg_mask.point(lambda p: min(255, int(p * 3.2)))
    lit_grooves.putalpha(lg_mask)
    canvas = Image.alpha_composite(canvas, lit_grooves)
    canvas = Image.alpha_composite(canvas, grooves_light)

    # 5. Realistic 3D metallic center spindle hub
    hub = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    hub_draw = ImageDraw.Draw(hub)

    r_shadow = max(8, int(r_disc * 0.072))
    shadow_layer = Image.new("RGBA", (hi, hi), (0, 0, 0, 0))
    ImageDraw.Draw(shadow_layer).ellipse(
        (c - r_shadow, c - r_shadow, c + r_shadow, c + r_shadow),
        fill=(0, 0, 0, 170),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, hi * 0.008)))
    canvas = Image.alpha_composite(canvas, shadow_layer)

    r_metal = max(6, int(r_disc * 0.056))
    hub_draw.ellipse(
        (c - r_metal, c - r_metal, c + r_metal, c + r_metal),
        fill=(152, 160, 174, 255),
        outline=(70, 76, 88, 255),
        width=2,
    )
    # Soft top-left metallic highlight on spindle collar
    hub_draw.pieslice(
        (c - r_metal + 2, c - r_metal + 2, c + r_metal - 2, c + r_metal - 2),
        start=165,
        end=315,
        fill=(226, 232, 242, 230),
    )

    r_recess = max(4, int(r_disc * 0.036))
    hub_draw.ellipse(
        (c - r_recess, c - r_recess, c + r_recess, c + r_recess),
        fill=(48, 52, 62, 255),
    )

    r_pin = max(3, int(r_disc * 0.024))
    hub_draw.ellipse(
        (c - r_pin, c - r_pin, c + r_pin, c + r_pin),
        fill=(172, 180, 194, 255),
        outline=(220, 226, 238, 255),
        width=1,
    )
    # Specular glint on center pin
    glint_r = max(2, r_pin // 2)
    gx = c - max(1, r_pin // 3)
    gy = c - max(1, r_pin // 3)
    hub_draw.ellipse(
        (gx - glint_r, gy - glint_r, gx + glint_r, gy + glint_r),
        fill=(250, 252, 255, 255),
    )
    canvas = Image.alpha_composite(canvas, hub)

    return canvas.resize((size, size), Image.Resampling.LANCZOS).convert("RGB")


def _render_fallback_disc_cover(size: int) -> Image.Image:
    """Render a colorful fallback vinyl disc cover when no artwork is found."""
    hi = max(64, size * 2)
    c = hi // 2
    base = Image.new("RGBA", (hi, hi), (28, 36, 68, 255))
    draw = ImageDraw.Draw(base)
    draw.pieslice((0, 0, hi, hi), start=-35, end=145, fill=(72, 104, 198, 255))
    draw.pieslice((0, 0, hi, hi), start=145, end=260, fill=(118, 68, 178, 255))
    base = base.filter(ImageFilter.GaussianBlur(radius=max(8, hi * 0.08)))
    b_draw = ImageDraw.Draw(base)
    r_inner = int(c * 0.365)
    b_draw.ellipse((c - r_inner, c - r_inner, c + r_inner, c + r_inner), fill=(52, 78, 152, 255))
    b_draw.pieslice(
        (c - r_inner, c - r_inner, c + r_inner, c + r_inner),
        start=-45,
        end=135,
        fill=(86, 120, 214, 255),
    )
    return _compose_vinyl_record_cover(base.convert("RGB"), size)


def _render_fallback_plain_cover(size: int) -> Image.Image:
    """Render a smooth asymmetric gradient cover without vinyl grooves for plain spinning circles."""
    hi = max(64, size * 2)
    base = Image.new("RGBA", (hi, hi), (28, 36, 68, 255))
    draw = ImageDraw.Draw(base)
    draw.pieslice((0, 0, hi, hi), start=-35, end=145, fill=(72, 104, 198, 255))
    draw.pieslice((0, 0, hi, hi), start=145, end=260, fill=(118, 68, 178, 255))
    base = base.filter(ImageFilter.GaussianBlur(radius=max(8, hi * 0.08)))
    return base.resize((size, size), Image.Resampling.LANCZOS).convert("RGB")


def _prepare_square_cover_sync(
    raw_image_path: Path | None,
    output_path: Path,
    size: int,
    *,
    style: str = "vinyl",
) -> Path:
    img: Image.Image | None = None
    if raw_image_path is not None and raw_image_path.is_file():
        try:
            with Image.open(raw_image_path) as opened:
                opened.load()
                img = opened.convert("RGB")
        except Exception as exc:
            logger.debug("Could not open cover image %s: %s", raw_image_path, exc)
            img = None

    use_vinyl = style != "plain"
    if img is None:
        final_img = _render_fallback_disc_cover(size) if use_vinyl else _render_fallback_plain_cover(size)
    else:
        img = _trim_letterbox_bars(img)
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        if w != h:
            img = img.crop((left, top, left + side, top + side))
        if use_vinyl:
            final_img = _compose_vinyl_record_cover(img, size)
        elif img.size != (size, size):
            final_img = img.resize((size, size), Image.Resampling.LANCZOS)
        else:
            final_img = img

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
        style: str = "vinyl",
    ) -> Path:
        """Find the best available artwork for the track and return a prepared square JPEG."""
        raw_dest = work_dir / "cover_raw.jpg"
        safe_style = "plain" if style == "plain" else "vinyl"
        square_dest = work_dir / f"cover_{safe_style}_{size}.jpg"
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

        return await asyncio.to_thread(
            _prepare_square_cover_sync,
            found_raw,
            square_dest,
            size,
            style=safe_style,
        )

    async def prepare_square_cover(
        self,
        raw_image_path: Path | None,
        output_path: Path,
        size: int = 480,
        *,
        style: str = "vinyl",
    ) -> Path:
        """Crop and resize any image to a square JPEG in either 'plain' or 'vinyl' style."""
        safe_style = "plain" if style == "plain" else "vinyl"
        return await asyncio.to_thread(
            _prepare_square_cover_sync,
            raw_image_path,
            output_path,
            size,
            style=safe_style,
        )
