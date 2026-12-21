from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any, Callable

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, ToolMessage, convert_to_messages, convert_to_openai_messages

log = logging.getLogger(__name__)

THINK_STRIP_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)

HEADROOM_MIN_CHARS = 8_000
HEADROOM_MODEL_LIMIT = 56_000
TOOL_COMPACT_MAX_CHARS = 2_000
POST_TURN_TOOL_MAX_CHARS = 900
AGGRESSIVE_TOOL_MAX_CHARS = 600
TOOL_COMPACT_MID = "\n...[tool output compacted]...\n"

_MEDIA_KEEP_KEYS = (
    "ok",
    "path",
    "media_attachments",
    "images",
    "image_path",
    "screenshot_path",
    "error",
    "model",
    "size",
    "bytes",
    "filename",
)


def headroom_enabled() -> bool:
    raw = (os.environ.get("TELEGRAM_BOT_HEADROOM") or os.environ.get("HEADROOM_ENABLED") or "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def headroom_mode() -> str:
    return (os.environ.get("TELEGRAM_BOT_HEADROOM_MODE") or "agent").strip().lower() or "agent"


def headroom_model_limit_max() -> int:
    from config.llm import llm_slot_context_limit

    return llm_slot_context_limit()


def headroom_model_limit(*, chat_max: bool = False) -> int:
    slot = headroom_model_limit_max()
    name = "TELEGRAM_BOT_HEADROOM_MODEL_LIMIT_MAX" if chat_max else "TELEGRAM_BOT_HEADROOM_MODEL_LIMIT"
    default = slot if chat_max else min(HEADROOM_MODEL_LIMIT, slot)
    raw = (os.environ.get(name) or "").strip()
    if raw:
        try:
            return min(slot, max(4_096, int(raw)))
        except ValueError:
            pass
    return default


def compute_dynamic_output_limit(
    requested_max_tokens: int,
    *,
    input_tokens: int,
    context_limit: int | None = None,
    headroom_ratio: float = 0.01,
    min_output_tokens: int = 1024,
    max_output_cap: int = 32_768,
) -> int:
    ctx = min(
        int(context_limit if context_limit is not None else headroom_model_limit()),
        headroom_model_limit_max(),
    )
    req = max(1, int(requested_max_tokens or 0))
    room = int(ctx * (1.0 - float(headroom_ratio))) - int(float(input_tokens) * 1.10)
    desired = min(max(req, int(min_output_tokens)), int(max_output_cap))
    return max(1, min(desired, room))


def _content_hash(content: Any) -> str:
    raw = content if isinstance(content, str) else str(content or "")
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _compact_tool_text(raw: str, max_chars: int) -> str:
    if len(raw) <= max_chars:
        return raw
    # Prefer valid JSON that keeps media paths — naive mid-cut breaks collect_media_attachments.
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, dict):
        keep: dict[str, Any] = {}
        for key in _MEDIA_KEEP_KEYS:
            if key in data:
                keep[key] = data[key]
        for key in ("what_i_see", "prompt", "text", "vision"):
            val = data.get(key)
            if val is None:
                continue
            text = str(val)
            keep[key] = (text[:180] + "…") if len(text) > 180 else text
        if "jev_qa" in data and isinstance(data.get("jev_qa"), dict):
            keep["jev_qa"] = {"action": data["jev_qa"].get("action")}
        compact = json.dumps(keep, ensure_ascii=False)
        if len(compact) <= max_chars:
            return compact
        for drop in ("what_i_see", "prompt", "text", "vision", "jev_qa"):
            keep.pop(drop, None)
        compact = json.dumps(keep, ensure_ascii=False)
        if len(compact) <= max_chars:
            return compact
        # Last resort: media paths only (still valid JSON).
        slim = {
            k: keep[k]
            for k in ("ok", "path", "media_attachments", "images", "image_path", "screenshot_path", "error")
            if k in keep
        }
        return json.dumps(slim or {"ok": keep.get("ok", True), "compacted": True}, ensure_ascii=False)
    mid_len = len(TOOL_COMPACT_MID)
    budget = max(64, max_chars - mid_len)
    head = int(budget * 0.7)
    tail = budget - head
    return raw[:head] + TOOL_COMPACT_MID + raw[-tail:]


