from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("bot.turn_recovery")
_LOCK = threading.Lock()
_MAX_TASK_CHARS = 24_000
_MAX_ANSWER_CHARS = 48_000


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _root(data_dir: Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir) / "usage"
    return Path(__file__).resolve().parent.parent / "data" / "usage"


def pending_path(data_dir: Path | None = None) -> Path:
    return _root(data_dir) / "pending_turns.json"


def _read(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in raw.items():
        if isinstance(val, dict) and val.get("chat_id") is not None:
            out[str(key)] = val
    return out


def _write(path: Path, data: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _key(chat_id: int, user_id: int) -> str:
    return f"{int(chat_id)}:{int(user_id)}"


def upsert_pending(
    *,
    chat_id: int,
    user_id: int,
    task: str,
    source: str = "text",
    ui_mode: int | None = None,
    chat_max: bool = False,
    username: str = "",
    pending_answer: str = "",
    status: str = "running",
    error: str = "",
    data_dir: Path | None = None,
) -> dict[str, Any]:
    path = pending_path(data_dir)
    body = (task or "").strip()[:_MAX_TASK_CHARS]
    answer = (pending_answer or "").strip()[:_MAX_ANSWER_CHARS]
    entry = {
        "chat_id": int(chat_id),
        "user_id": int(user_id),
        "username": str(username or "")[:64],
        "task": body,
        "source": str(source or "text")[:40],
        "ui_mode": int(ui_mode) if ui_mode is not None else None,
        "chat_max": bool(chat_max),
        "pending_answer": answer,
        "status": str(status or "running")[:40],
        "error": str(error or "")[:200],
        "updated_at": _utc_now(),
    }
    with _LOCK:
        data = _read(path)
        prev = data.get(_key(chat_id, user_id)) or {}
        if not entry["task"] and prev.get("task"):
            entry["task"] = str(prev.get("task") or "")[:_MAX_TASK_CHARS]
        if not entry["pending_answer"] and prev.get("pending_answer") and status != "running":
            entry["pending_answer"] = str(prev.get("pending_answer") or "")[:_MAX_ANSWER_CHARS]
        if entry.get("ui_mode") is None and prev.get("ui_mode") is not None:
            entry["ui_mode"] = prev.get("ui_mode")
        data[_key(chat_id, user_id)] = entry
        _write(path, data)
    return entry


def clear_pending(
    *,
    chat_id: int,
    user_id: int,
    data_dir: Path | None = None,
) -> None:
    path = pending_path(data_dir)
    with _LOCK:
        data = _read(path)
        if _key(chat_id, user_id) in data:
            data.pop(_key(chat_id, user_id), None)
            _write(path, data)


def list_pending(*, data_dir: Path | None = None) -> list[dict[str, Any]]:
    path = pending_path(data_dir)
    with _LOCK:
        return [dict(v) for v in _read(path).values()]


def take_all_for_recovery(*, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Atomically drain pending turns left by a previous process (restart/crash)."""
    path = pending_path(data_dir)
    with _LOCK:
        data = _read(path)
        if not data:
            return []
        items = [dict(v) for v in data.values()]
        _write(path, {})
    log.info("turn_recovery drained pending=%s", len(items))
    return items
