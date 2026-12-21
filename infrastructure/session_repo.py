from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    convert_to_messages,
    convert_to_openai_messages,
)

CONTEXT_MODE_1 = "mode_1"
CONTEXT_MODE_OBSIDIAN = "mode_obsidian"
CONTEXT_MODE_4 = "mode_4"
CONTEXT_MODE_4_MAX = "mode_4_max"

VALID_CONTEXT_IDS = frozenset(
    {CONTEXT_MODE_1, CONTEXT_MODE_OBSIDIAN, CONTEXT_MODE_4, CONTEXT_MODE_4_MAX}
)

VOICE_NOTES_BUFFER_KEY = "voice_notes_buffer"
VOICE_NOTES_BUFFER_MAX = 10
_VOICE_MERGE_RE = re.compile(
    r"(объедин\w*.{0,40}заметк|собери\w*.{0,40}заметк|вс[её]\s+это\s+в\s+заметк|"
    r"одн\w+\s+заметк|в\s+одну\s+заметк|merge.{0,20}note|combine.{0,20}note)",
    re.IGNORECASE | re.DOTALL,
)

_SAFE_SEGMENT = re.compile(r"[^a-zA-Z0-9._-]+")


def push_voice_note(user_data: dict[str, Any], text: str, *, ts: str | None = None) -> int:
    """Append transcript to in-memory voice buffer; returns 1-based index."""
    body = (text or "").strip()
    if not body:
        return 0
    buf = user_data.get(VOICE_NOTES_BUFFER_KEY)
    if not isinstance(buf, list):
        buf = []
    stamp = (ts or datetime.now(timezone.utc).isoformat()).strip()
    buf.append({"ts": stamp, "text": body})
    if len(buf) > VOICE_NOTES_BUFFER_MAX:
        buf = buf[-VOICE_NOTES_BUFFER_MAX :]
    user_data[VOICE_NOTES_BUFFER_KEY] = buf
    return len(buf)


def format_voice_buffer_block(user_data: dict[str, Any] | None) -> str | None:
    if not user_data:
        return None
    buf = user_data.get(VOICE_NOTES_BUFFER_KEY)
    if not isinstance(buf, list) or not buf:
        return None
    lines = [f"[Буфер последних голосовых сообщений пользователя ({len(buf)} шт.)]:"]
    for i, item in enumerate(buf, start=1):
        if not isinstance(item, dict):
            continue
        chunk = str(item.get("text") or "").strip()
        if not chunk:
            continue
        lines.append(f"{i}. {chunk}")
    if len(lines) <= 1:
        return None
    return "\n".join(lines)


def wants_voice_buffer_merge(text: str) -> bool:
    return bool(_VOICE_MERGE_RE.search(text or ""))


def inject_voice_buffer_if_needed(user_data: dict[str, Any], task: str) -> str:
    body = (task or "").strip()
    if not body or not wants_voice_buffer_merge(body):
        return body
    block = format_voice_buffer_block(user_data)
    if not block:
        return body
    if block in body:
        return body
    return f"{body}\n\n{block}"


def voice_human_message_content(index: int, text: str) -> str:
    return f"[Голосовое сообщение #{int(index)}]: {(text or '').strip()}"


def ui_mode_to_context(ui_mode: int) -> str:
    mode = int(ui_mode)
    if mode == 1:
        return CONTEXT_MODE_1
    if mode in (2, 3):
        return CONTEXT_MODE_OBSIDIAN
    if mode == 4:
        return CONTEXT_MODE_4
    raise ValueError(f"unsupported ui_mode: {ui_mode}")


def resolve_context_id(ui_mode: int, *, chat_max: bool = False) -> str:
    if int(ui_mode) == 4 and chat_max:
        return CONTEXT_MODE_4_MAX
    return ui_mode_to_context(ui_mode)


def session_key(user_id: str | int, context_id: str) -> str:
    uid = _sanitize_segment(str(user_id).strip() or "0")
    ctx = _sanitize_segment(context_id)
    if ctx not in VALID_CONTEXT_IDS:
        raise ValueError(f"unsupported context_id: {context_id}")
    return f"{uid}:{ctx}"


def _sanitize_segment(value: str) -> str:
    cleaned = _SAFE_SEGMENT.sub("-", (value or "").strip()).strip("-._")
    return (cleaned or "default")[:80]


