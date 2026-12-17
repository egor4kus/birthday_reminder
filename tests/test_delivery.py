from datetime import datetime, timedelta

import pytest
from aiogram.exceptions import (
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.methods import SendMessage

from birthday_reminder.delivery import deliver_one, send_reminder
from birthday_reminder.imports import Person
from birthday_reminder.storage import database, one


@pytest.mark.parametrize(
    "stored,expected",
    [
        ("?Маша", "? Маша"),
        ("? Маша", "? Маша"),
        ("☀Маша", "☀ Маша"),
        ("★Маша", "★ Маша"),
        ("❤Маша", "❤ Маша"),
        ("�️ Маша", "Маша"),
        ("💚Маша", "💚 Маша"),
        ("👩🏽‍💻Маша", "👩🏽‍💻 Маша"),
        ("❤️ Маша", "❤️ Маша"),
        ("Анна-Мария", "Анна-Мария"),
    ],
)
async def test_reminder_formats_existing_names(bot, stored, expected):
    await send_reminder(bot, -1, stored)
    assert bot.send_message.call_args.args == (
        -1,
        f"🎉 Сегодня день рождения: {expected}",
    )


async def join(db, now, chat=-1, uid=1):
    await db.membership(
        uid, chat, "Пример", "join", 42, now.timestamp(), now.timestamp()
    )


async def tick(bot, db, config, now):
    return await deliver_one(bot, db, config.at, lambda: now)


async def test_launch_pause_snapshot_resume_restart_and_new_group(config, bot, now):
    async with database(config.directory, 42, 123, now.timestamp()) as db:
        await join(db, now)
        await tick(bot, db, config, now)
        assert not await one(db.db, "SELECT * FROM daily_runs")
        await db.replace(
            [Person(n, 2, 29) for n in ("А<&", "Б", "В")], 0, now.timestamp()
        )
        await tick(bot, db, config, now - timedelta(seconds=1))
        bot.send_message.assert_not_called()
        await tick(bot, db, config, now)
        bot.send_message.assert_awaited_once()
        assert bot.send_message.call_args.args == (-1, "🎉 Сегодня день рождения: А<&")
        await db.set_enabled(False)
        await db.synced(now.timestamp())
        await db.replace([Person("Г", 2, 29)], 1, now.timestamp())
    async with database(config.directory, 42, 123, now.timestamp()) as db:
        later = now + timedelta(hours=2)
        await tick(bot, db, config, later)
        assert bot.send_message.await_count == 1
        await db.set_enabled(True)
        await join(db, later, -2, 2)
        for i in range(4):
            await tick(bot, db, config, later + timedelta(seconds=4 * i))
        assert {c.args for c in bot.send_message.await_args_list} == {
            (-1, f"🎉 Сегодня день рождения: {n}") for n in ("А<&", "Б", "В")
        } | {(-2, "🎉 Сегодня день рождения: Г")}
        await db.membership(3, -1, "", "leave", 10, 0, 0)
        await join(db, later, -1, 4)
        await tick(bot, db, config, later + timedelta(minutes=5))
        assert bot.send_message.await_count == 4
        assert (
            await one(
                db.db, "SELECT count(*) FROM daily_runs WHERE completed IS NOT NULL"
            )
        )[0] == 2


async def test_completed_without_matches_leap_day_and_new_year(store, bot, config, now):
    await join(store, now)
    await store.replace([Person("А", 2, 29), Person("Б", 1, 1)], 0, now.timestamp())
    for day in ((2027, 2, 28), (2027, 3, 1), (2027, 12, 31)):
        local = datetime(*day, 10, tzinfo=config.zone)
        await tick(bot, store, config, local)
    bot.send_message.assert_not_called()
    assert (await one(store.db, "SELECT count(completed) FROM daily_runs"))[0] == 3
    await store.replace([Person("В", 12, 31), Person("Г", 1, 1)], 1, now.timestamp())
    await tick(bot, store, config, local)
    bot.send_message.assert_not_called()
    await tick(bot, store, config, local + timedelta(days=1))
    assert bot.send_message.call_args.args[1].endswith("Г")


@pytest.mark.parametrize("repeat", [False, True])
async def test_unknown_delivery_needs_explicit_decision(
    store, bot, now, config, repeat
):
    await join(store, now)
    await store.replace([Person("А", 2, 29)], 0, now.timestamp())
    bot.send_message.side_effect = TelegramNetworkError(
        SendMessage(chat_id=-1, text="x"), "timeout"
    )
    await tick(bot, store, config, now)
    later = now + timedelta(minutes=1)
    await tick(bot, store, config, later)
    assert bot.send_message.await_count == 1
    item = (await store.status("2028-02-29"))[2][0]
    assert item["state"] == "unknown"
    assert await store.resolve(item["id"], 1, later, repeat)
    assert not await store.resolve(item["id"], 1, later, repeat)
    bot.send_message.side_effect = None
    await tick(bot, store, config, later)
    assert bot.send_message.await_count == 1 + repeat
    assert (await one(store.db, "SELECT completed FROM daily_runs"))[0]


async def test_forbidden_and_rate_limit_do_not_block_other_groups(
    store, bot, now, config
):
    for i in range(1, 4):
        await join(store, now, -i, i)
    await store.replace([Person("А", 2, 29)], 0, now.timestamp())
    method = SendMessage(chat_id=-1, text="x")
    bot.send_message.side_effect = [
        TelegramRetryAfter(method, "slow", 60),
        TelegramForbiddenError(method, "denied"),
        bot.send_message.return_value,
        bot.send_message.return_value,
    ]
    for _ in range(3):
        await tick(bot, store, config, now)
    await tick(bot, store, config, now + timedelta(seconds=59))
    assert bot.send_message.await_count == 3
    await tick(bot, store, config, now + timedelta(minutes=1))
    chats = [call.args[0] for call in bot.send_message.await_args_list]
    assert len(set(chats[:3])) == 3 and chats[-1] == chats[0]
    assert (await one(store.db, "SELECT chat_id FROM groups WHERE status='blocked'"))[
        0
    ] == chats[1]


async def test_crash_during_send_and_changed_owner(config, now):
    async with database(config.directory, 42, 123, now.timestamp()) as db:
        await join(db, now)
        await db.replace([Person("А", 2, 29)], 0, now.timestamp())
        await db.prepare(now)
        await db.claim(now)
    async with database(config.directory, 51, 123, now.timestamp()) as db:
        _, groups, issues = await db.status("2028-02-29")
        assert groups[0]["status"] == "unverified"
        assert issues[0]["state"] == "unknown"
