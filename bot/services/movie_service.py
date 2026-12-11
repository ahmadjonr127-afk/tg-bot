from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from bot.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MovieSummary:
    """Compact search result item for Kinopoisk / TMDB / OMDb / IMDb."""

    source: str  # "kinopoisk" | "tmdb" | "omdb" | "imdb"
    movie_id: str
    title: str
    original_title: str | None
    year: str | None
    kind: str | None
    rating: str | None
    poster_url: str | None
    extra_cast: str | None = None
    media_type: str = "movie"


@dataclass(frozen=True, slots=True)
class MovieDetails:
    """Detailed Kinopoisk / IMDb movie card payload."""

    source: str
    movie_id: str
    title: str
    original_title: str | None
    year: str | None
    rating_kp: str | None
    rating_imdb: str | None
    genres: list[str]
    countries: list[str]
    duration_min: int | None
    description: str | None
    cast: str | None
    poster_url: str | None
    kp_url: str | None
    imdb_url: str | None
    trailer_query: str
    is_preview_provider: bool = False


class MovieService:
    """Extensible movie search service supporting Kinopoisk, TMDB, OMDb, and zero-key IMDb fallback."""

    def __init__(self, settings: Settings, timeout: int = 12) -> None:
        self._settings = settings
        self._timeout = timeout
        self._search_cache: dict[tuple[str, str, str], tuple[float, list[MovieSummary]]] = {}

    @property
    def active_provider_name(self) -> str:
        return self.resolve_provider("auto")

    def resolve_provider(self, preferred: str = "auto") -> str:
        pref = (preferred or "auto").lower()
        if pref == "kinopoisk" and self._settings.kinopoisk_api_key.strip():
            return "kinopoisk"
        if pref == "tmdb" and self._settings.tmdb_api_key.strip():
            return "tmdb"
        if pref == "omdb" and self._settings.omdb_api_key.strip():
            return "omdb"
        if pref == "imdb":
            return "imdb"
        if self._settings.kinopoisk_api_key.strip():
            return "kinopoisk"
        if self._settings.tmdb_api_key.strip():
            return "tmdb"
        if self._settings.omdb_api_key.strip():
            return "omdb"
        return "imdb"

    def _http_proxy(self) -> str | None:
        proxy = self._settings.effective_proxy_url
        if proxy and proxy.startswith(("http://", "https://")):
            return proxy
        return None

    async def search_movies(
        self,
        query: str,
        *,
        lang: str = "ru",
        limit: int = 6,
        provider_override: str = "auto",
    ) -> list[MovieSummary]:
        """Search movies/series via the best configured provider."""
        cleaned = query.strip()
        if not cleaned:
            return []

        provider = self.resolve_provider(provider_override)
        cache_key = (provider, lang, cleaned.casefold())
        now = time.monotonic()
        cached = self._search_cache.get(cache_key)
        if cached is not None:
            expires_at, cached_items = cached
            if expires_at > now and len(cached_items) >= limit:
                return cached_items[:limit]

        res: list[MovieSummary] = []
        if provider == "kinopoisk":
            res = await self._search_kinopoisk(cleaned, limit=limit)
        elif provider == "tmdb":
            res = await self._search_tmdb(cleaned, lang=lang, limit=limit)
        elif provider == "omdb":
            res = await self._search_omdb(cleaned, limit=limit)

        if not res:
            res = await self._search_imdb_suggestion(cleaned, limit=limit)

        if res:
            if len(self._search_cache) >= 64:
                oldest = min(self._search_cache, key=lambda k: self._search_cache[k][0])
                self._search_cache.pop(oldest, None)
            self._search_cache[cache_key] = (now + 180.0, res)
        return res

    async def get_movie_details(self, summary: MovieSummary, *, lang: str = "ru") -> MovieDetails:
        """Fetch full movie details for the selected search result."""
        if summary.source == "kinopoisk" and self._settings.kinopoisk_api_key.strip():
            details = await self._details_kinopoisk(summary)
            if details is not None:
                return details
        elif summary.source == "tmdb" and self._settings.tmdb_api_key.strip():
            details = await self._details_tmdb(summary, lang=lang)
            if details is not None:
                return details
        elif summary.source == "omdb" and self._settings.omdb_api_key.strip():
            details = await self._details_omdb(summary)
            if details is not None:
                return details

        # Zero-key IMDb fallback details (optionally enriched by OMDb if configured)
        if summary.movie_id.startswith("tt") and self._settings.omdb_api_key.strip():
            enriched = await self._details_omdb(summary)
            if enriched is not None:
                return enriched

        year_suffix = f" {summary.year}" if summary.year else ""
        kp_query = quote(f"{summary.title}{year_suffix}".strip())
        return MovieDetails(
            source=summary.source,
            movie_id=summary.movie_id,
            title=summary.title,
            original_title=summary.original_title,
            year=summary.year,
            rating_kp=None,
            rating_imdb=summary.rating,
            genres=[summary.kind] if summary.kind else [],
            countries=[],
            duration_min=None,
            description=None,
            cast=summary.extra_cast,
            poster_url=summary.poster_url,
            kp_url=f"https://www.kinopoisk.ru/index.php?kp_query={kp_query}",
            imdb_url=f"https://www.imdb.com/title/{summary.movie_id}/" if summary.movie_id.startswith("tt") else None,
            trailer_query=f"{summary.title}{year_suffix} trailer",
            is_preview_provider=True,
        )

    async def _search_kinopoisk(self, query: str, limit: int) -> list[MovieSummary]:
        headers = {"X-API-KEY": self._settings.kinopoisk_api_key.strip()}
        url = "https://kinopoiskapiunofficial.tech/api/v2.1/films/search-by-keyword"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    url,
                    headers=headers,
                    params={"keyword": query, "page": 1},
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
        except Exception as exc:
            logger.warning("Kinopoisk search error: %s", exc)
            return []

        items: list[MovieSummary] = []
        for film in (data.get("films") or [])[:limit]:
            film_id = film.get("filmId")
            title = (film.get("nameRu") or film.get("nameEn") or "").strip()
            if not film_id or not title:
                continue
            orig = (film.get("nameEn") or "").strip() or None
            if orig == title:
                orig = None
            year = str(film.get("year") or "").strip() or None
            if year == "null":
                year = None
            rating = str(film.get("rating") or "").strip() or None
            if rating in {"null", "None"}:
                rating = None
            items.append(
                MovieSummary(
                    source="kinopoisk",
                    movie_id=str(film_id),
                    title=title,
                    original_title=orig,
                    year=year,
                    kind=str(film.get("type") or "").strip() or None,
                    rating=rating,
                    poster_url=film.get("posterUrlPreview") or film.get("posterUrl"),
                )
            )
        return items

    async def _details_kinopoisk(self, summary: MovieSummary) -> MovieDetails | None:
        headers = {"X-API-KEY": self._settings.kinopoisk_api_key.strip()}
        url = f"https://kinopoiskapiunofficial.tech/api/v2.2/films/{summary.movie_id}"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(url, headers=headers, proxy=self._http_proxy()) as resp:
                    if resp.status != 200:
                        return None
                    data: dict[str, Any] = await resp.json()
        except Exception as exc:
            logger.warning("Kinopoisk details error: %s", exc)
            return None

        title = (data.get("nameRu") or data.get("nameOriginal") or summary.title).strip()
        orig = (data.get("nameOriginal") or data.get("nameEn") or "").strip() or None
        if orig == title:
            orig = None
        imdb_id = data.get("imdbId")
        kp_rating = data.get("ratingKinopoisk")
        imdb_rating = data.get("ratingImdb")
        year = str(data.get("year")) if data.get("year") else summary.year
        return MovieDetails(
            source="kinopoisk",
            movie_id=summary.movie_id,
            title=title,
            original_title=orig,
            year=year,
            rating_kp=str(kp_rating) if kp_rating else None,
            rating_imdb=str(imdb_rating) if imdb_rating else None,
            genres=[g["genre"] for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("genre")],
            countries=[c["country"] for c in (data.get("countries") or []) if isinstance(c, dict) and c.get("country")],
            duration_min=int(data["filmLength"]) if data.get("filmLength") else None,
            description=(data.get("description") or data.get("shortDescription") or "").strip() or None,
            cast=None,
            poster_url=data.get("posterUrl") or summary.poster_url,
            kp_url=data.get("webUrl") or f"https://www.kinopoisk.ru/film/{summary.movie_id}/",
            imdb_url=f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
            trailer_query=f"{title} {year or ''} трейлер".strip(),
            is_preview_provider=False,
        )

    async def _search_tmdb(self, query: str, *, lang: str, limit: int) -> list[MovieSummary]:
        tmdb_lang = {"ru": "ru-RU", "uz": "ru-RU", "en": "en-US"}.get(lang, "ru-RU")
        url = "https://api.themoviedb.org/3/search/multi"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    url,
                    params={"api_key": self._settings.tmdb_api_key.strip(), "query": query, "language": tmdb_lang},
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
        except Exception as exc:
            logger.warning("TMDB search error: %s", exc)
            return []

        items: list[MovieSummary] = []
        for entry in data.get("results") or []:
            media_type = entry.get("media_type")
            if media_type not in {"movie", "tv"}:
                continue
            mid = entry.get("id")
            title = (entry.get("title") or entry.get("name") or "").strip()
            if not mid or not title:
                continue
            orig = (entry.get("original_title") or entry.get("original_name") or "").strip() or None
            if orig == title:
                orig = None
            date_val = str(entry.get("release_date") or entry.get("first_air_date") or "")
            year = date_val[:4] if len(date_val) >= 4 else None
            vote = entry.get("vote_average")
            poster = f"https://image.tmdb.org/t/p/w500{entry['poster_path']}" if entry.get("poster_path") else None
            items.append(
                MovieSummary(
                    source="tmdb",
                    movie_id=str(mid),
                    title=title,
                    original_title=orig,
                    year=year,
                    kind="TV" if media_type == "tv" else "Movie",
                    rating=f"{vote:.1f}" if isinstance(vote, (int, float)) and vote > 0 else None,
                    poster_url=poster,
                    media_type=media_type,
                )
            )
            if len(items) >= limit:
                break
        return items

    async def _details_tmdb(self, summary: MovieSummary, *, lang: str) -> MovieDetails | None:
        tmdb_lang = {"ru": "ru-RU", "uz": "ru-RU", "en": "en-US"}.get(lang, "ru-RU")
        url = f"https://api.themoviedb.org/3/{summary.media_type}/{summary.movie_id}"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    url,
                    params={
                        "api_key": self._settings.tmdb_api_key.strip(),
                        "language": tmdb_lang,
                        "append_to_response": "external_ids",
                    },
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
        except Exception as exc:
            logger.warning("TMDB details error: %s", exc)
            return None

        title = (data.get("title") or data.get("name") or summary.title).strip()
        orig = (data.get("original_title") or data.get("original_name") or "").strip() or None
        if orig == title:
            orig = None
        imdb_id = (data.get("external_ids") or {}).get("imdb_id")
        vote = data.get("vote_average")
        runtime = data.get("runtime")
        if not runtime and isinstance(data.get("episode_run_time"), list) and data["episode_run_time"]:
            runtime = data["episode_run_time"][0]
        kp_query = quote(f"{title} {summary.year or ''}".strip())
        return MovieDetails(
            source="tmdb",
            movie_id=summary.movie_id,
            title=title,
            original_title=orig,
            year=summary.year,
            rating_kp=None,
            rating_imdb=f"{vote:.1f}" if isinstance(vote, (int, float)) and vote > 0 else summary.rating,
            genres=[g["name"] for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("name")],
            countries=[
                c["name"] for c in (data.get("production_countries") or []) if isinstance(c, dict) and c.get("name")
            ],
            duration_min=int(runtime) if isinstance(runtime, int) and runtime > 0 else None,
            description=(data.get("overview") or "").strip() or None,
            cast=None,
            poster_url=f"https://image.tmdb.org/t/p/w500{data['poster_path']}" if data.get("poster_path") else summary.poster_url,
            kp_url=f"https://www.kinopoisk.ru/index.php?kp_query={kp_query}",
            imdb_url=f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
            trailer_query=f"{title} {summary.year or ''} trailer".strip(),
            is_preview_provider=False,
        )

    async def _search_omdb(self, query: str, limit: int) -> list[MovieSummary]:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    "https://www.omdbapi.com/",
                    params={"apikey": self._settings.omdb_api_key.strip(), "s": query},
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
        except Exception as exc:
            logger.warning("OMDb search error: %s", exc)
            return []

        items: list[MovieSummary] = []
        for entry in (data.get("Search") or [])[:limit]:
            imdb_id = entry.get("imdbID")
            title = (entry.get("Title") or "").strip()
            if not imdb_id or not title:
                continue
            poster = entry.get("Poster")
            items.append(
                MovieSummary(
                    source="omdb",
                    movie_id=str(imdb_id),
                    title=title,
                    original_title=None,
                    year=str(entry.get("Year") or "").strip() or None,
                    kind=str(entry.get("Type") or "").strip() or None,
                    rating=None,
                    poster_url=poster if poster and poster != "N/A" else None,
                )
            )
        return items

    async def _details_omdb(self, summary: MovieSummary) -> MovieDetails | None:
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    "https://www.omdbapi.com/",
                    params={"apikey": self._settings.omdb_api_key.strip(), "i": summary.movie_id, "plot": "short"},
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return None
                    data = await resp.json()
        except Exception as exc:
            logger.warning("OMDb details error: %s", exc)
            return None

        if data.get("Response") != "True":
            return None
        title = (data.get("Title") or summary.title).strip()
        year = str(data.get("Year") or summary.year or "").strip() or None
        rating = data.get("imdbRating")
        runtime_str = str(data.get("Runtime") or "")
        duration_min = None
        if runtime_str.split()[0].isdigit():
            duration_min = int(runtime_str.split()[0])
        genres = [g.strip() for g in str(data.get("Genre") or "").split(",") if g.strip() and g.strip() != "N/A"]
        countries = [c.strip() for c in str(data.get("Country") or "").split(",") if c.strip() and c.strip() != "N/A"]
        poster = data.get("Poster")
        kp_query = quote(f"{title} {year or ''}".strip())
        return MovieDetails(
            source="omdb",
            movie_id=summary.movie_id,
            title=title,
            original_title=None,
            year=year,
            rating_kp=None,
            rating_imdb=rating if rating and rating != "N/A" else None,
            genres=genres,
            countries=countries,
            duration_min=duration_min,
            description=data.get("Plot") if data.get("Plot") not in {None, "N/A"} else None,
            cast=data.get("Actors") if data.get("Actors") not in {None, "N/A"} else summary.extra_cast,
            poster_url=poster if poster and poster != "N/A" else summary.poster_url,
            kp_url=f"https://www.kinopoisk.ru/index.php?kp_query={kp_query}",
            imdb_url=f"https://www.imdb.com/title/{summary.movie_id}/",
            trailer_query=f"{title} {year or ''} trailer".strip(),
            is_preview_provider=False,
        )

    async def _search_imdb_suggestion(self, query: str, limit: int) -> list[MovieSummary]:
        url = f"https://v3.sg.media-imdb.com/suggestion/x/{quote(query)}.json"
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(url, proxy=self._http_proxy()) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
        except Exception as exc:
            logger.warning("IMDb suggestion fallback error: %s", exc)
            return []

        items: list[MovieSummary] = []
        for entry in data.get("d") or []:
            if not isinstance(entry, dict):
                continue
            imdb_id = str(entry.get("id") or "")
            if not imdb_id.startswith("tt"):
                continue
            title = str(entry.get("l") or "").strip()
            if not title:
                continue
            img = entry.get("i")
            poster_url = img.get("imageUrl") if isinstance(img, dict) else None
            year = str(entry.get("y")) if entry.get("y") else None
            items.append(
                MovieSummary(
                    source="imdb",
                    movie_id=imdb_id,
                    title=title,
                    original_title=None,
                    year=year,
                    kind=str(entry.get("q") or "").strip() or None,
                    rating=None,
                    poster_url=poster_url,
                    extra_cast=str(entry.get("s") or "").strip() or None,
                )
            )
            if len(items) >= limit:
                break
        return items
