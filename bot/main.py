from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand
from pydantic import ValidationError

from bot.config import Settings
from bot.database import Database
from bot.handlers.admin import router as admin_router
from bot.handlers.user import router as user_router
from bot.services.fragment_service import FragmentService
from bot.services.order_processor import OrderProcessor
from bot.services.ton_watcher import TonWatcher


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


async def run_bot() -> None:
    _setup_logging()
    logger = logging.getLogger("bot.main")

    try:
        settings = Settings()
    except ValidationError as exc:
        logger.error("Ошибка конфигурации .env:\n%s", exc)
        print(
            "\n[!] Не удалось загрузить настройки из файла .env.\n"
            "Скопируйте .env.example в .env и заполните хотя бы BOT_TOKEN.\n"
            f"\nДетали:\n{exc}\n",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    db = Database(settings.db_path)
    await db.connect(
        default_markup_percent=settings.default_markup_percent,
        default_min_stars=settings.min_stars,
        default_max_stars=settings.max_stars,
        default_fragment_payment_method=settings.fragment_payment_method,
    )

    fragment = FragmentService(settings, env_path=Path(".env"))
    await fragment.start()

    watcher = TonWatcher(
        receiver_address=fragment.receiver_address,
        api_provider=settings.fragment_api_provider,
        api_key=settings.fragment_api_key,
    )
    await watcher.start()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    processor = OrderProcessor(
        bot=bot,
        db=db,
        settings=settings,
        fragment=fragment,
        watcher=watcher,
    )

    dp.include_router(admin_router)
    dp.include_router(user_router)

    await bot.set_my_commands(
        [
            BotCommand(command="start", description="Главное меню"),
            BotCommand(command="buy", description="Купить Telegram Stars"),
            BotCommand(command="premium", description="Купить Telegram Premium"),
            BotCommand(command="rate", description="Текущий курс"),
            BotCommand(command="orders", description="Мои заказы"),
            BotCommand(command="help", description="Как купить"),
            BotCommand(command="admin", description="Админ-панель"),
        ]
    )

    await processor.recover_interrupted_orders()
    polling_task = asyncio.create_task(processor.run_polling_loop(), name="ton_payment_poller")
    logger.info(
        "Bot started! Wallet=%s | Receiver=%s | Admins=%s",
        fragment.wallet_address,
        fragment.receiver_address,
        settings.admin_ids,
    )

    try:
        await dp.start_polling(
            bot,
            settings=settings,
            db=db,
            fragment=fragment,
            watcher=watcher,
            processor=processor,
        )
    finally:
        polling_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await polling_task
        await bot.session.close()
        await watcher.close()
        await fragment.close()
        await db.close()


def main() -> None:
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        pass
