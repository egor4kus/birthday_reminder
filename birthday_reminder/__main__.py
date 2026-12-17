import asyncio
import logging
import os
import signal
import sqlite3
import time

from aiogram import Bot
from aiogram.exceptions import TelegramConflictError, TelegramUnauthorizedError

from .config import Settings
from .polling import poll
from .storage import database

log = logging.getLogger(__name__)


async def serve(config):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with Bot(config.token) as bot:
        await bot.get_me(request_timeout=10)
        async with database(
            config.directory, config.owner, bot.id, time.time()
        ) as store:
            await bot.delete_webhook(drop_pending_updates=False, request_timeout=10)
            log.info("Бот запущен. Напоминания в %s (%s)", config.at, config.zone)
            await poll(bot, store, config, stop)
    log.info("Бот остановлен")


def main():
    os.umask(0o077)
    try:
        config = Settings.from_env()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # Never enable SQL or HTTP debug logs, even if LOG_LEVEL=DEBUG.
    logging.basicConfig(
        level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("birthday_reminder").setLevel(config.log_level)
    log.setLevel(config.log_level)
    try:
        asyncio.run(serve(config))
    except TelegramUnauthorizedError:
        raise SystemExit(
            "Telegram отклонил BOT_TOKEN. Проверьте токен в .env."
        ) from None
    except TelegramConflictError:
        raise SystemExit(
            "Этот токен уже используется. Оставьте одну копию бота."
        ) from None
    except (sqlite3.Error, OSError) as exc:
        raise SystemExit(
            f"Ошибка ввода-вывода ({type(exc).__name__}). Проверьте DATA_DIR и права."
        ) from None
    except Exception as exc:  # noqa: BLE001 - tracebacks may contain Telegram URLs or personal data
        raise SystemExit(
            f"Ошибка бота ({type(exc).__name__}). Проверьте настройки и связь с Telegram."
        ) from None


if __name__ == "__main__":
    main()
