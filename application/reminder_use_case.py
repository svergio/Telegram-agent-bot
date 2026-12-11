from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from infrastructure import groq_llm, reminder_repo


def _optional_local_llm_module():
    try:
        from infrastructure import local_llm as mod

        return mod
    except BaseException:
        return None

MOSCOW = ZoneInfo("Europe/Moscow")
KIND_REMINDER = "reminder"
KIND_TIMER = "timer"

STAGE_5MIN_BEFORE = "5min_before"
STAGE_AT_TIME = "at_time"
STAGE_5MIN_AFTER = "5min_after"
STAGE_10MIN_AFTER = "10min_after"
REMINDER_STAGES = (
    STAGE_5MIN_BEFORE,
    STAGE_AT_TIME,
    STAGE_5MIN_AFTER,
    STAGE_10MIN_AFTER,
)


def _strip_reply_block(s: str) -> str:
    s = (s or "").strip()
    m = re.match(r"^```(?:\w*)\s*\n?(.*?)\n?```\s*$", s, re.DOTALL)
    if m:
        return m.group(1).strip()
    return s


def reminder_kind(rem: dict | None) -> str:
    if not rem:
        return KIND_REMINDER
    raw = (rem.get("kind") or KIND_REMINDER).strip().lower()
    return raw if raw in (KIND_REMINDER, KIND_TIMER) else KIND_REMINDER


def max_notification_stages(kind: str) -> int:
    return 1 if kind == KIND_TIMER else 4


def notifications_complete(rem: dict) -> bool:
    kind = reminder_kind(rem)
    sent = rem.get("sent_stages") or []
    if kind == KIND_TIMER:
        return STAGE_AT_TIME in sent or len(sent) >= max_notification_stages(kind)
    if STAGE_10MIN_AFTER in sent:
        return True
    return len(sent) >= max_notification_stages(kind)


def _parse_trigger(trigger_at: str) -> datetime | None:
    try:
        s = (trigger_at or "").strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        trigger_dt = datetime.fromisoformat(s)
        if trigger_dt.tzinfo:
            return trigger_dt.astimezone(MOSCOW).replace(tzinfo=None)
        return trigger_dt
    except (ValueError, TypeError):
        return None


def ensure_future_trigger(
    trigger_at: str,
    *,
    now: datetime | None = None,
    grace_sec: int = 30,
) -> str:
    """Normalize ISO trigger; raise ValueError if not strictly in the future (Moscow)."""
    parsed = _parse_trigger(trigger_at)
    if parsed is None:
        raise ValueError(f"invalid trigger_at: {trigger_at!r}")
    base = now or datetime.now(MOSCOW)
    if base.tzinfo is not None:
        base = base.astimezone(MOSCOW).replace(tzinfo=None)
    else:
        # Assume naive inputs are Moscow wall time.
        pass
    if (parsed - base).total_seconds() < -int(grace_sec):
        raise ValueError(
            f"trigger_at must be in the future (Europe/Moscow); got {trigger_at}, now={base.isoformat()}"
        )
    # Always store Moscow wall time without tz so due_stage comparisons stay consistent.
    return parsed.replace(microsecond=0).isoformat()


def _now_naive(now: datetime) -> datetime:
    return now.replace(tzinfo=None) if now.tzinfo else now


def reminder_stage(trigger_at: str, now: datetime) -> str | None:
    trigger_dt = _parse_trigger(trigger_at)
    if trigger_dt is None:
        return None
    delta_min = (trigger_dt - _now_naive(now)).total_seconds() / 60.0
    if 0 < delta_min <= 5:
        return STAGE_5MIN_BEFORE
    if -5 < delta_min <= 0:
        return STAGE_AT_TIME
    if -10 < delta_min <= -5:
        return STAGE_5MIN_AFTER
    if delta_min <= -10:
        return STAGE_10MIN_AFTER
    return None


def timer_stage(trigger_at: str, now: datetime) -> str | None:
    trigger_dt = _parse_trigger(trigger_at)
    if trigger_dt is None:
        return None
    if (_now_naive(now) - trigger_dt).total_seconds() >= 0:
        return STAGE_AT_TIME
    return None


