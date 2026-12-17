import os
import re
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class Settings:
    token: str = field(repr=False)
    owner: int
    zone: ZoneInfo
    at: time
    directory: Path
    log_level: str = "INFO"

    @classmethod
    def from_env(cls):
        token = os.getenv("BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,17}:[\w-]+", token, re.ASCII):
            raise ValueError("Укажите BOT_TOKEN от @BotFather.")
        owner = os.getenv("OWNER_USER_ID", "").strip()
        if not re.fullmatch(r"[1-9][0-9]{0,18}", owner) or int(owner) >= 2**63:
            raise ValueError(
                "OWNER_USER_ID должен быть положительным числовым ID Telegram."
            )
        try:
            zone = ZoneInfo(os.getenv("TIMEZONE", "Europe/Simferopol"))
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Неизвестный часовой пояс TIMEZONE.") from None
        at = os.getenv("REMINDER_TIME", "08:00")
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at, re.ASCII):
            raise ValueError("Задайте REMINDER_TIME в формате ЧЧ:ММ.")
        level = os.getenv("LOG_LEVEL", "INFO").upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError("Неверный LOG_LEVEL.")
        return cls(
            token,
            int(owner),
            zone,
            time.fromisoformat(at),
            Path(os.getenv("DATA_DIR", "data")),
            level,
        )
