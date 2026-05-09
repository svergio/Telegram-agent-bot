import os
from pathlib import Path

from dotenv import load_dotenv

_env_path = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_env_path)

BOT_TOKEN = os.getenv("BOT_TOKEN")
PASSWORD = os.getenv("PASSWORD")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
LOG_FILE = Path(__file__).resolve().parent.parent / ".log"
VOICE_PROMPT_FILE = Path(__file__).resolve().parent.parent / "voice_prompt.json"
REMINDERS_DIR = Path(__file__).resolve().parent.parent / "reminders"
REDIS_URL = (os.getenv("REDIS_URL") or "").strip() or None
PROMPT_MAX_CHARS = 800

if not BOT_TOKEN or not PASSWORD:
    raise SystemExit("Set BOT_TOKEN and PASSWORD in .env")


def get_reminder_backend():
    if REDIS_URL:
        from infrastructure.reminder_repo import RedisReminderBackend
        return RedisReminderBackend(REDIS_URL)
    return REMINDERS_DIR
