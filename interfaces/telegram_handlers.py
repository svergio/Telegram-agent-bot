from __future__ import annotations

import asyncio
import io
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from application import auth_use_case, log_use_case, mode_orchestrator, reminder_use_case, voice_use_case
from application.mode_orchestrator import (
    AgentRunOutcome,
    get_chat_max,
    get_deep_research,
    get_ui_mode,
    normalize_ui_mode,
    run_agent_turn,
    set_chat_max,
    set_deep_research,
    set_ui_mode,
)
from domain import auth
from domain.user_profile import (
    accept_tos,
    apply_referral,
    check_quota,
    consume_quota,
    ensure_ref_link_created,
    format_limits_compact,
    format_quota_badge,
    get_or_create_profile,
    has_accepted_tos,
    quota_exhausted_message,
    redeem_code,
    referral_link,
    remaining_quotas,
    tariff_label,
    toggle_debug_tools,
)
from config import (
    chat_model,
    legal_contact,
    payment_url,
    paywall_enabled,
    paywall_ref_bonus_images,
    paywall_ref_bonus_max,
    paywall_ref_bonus_smart,
    privacy_url,
    product_name,
    profile_banner_path,
    terms_url,
    tos_required,
    tos_version,
)
from telegram.constants import ParseMode
from infrastructure import note_draft_repo, reminder_repo
from infrastructure.tools_obsidian import commit_note_draft
from infrastructure.session_repo import (
    CONTEXT_MODE_1,
    CONTEXT_MODE_4,
    CONTEXT_MODE_4_MAX,
    CONTEXT_MODE_OBSIDIAN,
    append_session_turn,
    clear_session,
    format_stats_detail,
    format_stats_short,
    inject_voice_buffer_if_needed,
    push_voice_note,
    resolve_context_id,
    session_stats,
    voice_human_message_content,
)
from infrastructure.usage_tracker import (
    begin_turn,
    end_turn,
    note_tool,
    tools_from_trace,
    touch_user_state,
    update_phase,
)
from interfaces.keyboards import (
    CB_DIALOG_CLEAR,
    CB_DIALOG_STOP,
    CB_NOTE_CANCEL,
    CB_NOTE_CONFIRM,
    CB_PROFILE_BACK,
    CB_PROFILE_CTX,
    CB_PROFILE_DEBUG,
    CB_PROFILE_KEY,
    CB_PROFILE_PAY,
    CB_PROFILE_REF,
    CB_PROFILE_REF_GEN,
    CB_PROFILE_REFRESH,
    CB_PROFILE_REMS,
    CB_PROFILE_RESET,
    CB_PROFILE_TERMS,
    CB_TOS_ACCEPT,
    CB_TOS_READ,
    CB_REM_ACCEPT,
    CB_REM_CANCEL,
    CB_REM_LIST_CANCEL,
    CB_REM_LIST_REFRESH,
    CB_UI_MODE,
    CB_CLARIFY_CUSTOM,
    CB_CLARIFY_GO,
    CB_CLARIFY_OPT,
    CB_CLARIFY_SKIP,
    CB_COT_ABORT,
    CB_COT_CONTINUE,
    CB_VOICE_OK,
    CB_VOICE_REWRITE,
    clarify_questions_keyboard,
    cot_continue_keyboard,
    contexts_inline_keyboard,
    dialog_reply_keyboard,
    is_chat_max_button,
    is_chat_normal_button,
    is_deep_research_button,
    is_dialog_clear_button,
    is_dialog_stats_button,
    is_dialog_stop_button,
    is_profile_button,
    is_rem_list_button,
    mode_banner,
    mode_intro,
    mode_menu_keyboard,
    note_draft_keyboard,
    parse_mode_button,
    paywall_inline_keyboard,
    profile_inline_keyboard,
    referral_inline_keyboard,
    tos_consent_keyboard,
    reminder_confirm_keyboard,
    reminders_list_keyboard,
    reminders_reply_keyboard,
    voice_confirm_keyboard,
)
from interfaces.message_batcher import MessageBatcher
from interfaces.tg_format import is_reply_not_found, send_formatted_chunks
from interfaces.thinking_ui import ThinkingAnimator
from interfaces.turn_broker import TurnBroker

logger = logging.getLogger("bot")


class _NullAnimator:
    async def announce(self, *_a, **_k) -> None:
        return None

    async def on_step(self, *_a, **_k) -> None:
        return None

    async def start(self) -> None:
        return None

    async def stop(self, **_k) -> None:
        return None


async def _safe_send_message(
    bot: Any,
    chat_id: int,
    text: str,
    *,
    reply_to_message_id: int | None = None,
    **kwargs: Any,
) -> Any:
    try:
        return await bot.send_message(
            chat_id=chat_id,
            text=text,
            reply_to_message_id=reply_to_message_id,
            **kwargs,
        )
    except BadRequest as exc:
        if reply_to_message_id is not None and is_reply_not_found(exc):
            logger.info("reply target missing chat_id=%s; retry without reply_to", chat_id)
            return await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_to_message_id=None,
                **kwargs,
            )
        raise


def _friendly_media_error(exc: BaseException) -> str:
    msg = str(exc or "").strip()
    low = msg.lower()
    if "too long" in low or "longform" in low:
        return "Не удалось разобрать длинное аудио. Попробуй короче или ещё раз."
    if "не удалось разобрать речь" in low or "не удалось распознать" in low:
        return msg[:220] if msg else "Не удалось разобрать речь. Запиши ещё раз."
    if msg and len(msg) < 160 and not any(x in low for x in ("traceback", "runtimeerror", "valueerror")):
        return f"Не удалось разобрать медиа: {msg}"
    return "Не удалось разобрать медиа. Попробуй ещё раз."

REMINDER_CONFIRM_SECONDS = 40
PHOTO_PROMPT = (
    "Опиши изображение для пользователя Telegram: что на фото, текст если есть, "
    "контекст. По-русски, без markdown-заголовков."
)
VIDEO_NOTE_PROMPT = (
    "Это посекундные кадры Telegram-кружка. Для КАЖДОЙ секунды опиши отдельно: "
    "что в кадре, жесты рук/лица, движение камеры, весь читаемый текст на экране дословно. "
    "Формат только: t=0s: … / t=1s: … По-русски. Речь не выдумывай."
)


def _media_useful(transcript: str, visual: str) -> bool:
    tr = (transcript or "").strip()
    vis = (visual or "").strip()
    if tr and not tr.startswith("(STT") and "ошибка" not in tr.lower()[:40]:
        return True
    if len(vis) >= 40 and "пусто" not in vis.lower()[:30]:
        return True
    return False


def _wrap_media_task_for_agent(
    *,
    kind: str,
    user_text: str = "",
    transcript: str = "",
    visual: str = "",
) -> str:
    """Media analysis is internal; agent must answer the user, not dump the parse."""
    blocks: list[str] = [
        "Пользователь прислал медиа в Telegram.",
        f"Тип: {kind}.",
    ]
    q = (user_text or "").strip()
    if q:
        blocks.append(f"Вопрос/подпись пользователя (на это и отвечай):\n{q}")
    else:
        blocks.append(
            "Отдельного текста нет — кружок/фото само по себе. Ответь коротко по сути, "
            "без разбора сцены и без опросника."
        )
    secret: list[str] = []
    if (transcript or "").strip():
        secret.append(f"Речь (STT):\n{transcript.strip()}")
    if (visual or "").strip():
        secret.append(f"Картинка/кадры (служебно):\n{visual.strip()}")
    if secret:
        blocks.append(
            "Служебный разбор (ТОЛЬКО для тебя, никогда не копируй и не пересказывай пользователю):\n"
            + "\n\n".join(secret)
        )
    blocks.append(
        "Правила ответа пользователю:\n"
        "- Ответь как человек в чате: по вопросу и по сути медиа.\n"
        "- Запрещено: «судя по описанию/кадрам», t=0s/t=1s, посекундный/покадровый отчёт, "
        "«на видео крупным планом», списки «действия в кадре».\n"
        "- Не раскрывай VL/STT/ffmpeg и служебные теги.\n"
        "- Если есть вопрос — сразу ответ с опорой на медиа, без вступления-описания ролика."
    )
    return "\n\n".join(blocks)


def _attach_pending_media_to_text(ud: dict, text: str) -> str:
    pending = ud.pop("pending_media_task", None)
    if not isinstance(pending, dict):
        return text
    kind = str(pending.get("kind") or "медиа")
    return _wrap_media_task_for_agent(
        kind=kind,
        user_text=text,
        transcript=str(pending.get("transcript") or ""),
        visual=str(pending.get("visual") or ""),
    )


def _merge_followup_into_task(prev_task: str, followup: str) -> str:
    fu = (followup or "").strip()
    if not fu:
        return prev_task
    return (
        f"{prev_task}\n\n"
        "---\n"
        "Пользователь дописал, пока шло размышление. Учти ВСЕ сообщения вместе; "
        "если новое противоречит старому — приоритет у нового:\n"
        f"{fu}"
    )


def _short_voice(text: str, limit: int = 120) -> str:
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    return t[: limit - 1] + "…"


def _batcher(context: ContextTypes.DEFAULT_TYPE) -> MessageBatcher:
    b = context.bot_data.get("message_batcher")
    if b is None:
        b = MessageBatcher()
        context.bot_data["message_batcher"] = b
    return b


def _broker(context: ContextTypes.DEFAULT_TYPE) -> TurnBroker:
    b = context.bot_data.get("turn_broker")
    if b is None:
        b = TurnBroker()
        context.bot_data["turn_broker"] = b
    return b