def sessions_root(data_dir: Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "sessions"
    root = Path(__file__).resolve().parent.parent / "data" / "sessions"
    return root


def _assert_under_sessions_root(path: Path, *, data_dir: Path | None = None) -> Path:
    root = sessions_root(data_dir).resolve()
    resolved = path.resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"session path escapes sessions root: {path}") from exc
    return resolved


def session_path(user_id: str | int, context_id: str, *, data_dir: Path | None = None) -> Path:
    uid = _sanitize_segment(str(user_id).strip() or "0")
    ctx = _sanitize_segment(context_id)
    path = sessions_root(data_dir) / uid / f"{ctx}.jsonl"
    _assert_under_sessions_root(path, data_dir=data_dir)
    return path


def _redis_key(user_id: str | int, context_id: str) -> str:
    return f"session:{session_key(user_id, context_id)}"


def history_max_chars(*, context_id: str | None = None, chat_max: bool | None = None) -> int:
    """Session history budget in characters. MAX (`mode_4_max`) gets a larger default."""
    is_max = bool(chat_max)
    if context_id is not None:
        is_max = str(context_id).strip() == CONTEXT_MODE_4_MAX
    if is_max:
        raw = (
            os.environ.get("TELEGRAM_BOT_SESSION_MAX_CHARS_MAX")
            or os.environ.get("TELEGRAM_BOT_SESSION_MAX_CHARS_MODE_MAX")
            or "200000"
        ).strip()
        fallback = 200_000
    else:
        raw = (os.environ.get("TELEGRAM_BOT_SESSION_MAX_CHARS") or "80000").strip()
        fallback = 80_000
    try:
        return max(4_000, int(raw))
    except ValueError:
        return fallback


def session_compress_pct() -> float:
    """Trigger aggressive session rewrite when filled chars/budget >= this (0..1)."""
    raw = (os.environ.get("TELEGRAM_BOT_SESSION_COMPRESS_PCT") or "55").strip()
    try:
        val = float(raw)
    except ValueError:
        val = 55.0
    if val > 1.0:
        val = val / 100.0
    return min(0.95, max(0.20, val))


