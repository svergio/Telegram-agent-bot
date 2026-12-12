from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCK = threading.Lock()
_OPEN: dict[str, dict[str, Any]] = {}
_QUEUE: list[dict[str, Any]] = []
_DATA_DIR: Path | None = None

_EVENT_KEYS = frozenset(
    {
        "turn_id",
        "ts",
        "ended_at",
        "user_id",
        "username",
        "chat_id",
        "mode",
        "chat_max",
        "model",
        "source",
        "tools",
        "tool_counts",
        "phase_history",
        "duration_ms",
        "ok",
        "error",
    }
)

_LIVE_KEYS = frozenset(
    {
        "turn_id",
        "started_at",
        "user_id",
        "username",
        "chat_id",
        "mode",
        "chat_max",
        "model",
        "source",
        "tools",
        "tool_counts",
        "phase_history",
        "current_tool",
        "phase",
        "step",
        "max_steps",
        "llm_round",
        "elapsed_ms",
        "queue",
        "active_turns",
    }
)

_ACTIVE_TURN_KEYS = frozenset(
    {
        "turn_id",
        "started_at",
        "user_id",
        "username",
        "chat_id",
        "mode",
        "chat_max",
        "model",
        "source",
        "tools",
        "tool_counts",
        "phase_history",
        "current_tool",
        "phase",
        "step",
        "max_steps",
        "llm_round",
        "elapsed_ms",
    }
)

_USER_STATE_KEYS = frozenset(
    {
        "user_id",
        "username",
        "chat_id",
        "ui_mode",
        "chat_max",
        "deep_research",
        "active_context_id",
        "last_seen_at",
        "last_action",
    }
)

_FORBIDDEN_KEYS = frozenset(
    {
        "text",
        "task",
        "answer",
        "message",
        "content",
        "args",
        "thinking",
        "detail",
        "prompt",
        "result",
        "trace",
    }
)

_PHASE_MAP = {
    "media": "media",
    "llm": "llm",
    "think": "think",
    "tool_start": "tool",
    "tool_done": "tool",
    "answer": "answer",
}


