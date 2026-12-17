import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Update
from test_imports import workbook

from birthday_reminder.admin import Admin
from birthday_reminder.imports import MAX_SIZE, Person
from birthday_reminder.polling import access, poll
from birthday_reminder.storage import DAY, one


def user(uid):
    return {"id": uid, "is_bot": uid == 123, "first_name": "Тест"}


def membership(now, uid, actor=42, old="left", new="member"):
    return Update.model_validate(
        {
            "update_id": uid,
            "my_chat_member": {
                "chat": {"type": "supergroup", "id": -1, "title": "Группа"},
                "from": user(actor),
                "date": now,
                "old_chat_member": {"status": old, "user": user(123)},
                "new_chat_member": {"status": new, "user": user(123)},
            },
        }
    )


def admin_update(now, actor=42, chat=42, button=None, **fields):
    message = {
        "date": now,
        "message_id": 1234,
        "from": user(123 if button else actor),
        "chat": {"type": "private" if chat > 0 else "group", "id": chat},
        **fields,
    }
    if button:
        return Update.model_validate(
            {
                "update_id": 8,
                "callback_query": {
                    "id": "query",
                    "from": user(actor),
                    "message": message,
                    "data": button,
                    "chat_instance": "abc",
                },
            }
        )
    return Update.model_validate({"update_id": 8, "message": message})


def document(now, size=2000, **kwargs):
    return admin_update(
        now,
        document={
            "file_id": "id",
            "file_unique_id": "uid",
            "file_name": "example.xlsx",
            "file_size": size,
        },
        **kwargs,
    )


async def test_only_owner_in_private_chat(bot, config, store, now):
    admin = Admin(bot, config, store, lambda: now)
    for ids in ({"actor": 9, "chat": 9}, {"actor": 9}, {"chat": -1}):
        await admin.handle(admin_update(now, text="/start", **ids))
        await admin.handle(admin_update(now, button="pause", **ids))
        await admin.handle(admin_update(now, button="today", **ids))
        await admin.handle(document(now, **ids))
    assert admin.manual_requests == 0
    bot.send_message.assert_not_called()
    bot.download.assert_not_called()
    assert (await store.status("2028-02-29"))[0]["enabled"]
    await admin.handle(admin_update(now, text="/start"))
    assert "пуст" in bot.send_message.call_args.args[1]
    await admin.handle(admin_update(now, button="pause"))
    assert not (await store.status("2028-02-29"))[0]["enabled"]


async def test_manual_repeat_ignores_schedule_and_history_without_writes(
    bot, config, store, now
):
    await access(membership(now, 1), store, bot.id, now.timestamp())
    await store.replace([Person("А", 2, 29)], 0, now.timestamp())
    await store.prepare(now)
    item, _ = await store.claim(now)
    await store.finish(item, now.timestamp(), "sent", message_id=15)
    await store.set_enabled(False)
    await store.replace([Person("Б", 2, 29), Person("В", 3, 1)], 1, now.timestamp())
    changes = store.db.total_changes
    stop = asyncio.Event()
    button = admin_update(now, button="today")
    batches = [[button], [], [button], []]

    async def get_updates(**kwargs):
        if batches:
            return batches.pop(0)
        stop.set()
        return []

    bot.get_updates.side_effect = get_updates
    await poll(bot, store, config, stop, lambda: now.replace(hour=7))
    messages = [c.args for c in bot.send_message.await_args_list if c.args[0] < 0]
    assert messages == [(-1, "🎉 Сегодня день рождения: Б")] * 2
    assert store.db.total_changes == changes


