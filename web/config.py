import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")

REMINDERS_DIR = Path(os.getenv("REMINDERS_DIR", str(PROJECT_ROOT / "reminders")))
REDIS_URL = (os.getenv("REDIS_URL") or "").strip() or None
LOG_FILE = Path(os.getenv("LOG_FILE", str(PROJECT_ROOT / ".log")))
BOT_LOG_FILE = Path(os.getenv("BOT_LOG_FILE", str(PROJECT_ROOT / "bot.log")))
BOT_RESTART_SCRIPT = os.getenv("BOT_RESTART_SCRIPT", "").strip() or None
WEB_ADMIN_TOKEN = os.getenv("WEB_ADMIN_TOKEN", "").strip() or None
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip() or None
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip() or None


def get_reminder_backend():
    try:
        from infrastructure.postgres_db import postgres_enabled
        from infrastructure.reminder_repo import PostgresReminderBackend

        if postgres_enabled():
            return PostgresReminderBackend()
    except Exception:
        pass
    if REDIS_URL:
        from infrastructure.reminder_repo import RedisReminderBackend

        return RedisReminderBackend(REDIS_URL)
    return REMINDERS_DIR