def due_stage(rem: dict, now: datetime) -> str | None:
    trigger_at = rem.get("trigger_at") or ""
    if not trigger_at:
        return None
    if reminder_kind(rem) == KIND_TIMER:
        return timer_stage(trigger_at, now)
    return reminder_stage(trigger_at, now)


def calendar_now_payload(now: datetime | None = None) -> dict[str, str]:
    dt = now or datetime.now(MOSCOW)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MOSCOW)
    else:
        dt = dt.astimezone(MOSCOW)
    iso = dt.replace(microsecond=0).isoformat()
    weekday_names = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    return {
        "iso": iso,
        "timezone": "Europe/Moscow",
        "weekday": weekday_names[dt.weekday()],
        "iso_week": f"{dt.isocalendar().year}-W{dt.isocalendar().week:02d}",
        "date": dt.strftime("%Y-%m-%d"),
        "time": dt.strftime("%H:%M:%S"),
    }


def build_reminder_record(
    *,
    trigger_at: str,
    message: str,
    user_id: int | None = None,
    chat_id: int | None = None,
    user_name: str | None = None,
    created_at: datetime | None = None,
    kind: str = KIND_REMINDER,
    seconds: int | None = None,
) -> dict[str, Any]:
    created = created_at or datetime.now(MOSCOW)
    if created.tzinfo is None:
        created = created.replace(tzinfo=MOSCOW)
    rec: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "kind": kind if kind in (KIND_REMINDER, KIND_TIMER) else KIND_REMINDER,
        "trigger_at": trigger_at,
        "message": (message or "").strip(),
        "created_at": created.astimezone(MOSCOW).replace(microsecond=0).isoformat(),
        "sent_stages": [],
        "stopped": False,
    }
    if user_id is not None:
        rec["user_id"] = int(user_id)
    if chat_id is not None:
        rec["chat_id"] = chat_id
    if user_name is not None:
        rec["user_name"] = user_name or ""
    if seconds is not None:
        rec["timer_seconds"] = int(seconds)
    return rec


