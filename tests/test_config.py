import pytest

from birthday_reminder.config import Settings


@pytest.mark.parametrize(
    "name,value",
    [
        ("REMINDER_TIME", "24:00"),
        ("REMINDER_TIME", "7:30"),
        ("TIMEZONE", "Wrong/Place"),
        ("OWNER_USER_ID", "-100"),
        ("BOT_TOKEN", "invalid"),
        ("OWNER_USER_ID", ""),
    ],
)
def test_invalid_configuration(monkeypatch, name, value):
    monkeypatch.setenv("BOT_TOKEN", "123:testing")
    monkeypatch.setenv("OWNER_USER_ID", "42")
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Settings.from_env()
