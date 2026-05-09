import io
import logging
from datetime import datetime
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from application import auth_use_case, log_use_case, reminder_use_case, voice_use_case
from domain import auth
from infrastructure import groq_llm, reminder_repo

logger = logging.getLogger("bot")

REMINDER_CONFIRM_SECONDS = 40


def _reminder_confirm_keyboard(reminder_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("Принять", callback_data=f"rem_accept:{reminder_id}"),
            InlineKeyboardButton("Отменить", callback_data=f"rem_cancel:{reminder_id}"),
        ],
    ])


async def _send_reminder_reply_with_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE, reply_text: str, reminder_id: str) -> None:
    config = context.bot_data["config"]
    context.bot_data.setdefault("cancelled_reminders", set())
    if update.message:
        sent = await update.message.reply_text(reply_text, reply_markup=_reminder_confirm_keyboard(reminder_id))
    else:
        sent = await update.callback_query.message.reply_text(reply_text, reply_markup=_reminder_confirm_keyboard(reminder_id))
    chat_id = sent.chat_id
    message_id = sent.message_id
    context.bot_data.setdefault("_reminder_msg_text", {})[message_id] = reply_text
    job_queue = context.application.job_queue
    if job_queue:
        job_queue.run_once(
            _job_reminder_auto_accept,
            REMINDER_CONFIRM_SECONDS,
            data={"chat_id": chat_id, "message_id": message_id, "reminder_id": reminder_id},
        )


async def _job_reminder_auto_accept(context: ContextTypes.DEFAULT_TYPE) -> None:
    data = context.job.data
    reminder_id = data.get("reminder_id")
    if reminder_id in context.bot_data.get("cancelled_reminders", set()):
        return
    if reminder_id in context.bot_data.get("confirmed_reminders", set()):
        return
    chat_id = data.get("chat_id")
    message_id = data.get("message_id")
    if chat_id is None or message_id is None:
        return
    try:
        texts = context.bot_data.get("_reminder_msg_text", {})
        text = (texts.pop(message_id, None) or "") + " (Принято)"
        await context.bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text.strip() or "(Принято)",
            reply_markup=None,
        )
    except Exception:
        pass


async def _job_check_reminders(context: ContextTypes.DEFAULT_TYPE) -> None:
    config = context.bot_data.get("config")
    groq_client = context.bot_data.get("groq_client")
    if not config or not groq_client:
        return
    backend = config.get_reminder_backend()
    if isinstance(backend, Path) and (not backend.is_dir()):
        return
    now = datetime.now()
    for rem in reminder_repo.list_reminders(backend):
        if rem.get("stopped"):
            continue
        chat_id = rem.get("chat_id")
        if chat_id is None:
            continue
        sent = rem.get("sent_stages") or []
        if len(sent) >= 4:
            continue
        trigger_at = rem.get("trigger_at")
        if not trigger_at:
            continue
        stage = reminder_use_case.reminder_stage(trigger_at, now)
        if not stage or stage in sent:
            continue
        try:
            text, reasoning = groq_llm.reminder_notification_message(
                groq_client,
                rem.get("message") or "",
                trigger_at,
                stage,
                now,
                rem.get("user_name") or "",
            )
            if reasoning:
                logger.info("reminder reasoning: %s", reasoning)
            if text:
                await context.bot.send_message(chat_id=chat_id, text=text)
            reminder_repo.update_reminder(backend, rem["id"], {"sent_stages": sent + [stage]})
        except Exception:
            logger.exception("reminder notification failed for %s", rem.get("id"))


def _log_update(update: Update):
    if not update:
        return
    u = update
    if u.message:
        msg = u.message
        chat_id = msg.chat_id if msg.chat else None
        has_voice = bool(getattr(msg, "voice", None))
        duration = getattr(msg.voice, "duration", None) if has_voice else None
        logger.info("update message chat_id=%s has_voice=%s voice_duration=%s has_text=%s",
                    chat_id, has_voice, duration, bool(getattr(msg, "text", None)))
    elif u.callback_query:
        logger.info("update callback_query data=%s", getattr(u.callback_query, "data", None))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = auth_use_case.handle_start()
    await update.message.reply_text(text)


