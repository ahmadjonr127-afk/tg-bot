from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, unquote, urlparse

import aiohttp

from bot.config import Settings

logger = logging.getLogger(__name__)

_IMDB_ID_RE = re.compile(r"^tt\d+$")
_KP_RATING_RE = re.compile(r"<kp_rating[^>]*>([0-9]+(?:\.[0-9]+)?)</kp_rating>")
_IMDB_RATING_RE = re.compile(r"<imdb_rating[^>]*>([0-9]+(?:\.[0-9]+)?)</imdb_rating>")

MOVIE_GENRES: tuple[tuple[int, dict[str, str]], ...] = (
    (28, {"ru": "Боевик", "uz": "Jangari", "en": "Action"}),
    (35, {"ru": "Комедия", "uz": "Komediya", "en": "Comedy"}),
    (878, {"ru": "Фантастика", "uz": "Fantastika", "en": "Sci-Fi"}),
    (53, {"ru": "Триллер", "uz": "Triller", "en": "Thriller"}),
    (18, {"ru": "Драма", "uz": "Drama", "en": "Drama"}),
    (27, {"ru": "Ужасы", "uz": "Dahshat", "en": "Horror"}),
    (9648, {"ru": "Детектив", "uz": "Detektiv", "en": "Mystery"}),
    (12, {"ru": "Приключения", "uz": "Sarguzasht", "en": "Adventure"}),
    (16, {"ru": "Мультфильм", "uz": "Multfilm", "en": "Animation"}),
    (80, {"ru": "Криминал", "uz": "Jinoyat", "en": "Crime"}),
    (10749, {"ru": "Мелодрама", "uz": "Melodrama", "en": "Romance"}),
    (14, {"ru": "Фэнтези", "uz": "Fentezi", "en": "Fantasy"}),
)

_FALLBACK_GENRE_MOVIES: dict[int, tuple[tuple[str, str, str, str], ...]] = {
    28: (("tt0468569", "The Dark Knight", "2008", "9.0"), ("tt1392190", "Mad Max: Fury Road", "2015", "8.1"), ("tt0133093", "The Matrix", "1999", "8.7")),
    35: (("tt1675434", "The Intouchables", "2011", "8.5"), ("tt0109830", "Forrest Gump", "1994", "8.8"), ("tt2278388", "The Grand Budapest Hotel", "2014", "8.1")),
    878: (("tt1375666", "Inception", "2010", "8.8"), ("tt0816692", "Interstellar", "2014", "8.7"), ("tt1160419", "Dune", "2021", "8.0")),
    53: (("tt6751668", "Parasite", "2019", "8.5"), ("tt0114369", "Se7en", "1995", "8.6"), ("tt1130884", "Shutter Island", "2010", "8.2")),
    18: (("tt0111161", "The Shawshank Redemption", "1994", "9.3"), ("tt0120689", "The Green Mile", "1999", "8.6"), ("tt2582802", "Whiplash", "2014", "8.5")),
    27: (("tt0081505", "The Shining", "1980", "8.4"), ("tt5052448", "Get Out", "2017", "7.8"), ("tt0078748", "Alien", "1979", "8.5")),
    9648: (("tt8946378", "Knives Out", "2019", "7.9"), ("tt0482571", "The Prestige", "2006", "8.5"), ("tt0443706", "Zodiac", "2007", "7.7")),
    12: (("tt0167260", "The Lord of the Rings", "2003", "9.0"), ("tt0325980", "Pirates of the Caribbean", "2003", "8.1"), ("tt0088763", "Back to the Future", "1985", "8.5")),
    16: (("tt0245429", "Spirited Away", "2001", "8.6"), ("tt4633694", "Spider-Man: Into the Spider-Verse", "2018", "8.4"), ("tt2380307", "Coco", "2017", "8.4")),
    80: (("tt0068646", "The Godfather", "1972", "9.2"), ("tt0110912", "Pulp Fiction", "1994", "8.9"), ("tt0993846", "The Wolf of Wall Street", "2013", "8.2")),
    10749: (("tt0338013", "Eternal Sunshine of the Spotless Mind", "2004", "8.3"), ("tt3783958", "La La Land", "2016", "8.0"), ("tt0120338", "Titanic", "1997", "7.9")),
    14: (("tt0120737", "The Lord of the Rings: The Fellowship of the Ring", "2001", "8.9"), ("tt0241527", "Harry Potter and the Sorcerer's Stone", "2001", "7.7"), ("tt0457430", "Pan's Labyrinth", "2006", "8.2")),
}


