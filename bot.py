import logging
import sys
from pathlib import Path

from telegram import Update
from telegram.error import Conflict
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters

import config as config_module
from interfaces import telegram_handlers

LOG_DIR = Path(__file__).resolve().parent
LOG_FILE_PATH = LOG_DIR / "bot.log"


def setup_logging():
    log = logging.getLogger("bot")
    log.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    fh = logging.FileHandler(LOG_FILE_PATH, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(fmt)
    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(logging.INFO)
    ch.setFormatter(fmt)
    log.addHandler(fh)
    log.addHandler(ch)
    return log


def main():
    logger = setup_logging()
    logger.info("loading config")
    cfg = config_module
    has_groq = bool(cfg.GROQ_API_KEY)
    logger.info("BOT_TOKEN=%s GROQ=%s", bool(cfg.BOT_TOKEN), has_groq)

    groq_client = None
    if has_groq:
        import httpx
        from groq import Groq
        groq_client = Groq(api_key=cfg.GROQ_API_KEY, timeout=httpx.Timeout(90.0))
        try:
            groq_client.models.list()
            logger.info("GROQ API reachable")
        except Exception as e:
            logger.warning("GROQ API check failed: %s", e)

    from infrastructure.voice_prompt_repo import VoicePromptRepo
    voice_prompt_repo = VoicePromptRepo(cfg.VOICE_PROMPT_FILE)

    app = Application.builder().token(cfg.BOT_TOKEN).build()
    app.bot_data["config"] = cfg
    app.bot_data["groq_client"] = groq_client
    app.bot_data["voice_prompt_repo"] = voice_prompt_repo

    app.add_handler(CommandHandler("start", telegram_handlers.start))
    app.add_handler(CommandHandler("aunt", telegram_handlers.aunt))
    app.add_handler(CommandHandler("stop", telegram_handlers.stop))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, telegram_handlers.check_password), group=0)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, telegram_handlers.log_message), group=1)
    app.add_handler(CallbackQueryHandler(telegram_handlers.button_callback))
    app.add_handler(MessageHandler(filters.VOICE, telegram_handlers.voice_handler))
    if app.job_queue and groq_client:
        app.job_queue.run_repeating(telegram_handlers._job_check_reminders, interval=60, first=10)
    logger.info("handlers registered (voice=always)")

    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except Conflict:
        logger.error("Conflict: another bot instance is running. Stop other instances and start only one.")
        sys.exit(1)


if __name__ == "__main__":
    main()