def _clear_stuck_turn(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Drop stale generating/followup/live locks after crash or user reset."""
    try:
        _batcher(context).end(int(user_id))
    except Exception:
        pass
    try:
        from infrastructure.redis_client import get_redis

        r = get_redis()
        if r is not None:
            uid = int(user_id)
            r.delete(
                f"bot:gen:{uid}",
                f"bot:followup:{uid}",
                "bot:turn:active",
                "bot:live",
            )
    except Exception:
        pass
    try:
        from infrastructure.usage_tracker import live_path

        path = live_path(_data_dir(context))
        if path.is_file():
            path.unlink()
    except Exception:
        pass


def _data_dir(context: ContextTypes.DEFAULT_TYPE) -> Path | None:
    cfg = context.bot_data.get("config")
    if cfg is None:
        return None
    root = getattr(cfg, "PROJECT_ROOT", None)
    return Path(root) / "data" if root else None


def _username_of(update: Update) -> str:
    user = update.effective_user
    if user is None:
        return ""
    return getattr(user, "username", None) or ""


def _parse_llm_round(detail: Any) -> int | None:
    if not isinstance(detail, str):
        return None
    if not detail.startswith("llm_round="):
        return None
    try:
        return int(detail.split("=", 1)[1])
    except (TypeError, ValueError):
        return None


def _touch_user(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    ui_mode: int | None = None,
    chat_max: bool | None = None,
    deep_research: bool | None = None,
    action: str = "seen",
    active_context_id: str | None = None,
) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if user is None:
        return
    if deep_research is None and context.user_data is not None:
        deep_research = get_deep_research(context.user_data)
    touch_user_state(
        user_id=user.id,
        chat_id=chat.id if chat else None,
        username=_username_of(update),
        ui_mode=ui_mode,
        chat_max=chat_max,
        deep_research=deep_research,
        active_context_id=active_context_id,
        action=action,
        data_dir=_data_dir(context),
    )


def _drafts_dir(context: ContextTypes.DEFAULT_TYPE) -> Path | None:
    d = _data_dir(context)
    return d / "note_drafts" if d else None


def _obsidian_unlocked(user_id: int) -> bool:
    if auth.can_access_ui_mode(user_id, 2):
        return True
    try:
        return bool(get_or_create_profile(user_id).get("obsidian_unlocked"))
    except Exception:
        return False


def _quota_kind_for_turn(ui_mode: int, chat_max: bool) -> str | None:
    if int(ui_mode) == 4:
        return "max_chat" if chat_max else "smart_chat"
    return None


def _persist_voice_transcript(
    user_id: int,
    ui_mode: int,
    text: str,
    *,
    chat_max: bool,
    data_dir: Path | None,
    user_data: dict,
) -> int:
    n = push_voice_note(user_data, text)
    if n <= 0:
        return 0
    try:
        from langchain_core.messages import HumanMessage

        ctx_id = resolve_context_id(ui_mode, chat_max=bool(chat_max) and ui_mode == 4)
        append_session_turn(
            user_id,
            ctx_id,
            [HumanMessage(content=voice_human_message_content(n, text))],
            data_dir=data_dir,
            meta={"source": "voice_buffer", "voice_index": n},
        )
    except Exception:
        logger.exception("failed to persist voice buffer turn")
    return n


def _html_escape(text: str) -> str:
    return (
        (text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def _pre_tree(rows: list[tuple[str, str]]) -> str:
    lines: list[str] = []
    for i, (label, value) in enumerate(rows):
        branch = "└" if i == len(rows) - 1 else "├"
        lines.append(f"{branch} {_html_escape(label):<10} {_html_escape(value)}")
    return "<blockquote><pre>" + "\n".join(lines) + "</pre></blockquote>"


def _bot_username(context: ContextTypes.DEFAULT_TYPE) -> str:
    try:
        me = getattr(context.bot, "username", None)
        return (me or "").strip() or "BOT"
    except Exception:
        return "BOT"


def _memory_line(stats: dict[str, Any]) -> str:
    if stats.get("empty"):
        return "0% (пусто)"
    pct = int(stats.get("pct") or 0)
    chars = int(stats.get("chars") or 0)
    if chars >= 1000:
        size = f"{chars / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    elif chars:
        size = str(chars)
    else:
        size = "мало"
    return f"{pct}% · {size}"


def _quota_line(profile: dict[str, Any], kind: str, *, unit: str = "доступно") -> str:
    q = remaining_quotas(profile).get(kind) or {}
    left = q.get("left")
    limit = q.get("limit")
    if limit is None:
        return f"∞ {unit}"
    return f"{left} из {limit} {unit}"


def _active_reminders_count(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> int:
    config = context.bot_data.get("config")
    backend = config.get_reminder_backend() if config else None
    if backend is None:
        return 0
    try:
        return len(reminder_use_case.list_user_reminders(backend, user_id, active_only=True))
    except Exception:
        return 0


def _build_profile_card(
    user_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    display_name: str = "",
) -> tuple[str, Any]:
    data_dir = _data_dir(context)
    rem_count = _active_reminders_count(user_id, context)
    prof = get_or_create_profile(user_id, "")
    name = (display_name or prof.get("username") or f"id{user_id}").strip()
    brand = product_name()
    plan = tariff_label(prof)
    s_chat = session_stats(user_id, CONTEXT_MODE_4, data_dir=data_dir)
    s_max = session_stats(user_id, CONTEXT_MODE_4_MAX, data_dir=data_dir)
    s_obs = session_stats(user_id, CONTEXT_MODE_OBSIDIAN, data_dir=data_dir)
    text = "\n".join(
        [
            f"<b>{_html_escape(brand.upper())} — ЛИЧНЫЙ КАБИНЕТ</b>",
            f"<i>Персональный ИИ: ищет, пишет и проверяет код, рисует и помогает с заметками.</i>",
            "",
            "<b>Профиль</b>",
            _pre_tree(
                [
                    ("Имя", name),
                    ("ID", str(user_id)),
                    ("Статус", "Активен"),
                ]
            ),
            "",
            "<b>Тариф</b>",
            _pre_tree(
                [
                    ("План", plan),
                    ("Умный чат", _quota_line(prof, "smart_chat")),
                    ("Режим MAX", _quota_line(prof, "max_chat")),
                    ("Арт / ИИ", _quota_line(prof, "images", unit="генераций")),
                    ("Таймеры", _quota_line(prof, "reminders", unit="активных")),
                ]
            ),
            "",
            "<b>Память диалогов</b>",
            _pre_tree(
                [
                    ("Умный чат", _memory_line(s_chat)),
                    ("Режим MAX", _memory_line(s_max)),
                    ("Заметки", _memory_line(s_obs)),
                ]
            ),
            "",
            f"<i>Управляйте подпиской и инструментами кнопками ниже · напоминаний: {rem_count}</i>",
        ]
    )
    show_debug = bool(prof.get("obsidian_unlocked") or prof.get("is_vip"))
    markup = profile_inline_keyboard(
        show_debug=show_debug,
        debug_on=bool(prof.get("debug_tools_enabled")),
        rem_count=rem_count,
        tariff_short=tariff_label(prof, short=True),
        limits_compact=format_limits_compact(prof),
        is_vip=bool(prof.get("is_vip")) or not paywall_enabled(),
        show_paywall=paywall_enabled(),
    )
    return text, markup


def _tos_summary_html() -> str:
    brand = _html_escape(product_name())
    ver = _html_escape(tos_version())
    contact = _html_escape(legal_contact() or "через Оператора экземпляра")
    t_url = terms_url().strip()
    p_url = privacy_url().strip()
    lines = [
        f"<b>{brand} — условия (v{ver})</b>",
        "<i>Публичная оферта и политика ПДн. Ответы ИИ справочные, не профконсультация. MAX — 18+.</i>",
        "",
        "• дневные квоты Free / безлимит VIP",
        "• партнёрский буст к лимитам (не денежный)",
        "• запрет противоправного использования",
        "• обработка user_id, сообщений, медиа, квот",
        "",
        f"Контакт Оператора: {contact}",
    ]
    if t_url:
        lines.append(f'Оферта: <a href="{_html_escape(t_url)}">{_html_escape(t_url)}</a>')
    if p_url:
        lines.append(f'ПДн: <a href="{_html_escape(p_url)}">{_html_escape(p_url)}</a>')
    else:
        lines.append("Полный текст: TERMS.md / PRIVACY.md у Оператора.")
    return "\n".join(lines)


def _build_tos_screen(user_id: int) -> tuple[str, Any]:
    prof = get_or_create_profile(int(user_id))
    status = "не принято"
    if prof.get("tos_accepted_at") and str(prof.get("tos_version") or "") == tos_version():
        status = f"принято {_html_escape(str(prof.get('tos_accepted_at')))} (v{_html_escape(tos_version())})"
    elif prof.get("tos_accepted_at"):
        status = (
            f"устарело (было v{_html_escape(str(prof.get('tos_version') or '—'))}, "
            f"нужна v{_html_escape(tos_version())})"
        )
    text = (
        f"{_tos_summary_html()}\n\n"
        f"<b>Статус согласия:</b> {status}\n\n"
        "<i>Чтобы пользоваться ботом, примите условия оферты и политики ПДн.</i>"
    )
    return text, tos_consent_keyboard(terms_url=terms_url(), privacy_url=privacy_url())


async def _send_tos_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message: Any = None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_tos_screen(user.id)
    if edit_message is not None:
        try:
            await edit_message.edit_text(text, reply_markup=markup, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
            return
        except Exception:
            pass
    chat = update.effective_chat
    if chat:
        await context.bot.send_message(
            chat_id=chat.id,
            text=text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def _require_tos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Return True if the user is blocked pending ToS acceptance."""
    if not tos_required():
        return False
    user = update.effective_user
    if not user:
        return True
    if has_accepted_tos(user.id):
        return False
    await _send_tos_screen(update, context)
    return True


def _build_paywall_screen(user_id: int) -> tuple[str, Any]:
    brand = product_name()
    prof = get_or_create_profile(user_id)
    plan = tariff_label(prof)
    text = "\n".join(
        [
            f"<b>{_html_escape(brand.upper())} — ПОДПИСКА</b>",
            f"<i>Текущий план: {_html_escape(plan)}. Откройте полный доступ без дневных лимитов.</i>",
            "",
            "<b>Что даёт Adamat PRO / VIP</b>",
            _pre_tree(
                [
                    ("Чат", "Безлимит + глубокий поиск"),
                    ("MAX", "Без фильтров · арт · код"),
                    ("Разведка", "Поиск по открытым источникам в MAX"),
                    ("Заметки", "Поиск и черновики без возни"),
                ]
            ),
            "",
            "<i>Оформите подписку или активируйте промокод / лицензию. Лимиты Free можно поднять через партнёрку.</i>",
        ]
    )
    return text, paywall_inline_keyboard(payment_url=payment_url())


def _build_referral_screen(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> tuple[str, Any]:
    brand = product_name()
    prof = get_or_create_profile(user_id)
    refs = list(prof.get("referrals") or [])
    n = len(refs)
    boost_smart = n * paywall_ref_bonus_smart()
    boost_max = n * paywall_ref_bonus_max()
    boost_img = n * paywall_ref_bonus_images()
    link_created = bool(prof.get("ref_link_created"))
    ref = referral_link(user_id, _bot_username(context)) if link_created else ""
    blocks = [
        f"<b>ПАРТНЁРСКАЯ ПРОГРАММА {_html_escape(brand.upper())}</b>",
        "<i>Приглашайте друзей и коллег — получайте постоянный ежедневный буст к лимитам за каждого активного пользователя.</i>",
        "",
        "<b>Бонус за каждого друга</b>",
        _pre_tree(
            [
                ("Умный чат", f"+{paywall_ref_bonus_smart()} запроса / день"),
                ("Режим MAX", f"+{paywall_ref_bonus_max()} запрос / день"),
                ("Генерации", f"+{paywall_ref_bonus_images()} арта / день"),
            ]
        ),
        "",
        "<b>Ваша статистика</b>",
        _pre_tree(
            [
                ("Приглашено", f"{n} чел."),
                ("Ваш буст", f"+{boost_smart} / +{boost_max} / +{boost_img} в сутки"),
            ]
        ),
    ]
    if link_created and ref:
        blocks.extend(
            [
                "",
                "<b>Ваша ссылка</b>",
                f"<code>{_html_escape(ref)}</code>",
            ]
        )
    else:
        blocks.extend(["", "<i>Сгенерируйте персональную ссылку кнопкой ниже.</i>"])
    return "\n".join(blocks), referral_inline_keyboard(ref_link=ref, link_created=link_created)


def _build_contexts_screen(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> tuple[str, Any]:
    data_dir = _data_dir(context)
    ctx_labels = [
        (CONTEXT_MODE_1, "Напоминания"),
        (CONTEXT_MODE_OBSIDIAN, "Заметки"),
        (CONTEXT_MODE_4, "Умный чат"),
        (CONTEXT_MODE_4_MAX, "MAX"),
    ]
    rows: list[tuple[str, str]] = []
    reset_contexts: list[tuple[str, str]] = []
    for ctx_id, title in ctx_labels:
        stats = session_stats(user_id, ctx_id, data_dir=data_dir)
        line = _memory_line(stats)
        chars = int(stats.get("chars") or 0)
        budget = int(stats.get("budget_chars") or 0)
        if budget:
            line = f"{line} · {chars}/{budget}"
        rows.append((title, line))
        if not stats.get("empty"):
            pct = int(stats.get("pct") or 0)
            reset_contexts.append((ctx_id, f"{title} ({pct}%)"))
    text = "\n".join(
        [
            f"<b>{_html_escape(product_name().upper())} — ПАМЯТЬ ДИАЛОГОВ</b>",
            "<i>У каждого режима своя история. Очистка сбрасывает только выбранный режим.</i>",
            "",
            "<b>Заполненность</b>",
            _pre_tree(rows),
        ]
    )
    return text, contexts_inline_keyboard(reset_contexts)


async def _edit_or_send_html(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    markup: Any,
    *,
    edit_message=None,
) -> None:
    if edit_message is not None:
        try:
            await edit_message.edit_text(
                text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
            return
        except Exception:
            pass
    chat = update.effective_chat
    banner = profile_banner_path()
    path = Path(banner) if banner else None
    if path and not path.is_absolute():
        root = _data_dir(context)
        if root:
            path = root.parent / path
    if path and path.is_file() and edit_message is None:
        try:
            with path.open("rb") as fh:
                if update.message:
                    await update.message.reply_photo(
                        photo=fh,
                        caption=text,
                        reply_markup=markup,
                        parse_mode=ParseMode.HTML,
                    )
                    return
                if chat:
                    await context.bot.send_photo(
                        chat_id=chat.id,
                        photo=fh,
                        caption=text,
                        reply_markup=markup,
                        parse_mode=ParseMode.HTML,
                    )
                    return
        except Exception:
            logger.exception("failed to send profile banner")
    if update.message:
        await update.message.reply_text(
            text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    elif chat:
        await context.bot.send_message(
            chat_id=chat.id,
            text=text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )


async def _send_profile_card(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    display = (user.full_name or user.username or "").strip()
    text, markup = _build_profile_card(user.id, context, display_name=display)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_paywall_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
    user_id: int | None = None,
) -> None:
    uid = user_id or (update.effective_user.id if update.effective_user else 0)
    if not uid:
        return
    text, markup = _build_paywall_screen(uid)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_referral_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_referral_screen(user.id, context)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_contexts_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_contexts_screen(user.id, context)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_reminder_reply_with_confirm(
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    reply_text: str,
    reminder_id: str,
    *,
    reply_to_message_id: int | None = None,
) -> None:
    context.bot_data.setdefault("cancelled_reminders", set())
    sent = await _safe_send_message(
        context.bot,
        chat_id,
        reply_text,
        reply_markup=reminder_confirm_keyboard(reminder_id),
        reply_to_message_id=reply_to_message_id,
    )
    context.bot_data.setdefault("_reminder_msg_text", {})[sent.message_id] = reply_text
    job_queue = context.application.job_queue
    if job_queue:
        job_queue.run_once(
            _job_reminder_auto_accept,
            REMINDER_CONFIRM_SECONDS,
            data={"chat_id": sent.chat_id, "message_id": sent.message_id, "reminder_id": reminder_id},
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
    if not config:
        return
    llm_client = context.bot_data.get("llm_client")
    groq_client = context.bot_data.get("groq_client")
    backend = config.get_reminder_backend()
    if isinstance(backend, Path) and (not backend.is_dir()):
        return
    now = datetime.now()
    for rem in reminder_repo.list_reminders(backend):
        if rem.get("stopped"):
            continue
        if reminder_use_case.notifications_complete(rem):
            continue
        chat_id = rem.get("chat_id")
        if chat_id is None:
            continue
        sent = rem.get("sent_stages") or []
        stage = reminder_use_case.due_stage(rem, now)
        if not stage or stage in sent:
            continue
        try:
            text, reasoning = reminder_use_case.generate_notification_message(
                rem,
                stage,
                now,
                llm_client=llm_client,
                groq_client=groq_client,
            )
            if reasoning:
                logger.info("reminder reasoning: %s", reasoning)
            if text:
                await context.bot.send_message(chat_id=chat_id, text=text)
            reminder_repo.update_reminder(backend, rem["id"], {"sent_stages": sent + [stage]})
        except Exception:
            logger.exception("reminder notification failed for %s", rem.get("id"))


def _log_update(update: Update) -> None:
    if not update:
        return
    if update.message:
        msg = update.message
        chat_id = msg.chat_id if msg.chat else None
        has_voice = bool(getattr(msg, "voice", None))
        duration = getattr(msg.voice, "duration", None) if has_voice else None
        logger.info(
            "update message chat_id=%s has_voice=%s voice_duration=%s has_text=%s",
            chat_id,
            has_voice,
            duration,
            bool(getattr(msg, "text", None)),
        )
    elif update.callback_query:
        logger.info("update callback_query data=%s", getattr(update.callback_query, "data", None))


def _mode_badges(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> dict[int, str]:
    data_dir = _data_dir(context)
    s1 = format_stats_short(session_stats(user_id, CONTEXT_MODE_1, data_dir=data_dir))
    sobs = format_stats_short(session_stats(user_id, CONTEXT_MODE_OBSIDIAN, data_dir=data_dir))
    s4 = format_stats_short(session_stats(user_id, CONTEXT_MODE_4, data_dir=data_dir))
    return {1: s1, 2: sobs, 3: sobs, 4: s4}


def _dialog_keyboard_for(user_id: int, ui_mode: int, context: ContextTypes.DEFAULT_TYPE):
    data_dir = _data_dir(context)
    chat_max = get_chat_max(context.user_data) if ui_mode == 4 else False
    try:
        ctx_id = resolve_context_id(ui_mode, chat_max=chat_max)
    except ValueError:
        ctx_id = CONTEXT_MODE_4_MAX if chat_max else CONTEXT_MODE_4
    stats = session_stats(user_id, ctx_id, data_dir=data_dir)
    short = format_stats_short(stats)
    pct = int(stats.get("pct") or 0)
    stats_badge = f"{short} · {pct}%" if short else ""
    prof = get_or_create_profile(user_id)
    return dialog_reply_keyboard(
        clear_badge=short,
        stats_badge=stats_badge,
        chat_max=chat_max,
        show_max_toggle=(ui_mode == 4),
        deep_research=get_deep_research(context.user_data),
        show_deep_research=(ui_mode == 4),
        smart_quota=format_quota_badge(prof, "smart_chat"),
        max_quota=format_quota_badge(prof, "max_chat"),
        tariff_short=tariff_label(prof, short=True),
    )


def _reminders_keyboard_for(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    data_dir = _data_dir(context)
    stats = session_stats(user_id, CONTEXT_MODE_1, data_dir=data_dir)
    short = format_stats_short(stats)
    prof = get_or_create_profile(user_id)
    return reminders_reply_keyboard(
        clear_badge=short,
        rem_quota=format_quota_badge(prof, "reminders"),
    )


def _mode_reply_markup_for(user_id: int, ui_mode: int, context: ContextTypes.DEFAULT_TYPE):
    if ui_mode == 1:
        return _reminders_keyboard_for(user_id, context)
    if ui_mode in (2, 4):
        return _dialog_keyboard_for(user_id, ui_mode, context)
    return _mode_menu_for(user_id, context)


def _mode_menu_for(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    prof = get_or_create_profile(user_id)
    return mode_menu_keyboard(
        badges=_mode_badges(user_id, context),
        quota_badges={
            "reminders": format_quota_badge(prof, "reminders"),
            "smart_chat": format_quota_badge(prof, "smart_chat"),
            "max_chat": format_quota_badge(prof, "max_chat"),
        },
        tariff_short=tariff_label(prof, short=True),
        obsidian_unlocked=_obsidian_unlocked(user_id),
    )


def _reply_keyboard_for_user(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    """Current bottom ReplyKeyboard from profile + active ui_mode."""
    ui = get_ui_mode(context.user_data)
    if ui is None:
        return _mode_menu_for(user_id, context)
    return _mode_reply_markup_for(user_id, ui, context)


async def _sync_reply_keyboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    user_id: int | None = None,
) -> None:
    """Push updated ReplyKeyboard (Telegram cannot edit it in-place)."""
    uid = user_id or (update.effective_user.id if update.effective_user else 0)
    chat = update.effective_chat
    if not uid or not chat:
        return
    kb = _reply_keyboard_for_user(uid, context)
    try:
        sent = await context.bot.send_message(
            chat_id=chat.id,
            text="\u2060",
            reply_markup=kb,
        )
        try:
            await context.bot.delete_message(chat_id=chat.id, message_id=sent.message_id)
        except Exception:
            pass
    except Exception:
        logger.exception("failed to sync reply keyboard")


def _format_trigger_short(trigger_at: str | None) -> str:
    if not trigger_at:
        return "?"
    try:
        t = datetime.fromisoformat(str(trigger_at).replace("Z", ""))
        if t.tzinfo:
            t = t.replace(tzinfo=None)
        return t.strftime("%d.%m %H:%M")
    except (ValueError, TypeError):
        return str(trigger_at)[:16]


def _reminder_list_label(rem: dict) -> str:
    when = _format_trigger_short(rem.get("trigger_at"))
    msg = (rem.get("message") or "").strip() or rem.get("id") or "?"
    return f"{when} — {msg}"


def _build_reminders_list_payload(backend, user_id: int) -> tuple[str, list[dict]]:
    rows = reminder_use_case.list_user_reminders(backend, user_id, active_only=True)
    items: list[dict] = []
    lines = [f"Активные ({len(rows)}):"]
    if not rows:
        lines.append("Пусто.")
        return "\n".join(lines), items
    for i, rem in enumerate(rows, start=1):
        rid = str(rem.get("id") or "")
        label = _reminder_list_label(rem)
        lines.append(f"{i}. {label}")
        items.append({"id": rid, "label": label})
    return "\n".join(lines), items


def _record_ui_reminder_cancel(user_id: int, rem: dict | None, reminder_id: str, *, data_dir: Path | None) -> None:
    msg = (rem or {}).get("message") or ""
    when = (rem or {}).get("trigger_at") or ""
    content = (
        f"[UI] Пользователь отменил напоминание id={reminder_id}"
        f" «{msg}» на {when}"
    )
    try:
        from langchain_core.messages import HumanMessage

        append_session_turn(
            user_id,
            CONTEXT_MODE_1,
            [HumanMessage(content=content)],
            data_dir=data_dir,
            meta={"source": "ui_rem_cancel"},
        )
    except Exception:
        logger.exception("failed to append UI cancel to session")


async def _send_reminders_list(
    *,
    bot,
    chat_id: int,
    user_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    edit_message=None,
) -> None:
    config = context.bot_data.get("config")
    if not config:
        return
    backend = config.get_reminder_backend()
    text, items = _build_reminders_list_payload(backend, user_id)
    markup = reminders_list_keyboard(items) if items else None
    if edit_message is not None:
        try:
            await edit_message.edit_text(text, reply_markup=markup)
            return
        except Exception:
            pass
    await bot.send_message(chat_id=chat_id, text=text, reply_markup=markup)


async def _send_mode_menu(update: Update, context: ContextTypes.DEFAULT_TYPE, *, prefix: str = "") -> None:
    user_id = update.effective_user.id if update.effective_user else 0
    brand = product_name()
    footer = (
        f"<b>{_html_escape(brand)}</b> готов к работе.\n"
        "Режимы — в мини-меню снизу. На кнопках: остатки лимитов и тариф.\n"
        "Режим заметок открывается по подписке или лицензии в Профиле."
    )
    text = (prefix + "\n\n" if prefix else "") + footer
    markup = _mode_menu_for(user_id, context)
    kwargs = {"reply_markup": markup, "parse_mode": ParseMode.HTML}
    if update.message:
        await update.message.reply_text(text, **kwargs)
    elif update.callback_query and update.callback_query.message:
        await update.callback_query.message.reply_text(text, **kwargs)


async def _activate_ui_mode(update: Update, context: ContextTypes.DEFAULT_TYPE, mode: int) -> None:
    ud = context.user_data
    user_id = update.effective_user.id
    msg = update.message or (update.callback_query.message if update.callback_query else None)
    if msg is None:
        return
    if mode not in (1, 2, 3, 4):
        return
    mode = normalize_ui_mode(mode)
    if mode == 2:
        ok, gate = auth_use_case.handle_protected_mode_entry(user_id, mode)
        if not ok:
            set_ui_mode(ud, mode)
            if gate:
                await msg.reply_text(
                    (gate or "Режим заметок закрыт на тарифе Free.")
                    + "\nОткройте Профиль → Оплатить подписку или активируйте лицензию.",
                    reply_markup=_mode_menu_for(user_id, context),
                )
            return
    set_ui_mode(ud, mode)
    if mode == 4:
        set_chat_max(ud, False)
    try:
        ctx_id = resolve_context_id(mode, chat_max=get_chat_max(ud))
        stats = session_stats(user_id, ctx_id, data_dir=_data_dir(context))
        stats_line = format_stats_detail(stats)
    except Exception:
        ctx_id = None
        stats_line = ""
    _touch_user(
        update,
        context,
        ui_mode=mode,
        chat_max=get_chat_max(ud),
        action="mode_switch",
        active_context_id=ctx_id,
    )
    if mode == 1:
        body = mode_intro(mode)
        if stats_line:
            body = f"{body}\n\n{stats_line}"
        await msg.reply_text(
            body,
            reply_markup=_reminders_keyboard_for(user_id, context),
        )
    elif mode in (2, 4):
        body = mode_intro(mode, chat_max=get_chat_max(ud))
        if stats_line:
            body = f"{body}\n\n{stats_line}"
        await msg.reply_text(
            body,
            reply_markup=_dialog_keyboard_for(user_id, mode, context),
        )
    else:
        body = mode_intro(mode)
        if stats_line:
            body = f"{body}\n\n{stats_line}"
        await msg.reply_text(
            body,
            reply_markup=_mode_menu_for(user_id, context),
        )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    user_id = user.id if user else 0
    if user_id:
        get_or_create_profile(user_id, _username_of(update))
    brand = product_name()
    if paywall_enabled():
        prefix = (
            f"<b>Добро пожаловать в {_html_escape(brand)}</b>\n"
            "<i>Персональный ИИ: умный чат, глубокий поиск, проверка кода и заметки.</i>\n"
            "Откройте Профиль, чтобы оформить подписку или подключить партнёрскую программу."
        )
    else:
        prefix = (
            f"<b>Добро пожаловать в {_html_escape(brand)}</b>\n"
            "<i>Персональный ИИ: умный чат, глубокий поиск, проверка кода и заметки.</i>"
        )
    args = list(getattr(context, "args", None) or [])
    if args and user_id and paywall_enabled():
        raw = str(args[0] or "").strip()
        if raw.startswith("ref_"):
            try:
                referrer_id = int(raw[4:])
            except ValueError:
                referrer_id = 0
            if referrer_id and apply_referral(user_id, referrer_id):
                bonus = (
                    f"+{paywall_ref_bonus_smart()} умный / "
                    f"+{paywall_ref_bonus_max()} MAX / "
                    f"+{paywall_ref_bonus_images()} арт в сутки"
                )
                prefix = (
                    f"Партнёрская ссылка принята. Пригласившему начислен буст: {bonus}.\n\n"
                    + prefix
                )
                try:
                    await context.bot.send_message(
                        chat_id=referrer_id,
                        text=(
                            f"По вашей партнёрской ссылке {product_name()} присоединился новый пользователь.\n"
                            f"Ежедневный буст обновлён: {bonus}."
                        ),
                    )
                except Exception:
                    logger.exception("failed to notify referrer %s", referrer_id)
            elif referrer_id:
                prefix = "Партнёрская ссылка уже была учтена или недействительна.\n\n" + prefix
    if user_id and await _require_tos(update, context):
        return
    await _send_mode_menu(update, context, prefix=prefix)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _require_tos(update, context):
        return
    context.user_data.pop("ui_mode", None)
    await _send_mode_menu(update, context)


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _require_tos(update, context):
        return
    await _send_profile_card(update, context)


async def terms_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user:
        return
    get_or_create_profile(user.id, _username_of(update))
    await _send_tos_screen(update, context)


async def aunt(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    auth_use_case.handle_aunt_request(update.effective_user.id)
    await update.message.reply_text("Пришлите пароль:")


async def stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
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
        r
        for r in reminder_repo.list_reminders(backend)
        if r.get("chat_id") == chat_id and not r.get("stopped") and not reminder_use_case.notifications_complete(r)
    ]
    if not active:
        await update.message.reply_text("Нет активного напоминания в этом чате.")
        return
    last = max(active, key=lambda r: r.get("created_at") or "")
    reminder_repo.update_reminder(backend, last["id"], {"stopped": True})
    await update.message.reply_text("Напоминание остановлено, уведомления больше не придут.")


async def _try_registration(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    user_id = update.effective_user.id
    ok, reply = auth_use_case.handle_registration_message(user_id, text)
    if auth.is_waiting_registration(user_id) and not ok and not reply:
        return False
    if reply:
        await update.message.reply_text(reply)
        if ok:
            await _send_mode_menu(update, context, prefix="Режим заметок открыт.")
        return True
    return False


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
    await _run_user_task(update, context, correction, source="voice_correction")
    return True


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


async def _resolve_media_paths(paths: list[str]) -> list[Path | dict]:
    """Return local Path objects and/or pg media dicts {filename, data, mime}."""
    out: list[Path | dict] = []
    for raw in paths:
        item = (raw or "").strip()
        if not item:
            continue
        if item.startswith("pg://media/"):
            try:
                from infrastructure.postgres_db import load_media_blob

                blob = load_media_blob(item, is_admin=True)
                if blob:
                    out.append(blob)
            except Exception:
                logger.exception("load pg media failed %s", item)
            continue
        p = Path(item)
        if p.is_file():
            out.append(p)
            continue
        if not p.is_absolute():
            try:
                from infrastructure.second_brain_connector import get_connector

                vault = get_connector().vault
                candidate = (vault / item).resolve()
                if candidate.is_file():
                    out.append(candidate)
            except Exception:
                pass
    return out


async def _send_media(chat_id: int, context: ContextTypes.DEFAULT_TYPE, paths: list[str]) -> int:
    """Send media; returns number of items successfully handed to Telegram."""
    resolved = await _resolve_media_paths(paths)
    logger.info(
        "send_media count=%s resolved=%s raw=%s",
        len(resolved),
        [r if isinstance(r, dict) else str(r) for r in resolved],
        paths,
    )
    if paths and not resolved:
        logger.warning("media paths missing: %s", paths)
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                text="Не удалось приложить картинку — попробуйте ещё раз.",
            )
        except Exception:
            logger.debug("media-missing notice failed", exc_info=True)
        return 0
    sent = 0
    for item in resolved:
        if isinstance(item, dict):
            data = item.get("data") or b""
            name = str(item.get("filename") or "media.bin")
            mime = str(item.get("mime_type") or "")
            bio = io.BytesIO(data)
            bio.name = name
            try:
                if mime.startswith("image/") or Path(name).suffix.lower() in _IMAGE_SUFFIXES:
                    await context.bot.send_photo(chat_id=chat_id, photo=bio)
                else:
                    await context.bot.send_document(chat_id=chat_id, document=bio, filename=name)
                sent += 1
            except Exception:
                logger.exception("send pg media failed %s", name)
            continue
        path = item
        if path.suffix.lower() in _IMAGE_SUFFIXES:
            try:
                with path.open("rb") as fh:
                    await context.bot.send_photo(chat_id=chat_id, photo=fh)
                sent += 1
                continue
            except Exception:
                logger.exception("send_photo failed %s — trying document", path)
        try:
            with path.open("rb") as fh:
                await context.bot.send_document(
                    chat_id=chat_id,
                    document=fh,
                    filename=path.name,
                )
            sent += 1
        except Exception:
            logger.exception("send_document failed %s", path)
    return sent


def _format_clarify_message(payload: dict) -> str:
    summary = str(payload.get("summary") or "Нужны уточнения").strip()
    lines = [f"Уточню перед работой:\n{summary}", ""]
    for q in payload.get("questions") or []:
        qid = str(q.get("id") or "")
        text = str(q.get("text") or "").strip()
        if not text:
            continue
        lines.append(f"• {text}")
        answered = (payload.get("answers") or {}).get(qid)
        if answered:
            lines.append(f"  → {answered}")
    lines.append("")
    lines.append("Выбери вариант кнопкой, «Своё…» или «Погнали».")
    return "\n".join(lines).strip()


def _merge_clarify_into_task(task: str, answers: dict, *, skipped: bool = False) -> str:
    base = (task or "").rstrip()
    if skipped and not answers:
        return (
            f"{base}\n\n"
            "[clarify] Пользователь пропустил уточнения — работай с тем что есть, "
            "явные допущения коротко озвучь в ответе."
        )
    lines = [f"- {k}: {v}" for k, v in (answers or {}).items() if str(v).strip()]
    block = "\n".join(lines) if lines else "(ответов нет)"
    return f"{base}\n\n[clarify] Уточнения пользователя:\n{block}"


async def _deliver_clarify_pause(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    ui_mode: int,
    task: str,
    payload: dict,
    reply_to_message_id: int | None = None,
) -> None:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return
    questions = list(payload.get("questions") or [])
    ud = context.user_data
    ud["pending_clarify"] = {
        "task": task,
        "summary": payload.get("summary") or "",
        "questions": questions,
        "answers": dict(payload.get("answers") or {}),
        "chat_max": get_chat_max(ud),
        "ui_mode": ui_mode,
        "round": int((ud.get("pending_clarify") or {}).get("round") or 1),
    }
    ud.pop("state", None)
    text = _format_clarify_message(ud["pending_clarify"])
    reply_kb = _dialog_keyboard_for(user.id, ui_mode, context) if ui_mode in (2, 4) else None
    await _safe_send_message(
        context.bot,
        chat.id,
        text,
        reply_to_message_id=reply_to_message_id,
        reply_markup=clarify_questions_keyboard(questions),
    )
    if reply_kb:
        await context.bot.send_message(
            chat_id=chat.id,
            text="Клавиатура диалога активна.",
            reply_markup=reply_kb,
        )


async def _resume_after_clarify(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    skipped: bool = False,
) -> None:
    ud = context.user_data
    pending = ud.pop("pending_clarify", None) or {}
    ud.pop("state", None)
    ud.pop("clarify_qid", None)
    task = str(pending.get("task") or "").strip()
    if not task:
        await update.effective_message.reply_text("Нечего продолжать — пришли новый запрос.")
        return
    answers = dict(pending.get("answers") or {})
    ui_mode = int(pending.get("ui_mode") or get_ui_mode(ud) or 4)
    set_ui_mode(ud, ui_mode)
    if pending.get("chat_max") is not None:
        set_chat_max(ud, bool(pending.get("chat_max")))
    round_n = int(pending.get("round") or 1)
    try:
        from infrastructure.jev_gates import jev_verify_clarification

        gate = jev_verify_clarification(task, answers)
    except Exception:
        gate = {"verdict": "sufficient"}
    if (
        not skipped
        and gate.get("verdict") == "still_unclear"
        and round_n < 2
        and answers
    ):
        ud["pending_clarify"] = {
            **pending,
            "round": round_n + 1,
            "summary": "Ещё чуть-чуть уточним",
        }
        # Re-ask via a short agent turn would be heavy; nudge resume with note instead.
        task = (
            f"{task}\n\n"
            "[clarify] Jev: всё ещё неясно после ответов. "
            "Если критично — один clarify_ask_, иначе работай с допущениями."
        )
    merged = _merge_clarify_into_task(task, answers, skipped=skipped)
    await _run_user_task(
        update,
        context,
        merged,
        source="clarify_resume",
        reply_to_message_id=update.effective_message.message_id if update.effective_message else None,
    )


async def _deliver_cot_continue_pause(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    ui_mode: int,
    payload: dict,
    reply_to_message_id: int | None = None,
) -> None:
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return
    ud = context.user_data
    task = str(payload.get("task") or ud.get("last_user_task") or "").strip()
    open_steps = [str(x).strip() for x in (payload.get("open_steps") or []) if str(x).strip()]
    ud["pending_cot_continue"] = {
        "task": task,
        "turn_id": str(payload.get("turn_id") or "").strip(),
        "open_steps": open_steps,
        "ui_mode": ui_mode,
        "chat_max": get_chat_max(ud),
    }
    lines = [
        str(payload.get("summary") or "").strip()
        or (
            "Сбился на рассуждениях. Можно продолжить с того же плана "
            "или сбросить и сформулировать короче."
        )
    ]
    if open_steps:
        lines.append("")
        lines.append("Открытые шаги:")
        for title in open_steps[:8]:
            lines.append(f"• {title}")
    text = "\n".join(lines).strip()
    reply_kb = _dialog_keyboard_for(user.id, ui_mode, context) if ui_mode in (2, 4) else None
    await _safe_send_message(
        context.bot,
        chat.id,
        text,
        reply_to_message_id=reply_to_message_id,
        reply_markup=cot_continue_keyboard(),
    )
    if reply_kb:
        await context.bot.send_message(
            chat_id=chat.id,
            text="Клавиатура диалога активна.",
            reply_markup=reply_kb,
        )


async def _resume_after_cot_continue(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ud = context.user_data
    pending = ud.pop("pending_cot_continue", None) or {}
    task = str(pending.get("task") or ud.get("last_user_task") or "").strip()
    if not task:
        await update.effective_message.reply_text("Нечего продолжать — пришли новый запрос.")
        return
    ui_mode = int(pending.get("ui_mode") or get_ui_mode(ud) or 4)
    set_ui_mode(ud, ui_mode)
    if pending.get("chat_max") is not None:
        set_chat_max(ud, bool(pending.get("chat_max")))
    turn_id = str(pending.get("turn_id") or "").strip()
    if turn_id:
        ud["resume_turn_id"] = turn_id
    open_steps = [str(x).strip() for x in (pending.get("open_steps") or []) if str(x).strip()]
    open_block = ""
    if open_steps:
        open_block = "\nOpen steps:\n- " + "\n- ".join(open_steps[:8])
    merged = (
        f"{task.rstrip()}\n\n"
        "[cot_continue] Предыдущий ход сорвался на монологе вместо tool_calls. "
        "Добей задачу: только native tool_calls, без англ. планирования. "
        "Проверь downloads/ через workspace_list; недостающие картинки — generate_image_qwen; "
        "файлы отдай workspace_send."
        f"{open_block}"
    )
    await _run_user_task(
        update,
        context,
        merged,
        source="cot_continue",
        reply_to_message_id=update.effective_message.message_id if update.effective_message else None,
    )


async def _deliver_outcome(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    outcome: AgentRunOutcome,
    *,
    ui_mode: int,
    reply_to_message_id: int | None = None,
    source: str = "text",
    original_task: str = "",
) -> None:
    chat = update.effective_chat
    if not chat:
        return
    chat_id = chat.id
    if outcome.paused == "clarify" and outcome.clarify and outcome.clarify.get("questions"):
        await _deliver_clarify_pause(
            update,
            context,
            ui_mode=ui_mode,
            task=original_task or (context.user_data.get("last_user_task") or ""),
            payload=outcome.clarify,
            reply_to_message_id=reply_to_message_id,
        )
        return
    media = list(outcome.media_paths)
    if ui_mode == 2:
        media.extend(outcome.vault_image_paths)
    if media:
        await _send_media(chat_id, context, media)

    if outcome.paused == "cot_continue":
        payload = dict(outcome.cot_continue or {})
        if not payload.get("task"):
            payload["task"] = original_task or (context.user_data.get("last_user_task") or "")
        if outcome.answer and not payload.get("summary"):
            payload["summary"] = outcome.answer
        await _deliver_cot_continue_pause(
            update,
            context,
            ui_mode=ui_mode,
            payload=payload,
            reply_to_message_id=reply_to_message_id,
        )
        return
    answer = (outcome.answer or "").strip() or ("Готово." if outcome.ok else "Не удалось обработать запрос.")

    user = update.effective_user
    reply_kb = None
    if user and ui_mode == 1:
        reply_kb = _reminders_keyboard_for(user.id, context)
    elif user and ui_mode in (2, 4):
        reply_kb = _dialog_keyboard_for(user.id, ui_mode, context)
        try:
            stats = session_stats(
                user.id,
                resolve_context_id(ui_mode, chat_max=get_chat_max(context.user_data)),
                data_dir=_data_dir(context),
            )
            short = format_stats_short(stats)
            if short:
                answer = f"{answer}\n\n——\nПамять: {short} · {int(stats.get('pct') or 0)}%"
        except Exception:
            pass
    elif user:
        reply_kb = _mode_menu_for(user.id, context)

    if ui_mode == 2 and outcome.draft_id:
        draft = note_draft_repo.load_draft(outcome.draft_id, _drafts_dir(context))
        preview = note_draft_repo.build_obsidian_markdown(draft) if draft else answer
        await send_formatted_chunks(
            context.bot,
            chat_id,
            preview,
            reply_to_message_id=reply_to_message_id,
            reply_markup=note_draft_keyboard(outcome.draft_id),
        )
        if reply_kb:
            await context.bot.send_message(
                chat_id=chat_id,
                text="Черновик выше — подтверди кнопкой под ним.",
                reply_markup=reply_kb,
            )
    else:
        await send_formatted_chunks(
            context.bot,
            chat_id,
            answer,
            reply_to_message_id=reply_to_message_id,
            reply_markup=reply_kb,
        )

    config = context.bot_data.get("config")
    backend = config.get_reminder_backend() if config else None
    voice_confirm = source in ("voice", "voice_correction")
    for rid in outcome.reminder_ids:
        if not backend:
            continue
        rem = reminder_repo.load_reminder(backend, rid)
        msg = (rem.get("message") if rem else None) or "Напоминание создано"
        reply = f"Создано: {msg}"
        if voice_confirm:
            await _send_reminder_reply_with_confirm(
                chat_id, context, reply, rid, reply_to_message_id=reply_to_message_id
            )
        else:
            await _safe_send_message(
                context.bot,
                chat_id,
                reply,
                reply_to_message_id=reply_to_message_id,
            )

    if not outcome.ok and outcome.error:
        await context.bot.send_message(
            chat_id=chat_id,
            text="Не удалось выполнить запрос. Попробуйте ещё раз или очистите диалог.",
        )


async def _run_agent_once(
    *,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    chat_id: int,
    ui_mode: int,
    task_text: str,
    source: str,
    animator: ThinkingAnimator,
    reply_to_message_id: int | None,
    deliver: bool = True,
) -> AgentRunOutcome:
    cfg = context.bot_data["config"]
    llm = context.bot_data.get("llm")
    loop = asyncio.get_running_loop()
    data_dir = _data_dir(context)
    chat_max = get_chat_max(context.user_data)
    use_max = bool(chat_max) and ui_mode == 4
    username = ""
    if update.effective_user is not None:
        username = getattr(update.effective_user, "username", None) or ""
    resume_tid = str(context.user_data.pop("resume_turn_id", "") or "").strip()
    turn_id = resume_tid or begin_turn(
        user_id=user_id,
        chat_id=chat_id,
        username=username,
        mode=ui_mode,
        chat_max=use_max,
        model=chat_model(chat_max=use_max) if ui_mode == 4 else chat_model(chat_max=False),
        source=source,
        data_dir=data_dir,
    )

    def on_step(step: dict) -> None:
        if isinstance(step, dict):
            phase = step.get("phase")
            if phase == "tool_start":
                tool_name = step.get("tool")
                if tool_name:
                    note_tool(turn_id, str(tool_name), data_dir=data_dir)
            update_phase(
                turn_id,
                phase=str(phase) if phase else None,
                step=step.get("step"),
                max_steps=step.get("max_steps"),
                llm_round=_parse_llm_round(step.get("detail")),
                tool=step.get("tool") if phase == "tool_start" else None,
                data_dir=data_dir,
            )
        animator.schedule_on_step(loop, step)

    def on_plan_change(plan: dict) -> None:
        try:
            fut = asyncio.run_coroutine_threadsafe(animator.apply_plan_snapshot(plan), loop)
            fut.result(timeout=5)
        except Exception:
            logger.debug("plan checklist update failed", exc_info=True)

    outcome = AgentRunOutcome(
        ok=False,
        answer="",
        trace=[],
        media_paths=[],
        reminder_ids=[],
        draft_id=None,
        vault_image_paths=[],
        error="internal error",
    )
    try:
        try:
            outcome = await asyncio.to_thread(
                run_agent_turn,
                user_id=user_id,
                ui_mode=ui_mode,
                task=task_text,
                chat_id=chat_id,
                backend=cfg.get_reminder_backend(),
                llm=llm,
                on_step=on_step,
                data_dir=data_dir,
                drafts_dir=_drafts_dir(context),
                chat_max=chat_max,
                turn_id=turn_id,
                on_plan_change=on_plan_change,
            )
        except Exception:
            logger.exception("agent turn failed user=%s mode=%s source=%s", user_id, ui_mode, source)
            outcome = AgentRunOutcome(
                ok=False,
                answer="",
                trace=[],
                media_paths=[],
                reminder_ids=[],
                draft_id=None,
                vault_image_paths=[],
                error="internal error",
            )
    finally:
        err_code = None
        if not outcome.ok:
            raw_err = (outcome.error or "internal").strip().lower()
            err_code = "timeout" if "timeout" in raw_err else "internal"
        end_turn(
            turn_id,
            ok=bool(outcome.ok),
            error=err_code,
            tools=tools_from_trace(outcome.trace),
            data_dir=data_dir,
        )

    if deliver:
        await _deliver_outcome(
            update,
            context,
            outcome,
            ui_mode=ui_mode,
            reply_to_message_id=reply_to_message_id,
            source=source,
            original_task=task_text,
        )
    return outcome


async def _run_deep_research_once(
    *,
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    chat_id: int,
    task_text: str,
    source: str,
    animator: ThinkingAnimator,
) -> AgentRunOutcome:
    chat_max = get_chat_max(context.user_data)
    data_dir = _data_dir(context)
    username = _username_of(update)
    turn_id = begin_turn(
        user_id=user_id,
        chat_id=chat_id,
        username=username,
        mode=4,
        chat_max=chat_max,
        model=chat_model(chat_max=chat_max),
        source=f"deep_research:{source}",
        data_dir=data_dir,
    )
    loop = asyncio.get_running_loop()

    def on_step(step: dict) -> None:
        if isinstance(step, dict):
            phase = step.get("phase")
            if phase == "tool_start":
                tool_name = step.get("tool")
                if tool_name:
                    note_tool(turn_id, str(tool_name), data_dir=data_dir)
            update_phase(
                turn_id,
                phase=str(phase) if phase else None,
                step=step.get("step"),
                max_steps=step.get("max_steps") or step.get("max_rounds"),
                llm_round=_parse_llm_round(step.get("detail")),
                tool=step.get("tool") if phase == "tool_start" else None,
                data_dir=data_dir,
            )
        animator.schedule_on_step(loop, step)

    outcome = AgentRunOutcome(
        ok=False,
        answer="",
        trace=[],
        media_paths=[],
        reminder_ids=[],
        draft_id=None,
        vault_image_paths=[],
        error="deep research unavailable",
    )
    try:
        try:
            from infrastructure.deep_research import run_deep_research
        except ImportError as exc:
            outcome = AgentRunOutcome(
                ok=False,
                answer="",
                trace=[],
                media_paths=[],
                reminder_ids=[],
                draft_id=None,
                vault_image_paths=[],
                error=f"deep_research module missing: {exc}",
            )
        else:
            result = await asyncio.to_thread(
                run_deep_research,
                task_text,
                user_id=user_id,
                chat_max=chat_max,
                on_step=on_step,
            )
            if not isinstance(result, dict):
                result = {"ok": False, "error": "invalid deep research result"}
            media = [str(p) for p in (result.get("media_attachments") or result.get("media_paths") or []) if str(p).strip()]
            outcome = AgentRunOutcome(
                ok=bool(result.get("ok")),
                answer=str(result.get("answer") or result.get("summary") or "").strip(),
                trace=list(result.get("trace") or []),
                media_paths=media,
                reminder_ids=[],
                draft_id=None,
                vault_image_paths=[],
                error=None if result.get("ok") else str(result.get("error") or "deep research failed"),
            )
    except Exception:
        logger.exception("deep research failed user=%s", user_id)
        outcome = AgentRunOutcome(
            ok=False,
            answer="",
            trace=[],
            media_paths=[],
            reminder_ids=[],
            draft_id=None,
            vault_image_paths=[],
            error="internal error",
        )
    finally:
        err_code = None
        if not outcome.ok:
            raw_err = (outcome.error or "internal").strip().lower()
            err_code = "timeout" if "timeout" in raw_err else "internal"
        end_turn(
            turn_id,
            ok=bool(outcome.ok),
            error=err_code,
            tools=tools_from_trace(outcome.trace),
            data_dir=data_dir,
        )
    return outcome


async def _run_user_task(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    task: str = "",
    *,
    source: str = "text",
    reply_to_message_id: int | None = None,
    media_prep=None,
    media_label: str | None = None,
) -> None:
    if not update.effective_user or not update.effective_chat:
        return
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    ud = context.user_data
    ui_mode = get_ui_mode(ud)
    if ui_mode is None:
        await _send_mode_menu(update, context)
        return
    if (task or "").strip() and source not in {"clarify_resume", "cot_continue"}:
        ud["last_user_task"] = (task or "").strip()

    allowed, err = auth_use_case.ensure_mode_access(user_id, ui_mode)
    if not allowed:
        await context.bot.send_message(chat_id=chat_id, text=err or "Нет доступа.")
        return

    batcher = _batcher(context)
    if media_prep is not None:
        if batcher.is_generating(user_id):
            follow_text = ""
            if source == "voice":
                try:
                    try:
                        body = await media_prep(_NullAnimator())
                    except TypeError:
                        body = await media_prep()
                    cleaned = (body or "").strip()
                    if cleaned:
                        follow_text = f"[Голосовое вдогонку]: {cleaned}"
                except Exception:
                    logger.exception("followup voice STT failed user_id=%s", user_id)
            if not follow_text:
                stub = (task or "").strip() or f"[{source or 'медиа'}]"
                follow_text = f"[Медиа во время ответа] {stub}"
            batcher.prepare_incoming(
                user_id,
                ui_mode,
                follow_text,
                drafts_dir=_drafts_dir(context),
            )
            await _safe_send_message(
                context.bot,
                chat_id,
                "Принял, учту вместе с текущим ходом…",
                reply_to_message_id=reply_to_message_id,
            )
            return
        batcher.begin(user_id)
        seed_task = (task or "").strip()
    else:
        task_text, run_now = batcher.prepare_incoming(
            user_id, ui_mode, task, drafts_dir=_drafts_dir(context)
        )
        if not run_now:
            await _safe_send_message(
                context.bot,
                chat_id,
                "Принял, учту вместе с текущим ходом…",
                reply_to_message_id=reply_to_message_id,
            )
            return
        if not task_text:
            batcher.end(user_id)
            return
        seed_task = task_text

    broker = _broker(context)
    quota_kind = _quota_kind_for_turn(ui_mode, get_chat_max(ud))

    async def on_queued(ahead: int) -> None:
        await _safe_send_message(
            context.bot,
            chat_id,
            f"Запрос в очереди (перед тобой: {ahead}). Отвечу сразу по завершении текущего хода.",
            reply_to_message_id=reply_to_message_id,
        )

    async def execute() -> None:
        prof = get_or_create_profile(user_id, _username_of(update))
        debug_tools = bool(prof.get("debug_tools_enabled")) or bool(ud.get("debug_tools_enabled"))
        animator = ThinkingAnimator(context.bot, chat_id, debug_tools=debug_tools)
        await animator.start()
        if quota_kind:
            ok_q, err_q = check_quota(user_id, quota_kind)
            if not ok_q:
                await animator.stop(delete_status=True, keep_log=False)
                text, markup = _build_paywall_screen(user_id)
                lead = err_q or quota_exhausted_message(quota_kind)
                await _safe_send_message(
                    context.bot,
                    chat_id,
                    f"{lead}\n\n{text}",
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                    reply_to_message_id=reply_to_message_id,
                    disable_web_page_preview=True,
                )
                return
        try:
            body = seed_task
            if media_prep is not None:
                await animator.on_step(
                    {
                        "phase": "media",
                        "text": media_label or "Разбираю медиа…",
                    }
                )
                try:
                    body = await media_prep(animator)
                except TypeError:
                    body = await media_prep()
                except Exception as exc:
                    logger.exception("media_prep failed source=%s", source)
                    await animator.announce(_friendly_media_error(exc))
                    return
                if not (body or "").strip():
                    await animator.announce("Не удалось разобрать медиа.")
                    return
                early = batcher.drain_followup(user_id)
                if early:
                    logger.info("media fold followup chars=%s source=%s", len(early), source)
                    body = _merge_followup_into_task(body, early)
                    ud.pop("pending_media_task", None)
            else:
                body = _attach_pending_media_to_text(ud, body)

            body = inject_voice_buffer_if_needed(ud, body)

            turn_source = source
            while True:
                use_deep = bool(ui_mode == 4 and get_deep_research(ud))
                if use_deep:
                    from infrastructure.dr_routing import prefers_agent_over_deep_research

                    if prefers_agent_over_deep_research(body):
                        use_deep = False
                if use_deep:
                    outcome = await _run_deep_research_once(
                        update=update,
                        context=context,
                        user_id=user_id,
                        chat_id=chat_id,
                        task_text=body,
                        source=turn_source,
                        animator=animator,
                    )
                else:
                    outcome = await _run_agent_once(
                        update=update,
                        context=context,
                        user_id=user_id,
                        chat_id=chat_id,
                        ui_mode=ui_mode,
                        task_text=body,
                        source=turn_source,
                        animator=animator,
                        reply_to_message_id=reply_to_message_id,
                        deliver=False,
                    )
                follow = batcher.drain_followup(user_id)
                if not follow:
                    if outcome.ok and quota_kind:
                        consume_quota(user_id, quota_kind)
                    await _deliver_outcome(
                        update,
                        context,
                        outcome,
                        ui_mode=ui_mode,
                        reply_to_message_id=reply_to_message_id,
                        source=turn_source,
                        original_task=str(ud.get("last_user_task") or seed_task or ""),
                    )
                    ud.pop("pending_media_task", None)
                    break
                logger.info(
                    "rethink with followup chars=%s prev_source=%s",
                    len(follow),
                    turn_source,
                )
                await animator.announce("Учёл новое сообщение, думаю заново…")
                body = inject_voice_buffer_if_needed(ud, _merge_followup_into_task(body, follow))
                turn_source = "batch_rethink"
        finally:
            try:
                from infrastructure import agent_planner

                agent_planner.clear_all_for_user(user_id)
            except Exception:
                pass
            await animator.stop(delete_status=True, keep_log=False)

    try:
        if quota_kind:
            ok_q, err_q = check_quota(user_id, quota_kind)
            if not ok_q:
                text, markup = _build_paywall_screen(user_id)
                lead = err_q or quota_exhausted_message(quota_kind)
                await _safe_send_message(
                    context.bot,
                    chat_id,
                    f"{lead}\n\n{text}",
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                    reply_to_message_id=reply_to_message_id,
                    disable_web_page_preview=True,
                )
                return
        await broker.run(
            chat_id,
            execute,
            on_queued=on_queued,
            user_id=user_id,
            username=_username_of(update),
        )
    finally:
        batcher.end(user_id)


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    text = update.message.text.strip()
    if not text:
        return
    if await _handle_correction_text(update, context):
        return
    user_id = update.effective_user.id
    config = context.bot_data["config"]
    _ok_pw, pw_reply = auth_use_case.handle_check_password(user_id, text, config.PASSWORD)
    if pw_reply:
        await update.message.reply_text(pw_reply)
        return
    if await _try_registration(update, context, text):
        return
    if await _require_tos(update, context):
        return

    ud = context.user_data
    if ud.get("state") == "waiting_access_key":
        ok, reply = redeem_code(user_id, text)
        ud.pop("state", None)
        # Refresh ReplyKeyboard so «Профиль · FREE» / quotas update after VIP/Obsidian.
        await update.message.reply_text(
            reply if reply else ("Лицензия активирована." if ok else "Промокод не распознан."),
            reply_markup=_reply_keyboard_for_user(user_id, context) if ok else None,
        )
        if ok:
            await _sync_reply_keyboard(update, context, user_id=user_id)
        await _send_profile_card(update, context)
        return

    if ud.get("state") == "waiting_clarify_text":
        pending = ud.get("pending_clarify") or {}
        qid = str(ud.pop("clarify_qid", "") or "")
        ud.pop("state", None)
        if not pending or not qid:
            ud.pop("pending_clarify", None)
            await update.message.reply_text("Уточнение сброшено — пришли новый запрос.")
            return
        answers = dict(pending.get("answers") or {})
        answers[qid] = text[:500]
        pending["answers"] = answers
        ud["pending_clarify"] = pending
        qs = list(pending.get("questions") or [])
        unanswered = [q for q in qs if str(q.get("id")) not in answers]
        await update.message.reply_text(
            _format_clarify_message(pending),
            reply_markup=clarify_questions_keyboard(qs),
        )
        if not unanswered:
            await update.message.reply_text("Все ответы собраны — жми «Погнали» или допиши ещё.")
        return

    if is_profile_button(text):
        await _sync_reply_keyboard(update, context, user_id=user_id)
        await _send_profile_card(update, context)
        return

    mode_btn = parse_mode_button(text)
    if mode_btn is not None:
        await _activate_ui_mode(update, context, mode_btn)
        return
    if is_dialog_stop_button(text):
        _clear_stuck_turn(user_id, context)
        context.user_data.pop("ui_mode", None)
        set_chat_max(context.user_data, False)
        set_deep_research(context.user_data, False)
        _touch_user(update, context, ui_mode=None, chat_max=False, action="stop_dialog")
        await _send_mode_menu(update, context, prefix="Диалог остановлен. Зависший ход сброшен.")
        return
    if is_deep_research_button(text):
        set_ui_mode(context.user_data, 4)
        enabled = not get_deep_research(context.user_data)
        set_deep_research(context.user_data, enabled)
        _touch_user(
            update,
            context,
            ui_mode=4,
            chat_max=get_chat_max(context.user_data),
            deep_research=enabled,
            action="deep_research_toggle",
        )
        if enabled:
            msg = (
                "Глубокий поиск включён. Следующие сообщения пойдут через расширенный разбор. "
                "Текущий ход не прерывается."
            )
        else:
            msg = (
                "Глубокий поиск выключен — следующие сообщения пойдут в обычном режиме. "
                "Текущий ход не прерывается."
            )
        await update.message.reply_text(
            msg,
            reply_markup=_dialog_keyboard_for(user_id, 4, context),
        )
        return
    if is_dialog_clear_button(text):
        _clear_stuck_turn(user_id, context)
        context.user_data.pop("pending_clarify", None)
        context.user_data.pop("pending_cot_continue", None)
        context.user_data.pop("resume_turn_id", None)
        context.user_data.pop("clarify_qid", None)
        if context.user_data.get("state") == "waiting_clarify_text":
            context.user_data.pop("state", None)
        ui_mode = get_ui_mode(context.user_data) or 4
        set_ui_mode(context.user_data, ui_mode)
        ctx = mode_orchestrator.clear_mode_context(
            user_id,
            ui_mode,
            data_dir=_data_dir(context),
            chat_max=get_chat_max(context.user_data),
        )
        _touch_user(
            update,
            context,
            ui_mode=ui_mode,
            chat_max=get_chat_max(context.user_data),
            action="clear_context",
            active_context_id=ctx,
        )
        await update.message.reply_text(
            "Контекст для модели очищен (история + память чата). "
            "Режим сохранён. Сообщения в Telegram остаются — это лента чата.",
            reply_markup=_dialog_keyboard_for(user_id, ui_mode, context)
            if ui_mode in (2, 4)
            else _mode_reply_markup_for(user_id, ui_mode, context),
        )
        return
    if is_dialog_stats_button(text):
        ui_mode = get_ui_mode(context.user_data)
        if ui_mode is None:
            await _send_mode_menu(update, context, prefix="Сначала выбери режим.")
            return
        try:
            from infrastructure.context_usage import format_context_usage_report

            chat_max = get_chat_max(context.user_data)
            ctx_id = resolve_context_id(ui_mode, chat_max=chat_max)
            stats = session_stats(user_id, ctx_id, data_dir=_data_dir(context))
            detail = format_context_usage_report(
                user_id,
                ui_mode,
                chat_max=chat_max,
                data_dir=_data_dir(context),
                session=stats,
            )
        except Exception:
            detail = "Не удалось прочитать память диалога. Попробуйте ещё раз."
        await update.message.reply_text(
            detail,
            reply_markup=_mode_reply_markup_for(user_id, ui_mode, context),
        )
        return
    if is_chat_max_button(text):
        set_ui_mode(context.user_data, 4)
        set_chat_max(context.user_data, True)
        _touch_user(update, context, ui_mode=4, chat_max=True, action="mode_switch")
        await update.message.reply_text(
            mode_intro(4, chat_max=True),
            reply_markup=_dialog_keyboard_for(user_id, 4, context),
        )
        return
    if is_chat_normal_button(text):
        set_ui_mode(context.user_data, 4)
        set_chat_max(context.user_data, False)
        _touch_user(update, context, ui_mode=4, chat_max=False, action="mode_switch")
        await update.message.reply_text(
            mode_intro(4, chat_max=False),
            reply_markup=_dialog_keyboard_for(user_id, 4, context),
        )
        return
    if is_rem_list_button(text):
        if get_ui_mode(context.user_data) != 1:
            set_ui_mode(context.user_data, 1)
            await update.message.reply_text(
                mode_banner(1),
                reply_markup=_reminders_keyboard_for(user_id, context),
            )
        await _send_reminders_list(
            bot=context.bot,
            chat_id=update.effective_chat.id,
            user_id=user_id,
            context=context,
        )
        return

    ui_mode = get_ui_mode(ud)
    if ui_mode == 2:
        allowed, gate_msg = auth_use_case.handle_protected_mode_entry(user_id, ui_mode)
        if not allowed:
            if gate_msg:
                await update.message.reply_text(
                    gate_msg + "\nОткройте Профиль → Оплатить подписку или активируйте лицензию."
                )
            return
    if auth.is_waiting_registration(user_id):
        return
    await _run_user_task(update, context, text, source="text", reply_to_message_id=update.message.message_id)


async def log_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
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


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.photo:
        return
    if await _require_tos(update, context):
        return
    photo = update.message.photo[-1]
    caption = (update.message.caption or "").strip()
    file_id = photo.file_id

    async def media_prep(animator: ThinkingAnimator) -> str:
        await animator.announce("Смотрю фото…")
        tg_file = await context.bot.get_file(file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        from infrastructure import vlm_client

        desc = await asyncio.to_thread(
            vlm_client.describe_image,
            buf.getvalue(),
            PHOTO_PROMPT,
            source_name="telegram_photo.jpg",
        )
        if not (desc or "").strip():
            raise RuntimeError("пустое описание фото")
        context.user_data["pending_media_task"] = {
            "kind": "фото",
            "transcript": "",
            "visual": desc,
        }
        await animator.announce("Разбираю…")
        return _wrap_media_task_for_agent(kind="фото", user_text=caption, visual=desc)

    await _run_user_task(
        update,
        context,
        caption,
        source="photo",
        reply_to_message_id=update.message.message_id,
        media_prep=media_prep,
        media_label="Смотрю фото…",
    )


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Mode 4/MAX: save Telegram documents into workspace inbox/ for the agent."""
    if not update.message or not update.message.document or not update.effective_user:
        return
    if await _require_tos(update, context):
        return
    ui_mode = get_ui_mode(context.user_data)
    if ui_mode != 4:
        await update.message.reply_text(
            "Документы принимаю в умном чате или MAX. Откройте меню и выберите режим."
        )
        return
    doc = update.message.document
    caption = (update.message.caption or "").strip()
    filename = (doc.file_name or f"file_{doc.file_unique_id}").strip()
    file_id = doc.file_id
    user_id = update.effective_user.id

    async def media_prep(animator: ThinkingAnimator) -> str:
        from infrastructure.tools_workspace import save_user_document

        await animator.announce("Сохраняю файл…")
        tg_file = await context.bot.get_file(file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        saved = await asyncio.to_thread(
            save_user_document,
            user_id,
            filename,
            buf.getvalue(),
        )
        rel = f"inbox/{saved.name}"
        await animator.announce("Разбираю файл…")
        parts = [
            f"Файл пользователя сохранён: {rel}",
            "Для .pdf/.xlsx/.docx следуй skill office-docs "
            "(openpyxl / python-docx / pypdf; не workspace_read бинарник).",
            "Итог пиши в downloads/ и отдай через workspace_send.",
        ]
        if caption:
            parts.append(f"Подпись/запрос пользователя: {caption}")
        else:
            parts.append("Подписи нет — спроси, что сделать с файлом, или опиши содержимое.")
        return "\n".join(parts)

    await _run_user_task(
        update,
        context,
        caption or f"Получен файл {filename}",
        source="document",
        reply_to_message_id=update.message.message_id,
        media_prep=media_prep,
        media_label="Сохраняю файл…",
    )


async def video_note_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.video_note:
        return
    if await _require_tos(update, context):
        return
    note = update.message.video_note
    file_id = note.file_id
    ui_mode = get_ui_mode(context.user_data)
    user_id = update.effective_user.id if update.effective_user else 0

    async def media_prep(animator: ThinkingAnimator) -> str:
        from config import decision_model, video_note_max_frames
        from infrastructure import media_video, vlm_client
        from infrastructure.gigaam_transcription import transcribe
        from infrastructure.session_repo import compress_session_history, ui_mode_to_context

        await animator.announce("Скачиваю кружок…")
        tg_file = await context.bot.get_file(file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        video_bytes = buf.getvalue()

        await animator.announce("Смотрю кружок…")
        timed_frames, audio = await asyncio.to_thread(
            lambda: (
                media_video.sample_jpeg_frames_timed(
                    video_bytes, max_frames=video_note_max_frames()
                ),
                media_video.extract_audio_wav(video_bytes),
            )
        )
        logger.info(
            "video_note frames=%s stamps=%s audio_bytes=%s",
            len(timed_frames),
            [int(t) for t, _ in timed_frames[:12]],
            len(audio or b""),
        )

        def _pipeline() -> tuple[str, str]:
            from concurrent.futures import ThreadPoolExecutor

            def _stt() -> str:
                if not audio:
                    return ""
                try:
                    text = transcribe(audio, suffix=".wav") or ""
                except Exception as exc:
                    logger.exception("video_note STT failed audio_bytes=%s", len(audio or b""))
                    raise RuntimeError("Не удалось распознать речь из кружка") from exc
                if not text.strip():
                    logger.warning("video_note STT returned empty audio_bytes=%s", len(audio or b""))
                return text

            def _vl() -> str:
                if not timed_frames:
                    return ""
                return (
                    vlm_client.describe_video_frames(
                        timed_frames, VIDEO_NOTE_PROMPT, max_tokens=1200
                    )
                    or ""
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                fut_stt = pool.submit(_stt)
                fut_vl = pool.submit(_vl)
                return (fut_stt.result() or "").strip(), (fut_vl.result() or "").strip()

        transcript, visual = await asyncio.to_thread(_pipeline)
        useful = _media_useful(transcript, visual)
        logger.info(
            "video_note stt_len=%s vl_len=%s useful=%s",
            len(transcript),
            len(visual),
            useful,
        )

        if not useful:
            await animator.announce("В кружке мало полезного — чуть подчищу память…")
            if ui_mode is not None and user_id:
                try:
                    compress_session_history(
                        user_id,
                        resolve_context_id(ui_mode, chat_max=get_chat_max(context.user_data)),
                        data_dir=_data_dir(context),
                        model=decision_model(),
                        reason="video_note_empty",
                    )
                except Exception:
                    logger.exception("compress_session_history failed")
            context.user_data["pending_media_task"] = {
                "kind": "кружок",
                "transcript": "",
                "visual": "(не удалось разобрать содержимое)",
            }
            return _wrap_media_task_for_agent(
                kind="кружок",
                user_text="",
                transcript="",
                visual="(не удалось разобрать содержимое)",
            )

        context.user_data["pending_media_task"] = {
            "kind": "кружок (короткое видео + звук)",
            "transcript": transcript,
            "visual": visual,
        }
        await animator.announce("Разбираю…")
        return _wrap_media_task_for_agent(
            kind="кружок (короткое видео + звук)",
            user_text="",
            transcript=transcript,
            visual=visual,
        )

    await _run_user_task(
        update,
        context,
        "",
        source="video_note",
        reply_to_message_id=update.message.message_id,
        media_prep=media_prep,
        media_label="Смотрю кружок…",
    )


async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    _log_update(update)
    if not update.message or not update.message.voice:
        return
    if await _require_tos(update, context):
        return
    try:
        await _voice_handler_impl(update, context)
    except Exception:
        logger.exception("voice_handler failed")
        await update.message.reply_text("Произошла ошибка, попробуй позже.")


def _transcribe_voice_sync(buf: bytes, prompt: str) -> str:
    from infrastructure.gigaam_transcription import transcribe

    return transcribe(buf, prompt=prompt, suffix=".ogg")


async def _voice_handler_impl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = context.bot_data["config"]
    repo = context.bot_data["voice_prompt_repo"]
    ud = context.user_data
    state = ud.get("state")
    ui_mode = get_ui_mode(ud)
    # Confirm keyboard only for reminders (mode 1). Dialog modes 2/3/4 go straight to agent.
    need_confirm = ui_mode == 1

    async def download_voice() -> bytes:
        tg_file = await context.bot.get_file(update.message.voice.file_id)
        buf = io.BytesIO()
        await tg_file.download_to_memory(buf)
        return buf.getvalue()

    duration = getattr(update.message.voice, "duration", 0) or 0
    if duration < 2:
        await update.message.reply_text(
            "Запиши подлиннее, хотя бы 2–3 секунды — короткие фрагменты плохо распознаются."
        )
        return

    if not need_confirm:
        # STT inside media_prep so begin() covers decode and follow-ups batch into one think.
        async def media_prep(animator: ThinkingAnimator) -> str:
            await animator.announce("Расшифровываю голос…")
            audio = await download_voice()
            prompt = voice_use_case.get_prompt_for_transcription(repo)
            try:
                if state == "waiting_voice_again":
                    t1 = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
                    t2 = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
                    text = t1 if len(t1) >= len(t2) else t2
                    if not text:
                        text = t1 or t2 or ""
                    ud.pop("state", None)
                else:
                    text = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
            except Exception as e:
                logger.exception("transcribe failed")
                raise RuntimeError(str(e)[:200]) from e
            if not isinstance(text, str):
                text = str(text or "")
            if not text.strip():
                raise RuntimeError("Не удалось разобрать речь. Запиши ещё раз, чуть дольше и чётче.")
            _maybe_log_voice(update, config, text)
            voice_use_case.save_verified_phrase(repo, text)
            cleaned = text.strip()
            mode = get_ui_mode(ud) or 4
            _persist_voice_transcript(
                update.effective_user.id if update.effective_user else 0,
                mode,
                cleaned,
                chat_max=get_chat_max(ud),
                data_dir=_data_dir(context),
                user_data=ud,
            )
            await animator.announce(f"Расшифровал: {_short_voice(cleaned)}")
            return cleaned

        await _run_user_task(
            update,
            context,
            "",
            source="voice",
            reply_to_message_id=update.message.message_id,
            media_prep=media_prep,
            media_label="Расшифровываю голос…",
        )
        return

    status = await update.message.reply_text(
        "🎙 Расшифровываю голос…",
        reply_to_message_id=update.message.message_id,
    )
    audio = await download_voice()
    prompt = voice_use_case.get_prompt_for_transcription(repo)
    try:
        if state == "waiting_voice_again":
            t1 = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
            t2 = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
            text = t1 if len(t1) >= len(t2) else t2
            if not text:
                text = t1 or t2 or ""
            ud.pop("state", None)
        else:
            text = await asyncio.to_thread(_transcribe_voice_sync, audio, prompt)
    except Exception as e:
        logger.exception("transcribe failed")
        try:
            await status.edit_text("Ошибка распознавания: " + str(e)[:200] + ". Попробуй ещё раз.")
        except Exception:
            await update.message.reply_text("Ошибка распознавания: " + str(e)[:200])
        return

    if not isinstance(text, str):
        text = str(text or "")
    if not text.strip():
        try:
            await status.edit_text("Не удалось разобрать речь. Запиши ещё раз, чуть дольше и чётче.")
        except Exception:
            await update.message.reply_text("Не удалось разобрать речь. Запиши ещё раз.")
        return

    _maybe_log_voice(update, config, text)

    try:
        await status.edit_text(text, reply_markup=voice_confirm_keyboard())
        sent_id = status.message_id
    except Exception:
        sent = await update.message.reply_text(
            text,
            reply_to_message_id=update.message.message_id,
            reply_markup=voice_confirm_keyboard(),
        )
        sent_id = sent.message_id
    ud.setdefault("transcription_by_msg", {})[sent_id] = text
    ud.setdefault("voice_file_id_by_msg", {})[sent_id] = update.message.voice.file_id


def _maybe_log_voice(update: Update, config, text: str) -> None:
    if auth.logging_enabled and update.effective_chat and update.effective_chat.type == "private":
        log_use_case.append_message_log(
            update.effective_chat.id,
            update.effective_user.id,
            getattr(update.effective_user, "username", None) or "",
            text,
            config.LOG_FILE,
        )


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    config = context.bot_data["config"]
    ud = context.user_data
    msg_id = q.message.message_id
    by_msg = ud.get("transcription_by_msg") or {}
    repo = context.bot_data["voice_prompt_repo"]
    data = q.data or ""

    if data == CB_TOS_ACCEPT:
        user = update.effective_user
        if user:
            accept_tos(user.id)
            try:
                await q.edit_message_text(
                    f"Согласие принято (v{_html_escape(tos_version())}). Можно пользоваться ботом.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
            await _send_mode_menu(update, context, prefix="Условия приняты. Выберите режим:")
        return

    if data == CB_TOS_READ or data == CB_PROFILE_TERMS:
        await _send_tos_screen(update, context, edit_message=q.message)
        return

    if data not in {CB_TOS_ACCEPT, CB_TOS_READ, CB_PROFILE_TERMS}:
        user = update.effective_user
        if user and tos_required() and not has_accepted_tos(user.id):
            await _send_tos_screen(update, context, edit_message=q.message)
            return

    if data.startswith(CB_UI_MODE):
        try:
            mode = int(data[len(CB_UI_MODE) :])
        except ValueError:
            return
        await _activate_ui_mode(update, context, mode)
        return

    if data.startswith(CB_REM_ACCEPT):
        rid = data[len(CB_REM_ACCEPT) :]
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

    if data.startswith(CB_REM_CANCEL):
        rid = data[len(CB_REM_CANCEL) :]
        context.bot_data.setdefault("cancelled_reminders", set()).add(rid)
        backend = config.get_reminder_backend()
        rem = reminder_repo.load_reminder(backend, rid)
        reminder_use_case.cancel_reminder(backend, rid)
        user = update.effective_user
        if user:
            _record_ui_reminder_cancel(user.id, rem, rid, data_dir=_data_dir(context))
        try:
            await q.edit_message_text("Напоминание отменено.", reply_markup=None)
        except Exception:
            pass
        context.bot_data.setdefault("_reminder_msg_text", {}).pop(msg_id, None)
        return

    if data.startswith(CB_REM_LIST_CANCEL):
        rid = data[len(CB_REM_LIST_CANCEL) :]
        backend = config.get_reminder_backend()
        rem = reminder_repo.load_reminder(backend, rid)
        ok = reminder_use_case.cancel_reminder(backend, rid)
        user = update.effective_user
        if user and ok:
            _record_ui_reminder_cancel(user.id, rem, rid, data_dir=_data_dir(context))
        if user:
            await _send_reminders_list(
                bot=context.bot,
                chat_id=q.message.chat_id,
                user_id=user.id,
                context=context,
                edit_message=q.message,
            )
        else:
            try:
                await q.edit_message_text("Напоминание отменено." if ok else "Не найдено.", reply_markup=None)
            except Exception:
                pass
        return

    if data == CB_REM_LIST_REFRESH:
        user = update.effective_user
        if not user:
            return
        await _send_reminders_list(
            bot=context.bot,
            chat_id=q.message.chat_id,
            user_id=user.id,
            context=context,
            edit_message=q.message,
        )
        return

    if data == CB_PROFILE_PAY:
        await _send_paywall_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_REF:
        await _send_referral_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_REF_GEN:
        user = update.effective_user
        if not user:
            return
        ensure_ref_link_created(user.id)
        await _send_referral_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_CTX:
        await _send_contexts_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_BACK:
        await _send_profile_card(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_KEY:
        ud["state"] = "waiting_access_key"
        await q.message.reply_text(
            "Пришлите промокод или лицензию Adamat (VIP / заметки) одним сообщением."
        )
        return

    if data == CB_PROFILE_DEBUG:
        user = update.effective_user
        if not user:
            return
        ok, enabled = toggle_debug_tools(user.id)
        if not ok:
            await q.message.reply_text(
                "Подробный статус работы доступен после активации VIP или лицензии на заметки."
            )
            return
        await q.message.reply_text(
            f"Подробный статус: {'включён' if enabled else 'выключен'}."
        )
        await _send_profile_card(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_REMS:
        user = update.effective_user
        if not user:
            return
        await _send_reminders_list(
            bot=context.bot,
            chat_id=q.message.chat_id,
            user_id=user.id,
            context=context,
        )
        return

    if data == CB_PROFILE_REFRESH:
        user = update.effective_user
        if user:
            await _sync_reply_keyboard(update, context, user_id=user.id)
        await _send_profile_card(update, context, edit_message=q.message)
        return

    if data.startswith(CB_PROFILE_RESET):
        user = update.effective_user
        if not user:
            return
        ctx_id = data[len(CB_PROFILE_RESET) :].strip()
        if ctx_id:
            clear_session(user.id, ctx_id, data_dir=_data_dir(context))
            await q.message.reply_text("Диалог очищен. Можно писать новый запрос.")
        await _send_contexts_screen(update, context, edit_message=q.message)
        return

    if data.startswith(CB_NOTE_CONFIRM):
        draft_id = data[len(CB_NOTE_CONFIRM) :]
        try:
            commit_note_draft(draft_id)
            note_draft_repo.mark_status(draft_id, "committed", _drafts_dir(context))
            await q.edit_message_text("Заметка сохранена.", reply_markup=None)
        except Exception:
            await q.message.reply_text("Не удалось сохранить заметку. Попробуйте ещё раз.")
        return

    if data.startswith(CB_NOTE_CANCEL):
        draft_id = data[len(CB_NOTE_CANCEL) :]
        note_draft_repo.mark_status(draft_id, "cancelled", _drafts_dir(context))
        try:
            await q.edit_message_text("Черновик отменён.", reply_markup=None)
        except Exception:
            pass
        return

    if data == CB_DIALOG_STOP:
        ud.pop("ui_mode", None)
        ud.pop("pending_clarify", None)
        ud.pop("pending_cot_continue", None)
        ud.pop("resume_turn_id", None)
        ud.pop("clarify_qid", None)
        if ud.get("state") == "waiting_clarify_text":
            ud.pop("state", None)
        set_deep_research(ud, False)
        await q.message.reply_text(
            "Диалог остановлен.",
            reply_markup=_mode_menu_for(update.effective_user.id, context),
        )
        return

    if data == CB_DIALOG_CLEAR:
        ud.pop("pending_clarify", None)
        ud.pop("pending_cot_continue", None)
        ud.pop("resume_turn_id", None)
        ud.pop("clarify_qid", None)
        if ud.get("state") == "waiting_clarify_text":
            ud.pop("state", None)
        ui_mode = get_ui_mode(ud) or 4
        set_ui_mode(ud, ui_mode)
        uid = update.effective_user.id
        ctx = mode_orchestrator.clear_mode_context(
            uid,
            ui_mode,
            data_dir=_data_dir(context),
            chat_max=get_chat_max(ud),
        )
        _touch_user(
            update,
            context,
            ui_mode=ui_mode,
            chat_max=get_chat_max(ud),
            action="clear_context",
            active_context_id=ctx,
        )
        await q.message.reply_text(
            "Контекст для модели очищен (история + память чата). "
            "Режим сохранён. Сообщения в Telegram остаются — это лента чата.",
            reply_markup=_dialog_keyboard_for(uid, ui_mode, context)
            if ui_mode in (2, 4)
            else _mode_reply_markup_for(uid, ui_mode, context),
        )
        return

    if data == CB_COT_CONTINUE:
        await q.answer("Продолжаю")
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await _resume_after_cot_continue(update, context)
        return

    if data == CB_COT_ABORT:
        await q.answer("Сброс")
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        ud.pop("pending_cot_continue", None)
        ud.pop("resume_turn_id", None)
        ui_mode = get_ui_mode(ud) or 4
        set_ui_mode(ud, ui_mode)
        uid = update.effective_user.id
        ctx = mode_orchestrator.clear_mode_context(
            uid,
            ui_mode,
            data_dir=_data_dir(context),
            chat_max=get_chat_max(ud),
        )
        _touch_user(
            update,
            context,
            ui_mode=ui_mode,
            chat_max=get_chat_max(ud),
            action="clear_context",
            active_context_id=ctx,
        )
        await q.message.reply_text(
            "Контекст сброшен. Сформулируй задачу короче — или нажми Продолжить не надо, уже чисто.",
            reply_markup=_dialog_keyboard_for(uid, ui_mode, context)
            if ui_mode in (2, 4)
            else _mode_reply_markup_for(uid, ui_mode, context),
        )
        return

    if data == CB_CLARIFY_GO:
        await q.answer()
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await _resume_after_clarify(update, context, skipped=False)
        return

    if data == CB_CLARIFY_SKIP:
        await q.answer("Пропуск")
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await _resume_after_clarify(update, context, skipped=True)
        return

    if data.startswith(CB_CLARIFY_CUSTOM):
        qid = data[len(CB_CLARIFY_CUSTOM) :]
        pending = ud.get("pending_clarify") or {}
        if not pending or not qid:
            await q.answer("Нет активного опроса")
            return
        ud["state"] = "waiting_clarify_text"
        ud["clarify_qid"] = qid
        await q.answer()
        await q.message.reply_text(f"Напиши свой ответ на вопрос ({qid}):")
        return

    if data.startswith(CB_CLARIFY_OPT):
        rest = data[len(CB_CLARIFY_OPT) :]
        if ":" not in rest:
            await q.answer()
            return
        qid, idx_s = rest.rsplit(":", 1)
        try:
            idx = int(idx_s)
        except ValueError:
            await q.answer()
            return
        pending = ud.get("pending_clarify") or {}
        questions = list(pending.get("questions") or [])
        qobj = next((x for x in questions if str(x.get("id")) == qid), None)
        opts = list((qobj or {}).get("options") or [])
        if not qobj or idx < 0 or idx >= len(opts):
            await q.answer("Вариант устарел")
            return
        answers = dict(pending.get("answers") or {})
        answers[qid] = str(opts[idx])
        pending["answers"] = answers
        ud["pending_clarify"] = pending
        await q.answer(str(opts[idx])[:40])
        try:
            await q.edit_message_text(
                _format_clarify_message(pending),
                reply_markup=clarify_questions_keyboard(questions),
            )
        except Exception:
            pass
        return

    if data == CB_VOICE_OK:
        text = by_msg.pop(msg_id, None)
        (ud.get("voice_file_id_by_msg") or {}).pop(msg_id, None)
        if text:
            voice_use_case.save_verified_phrase(repo, text)
        try:
            await q.edit_message_text(q.message.text + "\n(Принято)", reply_markup=None)
        except Exception:
            pass
        if text:
            await _run_user_task(update, context, text, source="voice", reply_to_message_id=q.message.message_id)
        return

    if data == CB_VOICE_REWRITE:
        ud["state"] = "waiting_voice_again"
        by_msg.pop(msg_id, None)
        await q.message.reply_text("Пришли голосовое ещё раз")