async def test_private_upload_preview_match_cancel_expire_and_confirm(
    bot, config, store, now
):
    admin = Admin(bot, config, store, lambda: now)
    raw = workbook([("Майя", date(2020, 2, 29))])
    bot.download.side_effect = lambda doc, destination: destination.write(raw)
    await admin.handle(document(now, size=MAX_SIZE + 1))
    bot.download.assert_not_called()
    await admin.handle(document(now))
    await admin.upload
    apply = (
        bot.send_message.call_args.kwargs["reply_markup"]
        .inline_keyboard[0][0]
        .callback_data
    )
    assert await store.active_list() == (0, [])
    await admin.handle(admin_update(now, button=apply, actor=10))
    assert await store.active_list() == (0, [])
    await admin.handle(admin_update(now, button=apply))
    version, people = await store.active_list()
    assert version == 1 and people[0].name == "Майя"
    raw = workbook([("Мая", date(2024, 2, 29))])
    await admin.handle(document(now))
    await admin.upload
    key = f"i:{admin.draft.token}:0:"
    await admin.handle(admin_update(now, button=key + "apply"))
    assert await store.active_list() == (1, people)
    await admin.handle(admin_update(now, button=key + "cancel"))
    assert admin.draft is None
    await admin.handle(document(now))
    await admin.upload
    admin.draft.expires = 0
    await admin.handle(admin_update(now, button=f"i:{admin.draft.token}:0:new"))
    assert admin.draft is None
    await admin.handle(document(now))
    await admin.upload
    key = f"i:{admin.draft.token}:"
    await admin.handle(admin_update(now, button=key + "0:0"))
    await admin.handle(admin_update(now, button=apply))
    assert await store.active_list() == (1, people)
    await admin.handle(admin_update(now, button=key + "1:apply"))
    version, changed = await store.active_list()
    assert version == 2 and changed[0].id == people[0].id and changed[0].name == "Мая"


async def test_membership_redelivery_rejoin_and_missing_history(store, now):
    async def handle(*args, **kwargs):
        await access(membership(now, *args, **kwargs), store, 123, now.timestamp())

    async def allowed():
        return await one(store.db, "SELECT * FROM groups WHERE status='authorized'")

    await handle(1, actor=99)
    await handle(2, old="member", new="member")
    assert not await allowed()
    await handle(3)
    assert await allowed()
    await handle(4, old="member", new="left")
    await handle(3)
    assert not await allowed()
    await handle(5)
    await store.synced(now.timestamp())
    assert not await store.check_continuity(now.timestamp() + DAY - 1)
    assert await allowed()
    assert await store.check_continuity(now.timestamp() + DAY)
    await handle(6)
    assert not await allowed()


async def test_poll_drains_removal_before_send_and_commits_before_ack(
    store, now, config, bot
):
    await store.replace([Person("А", 2, 29)], 0, now.timestamp())
    stop = asyncio.Event()
    batches = [
        [membership(now, 1)],
        [membership(now, 2, old="member", new="left")],
        [],
        [membership(now, 3)],
        [],
    ]

    async def poll_step(offset, **kwargs):
        if offset is not None:
            assert await one(
                store.db,
                "SELECT 1 FROM membership_updates WHERE update_id=?",
                (offset - 1,),
            )
            assert not store.db.in_transaction
        if batches:
            bot.send_message.assert_not_called()
            return batches.pop(0)
        stop.set()
        return []

    bot.get_updates.side_effect = poll_step
    await poll(bot, store, config, stop, lambda: now)
    assert [c.kwargs["offset"] for c in bot.get_updates.await_args_list] == [
        None,
        2,
        3,
        None,
        4,
        None,
    ]
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.args[0] == -1


async def test_failed_membership_write_prevents_ack(store, now, config, bot):
    store.membership = AsyncMock(side_effect=RuntimeError("write failed"))
    bot.get_updates.return_value = [membership(now, 1)]
    with pytest.raises(RuntimeError, match="write failed"):
        await poll(bot, store, config, asyncio.Event(), lambda: now)
    bot.get_updates.assert_awaited_once()
    bot.send_message.assert_not_called()


async def test_group_migration_keeps_completed_day_and_revokes_access(store, now):
    await access(membership(now, 1), store, 123, now.timestamp())
    await store.replace([Person("А", 2, 29)], 0, now.timestamp())
    await store.prepare(now)
    item, _ = await store.claim(now)
    await store.finish(item, now.timestamp(), "sent", message_id=900)
    event = Update.model_validate(
        {
            "update_id": 2,
            "message": {
                "date": now,
                "message_id": 22,
                "chat": {"type": "group", "id": -1},
                "migrate_to_chat_id": -100001,
            },
        }
    )
    await access(event, store, 123, now.timestamp())
    assert (await one(store.db, "SELECT status FROM groups"))[0] == "unverified"
    await store.membership(
        3, -100001, "Группа", "join", 42, now.timestamp(), now.timestamp()
    )
    await store.prepare(now)
    assert (await one(store.db, "SELECT count(*) FROM daily_runs"))[0] == 1
    row = await one(store.db, "SELECT * FROM deliveries")
    assert row["chat_id"] == -100001 and row["message_id"] == 900