def history_enabled() -> bool:
    raw = (os.environ.get("TELEGRAM_BOT_SESSION_HISTORY") or "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _msg_chars(msg: dict[str, Any]) -> int:
    content = msg.get("content")
    if isinstance(content, str):
        n = len(content)
    elif isinstance(content, list):
        n = sum(len(str(x)) for x in content)
    else:
        n = len(str(content or ""))
    for tc in msg.get("tool_calls") or []:
        n += len(json.dumps(tc, ensure_ascii=False))
    return n


def _extract_reasoning_text(msg: AIMessage) -> str:
    ak = getattr(msg, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning"):
        v = ak.get(key)
        if v and str(v).strip():
            return str(v).strip()
    rm = getattr(msg, "response_metadata", None) or {}
    body = rm.get("body") if isinstance(rm.get("body"), dict) else {}
    choice = (body.get("choices") or [{}])[0]
    choice_msg = choice.get("message") or {}
    for key in ("reasoning_content", "reasoning"):
        v = choice_msg.get(key)
        if v and str(v).strip():
            return str(v).strip()
    return ""


def _inject_prior_reasoning(openai_msgs: list[dict[str, Any]], messages: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    lc_idx = 0
    for m in openai_msgs:
        row = dict(m) if isinstance(m, dict) else {"role": "assistant", "content": str(m)}
        if row.get("role") == "assistant" and lc_idx < len(messages):
            while lc_idx < len(messages) and not isinstance(messages[lc_idx], AIMessage):
                lc_idx += 1
            if lc_idx < len(messages) and isinstance(messages[lc_idx], AIMessage):
                reasoning = _extract_reasoning_text(messages[lc_idx])
                content = str(row.get("content") or "")
                if reasoning and "[Prior reasoning]" not in content:
                    row["content"] = f"[Prior reasoning]: {reasoning[:2000]}\n\n{content}"
                    row["reasoning"] = reasoning[:4000]
                lc_idx += 1
        out.append(row)
    return out


def _redis_client():
    try:
        from config import REDIS_URL
    except Exception:  # noqa: BLE001
        return None
    if not REDIS_URL:
        return None
    try:
        import redis

        return redis.from_url(REDIS_URL, decode_responses=True)
    except Exception:  # noqa: BLE001
        return None


def _redis_append_line(user_id: str | int, context_id: str, line: str) -> None:
    client = _redis_client()
    if client is None:
        return
    client.rpush(_redis_key(user_id, context_id), line)


def _redis_read_lines(user_id: str | int, context_id: str) -> list[str]:
    client = _redis_client()
    if client is None:
        return []
    rows = client.lrange(_redis_key(user_id, context_id), 0, -1) or []
    return [str(r) for r in rows if r]


def _redis_clear(user_id: str | int, context_id: str) -> None:
    client = _redis_client()
    if client is None:
        return
    client.delete(_redis_key(user_id, context_id))


def _use_postgres(data_dir: Path | None) -> bool:
    if data_dir is not None:
        return False
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


def _prepare_openai_msgs(
    messages: list[BaseMessage | dict[str, Any]],
) -> list[dict[str, Any]]:
    from infrastructure.context_compress import post_turn_gc_messages

    if messages and isinstance(messages[0], BaseMessage):
        lc_msgs = post_turn_gc_messages(list(messages))
        openai_msgs = convert_to_openai_messages(lc_msgs)
        return _inject_prior_reasoning(openai_msgs, lc_msgs)
    return list(messages)


def _pg_load_turn_rows(user_id: str | int, context_id: str) -> list[dict[str, Any]]:
    from infrastructure.postgres_db import db_cursor

    uid = int(user_id)
    with db_cursor(user_id=uid) as cur:
        cur.execute(
            """
            SELECT ts, messages, meta, chars
            FROM session_turns
            WHERE user_id = %s AND context_id = %s
            ORDER BY id
            """,
            (uid, context_id),
        )
        rows = cur.fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        ts, messages, meta, chars = row
        out.append(
            {
                "ts": ts.isoformat() if hasattr(ts, "isoformat") else str(ts or ""),
                "user_id": str(uid),
                "context_id": context_id,
                "messages": messages if isinstance(messages, list) else [],
                "meta": meta if isinstance(meta, dict) else {},
                "chars": int(chars or 0),
            }
        )
    return out


def append_session_turn(
    user_id: str | int,
    context_id: str,
    messages: list[BaseMessage | dict[str, Any]],
    *,
    data_dir: Path | None = None,
    meta: dict[str, Any] | None = None,
) -> Path:
    openai_msgs = _prepare_openai_msgs(messages)
    row = {
        "ts": _utc(),
        "user_id": str(user_id),
        "context_id": context_id,
        "messages": openai_msgs,
        "meta": meta or {},
    }
    line = json.dumps(row, ensure_ascii=False)
    chars = sum(_msg_chars(m) for m in openai_msgs if isinstance(m, dict))

    if _use_postgres(data_dir):
        from infrastructure.postgres_db import db_cursor

        uid = int(user_id)
        with db_cursor(user_id=uid) as cur:
            cur.execute(
                """
                INSERT INTO session_turns (user_id, context_id, messages, meta, chars)
                VALUES (%s, %s, %s::jsonb, %s::jsonb, %s)
                """,
                (
                    uid,
                    context_id,
                    json.dumps(openai_msgs, ensure_ascii=False),
                    json.dumps(meta or {}, ensure_ascii=False),
                    chars,
                ),
            )
        try:
            maybe_aggressively_compress_session(
                user_id,
                context_id,
                data_dir=data_dir,
                model=str((meta or {}).get("model") or ""),
                reason="post_turn_full",
            )
        except Exception:  # noqa: BLE001
            pass
        return Path(f"pg://session/{uid}/{context_id}")

    path = session_path(user_id, context_id, data_dir=data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    _redis_append_line(user_id, context_id, line)
    try:
        maybe_aggressively_compress_session(
            user_id,
            context_id,
            data_dir=data_dir,
            model=str((meta or {}).get("model") or ""),
            reason="post_turn_full",
        )
    except Exception:  # noqa: BLE001
        pass
    return path


def _parse_history_lines(lines: list[str], *, max_chars: int) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        batch = list(row.get("messages") or [])
        if not batch:
            continue
        for m in batch:
            if isinstance(m, dict) and m.get("role") == "assistant":
                reasoning = str(m.get("reasoning") or "").strip()
                content = str(m.get("content") or "")
                if reasoning and "[Prior reasoning]" not in content:
                    m["content"] = f"[Prior reasoning]: {reasoning[:2000]}\n\n{content}"
        batch_chars = sum(_msg_chars(m) for m in batch if isinstance(m, dict))
        if collected and sum(_msg_chars(m) for m in collected) + batch_chars > max_chars:
            break
        collected = batch + collected
        if sum(_msg_chars(m) for m in collected) >= max_chars:
            break
    while collected and sum(_msg_chars(m) for m in collected) > max_chars:
        first = collected[0]
        if isinstance(first, dict) and first.get("role") == "assistant" and first.get("tool_calls"):
            keep_ids = {
                str(c.get("id") or "")
                for c in (first.get("tool_calls") or [])
                if isinstance(c, dict)
            }
            end = 1
            while end < len(collected):
                nxt = collected[end]
                if not isinstance(nxt, dict) or nxt.get("role") != "tool":
                    break
                tid = str(nxt.get("tool_call_id") or "")
                if keep_ids and tid and tid not in keep_ids:
                    break
                end += 1
            del collected[:end]
            continue
        if isinstance(first, dict) and first.get("role") == "tool":
            collected.pop(0)
            continue
        collected.pop(0)
    # Drop leading orphan tool messages if any remain.
    while collected and isinstance(collected[0], dict) and collected[0].get("role") == "tool":
        collected.pop(0)
    return collected


def _messages_from_openai(collected: list[dict[str, Any]]) -> list[BaseMessage]:
    if not collected:
        return []
    try:
        return list(convert_to_messages(collected))
    except Exception:  # noqa: BLE001
        out: list[BaseMessage] = []
        for m in collected:
            role = str(m.get("role") or "")
            content = m.get("content") or ""
            if role == "user":
                out.append(HumanMessage(content=str(content)))
            elif role == "assistant":
                out.append(AIMessage(content=str(content), tool_calls=m.get("tool_calls") or []))
            elif role == "tool":
                out.append(
                    ToolMessage(
                        content=str(content),
                        tool_call_id=str(m.get("tool_call_id") or "unknown"),
                    )
                )
        return out


def load_session_messages(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
    max_chars: int | None = None,
) -> list[BaseMessage]:
    budget = (
        history_max_chars(context_id=context_id)
        if max_chars is None
        else max(1_000, int(max_chars))
    )
    if _use_postgres(data_dir):
        rows = _pg_load_turn_rows(user_id, context_id)
        lines = [json.dumps(r, ensure_ascii=False) for r in rows]
        collected = _parse_history_lines(lines, max_chars=budget)
        return _messages_from_openai(collected)

    path = session_path(user_id, context_id, data_dir=data_dir)
    jailed = _assert_under_sessions_root(path, data_dir=data_dir)
    lines: list[str] = []
    if jailed.is_file():
        try:
            lines = jailed.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
    if not lines:
        lines = _redis_read_lines(user_id, context_id)
    collected = _parse_history_lines(lines, max_chars=budget)
    return _messages_from_openai(collected)


def clear_session(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
    wipe_workspace: bool = True,
) -> None:
    # Always wipe file + redis. Also wipe Postgres when enabled — data_dir alone
    # must not leave orphan turns if the live path flipped between backends.
    path = session_path(user_id, context_id, data_dir=data_dir)
    jailed = _assert_under_sessions_root(path, data_dir=data_dir)
    if jailed.is_file():
        jailed.unlink(missing_ok=True)
    # Default layout under PROJECT_ROOT/data even when data_dir was None.
    if data_dir is not None:
        alt = session_path(user_id, context_id, data_dir=None)
        if alt != path:
            alt_jailed = _assert_under_sessions_root(alt, data_dir=None)
            if alt_jailed.is_file():
                alt_jailed.unlink(missing_ok=True)
    _redis_clear(user_id, context_id)
    try:
        from infrastructure.postgres_db import db_cursor, postgres_enabled

        if postgres_enabled():
            uid = int(user_id)
            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    "DELETE FROM session_turns WHERE user_id = %s AND context_id = %s",
                    (uid, context_id),
                )
    except Exception:
        pass
    if wipe_workspace:
        try:
            from infrastructure.workspace_session_files import clear_workspace_for_context

            clear_workspace_for_context(user_id, context_id, data_dir=data_dir)
        except Exception:
            # Workspace/PG cleanup is best-effort once session history is removed.
            pass
    try:
        # Lazy import: avoid import cycle with agent_planner at module load.
        from infrastructure import agent_planner

        agent_planner.clear_all_for_user(user_id)
    except Exception:
        pass  # best-effort plan wipe; session/history already cleared above


def compress_session_history(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
    model: str = "",
    reason: str = "media_empty",
    aggressive: bool = True,
) -> dict[str, Any]:
    """Force compress session and rewrite jsonl to a single compacted turn."""
    # Load without char trim so we compress the real fat history.
    budget = history_max_chars(context_id=context_id)
    msgs = load_session_messages(
        user_id, context_id, data_dir=data_dir, max_chars=max(budget * 3, 200_000)
    )
    if len(msgs) < 2:
        return {"ok": True, "skipped": "too_short", "before": len(msgs), "after": len(msgs)}
    from infrastructure.context_compress import aggressive_compress_lc_messages, compress_lc_messages

    try:
        if aggressive:
            compressed, before, after = aggressive_compress_lc_messages(
                msgs,
                model=model or "",
                protect_recent=2,
                target_chars=max(8_000, int(budget * 0.40)),
            )
        else:
            compressed, before, after = compress_lc_messages(
                msgs, model=model or "", protect_recent=2
            )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200], "before": len(msgs), "after": len(msgs)}

    openai_msgs = convert_to_openai_messages(compressed)
    meta = {
        "compressed": True,
        "aggressive": bool(aggressive),
        "reason": reason,
        "tokens_before": before,
        "tokens_after": after,
    }
    chars_after = sum(_msg_chars(m) for m in openai_msgs if isinstance(m, dict))
    if _use_postgres(data_dir):
        from infrastructure.postgres_db import db_cursor

        uid = int(user_id)
        with db_cursor(user_id=uid) as cur:
            cur.execute(
                "DELETE FROM session_turns WHERE user_id = %s AND context_id = %s",
                (uid, context_id),
            )
            cur.execute(
                """
                INSERT INTO session_turns (user_id, context_id, messages, meta, chars)
                VALUES (%s, %s, %s::jsonb, %s::jsonb, %s)
                """,
                (
                    uid,
                    context_id,
                    json.dumps(openai_msgs, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                    chars_after,
                ),
            )
        return {
            "ok": True,
            "before": before,
            "after": after,
            "messages": len(compressed),
            "chars_after": chars_after,
            "reason": reason,
        }

    path = session_path(user_id, context_id, data_dir=data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "ts": _utc(),
        "user_id": str(user_id),
        "context_id": context_id,
        "messages": openai_msgs,
        "meta": meta,
    }
    line = json.dumps(row, ensure_ascii=False)
    path.write_text(line + "\n", encoding="utf-8")
    _redis_clear(user_id, context_id)
    _redis_append_line(user_id, context_id, line)
    return {
        "ok": True,
        "before": before,
        "after": after,
        "messages": len(compressed),
        "chars_after": chars_after,
        "reason": reason,
    }


def maybe_aggressively_compress_session(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
    model: str = "",
    reason: str = "session_full",
    force: bool = False,
) -> dict[str, Any] | None:
    """Rewrite session when filled above TELEGRAM_BOT_SESSION_COMPRESS_PCT (default 55%)."""
    stats = session_stats(user_id, context_id, data_dir=data_dir)
    budget = int(stats.get("budget_chars") or history_max_chars(context_id=context_id))
    chars = int(stats.get("chars") or 0)
    threshold = session_compress_pct()
    if not force and (budget <= 0 or chars < int(budget * threshold)):
        return None
    result = compress_session_history(
        user_id,
        context_id,
        data_dir=data_dir,
        model=model,
        reason=reason,
        aggressive=True,
    )
    log = __import__("logging").getLogger("bot.session")
    log.info(
        "aggressive session compress user=%s ctx=%s chars=%s/%s -> %s reason=%s",
        user_id,
        context_id,
        chars,
        budget,
        result,
        reason,
    )
    return result


def session_stats(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    budget = history_max_chars(context_id=context_id)
    if _use_postgres(data_dir):
        rows = _pg_load_turn_rows(user_id, context_id)
        lines = [json.dumps(r, ensure_ascii=False) for r in rows]
    else:
        path = session_path(user_id, context_id, data_dir=data_dir)
        lines = []
        if path.is_file():
            try:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                lines = []
        if not lines:
            lines = _redis_read_lines(user_id, context_id)
    turns = 0
    compress_count = 0
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("messages"):
            turns += 1
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        if meta.get("compressed"):
            compress_count += 1
    collected = _parse_history_lines(lines, max_chars=budget)
    chars = sum(_msg_chars(m) for m in collected if isinstance(m, dict))
    tokens_approx = max(0, chars // 3)
    pct = int(round((chars / budget) * 100)) if budget else 0
    return {
        "context_id": context_id,
        "turns": turns,
        "messages": len(collected),
        "chars": chars,
        "tokens_approx": tokens_approx,
        "budget_chars": budget,
        "pct": min(100, pct),
        "compress_count": compress_count,
        "empty": turns == 0 and chars == 0,
    }


def list_session_summaries(*, limit: int = 200) -> dict[str, Any]:
    """Admin overview of sessions (Postgres or filesystem)."""
    cap = max(1, min(int(limit), 500))
    if _use_postgres(None):
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute(
                """
                SELECT user_id, context_id, COUNT(*) AS turns,
                       COALESCE(SUM(chars), 0) AS chars,
                       MAX(ts) AS updated_at
                FROM session_turns
                GROUP BY user_id, context_id
                ORDER BY MAX(ts) DESC NULLS LAST
                LIMIT %s
                """,
                (cap,),
            )
            rows = cur.fetchall()
            cur.execute("SELECT COUNT(*) FROM (SELECT 1 FROM session_turns GROUP BY user_id, context_id) t")
            count_row = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM session_turns")
            turns_row = cur.fetchone()
        items = []
        for row in rows:
            ts = row[4]
            items.append(
                {
                    "user_id": str(row[0]),
                    "context_id": row[1],
                    "turns": int(row[2] or 0),
                    "chars": int(row[3] or 0),
                    "bytes": int(row[3] or 0),
                    "updated_at": ts.isoformat() if hasattr(ts, "isoformat") else str(ts or ""),
                }
            )
        return {
            "count": int(count_row[0] or 0) if count_row else len(items),
            "total_turns": int(turns_row[0] or 0) if turns_row else sum(i["turns"] for i in items),
            "items": items,
        }

    root = sessions_root()
    items = []
    total_turns = 0
    if root.is_dir():
        for user_dir in sorted(root.iterdir()):
            if not user_dir.is_dir():
                continue
            for path in sorted(user_dir.glob("*.jsonl")):
                turns = 0
                try:
                    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                        if line.strip():
                            turns += 1
                except OSError:
                    turns = 0
                try:
                    mtime = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
                    size = path.stat().st_size
                except OSError:
                    mtime = None
                    size = 0
                items.append(
                    {
                        "user_id": user_dir.name,
                        "context_id": path.stem,
                        "turns": turns,
                        "bytes": size,
                        "updated_at": mtime,
                    }
                )
                total_turns += turns
    return {"count": len(items), "total_turns": total_turns, "items": items[:cap]}


def format_stats_short(stats: dict[str, Any] | None) -> str:
    if not stats or stats.get("empty"):
        return ""
    turns = int(stats.get("turns") or 0)
    chars = int(stats.get("chars") or 0)
    if chars >= 1000:
        size = f"{chars / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    else:
        size = str(chars)
    if turns:
        return f"{turns}т · {size}"
    return size


def format_stats_detail(stats: dict[str, Any] | None) -> str:
    if not stats or stats.get("empty"):
        return "Диалог пуст — можно начинать новый разговор."
    compress = int(stats.get("compress_count") or 0)
    lines = [
        f"Заполнено: {stats.get('pct')}%",
        f"Сообщений в памяти: {stats.get('messages')}",
        f"Объём: {stats.get('chars')} / {stats.get('budget_chars')}",
    ]
    if compress:
        lines.append(f"Оптимизаций памяти: {compress}")
    return "\n".join(lines)