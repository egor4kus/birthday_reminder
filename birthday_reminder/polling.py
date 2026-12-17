"""Sequential polling: drain queued membership changes before scheduling any send."""

import asyncio
import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import (
    AiogramError,
    TelegramConflictError,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)
from aiogram.types import Update

from .admin import Admin
from .delivery import deliver_one, send_today
from .storage import Store

log = logging.getLogger(__name__)
ALLOWED = ["my_chat_member", "message", "callback_query"]


async def access(update: Update, store: Store, bot_id: int, now: float):
    event = update.my_chat_member
    if event and event.chat.type in ("group", "supergroup"):
        old, new = event.old_chat_member, event.new_chat_member
        if old.user.id != bot_id or new.user.id != bot_id:
            return
        if new.status in ("left", "kicked") or not getattr(new, "is_member", True):
            action = "leave"
        elif old.status in ("left", "kicked") and new.status in (
            "member",
            "administrator",
            "restricted",
        ):
            action = "join"
        else:
            return
        await store.membership(
            update.update_id,
            event.chat.id,
            event.chat.title or str(event.chat.id),
            action,
            event.from_user.id,
            event.date.timestamp(),
            now,
        )
    message = update.message
    if (
        message
        and message.chat.type in ("group", "supergroup")
        and (message.migrate_to_chat_id or message.migrate_from_chat_id)
    ):
        old_id = message.migrate_from_chat_id or message.chat.id
        new_id = message.migrate_to_chat_id or message.chat.id
        await store.migrate(update.update_id, old_id, new_id, now)


async def poll(bot: Bot, store: Store, config, stop: asyncio.Event, clock=None):
    clock = clock or (lambda: datetime.now(config.zone))
    admin = Admin(bot, config, store, clock)
    # Start at Telegram's oldest unconfirmed update. Never discard a queued removal.
    offset = None
    timeout = 0
    backoff = 1
    try:
        while not stop.is_set():
            admin.expire()
            try:
                updates = await bot.get_updates(
                    offset=offset,
                    timeout=timeout,
                    allowed_updates=ALLOWED,
                    request_timeout=timeout + 10,
                )
            except (TelegramConflictError, TelegramUnauthorizedError):
                raise
            except (AiogramError, OSError) as exc:
                delay = (
                    exc.retry_after if isinstance(exc, TelegramRetryAfter) else backoff
                )
                log.warning("Нет синхронизации с Telegram: %s", type(exc).__name__)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except TimeoutError:
                    pass
                backoff = min(30, backoff * 2)
                timeout = 0
                continue
            if stop.is_set():
                break
            backoff = 1
            now = clock().timestamp()
            if await store.check_continuity(now):
                log.warning("Требуется повторное подключение групп")
                try:
                    await admin.show(
                        "Связи с Telegram не было больше суток. Удалите бота из групп и добавьте заново."
                    )
                except (AiogramError, OSError):
                    log.warning("Не удалось уведомить владельца")
            if updates:
                for update in updates:
                    await access(update, store, bot.id, now)
                    try:
                        await admin.handle(update)
                    except (AiogramError, OSError) as exc:
                        log.warning("Ошибка ответа в админке: %s", type(exc).__name__)
                    # A storage error must propagate before the next getUpdates acknowledges this batch.
                    offset = update.update_id + 1
                    if stop.is_set():
                        break
                timeout = 0
            elif admin.manual_requests:
                admin.manual_requests -= 1
                result = await send_today(bot, store, clock().date())
                try:
                    await admin.show(result)
                except (AiogramError, OSError):
                    log.warning("Не удалось сообщить владельцу результат ручной отправки")
                timeout = 0
            else:
                # The previous offset has been acknowledged. After a long idle period
                # Telegram can restart numbering with a lower, random update ID.
                offset = None
                await store.synced(now)
                timeout = await deliver_one(bot, store, config.at, clock)
    finally:
        await admin.discard()