@dataclass(frozen=True, slots=True)
class _ExternalEnrichment:
    kp_id: str | None = None
    rating_kp: str | None = None
    rating_imdb: str | None = None
    ruwiki_title: str | None = None
    enwiki_title: str | None = None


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
        self._enrichment_cache: dict[str, tuple[float, _ExternalEnrichment]] = {}

    def _tmdb_auth(self) -> tuple[dict[str, str], dict[str, str]]:
        """Return (headers, query_params) supporting both TMDB v3 API keys and v4 Bearer JWT tokens."""
        key = self._settings.tmdb_api_key.strip()
        if not key:
            return {}, {}
        if key.startswith("eyJ") and "." in key:
            return {"Authorization": f"Bearer {key}"}, {}
        return {}, {"api_key": key}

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

        # Zero-key IMDb fallback details (optionally enriched by OMDb if configured,
        # otherwise enriched via Wikidata + Kinopoisk XML + Wikipedia)
        if summary.movie_id.startswith("tt") and self._settings.omdb_api_key.strip():
            enriched = await self._details_omdb(summary)
            if enriched is not None:
                return enriched

        year_suffix = f" {summary.year}" if summary.year else ""
        kp_query = quote(f"{summary.title}{year_suffix}".strip())
        kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={kp_query}"
        rating_kp: str | None = None
        rating_imdb: str | None = summary.rating
        description: str | None = None
        title = summary.title
        original_title = summary.original_title

        if _IMDB_ID_RE.match(summary.movie_id):
            ext = await self._fetch_external_enrichment(summary.movie_id)
            if ext.kp_id:
                kp_url = f"https://www.kinopoisk.ru/film/{ext.kp_id}/"
            if ext.rating_kp:
                rating_kp = ext.rating_kp
            if ext.rating_imdb:
                rating_imdb = ext.rating_imdb

            wiki_target = self._pick_wiki_target(ext, lang)
            if wiki_target is not None:
                wiki_title, wiki_lang = wiki_target
                localized_title, summary_text = await self._fetch_wikipedia_summary(wiki_title, wiki_lang)
                if localized_title and wiki_lang == "ru" and localized_title.casefold() != title.casefold():
                    if original_title is None:
                        original_title = title
                    title = localized_title
                if summary_text:
                    description = summary_text

        trailer_suffix = "трейлер" if lang in {"ru", "uz"} else "trailer"
        return MovieDetails(
            source=summary.source,
            movie_id=summary.movie_id,
            title=title,
            original_title=original_title,
            year=summary.year,
            rating_kp=rating_kp,
            rating_imdb=rating_imdb,
            genres=[summary.kind] if summary.kind else [],
            countries=[],
            duration_min=None,
            description=description,
            cast=summary.extra_cast,
            poster_url=summary.poster_url,
            kp_url=kp_url,
            imdb_url=f"https://www.imdb.com/title/{summary.movie_id}/" if summary.movie_id.startswith("tt") else None,
            trailer_query=f"{title}{year_suffix} {trailer_suffix}".strip(),
            is_preview_provider=(description is None and rating_kp is None),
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
        auth_headers, auth_params = self._tmdb_auth()
        params = {**auth_params, "query": query, "language": tmdb_lang}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    url,
                    headers=auth_headers,
                    params=params,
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
            item = self._tmdb_entry_to_summary(entry, default_media_type=media_type)
            if item is not None:
                items.append(item)
            if len(items) >= limit:
                break
        return items

    @staticmethod
    def _tmdb_entry_to_summary(entry: dict[str, Any], *, default_media_type: str = "movie") -> MovieSummary | None:
        media_type = str(entry.get("media_type") or default_media_type)
        mid = entry.get("id")
        title = (entry.get("title") or entry.get("name") or "").strip()
        if not mid or not title:
            return None
        orig = (entry.get("original_title") or entry.get("original_name") or "").strip() or None
        if orig == title:
            orig = None
        date_val = str(entry.get("release_date") or entry.get("first_air_date") or "")
        year = date_val[:4] if len(date_val) >= 4 else None
        vote = entry.get("vote_average")
        poster = f"https://image.tmdb.org/t/p/w500{entry['poster_path']}" if entry.get("poster_path") else None
        return MovieSummary(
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

    async def _discover_tmdb(
        self,
        *,
        lang: str,
        genre_id: int | None = None,
        page: int = 1,
        min_votes: int = 250,
        min_rating: float = 6.2,
    ) -> list[MovieSummary]:
        if not self._settings.tmdb_api_key.strip():
            return []
        tmdb_lang = {"ru": "ru-RU", "uz": "ru-RU", "en": "en-US"}.get(lang, "ru-RU")
        auth_headers, auth_params = self._tmdb_auth()
        params: dict[str, Any] = {
            **auth_params,
            "language": tmdb_lang,
            "sort_by": "popularity.desc",
            "include_adult": "false",
            "vote_count.gte": min_votes,
            "vote_average.gte": min_rating,
            "page": page,
        }
        if genre_id is not None:
            params["with_genres"] = str(genre_id)
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    "https://api.themoviedb.org/3/discover/movie",
                    headers=auth_headers,
                    params=params,
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
        except Exception as exc:
            logger.warning("TMDB discover error: %s", exc)
            return []

        items: list[MovieSummary] = []
        for entry in data.get("results") or []:
            if isinstance(entry, dict):
                item = self._tmdb_entry_to_summary(entry, default_media_type="movie")
                if item is not None:
                    items.append(item)
        return items

    @staticmethod
    def _fallback_summaries_for_genre(genre_id: int) -> list[MovieSummary]:
        rows = _FALLBACK_GENRE_MOVIES.get(genre_id, ())
        return [
            MovieSummary(
                source="imdb",
                movie_id=imdb_id,
                title=title,
                original_title=None,
                year=year,
                kind="Movie",
                rating=rating,
                poster_url=None,
            )
            for imdb_id, title, year, rating in rows
        ]

    async def get_random_movie(self, *, lang: str = "ru") -> MovieSummary:
        """Pick a random high-rated popular movie (via TMDB discover or curated fallback)."""
        if self._settings.tmdb_api_key.strip():
            page = random.randint(1, 20)
            items = await self._discover_tmdb(lang=lang, page=page, min_votes=300, min_rating=6.5)
            if not items and page != 1:
                items = await self._discover_tmdb(lang=lang, page=1, min_votes=300, min_rating=6.5)
            if items:
                return random.choice(items)

        all_fallback = [item for gid in _FALLBACK_GENRE_MOVIES for item in self._fallback_summaries_for_genre(gid)]
        return random.choice(all_fallback)

    async def get_movies_by_random_genre(
        self,
        *,
        lang: str = "ru",
        limit: int = 6,
        exclude_genre_id: int | None = None,
    ) -> tuple[str, int, list[MovieSummary]]:
        """Pick a random genre and return (localized_genre_name, genre_id, movies)."""
        candidates = [g for g in MOVIE_GENRES if g[0] != exclude_genre_id] or list(MOVIE_GENRES)
        genre_id, names = random.choice(candidates)
        genre_name = names.get(lang, names["ru"])

        items: list[MovieSummary] = []
        if self._settings.tmdb_api_key.strip():
            page = random.randint(1, 8)
            items = await self._discover_tmdb(lang=lang, genre_id=genre_id, page=page, min_votes=200, min_rating=6.2)
            if not items and page != 1:
                items = await self._discover_tmdb(lang=lang, genre_id=genre_id, page=1, min_votes=200, min_rating=6.2)

        if not items:
            items = self._fallback_summaries_for_genre(genre_id)
        else:
            random.shuffle(items)

        return genre_name, genre_id, items[:limit]

    @staticmethod
    def _parse_kp_rating_xml(xml_text: str) -> tuple[str | None, str | None]:
        """Extract formatted Kinopoisk and IMDb ratings from rating.kinopoisk.ru XML."""
        def _fmt(match: re.Match[str] | None) -> str | None:
            if not match:
                return None
            try:
                val = float(match.group(1))
            except ValueError:
                return None
            return f"{val:.1f}" if val > 0 else None

        return _fmt(_KP_RATING_RE.search(xml_text)), _fmt(_IMDB_RATING_RE.search(xml_text))

    @staticmethod
    def _pick_wiki_target(ext: _ExternalEnrichment, lang: str) -> tuple[str, str] | None:
        if lang in {"ru", "uz"} and ext.ruwiki_title:
            return ext.ruwiki_title, "ru"
        if ext.enwiki_title:
            return ext.enwiki_title, "en"
        if ext.ruwiki_title:
            return ext.ruwiki_title, "ru"
        return None

    @staticmethod
    def _extract_wiki_title(wiki_url: str | None) -> str | None:
        if not wiki_url:
            return None
        path = urlparse(wiki_url).path
        if "/wiki/" not in path:
            return None
        raw = path.split("/wiki/", 1)[1].strip("/")
        return unquote(raw) if raw else None

    async def _fetch_external_enrichment(self, imdb_id: str) -> _ExternalEnrichment:
        """Fetch Kinopoisk ID, KP/IMDb ratings, and Wikipedia titles via Wikidata + rating.kinopoisk.ru."""
        if not _IMDB_ID_RE.match(imdb_id):
            return _ExternalEnrichment()

        now = time.monotonic()
        cached = self._enrichment_cache.get(imdb_id)
        if cached is not None and cached[0] > now:
            return cached[1]

        sparql = (
            "SELECT ?kp ?ruwiki ?enwiki WHERE { "
            f'?item wdt:P345 "{imdb_id}". '
            "OPTIONAL { ?item wdt:P2603 ?kp. } "
            "OPTIONAL { ?ruwiki schema:about ?item; schema:isPartOf <https://ru.wikipedia.org/>. } "
            "OPTIONAL { ?enwiki schema:about ?item; schema:isPartOf <https://en.wikipedia.org/>. } "
            "} LIMIT 1"
        )
        headers = {"User-Agent": "TelegaBot/1.0 (https://github.com/ahmadjonr127-afk/tg-bot)"}
        kp_id: str | None = None
        ruwiki_title: str | None = None
        enwiki_title: str | None = None
        rating_kp: str | None = None
        rating_imdb: str | None = None

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(
                    "https://query.wikidata.org/sparql",
                    params={"format": "json", "query": sparql},
                    headers=headers,
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        bindings = (data.get("results") or {}).get("bindings") or []
                        if bindings:
                            row = bindings[0]
                            raw_kp = str((row.get("kp") or {}).get("value") or "").strip()
                            if raw_kp.isdigit():
                                kp_id = raw_kp
                            ruwiki_title = self._extract_wiki_title((row.get("ruwiki") or {}).get("value"))
                            enwiki_title = self._extract_wiki_title((row.get("enwiki") or {}).get("value"))

                if kp_id:
                    async with session.get(
                        f"https://rating.kinopoisk.ru/{kp_id}.xml",
                        headers=headers,
                        proxy=self._http_proxy(),
                    ) as xml_resp:
                        if xml_resp.status == 200:
                            raw_bytes = await xml_resp.read()
                            xml_text = raw_bytes.decode("cp1251", errors="ignore")
                            rating_kp, rating_imdb = self._parse_kp_rating_xml(xml_text)
        except Exception as exc:
            logger.debug("External movie enrichment skipped for %s: %s", imdb_id, exc)

        result = _ExternalEnrichment(
            kp_id=kp_id,
            rating_kp=rating_kp,
            rating_imdb=rating_imdb,
            ruwiki_title=ruwiki_title,
            enwiki_title=enwiki_title,
        )
        if len(self._enrichment_cache) >= 128:
            oldest = min(self._enrichment_cache, key=lambda k: self._enrichment_cache[k][0])
            self._enrichment_cache.pop(oldest, None)
        self._enrichment_cache[imdb_id] = (now + 600.0, result)
        return result

    async def _fetch_wikipedia_summary(self, title: str, lang_code: str) -> tuple[str | None, str | None]:
        """Fetch clean title and short plot/overview extract from Wikipedia REST API."""
        domain = "ru.wikipedia.org" if lang_code == "ru" else "en.wikipedia.org"
        url = f"https://{domain}/api/rest_v1/page/summary/{quote(title, safe='')}"
        headers = {"User-Agent": "TelegaBot/1.0 (https://github.com/ahmadjonr127-afk/tg-bot)"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(url, headers=headers, proxy=self._http_proxy()) as resp:
                    if resp.status != 200:
                        return None, None
                    data = await resp.json()
        except Exception as exc:
            logger.debug("Wikipedia summary skipped for %s (%s): %s", title, lang_code, exc)
            return None, None

        clean_title = str(data.get("title") or "").strip() or None
        if clean_title and " (" in clean_title:
            clean_title = clean_title.split(" (", 1)[0].strip() or clean_title
        extract = str(data.get("extract") or "").strip() or None
        return clean_title, extract

    async def _details_tmdb(self, summary: MovieSummary, *, lang: str) -> MovieDetails | None:
        tmdb_lang = {"ru": "ru-RU", "uz": "ru-RU", "en": "en-US"}.get(lang, "ru-RU")
        url = f"https://api.themoviedb.org/3/{summary.media_type}/{summary.movie_id}"
        auth_headers, auth_params = self._tmdb_auth()
        params = {
            **auth_params,
            "language": tmdb_lang,
            "append_to_response": "external_ids,credits",
        }
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self._timeout)) as session:
                async with session.get(
                    url,
                    headers=auth_headers,
                    params=params,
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
        tmdb_rating = f"{vote:.1f}" if isinstance(vote, (int, float)) and vote > 0 else summary.rating
        runtime = data.get("runtime")
        if not runtime and isinstance(data.get("episode_run_time"), list) and data["episode_run_time"]:
            runtime = data["episode_run_time"][0]

        cast_list = [
            str(actor.get("name")).strip()
            for actor in ((data.get("credits") or {}).get("cast") or [])[:5]
            if isinstance(actor, dict) and actor.get("name")
        ]
        cast_str = ", ".join(cast_list) if cast_list else None
        description = (data.get("overview") or "").strip() or None

        kp_query = quote(f"{title} {summary.year or ''}".strip())
        kp_url = f"https://www.kinopoisk.ru/index.php?kp_query={kp_query}"
        rating_kp: str | None = None
        rating_imdb: str | None = tmdb_rating

        if isinstance(imdb_id, str) and _IMDB_ID_RE.match(imdb_id):
            ext = await self._fetch_external_enrichment(imdb_id)
            if ext.kp_id:
                kp_url = f"https://www.kinopoisk.ru/film/{ext.kp_id}/"
            if ext.rating_kp:
                rating_kp = ext.rating_kp
            if ext.rating_imdb:
                rating_imdb = ext.rating_imdb
            if not description:
                wiki_target = self._pick_wiki_target(ext, lang)
                if wiki_target is not None:
                    wiki_title, wiki_lang = wiki_target
                    _, wiki_desc = await self._fetch_wikipedia_summary(wiki_title, wiki_lang)
                    if wiki_desc:
                        description = wiki_desc

        trailer_suffix = "трейлер" if lang in {"ru", "uz"} else "trailer"
        return MovieDetails(
            source="tmdb",
            movie_id=summary.movie_id,
            title=title,
            original_title=orig,
            year=summary.year,
            rating_kp=rating_kp,
            rating_imdb=rating_imdb,
            genres=[g["name"] for g in (data.get("genres") or []) if isinstance(g, dict) and g.get("name")],
            countries=[
                c["name"] for c in (data.get("production_countries") or []) if isinstance(c, dict) and c.get("name")
            ],
            duration_min=int(runtime) if isinstance(runtime, int) and runtime > 0 else None,
            description=description,
            cast=cast_str,
            poster_url=f"https://image.tmdb.org/t/p/w500{data['poster_path']}" if data.get("poster_path") else summary.poster_url,
            kp_url=kp_url,
            imdb_url=f"https://www.imdb.com/title/{imdb_id}/" if imdb_id else None,
            trailer_query=f"{title} {summary.year or ''} {trailer_suffix}".strip(),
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

    @staticmethod
    def _parse_kp_rating_xml(xml_text: str) -> tuple[str | None, str | None]:
        """Extract formatted Kinopoisk and IMDb ratings from rating.kinopoisk.ru XML."""
        def _fmt(match: re.Match[str] | None) -> str | None:
            if not match:
                return None
            try:
                val = float(match.group(1))
            except ValueError:
                return None
            return f"{val:.1f}" if val > 0 else None

        return _fmt(_KP_RATING_RE.search(xml_text)), _fmt(_IMDB_RATING_RE.search(xml_text))

    @staticmethod
    def _pick_wiki_target(ext: _ExternalEnrichment, lang: str) -> tuple[str, str] | None:
        if lang in {"ru", "uz"} and ext.ruwiki_title:
            return ext.ruwiki_title, "ru"
        if ext.enwiki_title:
            return ext.enwiki_title, "en"
        if ext.ruwiki_title:
            return ext.ruwiki_title, "ru"
        return None

    @staticmethod
    def _extract_wiki_title(wiki_url: str | None) -> str | None:
        if not wiki_url:
            return None
        path = urlparse(wiki_url).path
        if "/wiki/" not in path:
            return None
        raw = path.split("/wiki/", 1)[1].strip("/")
        return unquote(raw) if raw else None

    async def _fetch_external_enrichment(self, imdb_id: str) -> _ExternalEnrichment:
        """Fetch Kinopoisk ID, KP/IMDb ratings, and Wikipedia titles via Wikidata + rating.kinopoisk.ru."""
        if not _IMDB_ID_RE.match(imdb_id):
            return _ExternalEnrichment()

        now = time.monotonic()
        cached = self._enrichment_cache.get(imdb_id)
        if cached is not None and cached[0] > now:
            return cached[1]

        sparql = (
            "SELECT ?kp ?ruwiki ?enwiki WHERE { "
            f'?item wdt:P345 "{imdb_id}". '
            "OPTIONAL { ?item wdt:P2603 ?kp. } "
            "OPTIONAL { ?ruwiki schema:about ?item; schema:isPartOf <https://ru.wikipedia.org/>. } "
            "OPTIONAL { ?enwiki schema:about ?item; schema:isPartOf <https://en.wikipedia.org/>. } "
            "} LIMIT 1"
        )
        headers = {"User-Agent": "TelegaBot/1.0 (https://github.com/ahmadjonr127-afk/tg-bot)"}
        kp_id: str | None = None
        ruwiki_title: str | None = None
        enwiki_title: str | None = None
        rating_kp: str | None = None
        rating_imdb: str | None = None

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(
                    "https://query.wikidata.org/sparql",
                    params={"format": "json", "query": sparql},
                    headers=headers,
                    proxy=self._http_proxy(),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        bindings = (data.get("results") or {}).get("bindings") or []
                        if bindings:
                            row = bindings[0]
                            raw_kp = str((row.get("kp") or {}).get("value") or "").strip()
                            if raw_kp.isdigit():
                                kp_id = raw_kp
                            ruwiki_title = self._extract_wiki_title((row.get("ruwiki") or {}).get("value"))
                            enwiki_title = self._extract_wiki_title((row.get("enwiki") or {}).get("value"))

                if kp_id:
                    async with session.get(
                        f"https://rating.kinopoisk.ru/{kp_id}.xml",
                        headers=headers,
                        proxy=self._http_proxy(),
                    ) as xml_resp:
                        if xml_resp.status == 200:
                            raw_bytes = await xml_resp.read()
                            xml_text = raw_bytes.decode("cp1251", errors="ignore")
                            rating_kp, rating_imdb = self._parse_kp_rating_xml(xml_text)
        except Exception as exc:
            logger.debug("External movie enrichment skipped for %s: %s", imdb_id, exc)

        result = _ExternalEnrichment(
            kp_id=kp_id,
            rating_kp=rating_kp,
            rating_imdb=rating_imdb,
            ruwiki_title=ruwiki_title,
            enwiki_title=enwiki_title,
        )
        if len(self._enrichment_cache) >= 128:
            oldest = min(self._enrichment_cache, key=lambda k: self._enrichment_cache[k][0])
            self._enrichment_cache.pop(oldest, None)
        self._enrichment_cache[imdb_id] = (now + 600.0, result)
        return result

    async def _fetch_wikipedia_summary(self, title: str, lang_code: str) -> tuple[str | None, str | None]:
        """Fetch clean title and short plot/overview extract from Wikipedia REST API."""
        domain = "ru.wikipedia.org" if lang_code == "ru" else "en.wikipedia.org"
        url = f"https://{domain}/api/rest_v1/page/summary/{quote(title, safe='')}"
        headers = {"User-Agent": "TelegaBot/1.0 (https://github.com/ahmadjonr127-afk/tg-bot)"}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as session:
                async with session.get(url, headers=headers, proxy=self._http_proxy()) as resp:
                    if resp.status != 200:
                        return None, None
                    data = await resp.json()
        except Exception as exc:
            logger.debug("Wikipedia summary skipped for %s (%s): %s", title, lang_code, exc)
            return None, None

        clean_title = str(data.get("title") or "").strip() or None
        if clean_title and " (" in clean_title:
            clean_title = clean_title.split(" (", 1)[0].strip() or clean_title
        extract = str(data.get("extract") or "").strip() or None
        return clean_title, extract
