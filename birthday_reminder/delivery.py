"""One delivery per pass, with a fresh opportunity to process updates between sends."""

import math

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
        result = await bot.send_message(
            item["chat_id"],
            f"🎉 Сегодня день рождения: {item['name']}",
            parse_mode=None,
            request_timeout=12,
        )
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
