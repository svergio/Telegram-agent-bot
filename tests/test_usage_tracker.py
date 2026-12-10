from __future__ import annotations

import json
from pathlib import Path

from infrastructure.usage_tracker import (
    begin_turn,
    end_turn,
    events_path,
    live_path,
    note_tool,
    read_live,
    read_recent,
    redact_activity_line,
    tools_from_trace,
)
from web.api import _tail_activity_redacted


def test_tracker_metadata_only_no_content_keys(tmp_path: Path, monkeypatch):
    import infrastructure.usage_tracker as ut

    # Isolate from other tests that leave a global in-memory queue.
    monkeypatch.setattr(ut, "_QUEUE", [])
    monkeypatch.setattr(ut, "_DATA_DIR", None)
    data_dir = tmp_path
    turn_id = begin_turn(
        user_id=42,
        chat_id=99,
        username="alice",
        mode=4,
        chat_max=True,
        model="qwen4-35b-uncensored",
        source="text",
        data_dir=data_dir,
    )
    live = read_live(data_dir=data_dir)
    assert live is not None
    assert live["turn_id"] == turn_id
    assert live["user_id"] == 42
    assert live["chat_max"] is True
    for bad in ("text", "task", "answer", "args", "thinking", "detail", "prompt"):
        assert bad not in live

    note_tool(turn_id, "generate_image_anime", data_dir=data_dir)
    live2 = read_live(data_dir=data_dir)
    assert live2["current_tool"] == "generate_image_anime"
    assert "generate_image_anime" in live2["tools"]

    event = end_turn(
        turn_id,
        ok=True,
        tools=["list_skills"],
        data_dir=data_dir,
    )
    assert event is not None
    assert event["ok"] is True
    assert set(event["tools"]) >= {"generate_image_anime", "list_skills"}
    assert event["duration_ms"] is not None
    for bad in ("text", "task", "answer", "args", "thinking", "content", "trace"):
        assert bad not in event

    assert read_live(data_dir=data_dir) is None
    recent = read_recent(limit=10, data_dir=data_dir)
    assert len(recent) == 1
    assert recent[0]["user_id"] == 42

    raw_line = events_path(data_dir).read_text(encoding="utf-8").strip()
    dumped = json.loads(raw_line)
    assert "answer" not in dumped
    assert "args" not in dumped
    assert live_path(data_dir).exists() is False or live_path(data_dir).stat().st_size == 0 or not live_path(data_dir).is_file()


def test_tools_from_trace_names_only():
    tools = tools_from_trace(
        [
            {"tool": "search_web", "args": {"q": "secret"}, "result": "leak"},
            {"tool": None, "text": "hello"},
            {"tool": "search_web"},
            {"step": 1},
        ]
    )
    assert tools == ["search_web"]


def test_redact_activity_line():
    line = "[2026-05-01 12:00:00 UTC] user_id=1 username=bob chat_id=2 | private secret hello"
    out = redact_activity_line(line)
    assert "private secret" not in out
    assert "user_id=1" in out
    assert "chat_id=2" in out
    assert "[redacted" in out
    assert "19 chars" in out or "chars]" in out


def test_api_activity_tail_redacted(tmp_path: Path):
    log = tmp_path / "activity.log"
    log.write_text(
        "[ts] user_id=7 username=x chat_id=8 | do not leak this chat\n"
        "[ts] user_id=9 username=y chat_id=10 | another secret\n",
        encoding="utf-8",
    )
    lines = _tail_activity_redacted(log, 10)
    assert len(lines) == 2
    joined = "\n".join(lines)
    assert "do not leak" not in joined
    assert "another secret" not in joined
    assert "user_id=7" in joined
    assert "redacted" in joined