async def aunt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    auth_use_case.handle_aunt_request(update.effective_user.id)
    await update.message.reply_text("Send password:")


async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    config = context.bot_data.get("config")
    if not config:
        await update.message.reply_text("Ошибка конфигурации.")
        return
    chat_id = update.effective_chat.id if update.effective_chat else None
    if chat_id is None:
        await update.message.reply_text("Нет активного напоминания в этом чате.")
        return
    backend = config.get_reminder_backend()
    if isinstance(backend, Path) and (not backend.is_dir()):
        await update.message.reply_text("Нет активного напоминания в этом чате.")
        return
    active = [
        r for r in reminder_repo.list_reminders(backend)
        if r.get("chat_id") == chat_id and not r.get("stopped") and len(r.get("sent_stages") or []) < 4
    ]
    if not active:
        await update.message.reply_text("Нет активного напоминания в этом чате.")
        return
    last = max(active, key=lambda r: r.get("created_at") or "")
    reminder_repo.update_reminder(backend, last["id"], {"stopped": True})
    await update.message.reply_text("Напоминание остановлено, уведомления больше не придут.")


async def check_password(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await _handle_correction_text(update, context):
        return
    config = context.bot_data["config"]
    user_id = update.effective_user.id
    ok, reply = auth_use_case.handle_check_password(user_id, update.message.text.strip(), config.PASSWORD)
    if reply:
        await update.message.reply_text(reply)
        return
    groq_client = context.bot_data.get("groq_client")
    if groq_client is None:
        await update.message.reply_text("Сервис временно недоступен.")
        return
    text = (update.message.text or "").strip()
    user_name = (update.effective_user.first_name or getattr(update.effective_user, "username", None) or "") if update.effective_user else ""
    rem, reply_text, reasoning = reminder_use_case.handle_reminder_request(
        groq_client, text, datetime.now(), config.get_reminder_backend(),
        prompt_info={"type": "text", "text": text},
        chat_id=update.message.chat_id,
        user_name=user_name,
    )
    if reasoning:
        logger.info("reminder reasoning: %s", reasoning)
    if rem:
        await _send_reminder_reply_with_confirm(update, context, reply_text, rem["id"])
    else:
        await update.message.reply_text(reply_text)


async def log_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not auth_use_case.is_logging_enabled():
        return
    if not update.message or not update.message.text:
        return
    if update.effective_chat and update.effective_chat.type != "private":
        return
    if not auth_use_case.should_log_message(update.effective_user.id):
        return
    config = context.bot_data["config"]
    log_use_case.append_message_log(
        update.effective_chat.id if update.effective_chat else None,
        update.effective_user.id,
        getattr(update.effective_user, "username", None) or "",
        update.message.text,
        config.LOG_FILE,
    )


async def _handle_correction_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    ud = context.user_data
    if ud.get("state") != "waiting_correction_text":
        return False
    correction = (update.message.text or "").strip()
    if not correction:
        return True
    last = ud.get("last_transcription") or ""
    repo = context.bot_data["voice_prompt_repo"]
    voice_use_case.save_correction(repo, last, correction)
    ud.pop("state", None)
    ud.pop("last_transcription", None)
    config = context.bot_data["config"]
    groq_client = context.bot_data.get("groq_client")
    if groq_client:
        user_name = (update.effective_user.first_name or getattr(update.effective_user, "username", None) or "") if update.effective_user else ""
        rem, reply_text, reasoning = reminder_use_case.handle_reminder_request(
            groq_client, correction, datetime.now(), config.get_reminder_backend(),
            prompt_info={"type": "voice", "transcription_bot": last, "transcription_user": correction},
            chat_id=update.message.chat_id,
            user_name=user_name,
        )
        if reasoning:
            logger.info("reminder reasoning: %s", reasoning)
        if rem:
            await _send_reminder_reply_with_confirm(update, context, reply_text, rem["id"])
            return True
    await update.message.reply_text("Записал, буду использовать для подсказок.")
    return True


async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _log_update(update)
    if not update.message or not update.message.voice:
        return
    groq_client = context.bot_data.get("groq_client")
    if groq_client is None:
        logger.warning("voice received but groq_client is None")
        await update.message.reply_text("Нет ключа GROQ в .env")
        return
    try:
        await _voice_handler_impl(update, context, groq_client)
    except Exception:
        logger.exception("voice_handler failed")
        await update.message.reply_text("Произошла ошибка, попробуй позже.")


async def _voice_handler_impl(update: Update, context: ContextTypes.DEFAULT_TYPE, groq_client):
    from infrastructure.groq_transcription import transcribe
    config = context.bot_data["config"]
    repo = context.bot_data["voice_prompt_repo"]
    ud = context.user_data
    state = ud.get("state")

    if state == "waiting_voice_again":
        duration = getattr(update.message.voice, "duration", 0) or 0
        if duration < 2:
            await update.message.reply_text("Запиши подлиннее, хотя бы 2–3 секунды.")
            return
        tg_file = await context.bot.get_file(update.message.voice.file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        logger.info("voice downloaded for rewrite flow")
        prompt = voice_use_case.get_prompt_for_transcription(repo)
        try:
            t1 = transcribe(groq_client, buf.getvalue(), prompt)
            t2 = transcribe(groq_client, buf.getvalue(), prompt)
        except Exception as e:
            logger.exception("transcribe failed in rewrite flow")
            await update.message.reply_text("Ошибка: " + str(e)[:150])
            return
        text = t1 if len(t1) >= len(t2) else t2
        if not text:
            text = t1 or t2 or "(ничего не разобрал)"
        ud.pop("state", None)
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("Норм", callback_data="ok"), InlineKeyboardButton("Перезаписать", callback_data="rewrite")],
        ])
        sent = await update.message.reply_text(text, reply_to_message_id=update.message.message_id, reply_markup=keyboard)
        ud.setdefault("transcription_by_msg", {})[sent.message_id] = text
        ud.setdefault("voice_file_id_by_msg", {})[sent.message_id] = update.message.voice.file_id
        if auth.logging_enabled and update.effective_chat and update.effective_chat.type == "private":
            log_use_case.append_message_log(
                update.effective_chat.id, update.effective_user.id,
                getattr(update.effective_user, "username", None) or "",
                text, config.LOG_FILE,
            )
        return

    duration = getattr(update.message.voice, "duration", 0) or 0
    if duration < 2:
        await update.message.reply_text("Запиши подлиннее, хотя бы 2–3 секунды — короткие фрагменты плохо распознаются.")
        return
    tg_file = await context.bot.get_file(update.message.voice.file_id)
    buf = io.BytesIO()
    await tg_file.download_to_memory(buf)
    logger.info("voice downloaded, size=%s", len(buf.getvalue()))
    prompt = voice_use_case.get_prompt_for_transcription(repo)
    try:
        text = transcribe(groq_client, buf.getvalue(), prompt)
    except Exception as e:
        err = str(e)
        logger.exception("transcribe failed")
        if "401" in err or "auth" in err.lower():
            await update.message.reply_text("Ошибка ключа GROQ. Проверь GROQ_API_KEY в .env")
        elif "429" in err or "rate" in err.lower():
            await update.message.reply_text("Лимит запросов GROQ. Подожди минуту.")
        else:
            await update.message.reply_text("Ошибка распознавания: " + err[:200] + ". Попробуй ещё раз.")
        return
    if not text:
        await update.message.reply_text("Не удалось разобрать речь. Запиши ещё раз, чуть дольше и чётче.")
        return
    logger.info("transcription ok len=%s", len(text))
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("Норм", callback_data="ok"), InlineKeyboardButton("Перезаписать", callback_data="rewrite")],
    ])
    sent = await update.message.reply_text(text, reply_to_message_id=update.message.message_id, reply_markup=keyboard)
    ud.setdefault("transcription_by_msg", {})[sent.message_id] = text
    ud.setdefault("voice_file_id_by_msg", {})[sent.message_id] = update.message.voice.file_id
    if auth.logging_enabled and update.effective_chat and update.effective_chat.type == "private":
        log_use_case.append_message_log(
            update.effective_chat.id, update.effective_user.id,
            getattr(update.effective_user, "username", None) or "",
            text, config.LOG_FILE,
        )


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    config = context.bot_data["config"]
    ud = context.user_data
    msg_id = q.message.message_id
    by_msg = ud.get("transcription_by_msg") or {}
    repo = context.bot_data["voice_prompt_repo"]

    if q.data and q.data.startswith("rem_accept:"):
        rid = q.data.replace("rem_accept:", "", 1)
        context.bot_data.setdefault("confirmed_reminders", set()).add(rid)
        try:
            await q.edit_message_text(q.message.text + "\n(Принято)", reply_markup=None)
        except Exception:
            pass
        context.bot_data.setdefault("_reminder_msg_text", {}).pop(msg_id, None)
        rem = reminder_repo.load_reminder(config.get_reminder_backend(), rid)
        if rem and rem.get("trigger_at"):
            try:
                t = datetime.fromisoformat(rem["trigger_at"].replace("Z", ""))
                if t.tzinfo:
                    t = t.replace(tzinfo=None)
                trigger_str = t.strftime("%d.%m.%Y в %H:%M")
                await q.message.reply_text(f"Уведомление придёт {trigger_str}")
            except (ValueError, TypeError):
                pass
        return
    if q.data and q.data.startswith("rem_cancel:"):
        rid = q.data.replace("rem_cancel:", "", 1)
        context.bot_data.setdefault("cancelled_reminders", set()).add(rid)
        reminder_repo.delete_reminder(config.get_reminder_backend(), rid)
        try:
            await q.edit_message_text("Напоминание отменено.", reply_markup=None)
        except Exception:
            pass
        context.bot_data.setdefault("_reminder_msg_text", {}).pop(msg_id, None)
        return

    if q.data == "ok":
        text = by_msg.pop(msg_id, None)
        voice_file_id = (ud.get("voice_file_id_by_msg") or {}).pop(msg_id, None)
        if text:
            voice_use_case.save_verified_phrase(repo, text)
        groq_client = context.bot_data.get("groq_client")
        if groq_client:
            user_name = (update.effective_user.first_name or getattr(update.effective_user, "username", None) or "") if update.effective_user else ""
            rem, reply_text, reasoning = reminder_use_case.handle_reminder_request(
                groq_client, text or "", datetime.now(), config.get_reminder_backend(),
                prompt_info={"type": "voice", "transcription_bot": text or "", "transcription_user": None},
                chat_id=q.message.chat_id,
                user_name=user_name,
            )
            if reasoning:
                logger.info("reminder reasoning: %s", reasoning)
            if rem and voice_file_id:
                try:
                    tg_file = await context.bot.get_file(voice_file_id)
                    buf = io.BytesIO()
                    await tg_file.download_to_memory(buf)
                    reminder_repo.save_reminder_voice(config.get_reminder_backend(), rem["id"], buf.getvalue())
                except Exception:
                    logger.exception("save reminder voice failed for %s", rem.get("id"))
            if rem:
                await _send_reminder_reply_with_confirm(update, context, reply_text, rem["id"])
                try:
                    await q.edit_message_text(q.message.text + "\n(Принято)", reply_markup=None)
                except Exception:
                    pass
                return
        try:
            await q.edit_message_text(q.message.text + "\n(Принято)", reply_markup=None)
        except Exception:
            pass
        return
    if q.data == "rewrite":
        ud["state"] = "waiting_voice_again"
        by_msg.pop(msg_id, None)
        await q.message.reply_text("Пришли голосовое ещё раз")
