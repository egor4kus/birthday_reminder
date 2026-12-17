from datetime import datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest
from aiogram import Bot

from birthday_reminder.config import Settings
from birthday_reminder.storage import database


@pytest.fixture
def config(tmp_path):
    return Settings("123:testing", 42, ZoneInfo("Europe/Simferopol"), time(8), tmp_path)


@pytest.fixture
def now(config):
    return datetime(2028, 2, 29, 8, tzinfo=config.zone)


@pytest.fixture
def bot():
    fake = AsyncMock(spec=Bot)
    fake.id = 123
    fake.send_message.return_value = SimpleNamespace(message_id=31)
    return fake


@pytest.fixture
async def store(config, now):
    async with database(config.directory, config.owner, 123, now.timestamp()) as db:
        yield db
