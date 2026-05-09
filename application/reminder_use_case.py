import re
from datetime import datetime

from infrastructure import groq_llm, reminder_repo


def _strip_reply_block(s: str) -> str:
    s = (s or "").strip()
    m = re.match(r"^```(?:\w*)\s*\n?(.*?)\n?```\s*$", s, re.DOTALL)
    if m:
        return m.group(1).strip()
    return s


def reminder_stage(trigger_at: str, now: datetime) -> str | None:
    try:
        s = trigger_at.replace("Z", "").strip()
        trigger_dt = datetime.fromisoformat(s)
        if trigger_dt.tzinfo:
            trigger_dt = trigger_dt.replace(tzinfo=None)
        now_naive = now.replace(tzinfo=None) if now.tzinfo else now
        delta_min = (trigger_dt - now_naive).total_seconds() / 60.0
    except (ValueError, TypeError):
        return None
    if 0 < delta_min <= 5:
        return "5min_before"
    if -5 < delta_min <= 0:
        return "at_time"
    if -10 < delta_min <= -5:
        return "5min_after"
    if delta_min <= -10:
        return "10min_after"
    return None


def handle_reminder_request(client, user_text: str, current_time: datetime, reminders_dir, prompt_info: dict | None = None, chat_id: int | None = None, user_name: str | None = None) -> tuple[dict | None, str, str]:
    out = groq_llm.reminder_chat(client, user_text, current_time)
    reply = _strip_reply_block(out.get("reply") or "") or "OK"
    reasoning = out.get("reasoning") or ""
    rem = out.get("reminder")
    if not rem or not isinstance(rem, dict):
        return None, reply, reasoning
    rem["created_at"] = current_time.isoformat()
    if chat_id is not None:
        rem["chat_id"] = chat_id
    if user_name is not None:
        rem["user_name"] = user_name or ""
    info = prompt_info if prompt_info is not None else {"type": "text", "text": user_text}
    reminder_repo.save_reminder(reminders_dir, rem, info)
    return rem, reply, reasoning
