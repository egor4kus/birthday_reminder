import sqlite3
from io import BytesIO

import pytest

from birthday_reminder.backup import backup, restore
from birthday_reminder.imports import Person
from birthday_reminder.storage import database


async def test_backup_while_open_restore_paused(config, now):
    file = config.directory / "birthdays.sqlite3"
    result = BytesIO()
    async with database(config.directory, 42, 123, now.timestamp()) as store:
        await store.replace([Person("Тест", 1, 1)], 0, now.timestamp())
        await store.membership(
            5, -1, "Группа", "join", 42, now.timestamp(), now.timestamp()
        )
        backup(file, result)
        await store.replace([Person("Другой", 2, 1)], 1, now.timestamp())
    with pytest.raises((ValueError, sqlite3.Error)):
        restore(file, BytesIO(b"broken"))
    async with database(config.directory, 42, 123, now.timestamp()) as store:
        assert (await store.active_list())[0] == 2
    result.seek(0)
    restore(file, result)
    async with database(config.directory, 42, 123, now.timestamp()) as store:
        assert (await store.active_list())[1][0].name == "Тест"
        settings, groups, _ = await store.status("2028-02-29")
        assert not settings["enabled"] and groups[0]["status"] == "unverified"
