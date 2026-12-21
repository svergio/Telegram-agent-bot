from __future__ import annotations

import asyncio
import io
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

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
from domain.access import get_access_policy
from domain.user_profile import (
    _max_active,
    accept_tos,
    apply_referral,
    ensure_ref_link_created,
    format_limits_compact,
    format_quota_badge,
    format_quota_layers_compact,
    format_quota_layers_line,
    free_5h_reset_available,
    get_or_create_profile,
    has_accepted_tos,
    mark_referral_trial,
    partner_funnel_stats,
    quota_exhausted_message,
    redeem_code,
    referral_link,
    remaining_quotas,
    reset_window_5h,
    tariff_label,
    toggle_debug_tools,
)
from config import (
    chat_model,
    legal_contact,
    partner_rate_percent,
    partner_withdraw_min_rub,
    payment_url,
    paywall_ref_bonus_images,
    paywall_ref_bonus_max,
    paywall_ref_bonus_smart,
    privacy_url,
    product_name,
    profile_banner_path,
    terms_url,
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
    VOICE_NOTES_BUFFER_KEY,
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
from infrastructure.turn_cancel import (
    TurnCancelledError,
    cancel_user_turns,
    user_turn_scope,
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
    CB_PARTNER_ACCRUALS,
    CB_PARTNER_PAYOUTS,
    CB_PARTNER_QR,
    CB_PARTNER_REQ,
    CB_PARTNER_WITHDRAW,
    CB_PARTNER_WITHDRAW_BAL,
    CB_PROFILE_BACK,
    CB_PROFILE_BALANCE,
    CB_PROFILE_CTX,
    CB_PROFILE_DEBUG,
    CB_PROFILE_GIFT,
    CB_PROFILE_KEY,
    CB_PROFILE_PAY,
    CB_PROFILE_REF,
    CB_PROFILE_REF_GEN,
    CB_PROFILE_REFRESH,
    CB_PROFILE_REMS,
    CB_PROFILE_RESET,
    CB_PROFILE_RESET5H,
    CB_PROFILE_SHOP,
    CB_PROFILE_TERMS,
    CB_RESET5H_FREE,
    CB_RESET5H_PAID,
    CB_SHOP_BUY,
    CB_TOPUP,
    CB_TOPUP_CANCEL,
    CB_TOPUP_PAY,
    CB_TOPUP_START,
    CB_LIMITS,
    CB_TOS_ACCEPT,
    CB_TOS_READ,
    CB_UPSELL_SNOOZE,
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
    balance_inline_keyboard,
    clarify_questions_keyboard,
    cot_continue_keyboard,
    contexts_inline_keyboard,
    dialog_reply_keyboard,
    exhausted_inline_keyboard,
    gift_inline_keyboard,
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
    reset5h_inline_keyboard,
    shop_inline_keyboard,
    tos_consent_keyboard,
    topup_providers_inline_keyboard,
    upsell_inline_keyboard,
    BTN_LIMITS,
    reminder_confirm_keyboard,
    reminders_list_keyboard,
    reminders_reply_keyboard,
    voice_confirm_keyboard,
)
from interfaces.message_batcher import MessageBatcher
from infrastructure.turn_recovery import clear_pending, take_all_for_recovery, upsert_pending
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
    from telegram.error import NetworkError, RetryAfter, TimedOut

    from interfaces.tg_rate_limit import get_tg_write_gate

    gate = get_tg_write_gate()
    last_exc: BaseException | None = None
    for attempt in range(1, 4):
        try:
            return await gate.call(
                lambda: bot.send_message(
                    chat_id=chat_id,
                    text=text,
                    reply_to_message_id=reply_to_message_id,
                    **kwargs,
                ),
                kind="deliver",
            )
        except BadRequest as exc:
            # BadRequest subclasses NetworkError — handle before transient retries.
            if reply_to_message_id is not None and is_reply_not_found(exc):
                logger.info("reply target missing chat_id=%s; retry without reply_to", chat_id)
                return await gate.call(
                    lambda: bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_to_message_id=None,
                        **kwargs,
                    ),
                    kind="deliver",
                )
            raise
        except RetryAfter as exc:
            last_exc = exc
            delay = float(getattr(exc, "retry_after", 1) or 1)
            await asyncio.sleep(min(max(delay, 0.5), 120.0))
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            if attempt >= 3:
                break
            await asyncio.sleep(0.6 * attempt)
    assert last_exc is not None
    raise last_exc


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
    uid = int(user_id)
    try:
        _batcher(context).end(uid)
    except Exception:
        pass
    owns_global = False
    try:
        from infrastructure.usage_tracker import read_live

        live = read_live(data_dir=_data_dir(context)) or {}
        owns_global = int(live.get("user_id") or 0) == uid
    except Exception:
        owns_global = False
    try:
        from infrastructure.redis_client import get_redis

        r = get_redis()
        if r is not None:
            keys = [f"bot:gen:{uid}", f"bot:followup:{uid}"]
            if owns_global:
                keys.extend(["bot:turn:active", "bot:live"])
            r.delete(*keys)
    except Exception:
        pass
    if owns_global:
        try:
            from infrastructure.usage_tracker import live_path

            path = live_path(_data_dir(context))
            if path.is_file():
                path.unlink()
        except Exception:
            pass


_TRANSIENT_USER_DATA_KEYS = (
    "ui_mode",
    "pending_clarify",
    "pending_cot_continue",
    "resume_turn_id",
    "clarify_qid",
    "clarify_block",
    "clarify_depth",
    "pending_media_task",
    "last_user_task",
    "state",
    "topup_amount",
    "last_transcription",
    VOICE_NOTES_BUFFER_KEY,
)


async def _abort_active_turns(
    user_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    chat_id: int | None = None,
) -> dict[str, int]:
    uid = int(user_id)
    was_generating = int(_batcher(context).is_generating(uid))
    tokens = cancel_user_turns(uid)
    broker_stats = _broker(context).cancel_for_user(uid, chat_id=chat_id)
    # Yield once so cancelled tasks delete ThinkingAnimator status and release TurnBroker lock immediately.
    await asyncio.sleep(0)
    try:
        _batcher(context).reset(uid)
    except Exception:
        logger.debug("batcher reset failed on abort", exc_info=True)
    _clear_stuck_turn(uid, context)
    if chat_id is not None:
        try:
            clear_pending(chat_id=int(chat_id), user_id=uid, data_dir=_data_dir(context))
        except Exception:
            logger.debug("clear_pending failed on abort", exc_info=True)
    return {
        "was_generating": was_generating,
        "tokens": tokens,
        **broker_stats,
    }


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