def _openai_message_chars(messages: list[dict[str, Any]]) -> int:
    total = 0
    for m in messages:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            total += sum(len(str(x)) for x in content)
        else:
            total += len(str(content or ""))
        for tc in m.get("tool_calls") or []:
            total += len(str(tc))
    return total


def gc_turn_messages(
    messages: list[Any],
    *,
    protect_recent: int = 4,
    tool_max_chars: int | None = None,
) -> list[Any]:
    if not messages:
        return messages
    protect = max(1, int(protect_recent))
    cutoff = max(0, len(messages) - protect)
    seen_tool: dict[str, int] = {}
    out: list[Any] = list(messages)

    for idx in range(len(out) - 1, -1, -1):
        m = out[idx]
        if not isinstance(m, ToolMessage):
            continue
        key = f"{getattr(m, 'name', '') or ''}:{_content_hash(m.content)}"
        if key in seen_tool:
            if idx < cutoff:
                out[idx] = ToolMessage(
                    content="[GC: duplicate tool output superseded]",
                    tool_call_id=str(getattr(m, "tool_call_id", "") or "gc"),
                    name=getattr(m, "name", None),
                )
        else:
            seen_tool[key] = idx

    cleaned: list[Any] = []
    for idx, m in enumerate(out):
        if isinstance(m, ToolMessage) and idx < cutoff:
            content = m.content if isinstance(m.content, str) else str(m.content or "")
            if content.startswith("TOOL_ERROR"):
                cleaned.append(
                    ToolMessage(
                        content="[GC: resolved tool error]",
                        tool_call_id=str(getattr(m, "tool_call_id", "") or "gc"),
                        name=getattr(m, "name", None),
                    )
                )
                continue
            if tool_max_chars is not None and len(content) > tool_max_chars:
                content = _compact_tool_text(content, tool_max_chars)
                m = ToolMessage(
                    content=content,
                    tool_call_id=str(getattr(m, "tool_call_id", "") or "gc"),
                    name=getattr(m, "name", None),
                )
        if isinstance(m, AIMessage) and idx < cutoff:
            content = m.content if isinstance(m.content, str) else None
            if isinstance(content, str) and "<think>" in content.lower():
                new_c = THINK_STRIP_RE.sub("", content).strip()
                if new_c != content:
                    m = m.model_copy(update={"content": new_c})
        cleaned.append(m)
    return cleaned


def post_turn_gc_messages(messages: list[Any], *, protect_recent: int = 4) -> list[Any]:
    return gc_turn_messages(messages, protect_recent=protect_recent, tool_max_chars=POST_TURN_TOOL_MAX_CHARS)


def _ensure_offline() -> None:
    if "HEADROOM_OFFLINE" not in os.environ:
        os.environ["HEADROOM_OFFLINE"] = "1"


