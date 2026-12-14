from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CachedMedia:
    """Cached Telegram file_id and metadata."""

    file_id: str
    title: str
    performer: str
    duration: int | None


@dataclass(frozen=True, slots=True)
class MediaCacheStats:
    """Summary counts of cached Telegram file_ids and active callback entries."""

    video_count: int
    video_audio_count: int
    audio_count: int
    callback_count: int
    video_note_count: int = 0


class MediaCacheService:
    """Persistent SQLite cache for Telegram media file_ids and short callback keys."""

    def __init__(self, db_path: Path, callback_ttl_seconds: int = 86400) -> None:
        self._db_path = db_path
        self._callback_ttl_seconds = callback_ttl_seconds
        self._conn: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()
        self._memory_callbacks: dict[str, tuple[float, dict[str, Any]]] = {}

    async def init(self) -> None:
        """Open SQLite connection and ensure schema exists."""
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_id_cache (
                media_kind TEXT NOT NULL,
                cache_key TEXT NOT NULL,
                file_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                performer TEXT NOT NULL DEFAULT '',
                duration INTEGER,
                created_at REAL NOT NULL,
                PRIMARY KEY (media_kind, cache_key)
            )
            """
        )
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS callback_store (
                key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        await self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_callback_expires ON callback_store (expires_at)"
        )
        await self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS lyrics_cache (
                artist_norm TEXT NOT NULL,
                title_norm TEXT NOT NULL,
                artist TEXT NOT NULL,
                title TEXT NOT NULL,
                text TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                PRIMARY KEY (artist_norm, title_norm)
            )
            """
        )
        await self._conn.commit()
        await self.purge_expired()
        logger.info("Initialized MediaCacheService at %s", self._db_path)

    async def close(self) -> None:
        """Close SQLite connection gracefully."""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    def _require_conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("MediaCacheService is not initialized. Call await media_cache.init() first.")
        return self._conn

    async def get_file_id(self, media_kind: str, cache_key: str) -> CachedMedia | None:
        """Retrieve a cached Telegram file_id by media kind and normalized key."""
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                SELECT file_id, title, performer, duration
                FROM file_id_cache
                WHERE media_kind = ? AND cache_key = ?
                """,
                (media_kind, cache_key),
            )
            row = await cursor.fetchone()
            await cursor.close()
        if row is None:
            return None
        return CachedMedia(
            file_id=row["file_id"],
            title=row["title"],
            performer=row["performer"],
            duration=row["duration"],
        )

    async def set_file_id(
        self,
        media_kind: str,
        cache_key: str,
        file_id: str,
        title: str = "",
        performer: str = "",
        duration: int | None = None,
    ) -> None:
        """Store or update a Telegram file_id in persistent SQLite cache."""
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                """
                INSERT INTO file_id_cache (media_kind, cache_key, file_id, title, performer, duration, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(media_kind, cache_key) DO UPDATE SET
                    file_id = excluded.file_id,
                    title = excluded.title,
                    performer = excluded.performer,
                    duration = excluded.duration,
                    created_at = excluded.created_at
                """,
                (media_kind, cache_key, file_id, title, performer, duration, time.time()),
            )
            await conn.commit()

    async def delete_file_id(self, media_kind: str, cache_key: str) -> None:
        """Invalidate a cached file_id entry."""
        conn = self._require_conn()
        async with self._lock:
            await conn.execute(
                "DELETE FROM file_id_cache WHERE media_kind = ? AND cache_key = ?",
                (media_kind, cache_key),
            )
            await conn.commit()

    async def save_callback_payload(
        self,
        payload: dict[str, Any],
        ttl_seconds: int | None = None,
    ) -> str:
        """Persist callback payload and return a short 10-char key safe for 64-byte callback_data."""
        ttl = ttl_seconds if ttl_seconds is not None else self._callback_ttl_seconds
        expires_at = time.time() + ttl
        key = secrets.token_hex(5)
        serialized = json.dumps(payload, ensure_ascii=False)

        self._memory_callbacks[key] = (expires_at, payload)
        if self._conn is not None:
            async with self._lock:
                await self._conn.execute(
                    """
                    INSERT OR REPLACE INTO callback_store (key, payload, expires_at)
                    VALUES (?, ?, ?)
                    """,
                    (key, serialized, expires_at),
                )
                await self._conn.commit()
        return key

    async def get_callback_payload(self, key: str) -> dict[str, Any] | None:
        """Return callback payload by short key, or None if missing or expired."""
        now = time.time()
        mem_entry = self._memory_callbacks.get(key)
        if mem_entry is not None:
            expires_at, payload = mem_entry
            if expires_at > now:
                return payload
            self._memory_callbacks.pop(key, None)

        if self._conn is None:
            return None

        async with self._lock:
            cursor = await self._conn.execute(
                "SELECT payload, expires_at FROM callback_store WHERE key = ?",
                (key,),
            )
            row = await cursor.fetchone()
            await cursor.close()
            if row is None:
                return None
            if row["expires_at"] <= now:
                await self._conn.execute("DELETE FROM callback_store WHERE key = ?", (key,))
                await self._conn.commit()
                return None

        payload = json.loads(row["payload"])
        self._memory_callbacks[key] = (row["expires_at"], payload)
        return payload

    async def purge_expired(self) -> int:
        """Delete expired callback records from both memory and SQLite."""
        now = time.time()
        expired_mem = [k for k, (exp, _) in self._memory_callbacks.items() if exp <= now]
        for k in expired_mem:
            self._memory_callbacks.pop(k, None)

        if self._conn is None:
            return len(expired_mem)

        async with self._lock:
            cursor = await self._conn.execute(
                "DELETE FROM callback_store WHERE expires_at <= ?",
                (now,),
            )
            deleted = cursor.rowcount if cursor.rowcount is not None else 0
            await cursor.close()
            await self._conn.commit()
        return max(deleted, len(expired_mem))

    async def get_stats(self) -> MediaCacheStats:
        """Return counts of cached videos, audio tracks, and active callback keys."""
        conn = self._require_conn()
        now = time.time()
        async with self._lock:
            counts: dict[str, int] = {}
            async with conn.execute(
                "SELECT media_kind, COUNT(*) AS cnt FROM file_id_cache GROUP BY media_kind"
            ) as cursor:
                async for row in cursor:
                    counts[str(row["media_kind"])] = int(row["cnt"])

            async with conn.execute(
                "SELECT COUNT(*) AS cnt FROM callback_store WHERE expires_at > ?",
                (now,),
            ) as cursor:
                cb_row = await cursor.fetchone()
                cb_count = int(cb_row["cnt"]) if cb_row else 0

        return MediaCacheStats(
            video_count=counts.get("video", 0),
            video_audio_count=counts.get("video_audio", 0),
            audio_count=counts.get("audio", 0),
            callback_count=cb_count,
            video_note_count=counts.get("video_note", 0),
        )

    async def list_recent_audio(self, *, limit: int = 10) -> list[tuple[str, CachedMedia]]:
        """Return most recently cached audio tracks as (cache_key, CachedMedia)."""
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                SELECT cache_key, file_id, title, performer, duration
                FROM file_id_cache
                WHERE media_kind = 'audio'
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (max(1, limit),),
            )
            rows = await cursor.fetchall()
            await cursor.close()
        return [
            (
                str(r["cache_key"]),
                CachedMedia(
                    file_id=str(r["file_id"]),
                    title=str(r["title"] or "Track"),
                    performer=str(r["performer"] or "Unknown Artist"),
                    duration=r["duration"],
                ),
            )
            for r in rows
        ]

    async def search_cached_audio(self, query: str, *, limit: int = 5) -> list[tuple[str, CachedMedia]]:
        """Case-insensitive Unicode search across cached Telegram audio tracks."""
        tokens = [t.casefold() for t in query.strip().split() if len(t) >= 2]
        if not tokens:
            return await self.list_recent_audio(limit=limit)

        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute(
                """
                SELECT cache_key, file_id, title, performer, duration
                FROM file_id_cache
                WHERE media_kind = 'audio'
                ORDER BY created_at DESC
                LIMIT 300
                """
            )
            rows = await cursor.fetchall()
            await cursor.close()

        matches: list[tuple[str, CachedMedia]] = []
        for r in rows:
            title = str(r["title"] or "")
            performer = str(r["performer"] or "")
            haystack = f"{performer} {title}".casefold()
            if all(tok in haystack for tok in tokens):
                matches.append(
                    (
                        str(r["cache_key"]),
                        CachedMedia(
                            file_id=str(r["file_id"]),
                            title=title or "Track",
                            performer=performer or "Unknown Artist",
                            duration=r["duration"],
                        ),
                    )
                )
                if len(matches) >= limit:
                    break
        return matches

    async def clear_file_id_cache(self) -> int:
        """Clear all stored Telegram file_ids from media cache."""
        conn = self._require_conn()
        async with self._lock:
            cursor = await conn.execute("DELETE FROM file_id_cache")
            deleted = cursor.rowcount if cursor.rowcount is not None else 0
            await cursor.close()
            await conn.commit()
        return deleted

    @staticmethod
    def _norm_lyric_part(value: str) -> str:
        return " ".join(value.casefold().split())

    async def get_cached_lyrics(self, artist: str, title: str) -> tuple[str, str, str, str] | None:
        """Return cached (artist, title, text, source) if stored in SQLite."""
        if self._conn is None:
            return None
        a_norm = self._norm_lyric_part(artist)
        t_norm = self._norm_lyric_part(title)
        if not t_norm:
            return None
        async with self._lock:
            cursor = await self._conn.execute(
                """
                SELECT artist, title, text, source
                FROM lyrics_cache
                WHERE artist_norm = ? AND title_norm = ?
                """,
                (a_norm, t_norm),
            )
            row = await cursor.fetchone()
            await cursor.close()
        if row is None:
            return None
        return str(row["artist"]), str(row["title"]), str(row["text"]), str(row["source"])

    async def set_cached_lyrics(
        self,
        *,
        artist: str,
        title: str,
        text: str,
        source: str,
    ) -> None:
        """Persist fetched lyrics in SQLite so repeat lookups are instant."""
        if self._conn is None:
            return
        a_norm = self._norm_lyric_part(artist)
        t_norm = self._norm_lyric_part(title)
        if not t_norm or not text.strip():
            return
        async with self._lock:
            await self._conn.execute(
                """
                INSERT INTO lyrics_cache (artist_norm, title_norm, artist, title, text, source, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(artist_norm, title_norm) DO UPDATE SET
                    artist = excluded.artist,
                    title = excluded.title,
                    text = excluded.text,
                    source = excluded.source,
                    created_at = excluded.created_at
                """,
                (a_norm, t_norm, artist, title, text, source, time.time()),
            )
            await self._conn.commit()

    @staticmethod
    def get_valid_snippet_path(snippet_path: str | None, ttl_seconds: int) -> Path | None:
        """Return snippet Path if it still exists on disk and has not exceeded ttl_seconds."""
        if not snippet_path:
            return None
        path = Path(snippet_path)
        try:
            stat = path.stat()
        except OSError:
            return None
        if stat.st_size <= 0 or (time.time() - stat.st_mtime) > ttl_seconds:
            return None
        return path
