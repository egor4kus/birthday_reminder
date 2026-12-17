"""One delivery per pass, with a fresh opportunity to process updates between sends."""

import asyncio
import math
import unicodedata

from aiogram.exceptions import (
    AiogramError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
    TelegramNotFound,
    TelegramRetryAfter,
    TelegramUnauthorizedError,
)

from .storage import Store


def display_name(name: str) -> str:
    """Keep leading emoji together, including skin tones and joined sequences."""
    prefix = []
    for i, char in enumerate(name):
        category = unicodedata.category(char)
        if char == "�" or category == "Co" or char.isspace():
            continue
        if category == "So" or char in "?？":
            prefix.append(char)
        elif category in ("Sk", "Mn", "Cf"):
            if prefix:
                prefix.append(char)
        else:
            marker = "".join(prefix).rstrip("\u200d")
            return f"{marker} {name[i:]}" if marker else name[i:]
    return "".join(prefix) or "имя не указано"


async def send_reminder(bot, chat_id, name):
    return await bot.send_message(
        chat_id,
        f"🎉 Сегодня день рождения: {display_name(name)}",
        parse_mode=None,
        request_timeout=12,
    )


async def send_today(bot, store: Store, today):
    loaded, names, chats = await store.manual_targets(today)
    if not loaded:
        return "Сначала загрузите список дней рождения."
    if not names:
        return "Сегодня именинников нет. В группы ничего не отправлено."
    if not chats:
        return "Нет подключённых групп. Добавьте меня в группу со своего аккаунта."

    sent = 0
    for index, name in enumerate(names):
        if index:
            await asyncio.sleep(3.1)
        for chat_id in chats:
            try:
                await send_reminder(bot, chat_id, name)
            except (AiogramError, OSError):
                continue
            sent += 1
    total = len(names) * len(chats)
    if sent != total:
        return f"Telegram подтвердил отправку {sent} из {total} сообщений. Проверьте группы."
    return f"Отправлено сообщений за сегодня — {sent}. Расписание не изменилось."


async def deliver_one(bot, store: Store, at, clock):
    """Return the maximum number of seconds to wait for the next Telegram update."""
    now = clock()
    if now.time() < at:
        return 20
    await store.prepare(now)
    local = clock()
    if local.date() != now.date() or local.time() < at:
        return 0
    item, delay = await store.claim(local)
    if not item:
        return min(20, math.ceil(delay))

    async def finish(state, **kwargs):
        await store.finish(item, clock().timestamp(), state, **kwargs)

    try:
        result = await send_reminder(bot, item["chat_id"], item["name"])
    except TelegramUnauthorizedError:
        raise
    except TelegramRetryAfter as exc:
        await finish(
            "pending" if item["attempts"] < 3 else "failed",
            error="429",
            retry=max(1, exc.retry_after),
        )
    except (
        TelegramForbiddenError,
        TelegramNotFound,
        TelegramMigrateToChat,
        TelegramBadRequest,
    ) as exc:
        # Do not follow a migration automatically. Only a fresh owner join grants access.
        await finish("pending", error=type(exc).__name__, blocked=True)
    except (AiogramError, OSError) as exc:
        # Telegram may have received the request even if the response was lost.
        await finish("unknown", error=type(exc).__name__)
    else:
        await finish("sent", message_id=result.message_id)
    return 0
