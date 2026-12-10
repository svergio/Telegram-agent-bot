from __future__ import annotations

import json
from pathlib import Path

from infrastructure.admin_inspector import (
    assert_no_content_leak,
    build_users_overview,
    inspect_session_file,
    modes_catalog,
    recent_turns_merged,
)
from infrastructure.session_repo import CONTEXT_MODE_4, clear_session
from infrastructure.usage_tracker import (
    begin_turn,
    end_turn,
    note_tool,
    read_live,
    read_queue,
    touch_user_state,
    update_phase,
    update_queue,
)


def _write_session(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "ts": "2026-05-01T10:00:00Z",
            "user_id": "42",
            "context_id": "mode_4",
            "messages": [
                {"role": "user", "content": "SECRET USER TEXT please hide"},
                {
                    "role": "assistant",
                    "content": "SECRET ANSWER",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "type": "function",
                            "function": {
                                "name": "search_web",
                                "arguments": "{\"q\":\"secret query\"}",
                            },
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "SECRET TOOL RESULT"},
            ],
            "meta": {"ui_mode": 4, "model": "qwen4-35b-iq2"},
        },
        {
            "ts": "2026-05-01T11:00:00Z",
            "user_id": "42",
            "context_id": "mode_4",
            "messages": [
                {"role": "user", "content": "another secret"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"id": "c2", "name": "generate_image_qwen", "args": {"prompt": "nude"}}],
                },
            ],
            "meta": {"compressed": True, "model": "qwen4-35b-iq2", "reason": "post_turn_full"},
        },
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def test_inspect_session_metadata_only(tmp_path: Path):
    path = tmp_path / "sessions" / "42" / "mode_4.jsonl"
    _write_session(path)
    meta = inspect_session_file(path)
    assert meta["turns_file"] == 2
    assert meta["compressed_count"] == 1
    assert meta["last_model"] == "qwen4-35b-iq2"
    names = {t["name"]: t["count"] for t in meta["tools"]}
    assert names["search_web"] == 1
    assert names["generate_image_qwen"] == 1
    blob = json.dumps(meta)
    assert "SECRET" not in blob
    assert "nude" not in blob
    assert "secret query" not in blob
    assert "content" not in meta
    assert "args" not in meta
    assert_no_content_leak(meta)


def test_users_overview_and_queue(tmp_path: Path, monkeypatch):
    data_dir = tmp_path
    path = data_dir / "sessions" / "42" / "mode_4.jsonl"
    _write_session(path)
    profiles_path = data_dir / "user_profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "profiles": {
                    "42": {
                        "user_id": 42,
                        "username": "alice",
                        "is_vip": True,
                        "referrals": [7, 8],
                        "obsidian_unlocked": True,
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    from domain import user_profile

    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", profiles_path)
    store = user_profile.UserProfilesStore(redis_url=None, backend="file")
    user_profile.reset_profile_store(store)
    touch_user_state(
        user_id=42,
        chat_id=99,
        username="alice",
        ui_mode=4,
        chat_max=False,
        action="mode_switch",
        data_dir=data_dir,
    )
    update_queue(
        [{"chat_id": 99, "user_id": 42, "username": "alice", "enqueued_at": "2026-05-01T12:00:00Z"}],
        data_dir=data_dir,
    )
    try:
        users = build_users_overview(data_dir=data_dir)
        assert any(u["user_id"] == 42 for u in users)
        u = next(x for x in users if x["user_id"] == 42)
        assert u["username"] == "alice"
        assert u["current_mode"] == 4
        assert u["status"] == "queued"
        assert u["tariff"] == "VIP"
        assert u["referral_count"] == 2
        assert u["contexts"]["mode_4"]["tools"]
        assert "SECRET" not in json.dumps(users)
        assert read_queue(data_dir=data_dir)[0]["chat_id"] == 99
    finally:
        user_profile.reset_profile_store(None)


def test_live_phase_and_recent(tmp_path: Path):
    data_dir = tmp_path
    tid = begin_turn(
        user_id=7,
        chat_id=8,
        username="bob",
        mode=4,
        chat_max=True,
        model="qwen4-35b-uncensored",
        source="text",
        data_dir=data_dir,
    )
    update_phase(tid, phase="llm", step=0, max_steps=14, llm_round=1, data_dir=data_dir)
    note_tool(tid, "generate_image_anime", data_dir=data_dir)
    live = read_live(data_dir=data_dir)
    assert live["phase"] == "tool"
    assert live["current_tool"] == "generate_image_anime"
    assert live["chat_max"] is True
    end_turn(tid, ok=True, tools=["list_skills"], data_dir=data_dir)
    recent = recent_turns_merged(limit=10, data_dir=data_dir)
    assert recent
    assert recent[0]["ok"] is True
    assert "generate_image_anime" in recent[0]["tools"]
    assert_no_content_leak(recent)


def test_modes_catalog_unified_obsidian_and_deep_research():
    modes = modes_catalog(ready_ids=["qwen4-35b-iq2"])
    keys = [m["key"] for m in modes if m.get("key") != "aux_models"]
    assert keys == ["mode_1", "mode_2", "mode_4", "mode_4_max"]
    m2 = next(m for m in modes if m["key"] == "mode_2")
    assert "Unified Obsidian" in m2["label"]
    assert "prepare_note_draft" in m2["tools"]
    assert "vault_rag_search" in m2["tools"]
    m4 = next(m for m in modes if m["key"] == "mode_4")
    assert m4["model_ready"] is True
    assert "deep_research" in m4["tools"]
    assert "Deep Research" in m4["label"]
    m4max = next(m for m in modes if m["key"] == "mode_4_max")
    assert "openosint_run" in m4max["tools"]
    assert "deep_research" in m4max["tools"]


def test_clear_session_api_helper(tmp_path: Path):
    path = tmp_path / "sessions" / "9" / f"{CONTEXT_MODE_4}.jsonl"
    _write_session(path)
    assert path.is_file()
    clear_session(9, CONTEXT_MODE_4, data_dir=tmp_path)
    assert not path.is_file()