def usage_root(data_dir: Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "usage"
    return Path(__file__).resolve().parent.parent / "data" / "usage"


def live_path(data_dir: Path | None = None) -> Path:
    return usage_root(data_dir) / "live.json"


def events_path(data_dir: Path | None = None) -> Path:
    return usage_root(data_dir) / "events.jsonl"


def users_state_path(data_dir: Path | None = None) -> Path:
    return usage_root(data_dir) / "users_state.json"


def _use_postgres(data_dir: Path | None = None) -> bool:
    if data_dir is not None or _DATA_DIR is not None:
        return False
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


def _pg_set_runtime(key: str, value: dict[str, Any] | list[Any] | None) -> None:
    from infrastructure.postgres_db import db_cursor

    with db_cursor(is_admin=True) as cur:
        if value is None:
            cur.execute("DELETE FROM runtime_state WHERE key = %s", (key,))
            return
        cur.execute(
            """
            INSERT INTO runtime_state (key, value, updated_at)
            VALUES (%s, %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW()
            """,
            (key, json.dumps(value, ensure_ascii=False)),
        )


def _pg_get_runtime(key: str) -> dict[str, Any] | list[Any] | None:
    from infrastructure.postgres_db import db_cursor

    with db_cursor(is_admin=True) as cur:
        cur.execute("SELECT value FROM runtime_state WHERE key = %s", (key,))
        row = cur.fetchone()
    if not row:
        return None
    val = row[0]
    return val if isinstance(val, (dict, list)) else None


def _pg_append_event(event: dict[str, Any]) -> None:
    from infrastructure.postgres_db import db_cursor

    uid = event.get("user_id")
    try:
        uid_i = int(uid) if uid is not None else None
    except (TypeError, ValueError):
        uid_i = None
    with db_cursor(user_id=uid_i, is_admin=uid_i is None) as cur:
        cur.execute(
            """
            INSERT INTO turn_events (turn_id, user_id, event)
            VALUES (%s, %s, %s::jsonb)
            """,
            (
                str(event.get("turn_id") or "")[:64] or None,
                uid_i,
                json.dumps(event, ensure_ascii=False),
            ),
        )


def _pg_upsert_user_state(uid: int, state: dict[str, Any]) -> None:
    from infrastructure.postgres_db import db_cursor

    with db_cursor(user_id=int(uid), is_admin=False) as cur:
        cur.execute(
            """
            INSERT INTO users_state (user_id, state, updated_at)
            VALUES (%s, %s::jsonb, NOW())
            ON CONFLICT (user_id) DO UPDATE SET state = EXCLUDED.state, updated_at = NOW()
            """,
            (int(uid), json.dumps(state, ensure_ascii=False)),
        )


def _pg_read_users_state() -> dict[str, Any]:
    from infrastructure.postgres_db import db_cursor

    with db_cursor(is_admin=True) as cur:
        cur.execute("SELECT user_id, state FROM users_state")
        rows = cur.fetchall()
    out: dict[str, Any] = {}
    for row in rows:
        st = row[1] if isinstance(row[1], dict) else {}
        out[str(row[0])] = st
    return out


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_dir(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def _atomic_write_json(path: Path, payload: dict[str, Any] | list[Any] | None) -> None:
    _ensure_dir(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    if payload is None:
        if path.exists():
            try:
                path.unlink()
            except OSError:
                pass
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    tmp.write_text(text + "\n", encoding="utf-8")
    tmp.replace(path)


def _strip_forbidden(obj: dict[str, Any], allowed: frozenset[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in obj.items():
        if key in _FORBIDDEN_KEYS:
            continue
        if key not in allowed:
            continue
        out[key] = val
    return out


def _normalize_tools(tools: list[str] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in tools or []:
        name = str(raw or "").strip()[:80]
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out[:64]


def _set_data_dir(data_dir: Path | None) -> None:
    global _DATA_DIR
    if data_dir is not None:
        _DATA_DIR = Path(data_dir)


def _effective_data_dir(data_dir: Path | None = None) -> Path | None:
    return data_dir if data_dir is not None else _DATA_DIR


def _queue_snapshot() -> list[dict[str, Any]]:
    return [dict(x) for x in _QUEUE]


def _elapsed_ms_from(payload: dict[str, Any]) -> int | None:
    if payload.get("elapsed_ms") is not None:
        try:
            return int(payload["elapsed_ms"])
        except (TypeError, ValueError):
            pass
    t0 = payload.get("_t0")
    if t0 is None:
        return None
    try:
        return int(max(0.0, (time.monotonic() - float(t0)) * 1000))
    except (TypeError, ValueError):
        return None


def _public_active_turn(payload: dict[str, Any]) -> dict[str, Any]:
    out = _strip_forbidden(payload, _ACTIVE_TURN_KEYS)
    elapsed = _elapsed_ms_from(payload)
    if elapsed is not None:
        out["elapsed_ms"] = elapsed
    out["tools"] = _normalize_tools(list(out.get("tools") or []))
    counts = payload.get("tool_counts")
    out["tool_counts"] = dict(counts) if isinstance(counts, dict) else {}
    hist = payload.get("phase_history")
    out["phase_history"] = list(hist)[-40:] if isinstance(hist, list) else []
    return out


def _active_turns_snapshot() -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for turn_id, payload in _OPEN.items():
        if not isinstance(payload, dict):
            continue
        row = _public_active_turn(payload)
        row["turn_id"] = str(payload.get("turn_id") or turn_id)
        turns.append(row)
    turns.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)
    return turns


def _bump_tool_count(target: dict[str, Any], name: str) -> None:
    counts = target.get("tool_counts")
    if not isinstance(counts, dict):
        counts = {}
    counts[name] = int(counts.get(name) or 0) + 1
    target["tool_counts"] = counts


def _append_phase_history(
    target: dict[str, Any],
    *,
    phase: str | None,
    tool: str | None = None,
) -> None:
    mapped = str(phase or "").strip()[:40]
    if not mapped and not tool:
        return
    hist = target.get("phase_history")
    if not isinstance(hist, list):
        hist = []
    entry: dict[str, Any] = {
        "phase": mapped or "tool",
        "at_ms": _elapsed_ms_from(target) or 0,
    }
    if tool:
        entry["tool"] = str(tool).strip()[:80]
    hist.append(entry)
    target["phase_history"] = hist[-40:]


def _live_public(live: dict[str, Any] | None) -> dict[str, Any] | None:
    if not live:
        return None
    out = _strip_forbidden(live, _LIVE_KEYS)
    elapsed = _elapsed_ms_from(live)
    if elapsed is not None:
        out["elapsed_ms"] = elapsed
    out["queue"] = _queue_snapshot()
    out["active_turns"] = _active_turns_snapshot()
    return out


_LIVE_REDIS_KEY = "bot:live"
_LIVE_REDIS_TTL_SEC = 60 * 60


def _redis_set_live(payload: dict[str, Any] | None) -> None:
    try:
        from infrastructure.redis_client import get_redis

        r = get_redis()
    except Exception:
        r = None
    if r is None:
        return
    try:
        if payload is None:
            r.delete(_LIVE_REDIS_KEY)
            return
        r.set(_LIVE_REDIS_KEY, json.dumps(payload, ensure_ascii=False), ex=_LIVE_REDIS_TTL_SEC)
    except Exception:
        pass


def _write_live_unlocked(path: Path, payload: dict[str, Any] | None) -> None:
    if payload is None:
        out = None if not _QUEUE else {"queue": _queue_snapshot()}
        _redis_set_live(out)
        _atomic_write_json(path, out)
        return
    public = dict(payload)
    public["queue"] = _queue_snapshot()
    t0 = public.get("_t0")
    if t0 is not None:
        try:
            public["elapsed_ms"] = int(max(0.0, (time.monotonic() - float(t0)) * 1000))
        except (TypeError, ValueError):
            public["elapsed_ms"] = None
    cleaned = _strip_forbidden(public, _LIVE_KEYS | {"_t0"})
    cleaned["queue"] = _queue_snapshot()
    # Hot path: Redis + local JSON only. Avoid Postgres on every tool step.
    _redis_set_live(cleaned)
    _atomic_write_json(path, cleaned)


def begin_turn(
    *,
    user_id: int,
    chat_id: int,
    username: str = "",
    mode: int | None = None,
    chat_max: bool = False,
    model: str = "",
    source: str = "text",
    data_dir: Path | None = None,
) -> str:
    _set_data_dir(data_dir)
    turn_id = uuid.uuid4().hex[:16]
    payload = {
        "turn_id": turn_id,
        "started_at": _utc_now(),
        "user_id": int(user_id),
        "username": str(username or "")[:64],
        "chat_id": int(chat_id),
        "mode": int(mode) if mode is not None else None,
        "chat_max": bool(chat_max),
        "model": str(model or "")[:120],
        "source": str(source or "text")[:40],
        "tools": [],
        "tool_counts": {},
        "phase_history": [{"phase": "llm", "at_ms": 0}],
        "current_tool": None,
        "phase": "llm",
        "step": 0,
        "max_steps": None,
        "llm_round": 0,
        "elapsed_ms": 0,
        "_t0": time.monotonic(),
    }
    with _LOCK:
        _OPEN[turn_id] = dict(payload)
        _write_live_unlocked(live_path(data_dir), payload)
    touch_user_state(
        user_id=user_id,
        chat_id=chat_id,
        username=username,
        ui_mode=mode,
        chat_max=chat_max,
        action="turn",
        data_dir=data_dir,
    )
    return turn_id


def note_tool(
    turn_id: str,
    tool_name: str,
    *,
    data_dir: Path | None = None,
) -> None:
    name = str(tool_name or "").strip()[:80]
    if not turn_id or not name:
        return
    path = live_path(_effective_data_dir(data_dir))
    with _LOCK:
        open_turn = _OPEN.get(turn_id)
        live = _read_live_unlocked(path)
        target = open_turn
        if target is None and live and str(live.get("turn_id") or "") == turn_id:
            target = live
        if target is None:
            return
        tools = _normalize_tools(list(target.get("tools") or []) + [name])
        target["tools"] = tools
        _bump_tool_count(target, name)
        target["current_tool"] = name
        target["phase"] = "tool"
        _append_phase_history(target, phase="tool", tool=name)
        if open_turn is not None:
            _OPEN[turn_id] = target
        if live and str(live.get("turn_id") or "") == turn_id:
            merged = {**live, **target}
            _write_live_unlocked(path, merged)


def update_phase(
    turn_id: str,
    *,
    phase: str | None = None,
    step: int | None = None,
    max_steps: int | None = None,
    llm_round: int | None = None,
    tool: str | None = None,
    data_dir: Path | None = None,
) -> None:
    if not turn_id:
        return
    path = live_path(_effective_data_dir(data_dir))
    with _LOCK:
        open_turn = _OPEN.get(turn_id)
        live = _read_live_unlocked(path)
        target = open_turn
        if target is None and live and str(live.get("turn_id") or "") == turn_id:
            target = live
        if target is None:
            return
        mapped_phase = None
        if phase:
            mapped_phase = _PHASE_MAP.get(str(phase), str(phase)[:40])
            target["phase"] = mapped_phase
        if step is not None:
            try:
                target["step"] = int(step)
            except (TypeError, ValueError):
                pass
        if max_steps is not None:
            try:
                target["max_steps"] = int(max_steps)
            except (TypeError, ValueError):
                pass
        if llm_round is not None:
            try:
                target["llm_round"] = int(llm_round)
            except (TypeError, ValueError):
                pass
        tool_name = None
        if tool:
            tool_name = str(tool).strip()[:80]
            if tool_name:
                target["current_tool"] = tool_name
                tools = _normalize_tools(list(target.get("tools") or []) + [tool_name])
                target["tools"] = tools
                # Counts are owned by note_tool(); avoid double-count when both are called.
        if mapped_phase or tool_name:
            _append_phase_history(target, phase=mapped_phase, tool=tool_name)
        if open_turn is not None:
            _OPEN[turn_id] = target
        if live and str(live.get("turn_id") or "") == turn_id:
            _write_live_unlocked(path, {**live, **target})


def end_turn(
    turn_id: str,
    *,
    ok: bool,
    error: str | None = None,
    tools: list[str] | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    if not turn_id:
        return None
    path = live_path(_effective_data_dir(data_dir))
    with _LOCK:
        open_turn = _OPEN.pop(turn_id, None) or {}
        live = _read_live_unlocked(path) or {}
        base = open_turn if open_turn else (live if str(live.get("turn_id") or "") == turn_id else {})
        t0 = base.get("_t0")
        try:
            duration_ms = int(max(0.0, (time.monotonic() - float(t0)) * 1000)) if t0 is not None else None
        except (TypeError, ValueError):
            duration_ms = None
        merged_tools = _normalize_tools(list(base.get("tools") or []) + list(tools or []))
        counts = dict(base.get("tool_counts") or {}) if isinstance(base.get("tool_counts"), dict) else {}
        for name in list(tools or []):
            clean = str(name or "").strip()[:80]
            if clean:
                counts[clean] = int(counts.get(clean) or 0) + 1
        hist = list(base.get("phase_history") or []) if isinstance(base.get("phase_history"), list) else []
        err = str(error or "").strip()[:80] or None
        event = _strip_forbidden(
            {
                "turn_id": turn_id,
                "ts": base.get("started_at") or _utc_now(),
                "ended_at": _utc_now(),
                "user_id": base.get("user_id"),
                "username": base.get("username") or "",
                "chat_id": base.get("chat_id"),
                "mode": base.get("mode"),
                "chat_max": bool(base.get("chat_max")),
                "model": base.get("model") or "",
                "source": base.get("source") or "",
                "tools": merged_tools,
                "tool_counts": counts,
                "phase_history": hist[-40:],
                "duration_ms": duration_ms,
                "ok": bool(ok),
                "error": err,
            },
            _EVENT_KEYS,
        )
        if live and str(live.get("turn_id") or "") == turn_id:
            # Keep queue-only live file if queue non-empty, else clear.
            # Isolated tmp data_dir must not inherit the process-global queue.
            isolated = _effective_data_dir(data_dir) is not None
            if _QUEUE and not isolated:
                _write_live_unlocked(path, {"queue": _queue_snapshot()})
            else:
                _atomic_write_json(path, None)
                _redis_set_live(None)
        _append_event_unlocked(events_path(_effective_data_dir(data_dir)), event)
    return event


def update_queue(
    waiting: list[dict[str, Any]] | None,
    *,
    data_dir: Path | None = None,
) -> None:
    _set_data_dir(data_dir)
    cleaned: list[dict[str, Any]] = []
    for item in waiting or []:
        if not isinstance(item, dict):
            continue
        try:
            chat_id = int(item.get("chat_id"))
        except (TypeError, ValueError):
            continue
        entry: dict[str, Any] = {"chat_id": chat_id}
        if item.get("user_id") is not None:
            try:
                entry["user_id"] = int(item["user_id"])
            except (TypeError, ValueError):
                pass
        if item.get("enqueued_at"):
            entry["enqueued_at"] = str(item["enqueued_at"])[:40]
        if item.get("username"):
            entry["username"] = str(item["username"])[:64]
        cleaned.append(entry)
    path = live_path(_effective_data_dir(data_dir))
    with _LOCK:
        _QUEUE[:] = cleaned
        live = _read_live_unlocked(path)
        if live:
            _write_live_unlocked(path, live)
        elif cleaned:
            _atomic_write_json(path, {"queue": cleaned})
        else:
            # no active turn and empty queue
            if path.is_file():
                try:
                    raw = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    raw = None
                if isinstance(raw, dict) and not raw.get("turn_id"):
                    _atomic_write_json(path, None)


def touch_user_state(
    *,
    user_id: int,
    chat_id: int | None = None,
    username: str = "",
    ui_mode: int | None = None,
    chat_max: bool | None = None,
    deep_research: bool | None = None,
    active_context_id: str | None = None,
    action: str = "seen",
    data_dir: Path | None = None,
) -> None:
    uid = str(int(user_id))
    path = users_state_path(_effective_data_dir(data_dir))
    with _LOCK:
        store = _read_users_state_unlocked(path)
        cur = dict(store.get(uid) or {})
        cur["user_id"] = int(user_id)
        if username:
            cur["username"] = str(username)[:64]
        if chat_id is not None:
            cur["chat_id"] = int(chat_id)
        if ui_mode is not None or action in ("stop_dialog",):
            cur["ui_mode"] = int(ui_mode) if ui_mode is not None else None
        if chat_max is not None:
            cur["chat_max"] = bool(chat_max)
        if deep_research is not None or action in ("stop_dialog",):
            cur["deep_research"] = bool(deep_research) if deep_research is not None else False
        if active_context_id is not None:
            cur["active_context_id"] = str(active_context_id)[:80]
        elif ui_mode is not None:
            try:
                from infrastructure.session_repo import resolve_context_id

                cur["active_context_id"] = resolve_context_id(
                    int(ui_mode), chat_max=bool(cur.get("chat_max"))
                )
            except Exception:
                pass
        cur["last_seen_at"] = _utc_now()
        cur["last_action"] = str(action or "seen")[:40]
        cleaned = _strip_forbidden(cur, _USER_STATE_KEYS)
        store[uid] = cleaned
        if _use_postgres(data_dir):
            try:
                _pg_upsert_user_state(int(user_id), cleaned)
            except Exception:
                pass
        else:
            _atomic_write_json(path, store)


def read_users_state(*, data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    if _use_postgres(data_dir):
        try:
            store = _pg_read_users_state()
        except Exception:
            store = {}
        out: dict[str, dict[str, Any]] = {}
        for key, val in store.items():
            if isinstance(val, dict):
                out[str(key)] = _strip_forbidden(val, _USER_STATE_KEYS)
        return out
    path = users_state_path(_effective_data_dir(data_dir))
    with _LOCK:
        store = _read_users_state_unlocked(path)
    out = {}
    for key, val in store.items():
        if isinstance(val, dict):
            out[str(key)] = _strip_forbidden(val, _USER_STATE_KEYS)
    return out


def _read_users_state_unlocked(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _read_live_unlocked(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    return raw


def _append_event_unlocked(path: Path, event: dict[str, Any]) -> None:
    cleaned = _strip_forbidden(event, _EVENT_KEYS)
    if _use_postgres(None) and _DATA_DIR is None:
        try:
            _pg_append_event(cleaned)
            return
        except Exception:
            pass
    _ensure_dir(path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(cleaned, ensure_ascii=False, separators=(",", ":")) + "\n")


def read_live(*, data_dir: Path | None = None) -> dict[str, Any] | None:
    with _LOCK:
        isolated = _effective_data_dir(data_dir) is not None
        # Hot path writes go to Redis/local JSON, not runtime_state in Postgres.
        live = _read_live_unlocked(live_path(_effective_data_dir(data_dir)))
        if live is None and _use_postgres(data_dir):
            try:
                pg_live = _pg_get_runtime("live")
                if isinstance(pg_live, dict):
                    live = pg_live
            except Exception:
                pass
        public = _live_public(live)
        active = _active_turns_snapshot()
        if public is None and (_QUEUE or active) and not isolated:
            out: dict[str, Any] = {"queue": _queue_snapshot(), "active_turns": active}
            if active:
                primary = active[0]
                out.update({k: primary.get(k) for k in _ACTIVE_TURN_KEYS if k in primary})
            return out
        if public is not None:
            if isolated:
                public["queue"] = list(public.get("queue") or [])
            else:
                public["queue"] = _queue_snapshot() if _QUEUE else list(public.get("queue") or [])
            public["active_turns"] = active
            if not public.get("turn_id") and active:
                primary = active[0]
                for k in _ACTIVE_TURN_KEYS:
                    if k in primary and public.get(k) is None:
                        public[k] = primary.get(k)
                public["turn_id"] = primary.get("turn_id")
        return public


def read_queue(*, data_dir: Path | None = None) -> list[dict[str, Any]]:
    with _LOCK:
        if _QUEUE:
            return _queue_snapshot()
        live = _read_live_unlocked(live_path(_effective_data_dir(data_dir)))
        if live and isinstance(live.get("queue"), list):
            return [dict(x) for x in live["queue"] if isinstance(x, dict)]
        if _use_postgres(data_dir):
            try:
                pg_live = _pg_get_runtime("live")
                if isinstance(pg_live, dict) and isinstance(pg_live.get("queue"), list):
                    return [dict(x) for x in pg_live["queue"] if isinstance(x, dict)]
            except Exception:
                pass
        return []


def read_recent(*, limit: int = 50, data_dir: Path | None = None) -> list[dict[str, Any]]:
    cap = max(1, min(int(limit), 200))
    if _use_postgres(data_dir):
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute(
                    """
                    SELECT event FROM turn_events
                    ORDER BY ts DESC, id DESC
                    LIMIT %s
                    """,
                    (cap,),
                )
                rows = cur.fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                obj = row[0]
                if isinstance(obj, dict):
                    out.append(_strip_forbidden(obj, _EVENT_KEYS))
            return out
        except Exception:
            pass
    path = events_path(_effective_data_dir(data_dir))
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        out.append(_strip_forbidden(obj, _EVENT_KEYS))
        if len(out) >= cap:
            break
    return out


def tools_from_trace(trace: list[dict[str, Any]] | None) -> list[str]:
    names: list[str] = []
    for entry in trace or []:
        if not isinstance(entry, dict):
            continue
        tool = entry.get("tool")
        if tool:
            names.append(str(tool))
    return _normalize_tools(names)


def redact_activity_line(line: str) -> str:
    """Keep ts/user/chat metadata; replace message body after ' | '."""
    raw = line.rstrip("\n")
    if " | " not in raw:
        return raw
    meta, body = raw.split(" | ", 1)
    n = len(body)
    return f"{meta} | [redacted {n} chars]"