def _sub_until_line(profile: dict[str, Any]) -> str | None:
    raw = profile.get("max_until") or profile.get("vip_until")
    if not raw:
        return None
    text = str(raw)
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        return dt.strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return str(raw)[:19]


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
    balance = int(prof.get("balance_rub") or 0)
    until = _sub_until_line(prof)
    tariff_rows = [
        ("План", plan),
        ("Баланс", f"{balance} ₽"),
    ]
    if until:
        tariff_rows.append(("До", until))
    tariff_rows.extend(
        [
            ("Умный чат", format_quota_layers_line(prof, "smart_chat")),
            ("Режим MAX", format_quota_layers_line(prof, "max_chat")),
            ("Арт / ИИ", format_quota_layers_line(prof, "images")),
            ("Таймеры", _quota_line(prof, "reminders", unit="активных")),
        ]
    )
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
                    ("Баланс", f"{balance} ₽"),
                    ("Статус", "Активен"),
                ]
            ),
            "",
            "<b>Тариф и лимиты (5ч · День · Месяц)</b>",
            _pre_tree(tariff_rows),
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
    show_debug = bool(
        prof.get("obsidian_unlocked")
        or prof.get("is_vip")
        or _max_active(prof)
    )
    markup = profile_inline_keyboard(
        show_debug=show_debug,
        debug_on=bool(prof.get("debug_tools_enabled")),
        rem_count=rem_count,
        tariff_short=tariff_label(prof, short=True),
        limits_compact=format_limits_compact(prof),
        is_vip=bool(prof.get("is_vip")) or not get_access_policy().paywall_active(),
        show_paywall=get_access_policy().paywall_active(),
        balance_rub=balance,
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
        "• квоты Free×1 / VIP×5 / MAX×20 (5ч + день + месяц)",
        "• партнёрка: разовый токен-буст + 50% с пополнений",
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
    if not get_access_policy().tos_required():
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
    bal = int(prof.get("balance_rub") or 0)
    text = "\n".join(
        [
            f"<b>{_html_escape(brand.upper())} — ТАРИФЫ</b>",
            f"<i>Текущий план: {_html_escape(plan)}. Баланс: {bal} ₽.</i>",
            "",
            "<b>Подписки</b>",
            _pre_tree(
                [
                    ("VIP ×5", "2990 ₽ · 30 дней · лимиты ×5"),
                    ("MAX ×20", "14990 ₽ · 30 дней · лимиты ×20"),
                ]
            ),
            "",
            "<i>Покупка списывает баланс. Пополните баланс или активируйте промокод.</i>",
        ]
    )
    return text, paywall_inline_keyboard(payment_url=payment_url())


def _build_shop_screen(user_id: int) -> tuple[str, Any]:
    brand = product_name()
    prof = get_or_create_profile(user_id)
    bal = int(prof.get("balance_rub") or 0)
    text = "\n".join(
        [
            f"<b>МАГАЗИН {_html_escape(brand.upper())}</b>",
            f"<i>Баланс: {bal} ₽ · без реальной оплаты (демо).</i>",
            "",
            "Подписки VIP×5 / MAX×20, пакеты к дневному лимиту, поштучные генерации с разными ценами, сброс окна 5ч.",
        ]
    )
    return text, shop_inline_keyboard()


def _build_balance_screen(user_id: int) -> tuple[str, Any]:
    prof = get_or_create_profile(user_id)
    bal = int(prof.get("balance_rub") or 0)
    ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
    ledger = list(ps.get("shop_ledger") or [])[:5]
    lines = [
        f"<b>БАЛАНС</b>",
        f"<i>Сейчас: {bal} ₽ · пополнение: сумма → способ оплаты → код.</i>",
        "",
        "<b>Последние операции</b>",
    ]
    if not ledger:
        lines.append("<i>Пока пусто.</i>")
    else:
        for row in ledger:
            if not isinstance(row, dict):
                continue
            lines.append(
                f"• {_html_escape(str(row.get('sku') or ''))}: "
                f"{row.get('amount')} ₽ · {_html_escape(str(row.get('note') or ''))}"
            )
    return "\n".join(lines), balance_inline_keyboard()


def _build_limits_screen(user_id: int) -> str:
    prof = get_or_create_profile(user_id)
    plan = tariff_label(prof)
    until = _sub_until_line(prof)
    rows = [
        ("План", plan),
        ("Баланс", f"{int(prof.get('balance_rub') or 0)} ₽"),
    ]
    if until:
        rows.append(("До", until))
    rows.extend(
        [
            ("Умный чат", format_quota_layers_line(prof, "smart_chat")),
            ("Режим MAX", format_quota_layers_line(prof, "max_chat")),
            ("Арт / ИИ", format_quota_layers_line(prof, "images")),
            ("Таймеры", format_quota_layers_line(prof, "reminders")),
        ]
    )
    return "\n".join(
        [
            "<b>ЛИМИТЫ (5ч · День · Месяц)</b>",
            _pre_tree(rows),
        ]
    )


def _build_gift_screen(user_id: int) -> tuple[str, Any]:
    prof = get_or_create_profile(user_id)
    bal = int(prof.get("balance_rub") or 0)
    text = "\n".join(
        [
            "<b>ПОДАРИТЬ ДРУГУ</b>",
            f"<i>С баланса ({bal} ₽) выпускается одноразовый код GIFT-…</i>",
            "",
            "VIP ×5 · 30 дней, MAX ×20 · 30 дней или сертификат 500 ₽.",
        ]
    )
    return text, gift_inline_keyboard()


def _build_reset5h_screen(user_id: int) -> tuple[str, Any]:
    prof = get_or_create_profile(user_id)
    free_ok = free_5h_reset_available(prof)
    text = "\n".join(
        [
            "<b>СБРОС ЛИМИТА 5 ЧАСОВ</b>",
            "<i>Обнуляет только окно 5ч. День и месяц не трогаем.</i>",
            "",
            f"Бесплатный сброс сегодня: {'доступен' if free_ok else 'уже использован'}.",
            "Платный сброс — 149 ₽ с баланса.",
        ]
    )
    return text, reset5h_inline_keyboard(free_available=free_ok)


def _build_referral_screen(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> tuple[str, Any]:
    brand = product_name()
    prof = get_or_create_profile(user_id)
    stats = partner_funnel_stats(prof)
    boost = stats["token_boost"]
    link_created = bool(prof.get("ref_link_created"))
    ref = referral_link(user_id, _bot_username(context)) if link_created else ""
    method = stats.get("payout_method") or "не задан"
    details = stats.get("payout_details") or "не указаны"
    rate = partner_rate_percent()
    blocks = [
        f"<b>ПАРТНЁРСКАЯ ПРОГРАММА {_html_escape(brand.upper())}</b>",
        "<blockquote>Приглашайте друзей по своей ссылке: получайте разовый буст токенов за старт и "
        f"{rate}% в рублях с каждого пополнения. Выводите заработанное удобным способом.</blockquote>",
        "",
        "<b>Статистика</b>",
        _pre_tree(
            [
                ("Приглашено", str(stats["invited"])),
                ("Пробник", f"{stats['trial']} ({stats['trial_pct']}%)"),
                ("Оплата", f"{stats['paid']} ({stats['paid_pct']}%)"),
                ("Токен-буст", f"+{boost['smart']} / +{boost['max']} / +{boost['images']} (разово)"),
                ("Баланс", f"{float(stats['partner_balance']):.2f} ₽"),
                ("Способ", str(method)),
                ("Реквизиты", str(details)),
            ]
        ),
        "",
        f"<b>Ставка {rate}%</b>",
        f"<blockquote>Пример: платёж 540 ₽ → бонус {540 * rate / 100:.1f} ₽</blockquote>",
        f"<i>Вывод доступен от {partner_withdraw_min_rub()} ₽</i>",
    ]
    if link_created and ref:
        blocks.insert(2, "")
        blocks.insert(3, "<b>Ваша ссылка</b>")
        blocks.insert(4, f"<code>{_html_escape(ref)}</code>")
    else:
        blocks.append("")
        blocks.append("<i>Сгенерируйте персональную ссылку кнопкой ниже.</i>")
    return "\n".join(blocks), referral_inline_keyboard(
        ref_link=ref,
        link_created=link_created,
        payout_method=str(method),
    )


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


async def _send_shop_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_shop_screen(user.id)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_balance_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_balance_screen(user.id)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_gift_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_gift_screen(user.id)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_reset5h_screen(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    edit_message=None,
) -> None:
    user = update.effective_user
    if not user:
        return
    text, markup = _build_reset5h_screen(user.id)
    await _edit_or_send_html(update, context, text, markup, edit_message=edit_message)


async def _send_partner_qr(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if not user or not chat:
        return
    ensure_ref_link_created(user.id)
    link = referral_link(user.id, _bot_username(context))
    png = get_access_policy().build_referral_qr_png(link)
    if not png:
        await context.bot.send_message(chat_id=chat.id, text=f"QR недоступен. Ссылка:\n{link}")
        return
    await context.bot.send_photo(
        chat_id=chat.id,
        photo=io.BytesIO(png),
        caption=f"Партнёрская ссылка\n<code>{_html_escape(link)}</code>",
        parse_mode=ParseMode.HTML,
    )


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
    now = datetime.now(reminder_use_case.MOSCOW).replace(tzinfo=None)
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
            text, reasoning = await asyncio.to_thread(
                reminder_use_case.generate_notification_message,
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
        smart_quota=format_quota_layers_compact(prof, "smart_chat"),
        max_quota=format_quota_layers_compact(prof, "max_chat"),
        tariff_short=tariff_label(prof, short=True),
    )


def _reminders_keyboard_for(user_id: int, context: ContextTypes.DEFAULT_TYPE):
    data_dir = _data_dir(context)
    stats = session_stats(user_id, CONTEXT_MODE_1, data_dir=data_dir)
    short = format_stats_short(stats)
    prof = get_or_create_profile(user_id)
    return reminders_reply_keyboard(
        clear_badge=short,
        rem_quota=format_quota_layers_compact(prof, "reminders"),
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
            "reminders": format_quota_layers_compact(prof, "reminders"),
            "smart_chat": format_quota_layers_compact(prof, "smart_chat"),
            "max_chat": format_quota_layers_compact(prof, "max_chat"),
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
    policy = get_access_policy()
    if policy.paywall_active():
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
    if args and user_id and policy.paywall_active():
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
                    f"+{paywall_ref_bonus_images()} арт (разово после 1-го запроса)"
                )
                prefix = (
                    f"Партнёрская ссылка принята. После первого запроса пригласившему "
                    f"начислится разовый буст: {bonus}. Также 50% с ваших пополнений.\n\n"
                    + prefix
                )
                try:
                    await context.bot.send_message(
                        chat_id=referrer_id,
                        text=(
                            f"По вашей партнёрской ссылке {product_name()} присоединился новый пользователь.\n"
                            f"После его первого запроса — разовый токен-буст: {bonus}. "
                            f"Далее 50% с пополнений."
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
    if not update.effective_user:
        return
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id if update.effective_chat else None
    stats = await _abort_active_turns(user_id, context, chat_id=chat_id)

    try:
        drafts_dir = _drafts_dir(context)
        for draft in note_draft_repo.list_pending_for_user(user_id, drafts_dir):
            note_draft_repo.mark_status(draft.draft_id, "cancelled", drafts_dir)
    except Exception:
        logger.debug("note draft cancel skipped on /stop", exc_info=True)

    try:
        auth.cancel_registration_wait(user_id)
    except Exception:
        logger.debug("registration wait cancel skipped on /stop", exc_info=True)

    try:
        if get_access_policy().paywall_active():
            from domain import shop as shop_mod

            shop_mod.clear_pending_topup(user_id)
    except Exception:
        logger.debug("pending topup clear skipped on /stop", exc_info=True)

    ud = context.user_data
    if ud is not None:
        for key in _TRANSIENT_USER_DATA_KEYS:
            ud.pop(key, None)
        set_chat_max(ud, False)
        set_deep_research(ud, False)

    data_dir = _data_dir(context)
    try:
        await asyncio.to_thread(
            mode_orchestrator.hard_reset_user_contexts,
            user_id,
            data_dir=data_dir,
        )
    except Exception:
        logger.exception("hard reset contexts failed user_id=%s", user_id)

    ringing_stopped = False
    config = context.bot_data.get("config")
    if config is not None and chat_id is not None:
        try:
            backend = config.get_reminder_backend()
            if not (isinstance(backend, Path) and not backend.is_dir()):
                ringing = [
                    r
                    for r in reminder_repo.list_reminders(backend)
                    if r.get("chat_id") == chat_id
                    and not r.get("stopped")
                    and bool(r.get("sent_stages"))
                    and not reminder_use_case.notifications_complete(r)
                ]
                if ringing:
                    last = max(ringing, key=lambda r: r.get("created_at") or "")
                    reminder_repo.update_reminder(backend, last["id"], {"stopped": True})
                    ringing_stopped = True
        except Exception:
            logger.debug("ringing reminder check on /stop failed", exc_info=True)

    _touch_user(
        update,
        context,
        ui_mode=None,
        chat_max=False,
        deep_research=False,
        action="hard_reset",
    )
    if await _require_tos(update, context):
        return

    aborted = any(
        stats.get(k, 0) > 0
        for k in ("was_generating", "tokens", "cancelled_tasks", "removed_queued", "was_active")
    )
    if aborted:
        prefix = "Хард-ресет выполнен: активный запрос и очередь остановлены, сессии, локи и workspace очищены."
    else:
        prefix = "Хард-ресет выполнен: сессии, память чата, локи и workspace очищены."
    if ringing_stopped:
        prefix += "\nАктивное уведомление напоминания тоже остановлено."
    await _send_mode_menu(update, context, prefix=prefix)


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
_ANIMATION_SUFFIXES = {".gif"}
_VIDEO_SUFFIXES = {".mp4", ".webm", ".mov"}
_VOICE_SUFFIXES = {".ogg", ".oga", ".opus"}
_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a"}


def _media_kind(name: str, mime: str = "") -> str:
    suffix = Path(name).suffix.lower()
    mt = (mime or "").lower()
    if suffix in _ANIMATION_SUFFIXES or mt == "image/gif":
        return "animation"
    if suffix in _IMAGE_SUFFIXES or mt.startswith("image/"):
        return "photo"
    if suffix in _VIDEO_SUFFIXES or mt.startswith("video/"):
        return "video"
    if suffix in _VOICE_SUFFIXES or mt in {"audio/ogg", "audio/opus"}:
        return "voice"
    if suffix in _AUDIO_SUFFIXES or mt.startswith("audio/"):
        return "audio"
    return "document"


def _path_inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _allowed_media_roots(user_id: int) -> list[Path]:
    roots: list[Path] = []
    try:
        from infrastructure.tools_workspace import workspace_root

        roots.append(workspace_root(user_id))
    except Exception:
        pass
    try:
        from config import media_dir

        roots.append(media_dir())
    except Exception:
        pass
    try:
        from infrastructure.tools_external import _MEDIA_TEMP_DIR

        roots.append(_MEDIA_TEMP_DIR)
    except Exception:
        pass
    return roots


async def _resolve_media_paths(
    paths: list[str],
    *,
    user_id: int = 0,
    ui_mode: int = 0,
) -> list[Path | dict]:
    """Return local Path objects and/or pg media dicts {filename, data, mime}."""
    out: list[Path | dict] = []
    uid = int(user_id or 0)
    allowed_roots = _allowed_media_roots(uid) if uid > 0 else []
    for raw in paths:
        item = (raw or "").strip()
        if not item:
            continue
        if item.startswith("pg://media/"):
            if uid <= 0:
                continue
            try:
                from infrastructure.postgres_db import load_media_blob

                blob = load_media_blob(item, user_id=uid, is_admin=False)
                if blob and int(blob.get("user_id") or 0) == uid:
                    out.append(blob)
            except Exception:
                logger.exception("load pg media failed %s", item)
            continue
        try:
            p = Path(item)
            if p.is_symlink():
                continue
            if p.is_file() and any(_path_inside(root, p) for root in allowed_roots):
                out.append(p.resolve())
                continue
        except OSError:
            pass
        if int(ui_mode) == 2 and not Path(item).is_absolute():
            try:
                from infrastructure.second_brain_connector import (
                    get_connector,
                    is_protected_vault_rel,
                )

                rel = item.replace("\\", "/").lstrip("/")
                if ".." in Path(rel).parts or is_protected_vault_rel(rel):
                    continue
                vault = get_connector().vault.resolve()
                candidate = (vault / rel).resolve()
                if candidate.is_symlink():
                    continue
                if candidate.is_file() and _path_inside(vault, candidate):
                    out.append(candidate)
            except Exception:
                pass
    return out


async def _tg_send_with_retry(coro_factory, *, label: str) -> None:
    """Retry transient Telegram failures (Bad Gateway / timeout / flood)."""
    from telegram.error import NetworkError, RetryAfter, TimedOut

    from interfaces.tg_rate_limit import get_tg_write_gate

    gate = get_tg_write_gate()
    last_exc: BaseException | None = None
    for attempt in range(1, 4):
        try:
            await gate.call(coro_factory, kind="deliver")
            return
        except RetryAfter as exc:
            last_exc = exc
            delay = float(getattr(exc, "retry_after", 1) or 1)
            await asyncio.sleep(min(max(delay, 0.5), 120.0))
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            logger.warning(
                "tg media transient fail attempt=%s/%s label=%s err=%s",
                attempt,
                3,
                label,
                exc,
            )
            if attempt >= 3:
                break
            await asyncio.sleep(0.8 * attempt)
        except Exception as exc:
            last_exc = exc
            break
    assert last_exc is not None
    raise last_exc


def _media_log_item(item) -> str:
    if isinstance(item, dict):
        data = item.get("data") or b""
        size = len(data) if isinstance(data, (bytes, bytearray)) else 0
        return (
            f"pg://media/{item.get('media_id')}"
            f" name={item.get('filename')}"
            f" mime={item.get('mime_type')}"
            f" bytes={size}"
        )
    return str(item)


_TG_MEDIA_TIMEOUTS = {
    "read_timeout": 120.0,
    "write_timeout": 120.0,
    "connect_timeout": 30.0,
    "pool_timeout": 30.0,
}

_TG_SEND_METHODS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "animation": ("send_animation", "animation", {}),
    "photo": ("send_photo", "photo", {}),
    "video": ("send_video", "video", {"supports_streaming": True}),
    "voice": ("send_voice", "voice", {}),
    "audio": ("send_audio", "audio", {}),
}


def _named_bytesio(data: bytes, name: str) -> io.BytesIO:
    bio = io.BytesIO(data)
    bio.name = name
    bio.seek(0)
    return bio


async def _deliver_media_item(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    *,
    name: str,
    kind: str,
    open_fh: Callable[[], Any],
    label_prefix: str = "",
) -> None:
    spec = _TG_SEND_METHODS.get(kind)
    if spec:
        method, field, extra = spec

        async def _typed():
            with open_fh() as fh:
                return await getattr(context.bot, method)(
                    chat_id=chat_id, **{field: fh}, **extra, **_TG_MEDIA_TIMEOUTS
                )

        try:
            await _tg_send_with_retry(_typed, label=f"{label_prefix}{kind}:{name}")
            return
        except Exception:
            logger.exception("%s failed %s — trying document", method, name)

    async def _doc():
        with open_fh() as fh:
            return await context.bot.send_document(
                chat_id=chat_id,
                document=fh,
                filename=name,
                **_TG_MEDIA_TIMEOUTS,
            )

    await _tg_send_with_retry(_doc, label=f"{label_prefix}doc:{name}")


async def _send_media(
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    paths: list[str],
    *,
    user_id: int = 0,
    ui_mode: int = 0,
) -> int:
    """Send media; returns number of items successfully handed to Telegram."""
    resolved = await _resolve_media_paths(paths, user_id=user_id, ui_mode=ui_mode)
    logger.info(
        "send_media count=%s resolved=%s raw=%s",
        len(resolved),
        [_media_log_item(r) for r in resolved],
        paths,
    )
    if paths and not resolved:
        logger.warning("media paths missing: %s", paths)
        try:
            await _safe_send_message(
                context.bot,
                chat_id,
                "Не удалось приложить картинку — файл не найден. Попробуй ещё раз.",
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
            try:
                await _deliver_media_item(
                    context,
                    chat_id,
                    name=name,
                    kind=_media_kind(name, mime),
                    open_fh=lambda _data=data, _name=name: _named_bytesio(_data, _name),
                    label_prefix="pg-",
                )
                sent += 1
            except Exception:
                logger.exception("send pg media failed %s", name)
            continue
        path = item
        try:
            await _deliver_media_item(
                context,
                chat_id,
                name=path.name,
                kind=_media_kind(path.name),
                open_fh=lambda _path=path: _path.open("rb"),
            )
            sent += 1
        except Exception:
            logger.exception("send_document failed %s", path)
    return sent


async def _send_media_or_warn(
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    paths: list[str],
    *,
    user_id: int = 0,
    ui_mode: int = 0,
) -> int:
    """Send media and tell the user if Telegram delivery failed after retries."""
    wanted = len([p for p in (paths or []) if str(p).strip()])
    if wanted <= 0:
        return 0
    sent = await _send_media(
        chat_id, context, paths, user_id=user_id, ui_mode=ui_mode
    )
    if sent < wanted:
        logger.error(
            "media deliver incomplete chat_id=%s sent=%s wanted=%s paths=%s",
            chat_id,
            sent,
            wanted,
            paths,
        )
        try:
            await _safe_send_message(
                context.bot,
                chat_id,
                "Картинка сгенерирована, но вложение в Telegram не дошло "
                "(сеть/API). Напиши «пришли ещё раз» — повторю отправку.",
            )
        except Exception:
            logger.debug("media-fail notice failed", exc_info=True)
    return sent


def _format_clarify_message(payload: dict) -> str:
    from interfaces.keyboards import clarify_active_question

    summary = str(payload.get("summary") or "Нужны уточнения").strip()
    questions = list(payload.get("questions") or [])
    answers = dict(payload.get("answers") or {})
    active = clarify_active_question(questions, answers)
    total = len(questions)
    done = sum(1 for q in questions if str(answers.get(str(q.get("id") or "")) or "").strip())
    lines = [f"Уточню перед работой:\n{summary}", ""]
    if done:
        lines.append(f"Отвечено {done}/{total}:")
        for q in questions:
            qid = str(q.get("id") or "")
            text = str(q.get("text") or "").strip()
            ans = answers.get(qid)
            if ans and text:
                lines.append(f"✓ {text} → {ans}")
        lines.append("")
    if active:
        step = done + 1
        lines.append(f"Вопрос {step}/{total}:")
        lines.append(str(active.get("text") or "").strip())
        lines.append("")
        lines.append("Выбери вариант или «Своё…».")
    else:
        lines.append("Все ответы собраны — жми «Погнали» или «Пропустить».")
    return "\n".join(lines).strip()


def _merge_clarify_into_task(task: str, answers: dict, *, skipped: bool = False) -> str:
    base = (task or "").rstrip()
    if skipped and not answers:
        return (
            f"{base}\n\n"
            "[clarify] Пользователь пропустил уточнения — работай с тем что есть, "
            "явные допущения коротко озвучь в ответе. Запрещено снова вызывать clarify_ask_."
        )
    lines = [f"- {k}: {v}" for k, v in (answers or {}).items() if str(v).strip()]
    block = "\n".join(lines) if lines else "(ответов нет)"
    return (
        f"{base}\n\n[clarify] Уточнения пользователя:\n{block}\n"
        "Продолжай работу с этими ответами. Запрещено снова вызывать clarify_ask_."
    )


def _clarify_all_answered(pending: dict) -> bool:
    questions = list(pending.get("questions") or [])
    answers = dict(pending.get("answers") or {})
    if not questions:
        return False
    for q in questions:
        qid = str(q.get("id") or "")
        if not qid or not str(answers.get(qid) or "").strip():
            return False
    return True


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
    answers = dict(payload.get("answers") or {})
    ud["pending_clarify"] = {
        "task": task,
        "summary": payload.get("summary") or "",
        "questions": questions,
        "answers": answers,
        "chat_max": get_chat_max(ud),
        "ui_mode": ui_mode,
        "round": int(ud.get("clarify_depth") or 1),
    }
    ud.pop("state", None)
    text = _format_clarify_message(ud["pending_clarify"])
    reply_kb = _dialog_keyboard_for(user.id, ui_mode, context) if ui_mode in (2, 4) else None
    await _safe_send_message(
        context.bot,
        chat.id,
        text,
        reply_to_message_id=reply_to_message_id,
        reply_markup=clarify_questions_keyboard(questions, answers=answers),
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
    # One clarify round per user task — resume must not re-enter clarify_ask_.
    ud["clarify_block"] = True
    task = str(pending.get("task") or "").strip()
    if not task:
        await update.effective_message.reply_text("Нечего продолжать — пришли новый запрос.")
        return
    answers = dict(pending.get("answers") or {})
    ui_mode = int(pending.get("ui_mode") or get_ui_mode(ud) or 4)
    set_ui_mode(ud, ui_mode)
    if pending.get("chat_max") is not None:
        set_chat_max(ud, bool(pending.get("chat_max")))
    merged = _merge_clarify_into_task(task, answers, skipped=skipped)
    # Don't reply_to the bot's own clarify card — looks like self-reply in Telegram.
    await _run_user_task(
        update,
        context,
        merged,
        source="clarify_resume",
        reply_to_message_id=None,
    )


async def _record_clarify_answer(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    qid: str,
    answer: str,
    edit_message: Any | None = None,
) -> None:
    ud = context.user_data
    pending = ud.get("pending_clarify") or {}
    if not pending or not qid:
        return
    answers = dict(pending.get("answers") or {})
    answers[qid] = str(answer)[:500]
    pending["answers"] = answers
    ud["pending_clarify"] = pending
    questions = list(pending.get("questions") or [])
    if _clarify_all_answered(pending):
        if edit_message is not None:
            try:
                await edit_message.edit_text(
                    _format_clarify_message(pending),
                    reply_markup=None,
                )
            except Exception:
                pass
        msg = update.effective_message
        if msg is not None:
            await msg.reply_text("Принял ответы — продолжаю.")
        await _resume_after_clarify(update, context, skipped=False)
        return
    text = _format_clarify_message(pending)
    kb = clarify_questions_keyboard(questions, answers=answers)
    if edit_message is not None:
        try:
            await edit_message.edit_text(text, reply_markup=kb)
            return
        except Exception:
            pass
    if update.effective_message is not None:
        await update.effective_message.reply_text(text, reply_markup=kb)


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
        ud = context.user_data
        # After user already answered once — never ask again in the same chain.
        if source == "clarify_resume" or ud.get("clarify_block"):
            logger.info(
                "clarify suppressed source=%s block=%s",
                source,
                bool(ud.get("clarify_block")),
            )
        else:
            ud["clarify_depth"] = int(ud.get("clarify_depth") or 0) + 1
            await _deliver_clarify_pause(
                update,
                context,
                ui_mode=ui_mode,
                task=original_task or (ud.get("last_user_task") or ""),
                payload=outcome.clarify,
                reply_to_message_id=reply_to_message_id,
            )
            return
    media = list(outcome.media_paths)
    if ui_mode == 2:
        media.extend(outcome.vault_image_paths)
    media_names = [
        Path(str(p)).name
        for p in media
        if str(p).strip() and not str(p).startswith("pg://")
    ]
    # Callback on bot clarify card → never thread-reply to ourselves.
    if source in {"clarify_resume", "cot_continue"}:
        reply_to_message_id = None

    if outcome.paused == "cot_continue":
        if media:
            uid = update.effective_user.id if update.effective_user else 0
            await _send_media_or_warn(
                chat_id, context, media, user_id=uid, ui_mode=ui_mode
            )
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
    answer = (outcome.answer or "").strip()
    lame = {
        "",
        "Продолжаю с твоими уточнениями.",
        "Продолжаю с твоими уточнениями",
        "Продолжаю по твоим уточнениям.",
        "Продолжаю по твоим уточнениям",
        "Готово.",
    }
    if answer in lame or not answer:
        if media_names:
            files = ", ".join(f"`{n}`" for n in media_names[:3])
            answer = f"Вот файл — держи: {files}"
        elif source == "clarify_resume" or context.user_data.get("clarify_block"):
            answer = (
                "Не получилось собрать файлы в downloads/|output/. "
                "Продолжи задачу — положи продукт через workspace_run в output/."
            )
        else:
            answer = "Готово." if outcome.ok else "Не удалось обработать запрос."
    elif media_names and not any(n in answer for n in media_names):
        files = ", ".join(f"`{n}`" for n in media_names[:3])
        answer = f"{answer.rstrip()}\n\nВот файл — держи: {files}"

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

    user_id = int(user.id) if user else 0
    data_dir = _data_dir(context)
    try:
        # Text first («держи файл»), then attachment — not a silent dump + self-reply.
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
                await _safe_send_message(
                    context.bot,
                    chat_id,
                    "Черновик выше — подтверди кнопкой под ним.",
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
        if media:
            await _send_media_or_warn(
                chat_id, context, media, user_id=user_id, ui_mode=ui_mode
            )
        if user_id:
            clear_pending(chat_id=chat_id, user_id=user_id, data_dir=data_dir)
    except Exception as exc:
        logger.exception("deliver answer failed chat_id=%s", chat_id)
        if user_id:
            upsert_pending(
                chat_id=chat_id,
                user_id=user_id,
                task=str(original_task or context.user_data.get("last_user_task") or ""),
                source=source,
                ui_mode=ui_mode,
                chat_max=get_chat_max(context.user_data),
                username=_username_of(update),
                pending_answer=answer,
                status="deliver_failed",
                error=str(exc)[:200],
                data_dir=data_dir,
            )
        raise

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
        def _done(fut: asyncio.Future) -> None:
            try:
                fut.result()
            except Exception:
                logger.debug("plan checklist update failed", exc_info=True)

        try:
            fut = asyncio.run_coroutine_threadsafe(
                animator.apply_plan_snapshot(plan), loop
            )
            fut.add_done_callback(_done)
        except Exception:
            logger.debug("plan checklist schedule failed", exc_info=True)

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
                clarify_block=bool(
                    source == "clarify_resume" or context.user_data.get("clarify_block")
                ),
            )
        except (asyncio.CancelledError, TurnCancelledError) as exc:
            outcome = AgentRunOutcome(
                ok=False,
                answer="",
                trace=[],
                media_paths=[],
                reminder_ids=[],
                draft_id=None,
                vault_image_paths=[],
                error="cancelled",
            )
            raise asyncio.CancelledError("turn cancelled") from exc
        except Exception as exc:
            logger.exception("agent turn failed user=%s mode=%s source=%s", user_id, ui_mode, source)
            err_txt = str(exc or "").strip()
            low = err_txt.lower()
            if "timed out" in low or "timeout" in low:
                err_label = f"timeout: {err_txt[:120]}"
            else:
                err_label = (err_txt[:120] if err_txt else "internal error")
            outcome = AgentRunOutcome(
                ok=False,
                answer="",
                trace=[],
                media_paths=[],
                reminder_ids=[],
                draft_id=None,
                vault_image_paths=[],
                error=err_label,
            )
    finally:
        err_code = None
        if not outcome.ok:
            raw_err = (outcome.error or "internal").strip().lower()
            err_code = (
                "timeout"
                if ("timeout" in raw_err or "timed out" in raw_err)
                else (outcome.error or "internal")[:120]
            )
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
    except (asyncio.CancelledError, TurnCancelledError) as exc:
        outcome = AgentRunOutcome(
            ok=False,
            answer="",
            trace=[],
            media_paths=[],
            reminder_ids=[],
            draft_id=None,
            vault_image_paths=[],
            error="cancelled",
        )
        raise asyncio.CancelledError("turn cancelled") from exc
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
            if raw_err == "cancelled":
                err_code = "cancelled"
            elif "timeout" in raw_err:
                err_code = "timeout"
            else:
                err_code = "internal"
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
        # Fresh user turn — allow one clarify round again.
        ud.pop("clarify_block", None)
        ud["clarify_depth"] = 0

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
        policy = get_access_policy()
        if quota_kind:
            gate = policy.can_run(user_id, quota_kind)
            if not gate.ok:
                await animator.stop(delete_status=True, keep_log=False)
                payload = policy.exhausted_payload(user_id, quota_kind, gate.message or "")
                lead = gate.message or quota_exhausted_message(quota_kind)
                markup = exhausted_inline_keyboard(
                    free_reset=bool(payload.get("free_reset")),
                    layer=str(payload.get("layer") or "day"),
                )
                await _safe_send_message(
                    context.bot,
                    chat_id,
                    lead,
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
            data_dir = _data_dir(context)
            upsert_pending(
                chat_id=chat_id,
                user_id=user_id,
                task=body,
                source=source,
                ui_mode=ui_mode,
                chat_max=get_chat_max(ud),
                username=_username_of(update),
                status="running",
                data_dir=data_dir,
            )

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
                    # Always consume after a finished turn (incl. deliverable_failed):
                    # GPU/time already burned; free retries invite essay-without-files abuse.
                    if outcome.ok and quota_kind:
                        policy.consume(user_id, quota_kind)
                        mark_referral_trial(user_id)
                        nudge = policy.low_quota_nudge(user_id, quota_kind)
                        if not nudge:
                            nudge = policy.after_turn_nudge(user_id)
                        else:
                            policy.note_turn(user_id)
                        if nudge and nudge.get("text"):
                            try:
                                await context.bot.send_message(
                                    chat_id=chat_id,
                                    text=str(nudge["text"]),
                                    reply_markup=upsell_inline_keyboard(),
                                )
                            except Exception:
                                pass
                        else:
                            policy.note_turn(user_id)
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
                upsert_pending(
                    chat_id=chat_id,
                    user_id=user_id,
                    task=body,
                    source=turn_source,
                    ui_mode=ui_mode,
                    chat_max=get_chat_max(ud),
                    username=_username_of(update),
                    status="running",
                    data_dir=data_dir,
                )
        finally:
            try:
                from infrastructure import agent_planner

                agent_planner.clear_all_for_user(user_id)
            except Exception:
                pass
            await animator.stop(delete_status=True, keep_log=False)

    with user_turn_scope(user_id) as cancel_token:
        try:
            if quota_kind:
                policy = get_access_policy()
                gate = policy.can_run(user_id, quota_kind)
                if not gate.ok:
                    payload = policy.exhausted_payload(user_id, quota_kind, gate.message or "")
                    markup = exhausted_inline_keyboard(
                        free_reset=bool(payload.get("free_reset")),
                        layer=str(payload.get("layer") or "day"),
                    )
                    lead = gate.message or quota_exhausted_message(quota_kind)
                    await _safe_send_message(
                        context.bot,
                        chat_id,
                        lead,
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
        except (asyncio.CancelledError, TurnCancelledError):
            logger.info("user turn cancelled user=%s chat=%s", user_id, chat_id)
            try:
                clear_pending(chat_id=chat_id, user_id=user_id, data_dir=_data_dir(context))
            except Exception:
                logger.debug("clear_pending after cancel failed", exc_info=True)
        finally:
            if not cancel_token.cancelled:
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

    if ud.get("state") == "waiting_topup_amount":
        from config import topup_max_amount

        raw = text.replace(" ", "").replace("₽", "").strip()
        try:
            amt = int(raw)
        except ValueError:
            amt = 0
        cap = topup_max_amount()
        if amt <= 0:
            await update.message.reply_text("Пришлите сумму пополнения числом, например 2990.")
            return
        if cap > 0 and amt > cap:
            await update.message.reply_text(f"Максимум пополнения: {cap} ₽.")
            return
        ud["topup_amount"] = amt
        ud["state"] = "waiting_topup_provider"
        await update.message.reply_text(
            f"Сумма: <b>{amt} ₽</b>\nВыберите способ оплаты:",
            parse_mode=ParseMode.HTML,
            reply_markup=topup_providers_inline_keyboard(),
        )
        return

    if ud.get("state") == "waiting_topup_confirm":
        from domain import shop as shop_mod

        ok, msg = shop_mod.confirm_topup(user_id, text)
        if ok:
            ud.pop("state", None)
            ud.pop("topup_amount", None)
            await update.message.reply_text(msg)
            await _send_balance_screen(update, context)
            await _sync_reply_keyboard(update, context, user_id=user_id)
        else:
            await update.message.reply_text(msg)
        return

    if text == BTN_LIMITS or text.startswith("Лимиты"):
        await update.message.reply_text(
            _build_limits_screen(user_id),
            parse_mode=ParseMode.HTML,
        )
        return

    if ud.get("state") == "waiting_partner_requisites":
        ud.pop("state", None)
        parts = [p.strip() for p in text.replace(":", "|").split("|", 1)]
        method = parts[0] if parts else ""
        details = parts[1] if len(parts) > 1 else ""
        ok, msg = get_access_policy().set_payout_requisites(user_id, method, details)
        await update.message.reply_text(msg)
        await _send_referral_screen(update, context)
        return

    if ud.get("state") == "waiting_clarify_text":
        pending = ud.get("pending_clarify") or {}
        qid = str(ud.pop("clarify_qid", "") or "")
        ud.pop("state", None)
        if not pending or not qid:
            ud.pop("pending_clarify", None)
            await update.message.reply_text("Уточнение сброшено — пришли новый запрос.")
            return
        await _record_clarify_answer(
            update,
            context,
            qid=qid,
            answer=text[:500],
            edit_message=None,
        )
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
        chat_id = update.effective_chat.id if update.effective_chat else None
        await _abort_active_turns(user_id, context, chat_id=chat_id)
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
            "Контекст для модели очищен (история + память чата + файлы workspace/песочницы). "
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


async def _answer_cb(q, text: str | None = None) -> None:
    try:
        if text:
            await q.answer(str(text)[:200])
        else:
            await q.answer()
    except Exception:
        pass


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    config = context.bot_data["config"]
    ud = context.user_data
    msg_id = q.message.message_id
    by_msg = ud.get("transcription_by_msg") or {}
    repo = context.bot_data["voice_prompt_repo"]
    data = q.data or ""
    # Answer once up-front except for branches that need a custom toast.
    _defer_answer = data in {
        CB_COT_CONTINUE,
        CB_COT_ABORT,
        CB_CLARIFY_GO,
        CB_CLARIFY_SKIP,
        CB_CLARIFY_CUSTOM,
    } or data.startswith(CB_CLARIFY_OPT)
    if not _defer_answer:
        await _answer_cb(q)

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
        if user and get_access_policy().tos_required() and not has_accepted_tos(user.id):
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
        user = update.effective_user
        rem = reminder_repo.load_reminder(config.get_reminder_backend(), rid)
        if not user or not rem or int(rem.get("user_id") or 0) != int(user.id):
            try:
                await q.edit_message_text("Напоминание не найдено.", reply_markup=None)
            except Exception:
                pass
            return
        context.bot_data.setdefault("confirmed_reminders", set()).add(rid)
        try:
            await q.edit_message_text(q.message.text + "\n(Принято)", reply_markup=None)
        except Exception:
            pass
        context.bot_data.setdefault("_reminder_msg_text", {}).pop(msg_id, None)
        if rem.get("trigger_at"):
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
        user = update.effective_user
        backend = config.get_reminder_backend()
        rem = reminder_repo.load_reminder(backend, rid)
        if not user or not rem or int(rem.get("user_id") or 0) != int(user.id):
            try:
                await q.edit_message_text("Напоминание не найдено.", reply_markup=None)
            except Exception:
                pass
            return
        context.bot_data.setdefault("cancelled_reminders", set()).add(rid)
        reminder_use_case.cancel_reminder(backend, rid, user_id=user.id)
        _record_ui_reminder_cancel(user.id, rem, rid, data_dir=_data_dir(context))
        try:
            await q.edit_message_text("Напоминание отменено.", reply_markup=None)
        except Exception:
            pass
        context.bot_data.setdefault("_reminder_msg_text", {}).pop(msg_id, None)
        return

    if data.startswith(CB_REM_LIST_CANCEL):
        rid = data[len(CB_REM_LIST_CANCEL) :]
        user = update.effective_user
        backend = config.get_reminder_backend()
        rem = reminder_repo.load_reminder(backend, rid)
        ok = False
        if user and rem and int(rem.get("user_id") or 0) == int(user.id):
            ok = reminder_use_case.cancel_reminder(backend, rid, user_id=user.id)
            if ok:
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

    if data == CB_PROFILE_SHOP:
        await _send_shop_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_BALANCE:
        await _send_balance_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_GIFT:
        await _send_gift_screen(update, context, edit_message=q.message)
        return

    if data == CB_PROFILE_RESET5H:
        await _send_reset5h_screen(update, context, edit_message=q.message)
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

    if data == CB_PARTNER_QR:
        await _send_partner_qr(update, context)
        return

    if data == CB_PARTNER_WITHDRAW:
        user = update.effective_user
        if not user:
            return
        ok, msg = get_access_policy().request_withdraw(user.id, to_bot_balance=False)
        await q.message.reply_text(msg)
        if ok:
            await _send_referral_screen(update, context, edit_message=q.message)
        return

    if data == CB_PARTNER_WITHDRAW_BAL:
        user = update.effective_user
        if not user:
            return
        ok, msg = get_access_policy().request_withdraw(user.id, to_bot_balance=True)
        await q.message.reply_text(msg)
        await _send_referral_screen(update, context, edit_message=q.message)
        return

    if data == CB_PARTNER_REQ:
        ud["state"] = "waiting_partner_requisites"
        await q.message.reply_text(
            "Пришлите способ и реквизиты одним сообщением.\n"
            "Формат: СБП|телефон  или  Карта|номер  или  USDT|кошелёк  или  Баланс бота|-"
        )
        return

    if data == CB_PARTNER_ACCRUALS:
        user = update.effective_user
        if not user:
            return
        prof = get_or_create_profile(user.id)
        ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
        rows = list(ps.get("accruals") or [])[:10]
        if not rows:
            await q.message.reply_text("Начислений пока нет.")
        else:
            lines = ["История начислений:"]
            for row in rows:
                if isinstance(row, dict):
                    lines.append(
                        f"• +{row.get('bonus')} ₽ с платежа {row.get('payment')} ₽ "
                        f"(user {row.get('from_user')})"
                    )
            await q.message.reply_text("\n".join(lines))
        return

    if data == CB_PARTNER_PAYOUTS:
        user = update.effective_user
        if not user:
            return
        prof = get_or_create_profile(user.id)
        ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
        rows = list(ps.get("payouts") or [])[:10]
        if not rows:
            await q.message.reply_text("Выводов пока нет.")
        else:
            lines = ["История выводов:"]
            for row in rows:
                if isinstance(row, dict):
                    lines.append(
                        f"• {row.get('amount')} ₽ · {row.get('method')} · {row.get('status')}"
                    )
            await q.message.reply_text("\n".join(lines))
        return

    if data.startswith(CB_SHOP_BUY):
        user = update.effective_user
        if not user:
            return
        sku = data[len(CB_SHOP_BUY) :].strip()
        ok, msg = get_access_policy().purchase(user.id, sku)
        await q.message.reply_text(msg)
        if sku.startswith("gift_"):
            await _send_gift_screen(update, context, edit_message=q.message)
        elif sku.startswith("topup_"):
            await _send_balance_screen(update, context, edit_message=q.message)
        else:
            await _send_shop_screen(update, context, edit_message=q.message)
        return

    if data == CB_TOPUP_START:
        user = update.effective_user
        if not user:
            return
        ud = context.user_data
        ud["state"] = "waiting_topup_amount"
        ud.pop("topup_amount", None)
        await q.message.reply_text(
            "Введите сумму пополнения в рублях (числом).\n"
            "Дальше: способ оплаты → код подтверждения."
        )
        return

    if data == CB_TOPUP_CANCEL:
        from domain import shop as shop_mod

        user = update.effective_user
        ud = context.user_data
        ud.pop("state", None)
        ud.pop("topup_amount", None)
        if user:
            shop_mod.clear_pending_topup(user.id)
        await q.message.reply_text("Пополнение отменено.")
        await _send_balance_screen(update, context, edit_message=q.message)
        return

    if data.startswith(CB_TOPUP_PAY):
        from domain import shop as shop_mod

        user = update.effective_user
        if not user:
            return
        ud = context.user_data
        provider_id = data[len(CB_TOPUP_PAY) :].strip()
        amt = int(ud.get("topup_amount") or 0)
        if amt <= 0:
            ud["state"] = "waiting_topup_amount"
            await q.message.reply_text("Сначала введите сумму пополнения числом.")
            return
        ok, instructions, _pending = shop_mod.start_topup(user.id, amt, provider_id)
        if not ok:
            await q.message.reply_text(instructions)
            return
        ud["state"] = "waiting_topup_confirm"
        await q.message.reply_text(
            instructions,
            parse_mode=ParseMode.HTML,
        )
        await q.message.reply_text("Пришлите код подтверждения одним сообщением.")
        return

    if data.startswith(CB_TOPUP):
        user = update.effective_user
        if not user:
            return
        raw_amt = data[len(CB_TOPUP) :].strip()
        try:
            amt = int(raw_amt)
        except ValueError:
            amt = 0
        ok, msg = get_access_policy().demo_topup(user.id, amt)
        await q.message.reply_text(msg)
        await _send_balance_screen(update, context, edit_message=q.message)
        return

    if data == CB_LIMITS:
        user = update.effective_user
        if not user:
            return
        await q.message.reply_text(
            _build_limits_screen(user.id),
            parse_mode=ParseMode.HTML,
        )
        return

    if data == CB_RESET5H_FREE:
        user = update.effective_user
        if not user:
            return
        ok, msg = reset_window_5h(user.id, paid=False)
        await q.message.reply_text(msg)
        await _send_reset5h_screen(update, context, edit_message=q.message)
        return

    if data == CB_RESET5H_PAID:
        user = update.effective_user
        if not user:
            return
        ok, msg = reset_window_5h(user.id, paid=True)
        await q.message.reply_text(msg)
        await _send_reset5h_screen(update, context, edit_message=q.message)
        return

    if data == CB_UPSELL_SNOOZE:
        user = update.effective_user
        if user:
            get_access_policy().snooze_upsell(user.id)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await q.message.reply_text("Ок, напомню позже.")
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
            f"Пришлите промокод или лицензию {product_name()} (VIP / заметки / GIFT-…) одним сообщением."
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
        from infrastructure.session_repo import VALID_CONTEXT_IDS

        ctx_id = data[len(CB_PROFILE_RESET) :].strip()
        if ctx_id and ctx_id in VALID_CONTEXT_IDS:
            clear_session(user.id, ctx_id, data_dir=_data_dir(context))
            await q.message.reply_text("Диалог очищен. Можно писать новый запрос.")
        await _send_contexts_screen(update, context, edit_message=q.message)
        return

    if data.startswith(CB_NOTE_CONFIRM):
        draft_id = data[len(CB_NOTE_CONFIRM) :]
        user = update.effective_user
        draft = note_draft_repo.load_draft(draft_id, _drafts_dir(context))
        if not user or draft is None or int(draft.user_id) != int(user.id):
            try:
                await q.edit_message_text("Черновик не найден.", reply_markup=None)
            except Exception:
                pass
            return
        try:
            commit_note_draft(draft_id)
            note_draft_repo.mark_status(draft_id, "committed", _drafts_dir(context))
            await q.edit_message_text("Заметка сохранена.", reply_markup=None)
        except Exception:
            await q.message.reply_text("Не удалось сохранить заметку. Попробуйте ещё раз.")
        return

    if data.startswith(CB_NOTE_CANCEL):
        draft_id = data[len(CB_NOTE_CANCEL) :]
        user = update.effective_user
        draft = note_draft_repo.load_draft(draft_id, _drafts_dir(context))
        if not user or draft is None or int(draft.user_id) != int(user.id):
            try:
                await q.edit_message_text("Черновик не найден.", reply_markup=None)
            except Exception:
                pass
            return
        note_draft_repo.mark_status(draft_id, "cancelled", _drafts_dir(context))
        try:
            await q.edit_message_text("Черновик отменён.", reply_markup=None)
        except Exception:
            pass
        return

    if data == CB_DIALOG_STOP:
        chat_id = update.effective_chat.id if update.effective_chat else None
        await _abort_active_turns(update.effective_user.id, context, chat_id=chat_id)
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
            "Контекст для модели очищен (история + память чата + файлы workspace/песочницы). "
            "Режим сохранён. Сообщения в Telegram остаются — это лента чата.",
            reply_markup=_dialog_keyboard_for(uid, ui_mode, context)
            if ui_mode in (2, 4)
            else _mode_reply_markup_for(uid, ui_mode, context),
        )
        return

    if data == CB_COT_CONTINUE:
        await _answer_cb(q, "Продолжаю")
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await _resume_after_cot_continue(update, context)
        return

    if data == CB_COT_ABORT:
        await _answer_cb(q, "Сброс")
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
        await _answer_cb(q)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        await _resume_after_clarify(update, context, skipped=False)
        return

    if data == CB_CLARIFY_SKIP:
        await _answer_cb(q, "Пропуск")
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
            await _answer_cb(q, "Нет активного опроса")
            return
        ud["state"] = "waiting_clarify_text"
        ud["clarify_qid"] = qid
        await _answer_cb(q)
        await q.message.reply_text(f"Напиши свой ответ на вопрос ({qid}):")
        return

    if data.startswith(CB_CLARIFY_OPT):
        rest = data[len(CB_CLARIFY_OPT) :]
        if ":" not in rest:
            await _answer_cb(q)
            return
        qid, idx_s = rest.rsplit(":", 1)
        try:
            idx = int(idx_s)
        except ValueError:
            await _answer_cb(q)
            return
        pending = ud.get("pending_clarify") or {}
        questions = list(pending.get("questions") or [])
        qobj = next((x for x in questions if str(x.get("id")) == qid), None)
        opts = list((qobj or {}).get("options") or [])
        if not qobj or idx < 0 or idx >= len(opts):
            await _answer_cb(q, "Вариант устарел")
            return
        await _answer_cb(q, str(opts[idx])[:40])
        await _record_clarify_answer(
            update,
            context,
            qid=qid,
            answer=str(opts[idx]),
            edit_message=q.message,
        )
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


async def recover_pending_turns_after_restart(application: Any) -> None:
    """After rebuild/crash: warn users and requeue unfinished tasks / undelivered answers."""
    items = take_all_for_recovery()
    if not items:
        return
    bot = application.bot
    broker: TurnBroker = application.bot_data.get("turn_broker") or TurnBroker()
    application.bot_data["turn_broker"] = broker
    batcher: MessageBatcher = application.bot_data.get("message_batcher") or MessageBatcher()
    application.bot_data["message_batcher"] = batcher
    logger.info("recovering pending turns count=%s", len(items))

    for item in items:
        try:
            chat_id = int(item.get("chat_id"))
            user_id = int(item.get("user_id"))
        except (TypeError, ValueError):
            continue
        task = str(item.get("task") or "").strip()
        answer = str(item.get("pending_answer") or "").strip()
        status = str(item.get("status") or "")
        ui_mode = item.get("ui_mode")
        try:
            ui_mode_i = int(ui_mode) if ui_mode is not None else 4
        except (TypeError, ValueError):
            ui_mode_i = 4
        chat_max = bool(item.get("chat_max"))
        username = str(item.get("username") or "")

        if answer and status == "deliver_failed":
            try:
                await _safe_send_message(
                    bot,
                    chat_id,
                    "Бот перезапустился во время отправки ответа. Досылаю результат предыдущей задачи:",
                )
                await send_formatted_chunks(bot, chat_id, answer)
                clear_pending(chat_id=chat_id, user_id=user_id)
            except Exception:
                logger.exception("recover deliver_failed failed chat_id=%s", chat_id)
                upsert_pending(
                    chat_id=chat_id,
                    user_id=user_id,
                    task=task,
                    source=str(item.get("source") or "recovery"),
                    ui_mode=ui_mode_i,
                    chat_max=chat_max,
                    username=username,
                    pending_answer=answer,
                    status="deliver_failed",
                    error="recovery_send_failed",
                )
            continue

        if not task:
            try:
                await _safe_send_message(
                    bot,
                    chat_id,
                    "Бот перезапустился. Предыдущая задача прервалась — пришли запрос ещё раз.",
                )
            except Exception:
                logger.debug("recovery notice failed chat_id=%s", chat_id, exc_info=True)
            continue

        try:
            await _safe_send_message(
                bot,
                chat_id,
                "Бот перезапустился / была ошибка. Подхватываю незавершённую задачу и ставлю снова в очередь…",
            )
        except Exception:
            logger.debug("recovery queue notice failed chat_id=%s", chat_id, exc_info=True)

        async def _run_one(
            *,
            _chat_id: int = chat_id,
            _user_id: int = user_id,
            _task: str = task,
            _ui_mode: int = ui_mode_i,
            _chat_max: bool = chat_max,
            _username: str = username,
            _source: str = str(item.get("source") or "recovery"),
        ) -> None:
            upsert_pending(
                chat_id=_chat_id,
                user_id=_user_id,
                task=_task,
                source=_source,
                ui_mode=_ui_mode,
                chat_max=_chat_max,
                username=_username,
                status="running",
            )
            batcher.begin(_user_id)
            animator = ThinkingAnimator(bot, _chat_id, debug_tools=False)
            await animator.start()
            with user_turn_scope(_user_id) as cancel_token:
                try:

                    def _sync() -> AgentRunOutcome:
                        return run_agent_turn(
                            user_id=_user_id,
                            ui_mode=_ui_mode,
                            task=_task,
                            chat_id=_chat_id,
                            backend=None,
                            llm=application.bot_data.get("llm"),
                            on_step=None,
                            data_dir=None,
                            drafts_dir=None,
                            chat_max=_chat_max,
                            turn_id="",
                            on_plan_change=None,
                        )

                    outcome = await asyncio.to_thread(_sync)
                    text = (outcome.answer or "").strip() or (
                        "Готово." if outcome.ok else "Не удалось обработать восстановленный запрос."
                    )
                    media = list(outcome.media_paths or [])
                    if media:
                        try:
                            ctx = type("Ctx", (), {"bot": bot})()
                            await _send_media_or_warn(
                                _chat_id,
                                ctx,
                                media,
                                user_id=_user_id,
                                ui_mode=_ui_mode,
                            )
                        except Exception:
                            logger.debug("recovery media send failed", exc_info=True)
                    await send_formatted_chunks(bot, _chat_id, text)
                    clear_pending(chat_id=_chat_id, user_id=_user_id)
                except (asyncio.CancelledError, TurnCancelledError):
                    logger.info("recovery turn cancelled chat_id=%s user_id=%s", _chat_id, _user_id)
                    clear_pending(chat_id=_chat_id, user_id=_user_id)
                    raise
                except Exception as exc:
                    logger.exception("recovery requeue failed chat_id=%s", _chat_id)
                    upsert_pending(
                        chat_id=_chat_id,
                        user_id=_user_id,
                        task=_task,
                        source="recovery",
                        ui_mode=_ui_mode,
                        chat_max=_chat_max,
                        username=_username,
                        status="deliver_failed",
                        error=str(exc)[:200],
                    )
                    try:
                        await _safe_send_message(
                            bot,
                            _chat_id,
                            "Не удалось автоматически добить прошлую задачу. Пришли её ещё раз текстом.",
                        )
                    except Exception:
                        pass
                finally:
                    await animator.stop(delete_status=True, keep_log=False)
                    if not cancel_token.cancelled:
                        batcher.end(_user_id)

        try:
            await broker.run(
                chat_id,
                _run_one,
                user_id=user_id,
                username=username,
            )
        except asyncio.CancelledError:
            logger.info("recovery broker cancelled chat_id=%s", chat_id)
        except Exception:
            logger.exception("recovery broker failed chat_id=%s", chat_id)