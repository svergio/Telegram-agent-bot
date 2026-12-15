from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from application.mode_orchestrator import (
    build_tools_for_mode,
    normalize_ui_mode,
    skills_append_for_mode,
    system_prompt_base_for_mode,
)
from infrastructure.context_compress import headroom_model_limit
from infrastructure.session_repo import (
    format_stats_detail,
    load_session_messages,
    resolve_context_id,
    session_stats,
)

_SUMMARY_PREFIXES = (
    "[Сводка предыдущего диалога",
    "[Сводка",
    "[Session summary",
    "[prior_summary]",
)

_TOKEN_COUNTER: Any | None = None
_TOKEN_COUNTER_FAILED = False


def _token_counter() -> Any | None:
    global _TOKEN_COUNTER, _TOKEN_COUNTER_FAILED
    if _TOKEN_COUNTER is not None:
        return _TOKEN_COUNTER
    if _TOKEN_COUNTER_FAILED:
        return None
    try:
        from headroom.providers.openai import OpenAITokenCounter

        _TOKEN_COUNTER = OpenAITokenCounter("gpt-4o")
        return _TOKEN_COUNTER
    except Exception:
        _TOKEN_COUNTER_FAILED = True
        return None


def estimate_tokens(text: str) -> int:
    raw = text or ""
    if not raw:
        return 0
    counter = _token_counter()
    if counter is not None:
        try:
            return max(0, int(counter.count_text(raw)))
        except Exception:
            pass
    return max(1, len(raw) // 3)


def _msg_text(msg: Any) -> str:
    content = getattr(msg, "content", None)
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            else:
                parts.append(str(block))
        text = "\n".join(parts)
    else:
        text = str(content or "")
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        try:
            text = f"{text}\n{json.dumps(tool_calls, ensure_ascii=False, default=str)}"
        except Exception:
            text = f"{text}\n{tool_calls}"
    return text


def _is_summary_message(text: str) -> bool:
    t = (text or "").lstrip()
    return any(t.startswith(p) for p in _SUMMARY_PREFIXES)


def _tools_schema_text(tools: list[Any]) -> str:
    parts: list[str] = []
    for tool in tools:
        name = str(getattr(tool, "name", "") or "")
        desc = str(getattr(tool, "description", "") or "")
        schema = ""
        args_schema = getattr(tool, "args_schema", None)
        if args_schema is not None:
            try:
                if hasattr(args_schema, "model_json_schema"):
                    schema = json.dumps(
                        args_schema.model_json_schema(),
                        ensure_ascii=False,
                        default=str,
                    )
                elif hasattr(args_schema, "schema"):
                    schema = json.dumps(args_schema.schema(), ensure_ascii=False, default=str)
            except Exception:
                schema = ""
        parts.append(f"{name}\n{desc}\n{schema}".rstrip())
    return "\n\n".join(p for p in parts if p)


def _fmt_k(n: int) -> str:
    n = int(n or 0)
    if n >= 1000:
        s = f"{n / 1000:.1f}".rstrip("0").rstrip(".")
        return f"{s}k"
    return str(n)


def estimate_context_breakdown(
    user_id: int,
    ui_mode: int,
    *,
    chat_max: bool = False,
    data_dir: Path | None = None,
    backend: Any = "/tmp",
) -> dict[str, Any]:
    mode = normalize_ui_mode(ui_mode)
    chat_max_flag = bool(chat_max) and mode == 4
    context_id = resolve_context_id(mode, chat_max=chat_max_flag)
    limit = headroom_model_limit(chat_max=chat_max_flag)

    system_text = system_prompt_base_for_mode(mode, chat_max=chat_max_flag)
    skills_text = skills_append_for_mode(mode, chat_max=chat_max_flag)
    try:
        tools = build_tools_for_mode(
            mode,
            user_id=int(user_id),
            chat_id=int(user_id),
            backend=backend,
            chat_max=chat_max_flag,
        )
        tools_text = _tools_schema_text(tools)
    except Exception:
        tools_text = ""

    summary_parts: list[str] = []
    dialog_parts: list[str] = []
    try:
        msgs = load_session_messages(user_id, context_id, data_dir=data_dir)
    except Exception:
        msgs = []
    for msg in msgs:
        text = _msg_text(msg)
        if not text:
            continue
        if _is_summary_message(text):
            summary_parts.append(text)
        else:
            dialog_parts.append(text)

    segments = [
        {"id": "system", "label": "Системный промпт", "tokens": estimate_tokens(system_text)},
        {"id": "tools", "label": "Инструменты", "tokens": estimate_tokens(tools_text)},
        {"id": "skills", "label": "Skills", "tokens": estimate_tokens(skills_text)},
        {
            "id": "summary",
            "label": "Сводка диалога",
            "tokens": estimate_tokens("\n\n".join(summary_parts)),
        },
        {
            "id": "dialog",
            "label": "Диалог",
            "tokens": estimate_tokens("\n\n".join(dialog_parts)),
        },
    ]
    used = sum(int(s["tokens"]) for s in segments)
    pct = min(100, round(used * 100 / limit)) if limit else 0
    return {
        "context_id": context_id,
        "ui_mode": mode,
        "chat_max": chat_max_flag,
        "limit_tokens": limit,
        "used_tokens": used,
        "pct": pct,
        "segments": segments,
    }


def format_context_usage_detail(
    breakdown: dict[str, Any] | None,
    session: dict[str, Any] | None = None,
) -> str:
    if not breakdown:
        session_line = format_stats_detail(session) if session else "Диалог пуст — можно начинать новый разговор."
        return session_line

    used = int(breakdown.get("used_tokens") or 0)
    limit = int(breakdown.get("limit_tokens") or 0)
    pct = int(breakdown.get("pct") or 0)
    lines = [
        f"Окно модели: {pct}% · ~{_fmt_k(used)} / {_fmt_k(limit)}",
    ]
    for seg in breakdown.get("segments") or []:
        tokens = int(seg.get("tokens") or 0)
        if tokens <= 0 and seg.get("id") in {"summary", "skills"}:
            continue
        label = str(seg.get("label") or seg.get("id") or "")
        lines.append(f"{label:<20} {_fmt_k(tokens)}")

    if session is not None:
        turns = int(session.get("turns") or 0)
        chars = int(session.get("chars") or 0)
        budget = int(session.get("budget_chars") or 0)
        spct = int(session.get("pct") or 0)
        if session.get("empty"):
            lines.append("——")
            lines.append("Память сессии: пусто")
        else:
            turn_bit = f" · {turns}т" if turns else ""
            lines.append("——")
            lines.append(
                f"Память сессии: {spct}% · {_fmt_k(chars)} / {_fmt_k(budget)}{turn_bit}"
            )
            compress = int(session.get("compress_count") or 0)
            if compress:
                lines.append(f"Оптимизаций памяти: {compress}")
    return "\n".join(lines)


def format_context_usage_report(
    user_id: int,
    ui_mode: int,
    *,
    chat_max: bool = False,
    data_dir: Path | None = None,
    session: dict[str, Any] | None = None,
    backend: Any = "/tmp",
) -> str:
    mode = normalize_ui_mode(ui_mode)
    chat_max_flag = bool(chat_max) and mode == 4
    ctx_id = resolve_context_id(mode, chat_max=chat_max_flag)
    stats = session if session is not None else session_stats(user_id, ctx_id, data_dir=data_dir)
    try:
        breakdown = estimate_context_breakdown(
            user_id,
            mode,
            chat_max=chat_max_flag,
            data_dir=data_dir,
            backend=backend,
        )
    except Exception:
        return format_stats_detail(stats)
    return format_context_usage_detail(breakdown, stats)
