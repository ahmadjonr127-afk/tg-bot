from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.database import Database
from bot.i18n import get_locale

logger = logging.getLogger(__name__)


class ActiveTaskMiddleware(BaseMiddleware):
    """Limits each user to one concurrent heavy media/movie operation without blocking Stars Shop."""

    def __init__(self, *, default_lang: str = "ru") -> None:
        self._default_lang = default_lang
        self._active_users: set[int] = set()

    @property
    def active_users(self) -> frozenset[int]:
        return frozenset(self._active_users)

    async def _get_msg_text(self, data: dict[str, Any], user_id: int) -> str:
        db: Database | None = data.get("db")
        lang = self._default_lang
        if db is not None:
            try:
                lang = await db.get_user_language(user_id, default=self._default_lang)
            except Exception:
                pass
        return get_locale(lang).already_processing

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None:
            return await handler(event, data)

        user_id: int = user.id
        if user_id in self._active_users:
            logger.info("Throttled concurrent media/movie request for user_id=%s", user_id)
            text = await self._get_msg_text(data, user_id)
            if isinstance(event, CallbackQuery):
                await event.answer(text, show_alert=False)
            elif isinstance(event, Message):
                await event.answer(text)
            return None

        self._active_users.add(user_id)
        try:
            return await handler(event, data)
        finally:
            self._active_users.discard(user_id)
