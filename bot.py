import asyncio
import logging
import sys
from pathlib import Path

from telegram import BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeDefault, Update
from telegram.error import Conflict, NetworkError, TimedOut
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, MessageHandler, filters
from telegram.request import HTTPXRequest

import config as config_module
from interfaces import telegram_handlers
from interfaces.message_batcher import MessageBatcher
from interfaces.turn_broker import TurnBroker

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
    cfg.require_runtime_secrets()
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

    llm = None
    llm_client = None
    try:
        from infrastructure.local_llm import make_chat_openai

        model = getattr(cfg, "DEFAULT_DECISION_MODEL", "qwen4-35b-iq2")
        llm = make_chat_openai(model, temperature=0.2, max_tokens=1200)
        llm_client = llm
        logger.info("local LLM client ready model=%s", model)
    except Exception as e:
        logger.warning("local LLM init failed: %s", e)

    from infrastructure.voice_prompt_repo import VoicePromptRepo

    voice_prompt_repo = VoicePromptRepo()
    try:
        from infrastructure.postgres_db import ensure_schema

        ensure_schema()
        logger.info("postgres schema ready")
    except Exception as e:
        logger.warning("postgres init failed: %s", e)

    async def _post_init(application: Application) -> None:
        from config import product_name

        brand = product_name()
        commands = [
            BotCommand("start", f"Запустить {brand}"),
            BotCommand("profile", "Личный кабинет и подписка"),
            BotCommand("menu", "Переключить режим работы"),
            BotCommand("terms", "Оферта и политика ПДн"),
            BotCommand("stop", "Остановить запрос и сбросить сессию"),
        ]
        try:
            await application.bot.delete_my_commands()
            await application.bot.set_my_commands(commands, scope=BotCommandScopeDefault())
            await application.bot.set_my_commands(commands, scope=BotCommandScopeAllPrivateChats())
        except (TimedOut, NetworkError) as e:
            logger.warning("bot commands sync skipped: %s", e)
        async def _recover() -> None:
            try:
                await telegram_handlers.recover_pending_turns_after_restart(application)
            except Exception:
                logger.exception("pending turn recovery failed")

        # Awaiting recovery here would block polling, so /stop could not reach a recovered turn.
        application.bot_data["_recovery_task"] = asyncio.create_task(_recover())

    def _tg_http() -> HTTPXRequest:
        # PTB uses media_write_timeout (default 20s) for sendPhoto/sendDocument.
        # That was too tight on VDS: TimedOut on retries, then the turn hung.
        return HTTPXRequest(
            connect_timeout=30.0,
            read_timeout=120.0,
            write_timeout=120.0,
            media_write_timeout=180.0,
            pool_timeout=30.0,
            connection_pool_size=8,
        )

    app = (
        Application.builder()
        .token(cfg.BOT_TOKEN)
        .request(_tg_http())
        .get_updates_request(_tg_http())
        .concurrent_updates(True)
        .post_init(_post_init)
        .build()
    )
    app.bot_data["config"] = cfg
    app.bot_data["groq_client"] = groq_client
    app.bot_data["llm"] = llm
    app.bot_data["llm_client"] = llm_client
    app.bot_data["voice_prompt_repo"] = voice_prompt_repo
    app.bot_data["message_batcher"] = MessageBatcher()
    app.bot_data["turn_broker"] = TurnBroker()

    app.add_handler(CommandHandler("start", telegram_handlers.start))
    app.add_handler(CommandHandler("menu", telegram_handlers.menu_command))
    app.add_handler(CommandHandler("profile", telegram_handlers.profile_command))
    app.add_handler(CommandHandler("terms", telegram_handlers.terms_command))
    app.add_handler(CommandHandler("aunt", telegram_handlers.aunt))
    app.add_handler(CommandHandler("stop", telegram_handlers.stop, block=False))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, telegram_handlers.text_handler), group=0)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, telegram_handlers.log_message), group=1)
    app.add_handler(MessageHandler(filters.PHOTO, telegram_handlers.photo_handler))
    app.add_handler(MessageHandler(filters.Document.ALL, telegram_handlers.document_handler))
    app.add_handler(MessageHandler(filters.VIDEO_NOTE, telegram_handlers.video_note_handler))
    app.add_handler(CallbackQueryHandler(telegram_handlers.button_callback))
    app.add_handler(MessageHandler(filters.VOICE, telegram_handlers.voice_handler))
    if app.job_queue:
        app.job_queue.run_repeating(telegram_handlers._job_check_reminders, interval=60, first=10)
    logger.info("handlers registered (text/voice/photo/document/video_note/callbacks)")

    try:
        app.run_polling(allowed_updates=Update.ALL_TYPES, bootstrap_retries=-1)
    except Conflict:
        logger.error("Conflict: another bot instance is running. Stop other instances and start only one.")
        sys.exit(1)


if __name__ == "__main__":
    main()