def create_reminder_at(
    trigger_at: str,
    message: str,
    *,
    user_id: int | None = None,
    chat_id: int | None = None,
    user_name: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    normalized = ensure_future_trigger(trigger_at, now=now)
    return build_reminder_record(
        trigger_at=normalized,
        message=message,
        user_id=user_id,
        chat_id=chat_id,
        user_name=user_name,
        created_at=now,
        kind=KIND_REMINDER,
    )


def create_timer(
    seconds: int,
    message: str,
    *,
    user_id: int | None = None,
    chat_id: int | None = None,
    user_name: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    sec = max(1, int(seconds))
    base = now or datetime.now(MOSCOW)
    if base.tzinfo is None:
        base = base.replace(tzinfo=MOSCOW)
    trigger = base + timedelta(seconds=sec)
    trigger_at = trigger.replace(microsecond=0).isoformat()
    return build_reminder_record(
        trigger_at=trigger_at,
        message=message,
        user_id=user_id,
        chat_id=chat_id,
        user_name=user_name,
        created_at=base,
        kind=KIND_TIMER,
        seconds=sec,
    )


def format_fallback_notification(rem: dict, stage: str, now: datetime | None = None) -> str:
    msg = (rem.get("message") or "Reminder").strip()
    kind = reminder_kind(rem)
    when = rem.get("trigger_at") or ""
    if kind == KIND_TIMER:
        return f"⏱ Таймер: {msg}"
    cal = calendar_now_payload(now)
    if stage == STAGE_5MIN_BEFORE:
        return f"Через ~5 минут: {msg}\nЗапланировано: {when}"
    if stage == STAGE_AT_TIME:
        return f"Время. {msg}\nСейчас: {cal['time']}"
    if stage == STAGE_5MIN_AFTER:
        return (
            f"Уже +5 минут — ты проебал. Вставай: {msg}\n"
            f"Было на {when}, сейчас {cal['iso']}"
        )
    if stage == STAGE_10MIN_AFTER:
        return (
            f"Уже +10 минут и ты всё ещё игнорируешь. {msg}. Хватит тянуть.\n"
            f"Было на {when}, сейчас {cal['iso']}"
        )
    return f"Напоминание: {msg}\nЗапланировано: {when}\nСейчас: {cal['iso']}"


def generate_notification_message(
    rem: dict,
    stage: str,
    now: datetime,
    *,
    llm_client: Any = None,
    groq_client: Any = None,
) -> tuple[str, str]:
    message = rem.get("message") or ""
    trigger_at = rem.get("trigger_at") or ""
    user_name = rem.get("user_name") or ""
    reasoning = ""

    local_llm = _optional_local_llm_module()
    if local_llm is not None and hasattr(local_llm, "reminder_notification_message"):
        try:
            text, reasoning = local_llm.reminder_notification_message(
                llm_client,
                message,
                trigger_at,
                stage,
                now,
                user_name,
                kind=reminder_kind(rem),
            )
            text = _strip_reply_block(text or "")
            if text:
                return text, reasoning or ""
        except Exception:
            pass

    if groq_client is not None:
        try:
            text, reasoning = groq_llm.reminder_notification_message(
                groq_client,
                message,
                trigger_at,
                stage,
                now,
                user_name,
            )
            text = _strip_reply_block(text or "")
            if text:
                return text, reasoning or ""
        except Exception:
            pass

    return format_fallback_notification(rem, stage, now), reasoning


def save_reminder_to_backend(
    backend,
    reminder: dict,
    prompt_info: dict | None = None,
    *,
    index_user_rag: bool = True,
) -> str:
    info = prompt_info if prompt_info is not None else {"type": "tool", "text": reminder.get("message") or ""}
    rid = reminder_repo.save_reminder(backend, reminder, info)
    if index_user_rag and reminder.get("user_id") is not None:
        try:
            from infrastructure import user_rag

            user_rag.index_reminder(reminder["user_id"], rid, reminder.get("message") or "")
        except Exception:
            pass
    return rid


def list_user_reminders(backend, user_id: int | None = None, *, active_only: bool = False) -> list[dict]:
    rows = reminder_repo.list_reminders(backend, user_id=user_id)
    if not active_only:
        return rows
    return [r for r in rows if not r.get("stopped") and not notifications_complete(r)]


def cancel_reminder(backend, reminder_id: str, *, user_id: int | None = None) -> bool:
    data = reminder_repo.load_reminder(backend, reminder_id)
    if data is None:
        return False
    if user_id is not None and int(data.get("user_id") or 0) != int(user_id):
        return False
    reminder_repo.update_reminder(backend, reminder_id, {"stopped": True})
    return True


def reschedule_reminder(
    backend,
    reminder_id: str,
    trigger_at: str,
    *,
    now: datetime | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    data = reminder_repo.load_reminder(backend, reminder_id)
    if data is None:
        raise ValueError(f"reminder not found: {reminder_id}")
    if user_id is not None and int(data.get("user_id") or 0) != int(user_id):
        raise ValueError(f"reminder not found: {reminder_id}")
    normalized = ensure_future_trigger(trigger_at, now=now)
    reminder_repo.update_reminder(
        backend,
        reminder_id,
        {
            "trigger_at": normalized,
            "sent_stages": [],
            "stopped": False,
        },
    )
    updated = reminder_repo.load_reminder(backend, reminder_id) or {}
    return {
        "id": reminder_id,
        "kind": reminder_kind(updated),
        "trigger_at": updated.get("trigger_at") or normalized,
        "message": updated.get("message") or "",
        "rescheduled": True,
    }


def handle_reminder_request(client, user_text: str, current_time: datetime, reminders_dir, prompt_info: dict | None = None, chat_id: int | None = None, user_name: str | None = None) -> tuple[dict | None, str, str]:
    out = groq_llm.reminder_chat(client, user_text, current_time)
    reply = _strip_reply_block(out.get("reply") or "") or "OK"
    reasoning = out.get("reasoning") or ""
    rem = out.get("reminder")
    if not rem or not isinstance(rem, dict):
        return None, reply, reasoning
    rem.setdefault("kind", KIND_REMINDER)
    rem["created_at"] = current_time.isoformat()
    if chat_id is not None:
        rem["chat_id"] = chat_id
    if user_name is not None:
        rem["user_name"] = user_name or ""
    info = prompt_info if prompt_info is not None else {"type": "text", "text": user_text}
    reminder_repo.save_reminder(reminders_dir, rem, info)
    return rem, reply, reasoning