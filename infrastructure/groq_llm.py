import json
import re
from datetime import datetime

REMINDER_MODEL = "qwen/qwen3-32b"

_THINK_PATTERN = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)


def _split_think_and_content(raw: str) -> tuple[str, str]:
    content = (raw or "").strip()
    think = ""
    m = _THINK_PATTERN.search(content)
    if m:
        think = m.group(1).strip()
        content = (_THINK_PATTERN.sub("", content).strip() or "").strip()
    return think, content


def _system_prompt(now: datetime) -> str:
    return f"""Current date and time: {now.isoformat()}
You are a reminder assistant. The user sends a message (text or transcribed voice). If they ask to be reminded of something, respond with JSON only:
{{"reminder": {{"trigger_at": "<ISO datetime when to remind>", "message": "<reminder text>"}}, "reply": "<reply to user>"}}
If they do NOT ask for a reminder, respond with:
{{"reminder": null, "reply": "<reply>"}}

Rules for "reply": write a normal, friendly reply in Russian (about 40-60 words). Do not be laconic: acknowledge what they asked, confirm the reminder or explain briefly. Plain text only: no markdown, no backticks, no code blocks, no asterisks for bold.
Always return exactly one valid JSON object, no other text."""


def reminder_chat(client, user_text: str, current_time: datetime) -> dict:
    sys = _system_prompt(current_time)
    r = client.chat.completions.create(
        model=REMINDER_MODEL,
        messages=[
            {"role": "system", "content": sys},
            {"role": "user", "content": user_text.strip() or "(empty)"},
        ],
        response_format={"type": "json_object"},
        reasoning_format="parsed",
    )
    msg = r.choices[0].message
    raw = (msg.content or "").strip()
    think_from_content, rest = _split_think_and_content(raw)
    parse_raw = rest if rest else raw
    out = json.loads(parse_raw)
    reasoning = (getattr(msg, "reasoning", None) or "").strip() or think_from_content
    if reasoning:
        out["reasoning"] = reasoning
    return out


def _notification_prompt(reminder_message: str, trigger_at: str, stage: str, user_name: str, now: datetime) -> str:
    stage_desc = {
        "5min_before": "мягко напомнить",
        "at_time": "строго напомнить, время пришло",
        "5min_after": "агрессивнее — опоздали на 5 минут",
        "10min_after": "ещё агрессивнее — опоздали на 10 минут",
    }
    tone = stage_desc.get(stage, "напомнить")
    name_part = f" Обращайся к пользователю по имени: {user_name}." if user_name else ""
    return f"""Current time: {now.isoformat()}
Напиши одно короткое сообщение на русском для напоминания.
Дело: {reminder_message}
Время срабатывания: {trigger_at}
Тон: {tone}.{name_part}
Верни только текст сообщения, без кавычек и без JSON."""


def reminder_notification_message(client, reminder_message: str, trigger_at: str, stage: str, now: datetime, user_name: str = "") -> tuple[str, str]:
    prompt = _notification_prompt(reminder_message, trigger_at, stage, user_name or "", now)
    r = client.chat.completions.create(
        model=REMINDER_MODEL,
        messages=[{"role": "user", "content": prompt}],
        reasoning_format="parsed",
    )
    msg = r.choices[0].message
    raw = (msg.content or "").strip()
    think_from_content, text = _split_think_and_content(raw)
    if not text:
        text = raw
    reasoning = (getattr(msg, "reasoning", None) or "").strip() or think_from_content
    return text, reasoning