def _headroom_offline() -> bool:
    raw = (os.environ.get("HEADROOM_OFFLINE") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _deterministic_tool_compact(
    messages: list[dict[str, Any]],
    *,
    protect_recent: int,
    max_chars: int = TOOL_COMPACT_MAX_CHARS,
) -> list[dict[str, Any]]:
    protect = max(1, int(protect_recent))
    cutoff = max(0, len(messages) - protect)
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(messages):
        if (
            idx < cutoff
            and isinstance(m, dict)
            and m.get("role") == "tool"
            and isinstance(m.get("content"), str)
            and len(m["content"]) > max_chars
        ):
            raw_c = m["content"]
            out.append({**m, "content": _compact_tool_text(raw_c, max_chars)})
        else:
            out.append(m)
    return out


def compress_openai_messages(
    messages: list[dict[str, Any]],
    *,
    model: str = "",
    model_limit: int | None = None,
    protect_recent: int = 4,
    mode: str | None = None,
) -> tuple[list[dict[str, Any]], int, int]:
    _ensure_offline()
    limit = model_limit if model_limit is not None else headroom_model_limit()
    from headroom import compress

    use_mode = (mode or headroom_mode()).strip().lower() or "agent"
    protect = max(1, int(protect_recent))
    mid = model or "gpt-4o"
    result = compress(
        messages,
        model=mid,
        model_limit=limit,
        mode=use_mode,
        protect_recent=protect,
    )
    before = int(getattr(result, "tokens_before", 0) or 0)
    after = int(getattr(result, "tokens_after", 0) or 0)
    out = list(result.messages or messages)

    has_tool_history = any(
        isinstance(m, dict) and (m.get("role") == "tool" or bool(m.get("tool_calls")))
        for m in messages
    )
    saved_pct = ((before - after) / float(before) * 100.0) if before > 0 else 0.0
    before_chars = _openai_message_chars(out)

    if has_tool_history:
        # Agent traces are mostly tool dumps — compact whenever we are mid/large.
        if saved_pct < 15.0 or before_chars > int(limit * 4 * 0.35):
            out = _deterministic_tool_compact(out, protect_recent=protect)
            chars_after = _openai_message_chars(out)
            if chars_after < before_chars and after > 0:
                after = max(1, after - (before_chars - chars_after) // 4)
    elif (
        use_mode == "agent"
        and before >= 2500
        and after >= int(before * 0.98)
        and not _headroom_offline()
    ):
        crush = compress(
            messages,
            model=mid,
            model_limit=limit,
            mode="chat",
            protect_recent=protect,
        )
        c_before = int(getattr(crush, "tokens_before", 0) or 0)
        c_after = int(getattr(crush, "tokens_after", 0) or 0)
        if c_after < after:
            out = list(crush.messages or out)
            before = c_before or before
            after = c_after
    return out, before, after


def compress_lc_messages(
    messages: list[Any],
    *,
    model: str = "",
    model_limit: int | None = None,
    protect_recent: int = 4,
) -> tuple[list[Any], int, int]:
    openai_msgs = convert_to_openai_messages(messages)
    comp_oa, before, after = compress_openai_messages(
        openai_msgs,
        model=model,
        model_limit=model_limit,
        protect_recent=protect_recent,
    )
    lc_msgs = convert_to_messages(comp_oa)
    cleaned: list[Any] = []
    for m in lc_msgs:
        if isinstance(m, AIMessage) and getattr(m, "name", None):
            m = m.model_copy(update={"name": None})
        cleaned.append(m)
    return cleaned, before, after


def _assistant_tool_call_ids(msg: dict[str, Any]) -> set[str]:
    ids: set[str] = set()
    for call in msg.get("tool_calls") or []:
        if isinstance(call, dict):
            cid = str(call.get("id") or "").strip()
            if cid:
                ids.add(cid)
    return ids


def _drop_message_group(out: list[dict[str, Any]], start_idx: int) -> list[dict[str, Any]]:
    """Drop assistant+tool group or a lone message without breaking tool_call pairing."""
    if start_idx < 0 or start_idx >= len(out):
        return out
    msg = out[start_idx]
    if not isinstance(msg, dict):
        out.pop(start_idx)
        return out
    if msg.get("role") == "assistant" and msg.get("tool_calls"):
        keep_ids = _assistant_tool_call_ids(msg)
        end = start_idx + 1
        while end < len(out):
            nxt = out[end]
            if not isinstance(nxt, dict) or nxt.get("role") != "tool":
                break
            tid = str(nxt.get("tool_call_id") or "").strip()
            if keep_ids and tid and tid not in keep_ids:
                break
            end += 1
        del out[start_idx:end]
        return out
    if msg.get("role") == "tool":
        # Drop orphan tool rows; also drop the preceding assistant tool_calls if present.
        if start_idx > 0:
            prev = out[start_idx - 1]
            if isinstance(prev, dict) and prev.get("role") == "assistant" and prev.get("tool_calls"):
                return _drop_message_group(out, start_idx - 1)
        out.pop(start_idx)
        return out
    out.pop(start_idx)
    return out


def _drop_oldest_until(
    messages: list[dict[str, Any]],
    *,
    target_chars: int,
    protect_recent: int,
) -> list[dict[str, Any]]:
    if not messages:
        return messages
    protect = max(1, int(protect_recent))
    out = list(messages)
    while len(out) > protect and _openai_message_chars(out) > target_chars:
        cutoff = max(0, len(out) - protect)
        drop_idx = 0
        for i in range(cutoff):
            m = out[i]
            if isinstance(m, dict) and (
                m.get("role") == "tool" or (m.get("role") == "assistant" and m.get("tool_calls"))
            ):
                drop_idx = i
                break
        before = len(out)
        out = _drop_message_group(out, drop_idx)
        if len(out) >= before:
            # Safety: force progress if grouping failed.
            if out:
                out.pop(0)
            else:
                break
    return out


def _compact_all_tools(
    messages: list[dict[str, Any]],
    *,
    max_chars: int,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "tool" and isinstance(m.get("content"), str):
            raw = m["content"]
            if len(raw) > max_chars:
                out.append({**m, "content": _compact_tool_text(raw, max_chars)})
                continue
        out.append(m)
    return out


def session_summarize_enabled() -> bool:
    raw = (os.environ.get("TELEGRAM_BOT_SESSION_SUMMARIZE") or "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _messages_to_transcript(messages: list[dict[str, Any]], *, max_chars: int = 24_000) -> str:
    lines: list[str] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "unknown")
        if role == "tool":
            name = ""
            content = m.get("content")
            text = content if isinstance(content, str) else str(content or "")
            text = _compact_tool_text(text, 400)
            lines.append(f"[tool]{name}: {text}")
        elif role == "assistant":
            content = m.get("content")
            text = content if isinstance(content, str) else str(content or "")
            tcs = m.get("tool_calls") or []
            if tcs:
                names = []
                for tc in tcs:
                    if isinstance(tc, dict):
                        names.append(str((tc.get("function") or {}).get("name") or tc.get("name") or "tool"))
                lines.append(f"[assistant→tools]: {', '.join(names) or 'tools'}")
            if text.strip():
                lines.append(f"[assistant]: {_compact_tool_text(text, 800)}")
        elif role == "user":
            content = m.get("content")
            text = content if isinstance(content, str) else str(content or "")
            lines.append(f"[user]: {_compact_tool_text(text, 1200)}")
        elif role == "system":
            content = m.get("content")
            text = content if isinstance(content, str) else str(content or "")
            if text.startswith("[Сводка") or text.startswith("[Session summary"):
                lines.append(f"[prior_summary]: {_compact_tool_text(text, 1500)}")
    blob = "\n".join(lines)
    if len(blob) > max_chars:
        head = int(max_chars * 0.65)
        tail = max_chars - head
        blob = blob[:head] + "\n…\n" + blob[-tail:]
    return blob


def llm_summarize_messages(
    messages: list[dict[str, Any]],
    *,
    model: str = "",
    max_summary_chars: int = 2200,
) -> str | None:
    """Ask local Qwen to summarize older agent turns into durable session memory."""
    if not messages:
        return None
    transcript = _messages_to_transcript(messages)
    if len(transcript) < 400:
        return None
    mid = (model or "").strip()
    if not mid:
        try:
            from config import decision_model

            mid = decision_model()
        except Exception:  # noqa: BLE001
            mid = "qwen4-35b-iq2"
    prompt = (
        "Суммируй предыдущий диалог пользователя с агентом для продолжения работы.\n"
        "Сохрани: цель пользователя, ключевые факты, выводы, открытые задачи, "
        "какие tools уже вызывались и с каким итогом (без сырых dump'ов).\n"
        "Пиши по-русски, сжато, списком. Без Markdown-ограждений. "
        f"Не больше {max_summary_chars} символов.\n\n"
        f"Транскрипт:\n{transcript}"
    )
    try:
        from infrastructure.local_llm import (
            extract_message_text,
            make_chat_openai,
            resolve_model_profile,
            track_inflight,
        )

        profile = resolve_model_profile(mid, utility=True)
        llm = make_chat_openai(
            mid,
            thinking=bool(profile["thinking"]),
            reasoning_effort=profile["reasoning_effort"],
            max_tokens=900,
            temperature=0.2,
        )
        with track_inflight(mid):
            resp = llm.invoke([{"role": "user", "content": prompt}])
        text = extract_message_text(resp).strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("[summarize] llm failed: %s", exc)
        return None
    if not text:
        return None
    text = THINK_STRIP_RE.sub("", text).strip()
    if len(text) > max_summary_chars:
        text = text[: max_summary_chars - 1] + "…"
    return text


def _split_for_summary(
    messages: list[dict[str, Any]],
    *,
    keep_recent: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    keep = max(2, int(keep_recent))
    if len(messages) <= keep + 1:
        return [], list(messages)
    # Prefer cutting before a user message when possible.
    cut = len(messages) - keep
    for i in range(cut, max(0, cut - 6), -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            cut = i
            break
    return list(messages[:cut]), list(messages[cut:])


def _filter_old_with_jev(old: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop noise turns via JEV when safe; keep_verbatim stays for summarizer context."""
    if len(old) < 3:
        return old
    snippets: list[str] = []
    for m in old:
        role = str(m.get("role") or "")
        content = m.get("content")
        text = content if isinstance(content, str) else str(content or "")
        snippets.append(f"{role}: {text[:300]}")
    try:
        from infrastructure.jev_gates import jev_select_turns_for_compression

        decisions = jev_select_turns_for_compression(snippets)
    except Exception:
        decisions = {}
    if not decisions:
        return old
    kept: list[dict[str, Any]] = []
    for i, m in enumerate(old):
        choice = decisions.get(str(i), "summarize")
        if choice == "drop_noise":
            continue
        kept.append(m)
    return kept if len(kept) >= 2 else old


def summarize_and_fold_messages(
    messages: list[dict[str, Any]],
    *,
    model: str = "",
    protect_recent: int = 6,
) -> tuple[list[dict[str, Any]], bool]:
    """Replace older turns with one summary user-message; keep recent intact."""
    if not session_summarize_enabled():
        return messages, False
    old, recent = _split_for_summary(messages, keep_recent=protect_recent)
    if len(old) < 3:
        return messages, False
    old = _filter_old_with_jev(old)
    if len(old) < 3:
        return recent if recent else messages, bool(recent)
    transcript = _messages_to_transcript(old)
    summary = llm_summarize_messages(old, model=model)
    if not summary:
        return messages, False
    try:
        from infrastructure.jev_gates import jev_verify_summary

        verdict = jev_verify_summary(transcript, summary)
        if isinstance(verdict, dict) and verdict.get("ok") is False:
            # Keep a short tail of old messages instead of destructive fold.
            tail = old[-3:] if len(old) >= 3 else old
            folded = [
                {
                    "role": "user",
                    "content": (
                        "[Сводка предыдущего диалога — внутренний контекст агента]\n"
                        f"{summary}\n\n"
                        "[Фрагменты сохранены: JEV отметил риск потери фактов/задач]"
                    ),
                }
            ] + tail + recent
            log.info("[summarize] jev rejected fold quality; kept tail=%s", len(tail))
            return folded, True
    except Exception:
        pass
    folded = [
        {
            "role": "user",
            "content": (
                "[Сводка предыдущего диалога — внутренний контекст агента]\n"
                f"{summary}"
            ),
        }
    ] + recent
    log.info(
        "[summarize] folded old_msgs=%s recent=%s summary_chars=%s",
        len(old),
        len(recent),
        len(summary),
    )
    return folded, True


def aggressive_compress_lc_messages(
    messages: list[Any],
    *,
    model: str = "",
    model_limit: int | None = None,
    protect_recent: int = 2,
    target_chars: int = 32_000,
    summarize: bool | None = None,
) -> tuple[list[Any], int, int]:
    """Agent session shrink: tool GC → optional LLM summary → headroom → drop."""
    protect = max(1, int(protect_recent))
    do_summary = session_summarize_enabled() if summarize is None else bool(summarize)
    gc_msgs = gc_turn_messages(
        list(messages),
        protect_recent=1,
        tool_max_chars=AGGRESSIVE_TOOL_MAX_CHARS,
    )
    openai_msgs = convert_to_openai_messages(gc_msgs)
    before_chars = _openai_message_chars(openai_msgs)
    openai_msgs = _compact_all_tools(openai_msgs, max_chars=AGGRESSIVE_TOOL_MAX_CHARS)

    summarized = False
    # Summarize once context is mid/large — not only when over hard target.
    if do_summary and (before_chars >= int(target_chars * 0.7) or len(openai_msgs) >= 10):
        keep = max(6, protect * 3)
        openai_msgs, summarized = summarize_and_fold_messages(
            openai_msgs,
            model=model,
            protect_recent=keep,
        )
        openai_msgs = _compact_all_tools(openai_msgs, max_chars=AGGRESSIVE_TOOL_MAX_CHARS)

    try:
        comp_oa, before, after = compress_openai_messages(
            openai_msgs,
            model=model,
            model_limit=model_limit,
            protect_recent=protect,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("[aggressive] headroom failed: %s", exc)
        comp_oa, before, after = openai_msgs, before_chars // 4, before_chars // 4

    comp_oa = _compact_all_tools(comp_oa, max_chars=AGGRESSIVE_TOOL_MAX_CHARS)
    if _openai_message_chars(comp_oa) > int(target_chars):
        comp_oa = _drop_oldest_until(
            comp_oa,
            target_chars=int(target_chars),
            protect_recent=protect,
        )
    if _openai_message_chars(comp_oa) > int(target_chars):
        comp_oa = _compact_all_tools(comp_oa, max_chars=max(240, AGGRESSIVE_TOOL_MAX_CHARS // 2))
        comp_oa = _drop_oldest_until(
            comp_oa,
            target_chars=int(target_chars),
            protect_recent=max(1, protect),
        )
    after_chars = _openai_message_chars(comp_oa)
    if after <= 0 or after_chars < before_chars:
        after = max(1, after_chars // 4)
    if before <= 0:
        before = max(1, before_chars // 4)

    lc_msgs = convert_to_messages(comp_oa)
    cleaned: list[Any] = []
    for m in lc_msgs:
        if isinstance(m, AIMessage) and getattr(m, "name", None):
            m = m.model_copy(update={"name": None})
        cleaned.append(m)
    log.info(
        "[aggressive] chars %s -> %s msgs %s -> %s summarized=%s",
        before_chars,
        after_chars,
        len(messages),
        len(cleaned),
        summarized,
    )
    return cleaned, before, after


class HeadroomCompressMiddleware(AgentMiddleware):
    tools = ()

    def __init__(
        self,
        *,
        model_name: str = "",
        model_limit: int | None = None,
        protect_recent: int = 4,
        enabled: bool | None = None,
        min_messages: int = 4,
        min_chars: int = HEADROOM_MIN_CHARS,
    ) -> None:
        self.model_name = model_name
        self.model_limit = model_limit if model_limit is not None else headroom_model_limit()
        self.protect_recent = protect_recent
        self.enabled = headroom_enabled() if enabled is None else enabled
        self.min_messages = max(2, int(min_messages))
        self.min_chars = max(1_000, int(min_chars))
        if self.enabled:
            _ensure_offline()

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        msgs = list(request.messages or [])
        if len(msgs) >= self.min_messages:
            try:
                msgs = gc_turn_messages(msgs, protect_recent=self.protect_recent)
            except Exception as exc:  # noqa: BLE001
                log.warning("[gc-turn] skipped: %s", exc)
        total_chars = sum(
            len(m.content) if isinstance(getattr(m, "content", None), str) else len(str(getattr(m, "content", "") or ""))
            for m in msgs
        )
        should_compress = (
            self.enabled
            and len(msgs) >= self.min_messages
            and total_chars >= self.min_chars
        )
        if not should_compress:
            if msgs is not request.messages:
                return handler(request.override(messages=msgs))
            return handler(request)

        try:
            compressed, before, after = compress_lc_messages(
                msgs,
                model=self.model_name,
                model_limit=self.model_limit,
                protect_recent=self.protect_recent,
            )
            if before != after or compressed is not msgs:
                log.info(
                    "[headroom] compress %s -> %s tokens (model=%s)",
                    before,
                    after,
                    self.model_name,
                )
            request = request.override(messages=compressed)
            try:
                compute_dynamic_output_limit(
                    8192,
                    input_tokens=after or before,
                    context_limit=self.model_limit,
                )
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            log.warning("[headroom] compress skipped: %s", exc)
            if msgs is not request.messages:
                request = request.override(messages=msgs)
        return handler(request)