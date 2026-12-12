from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_promote_hydrate_clear_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import workspace_session_files as wsf
    from infrastructure.tools_workspace import ensure_workspace, workspace_root

    store: dict[str, dict] = {}

    def fake_save(*, user_id, data, kind="workspace_file", filename="", mime_type="", meta=None, media_id=None):
        mid = media_id or f"m{len(store)+1}"
        store[mid] = {
            "media_id": mid,
            "user_id": int(user_id),
            "filename": filename,
            "mime_type": mime_type,
            "data": data,
            "meta": dict(meta or {}),
        }
        return f"pg://media/{mid}"

    def fake_list(user_id: int, context_id: str):
        out = []
        for item in store.values():
            if item["user_id"] == int(user_id) and (item["meta"] or {}).get("context_id") == context_id:
                out.append(
                    {
                        "media_id": item["media_id"],
                        "filename": item["filename"],
                        "mime_type": item["mime_type"],
                        "data": item["data"],
                        "meta": item["meta"],
                        "uri": f"pg://media/{item['media_id']}",
                    }
                )
        return out

    def fake_delete_user(user_id: int) -> int:
        keys = [k for k, v in store.items() if v["user_id"] == int(user_id)]
        for k in keys:
            del store[k]
        return len(keys)

    monkeypatch.setattr(
        "infrastructure.postgres_db.postgres_enabled", lambda: True
    )
    monkeypatch.setattr(
        "infrastructure.postgres_db.save_media_blob", fake_save
    )
    monkeypatch.setattr(wsf, "list_media_for_context", fake_list)
    monkeypatch.setattr(wsf, "delete_media_blobs_for_user", fake_delete_user)
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))

    uid = 4242
    ctx = "mode_4"
    root = ensure_workspace(uid, data_dir=tmp_path)
    f = root / "scripts" / "note.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("hello session", encoding="utf-8")

    uri = wsf.promote_workspace_file(uid, ctx, f, data_dir=tmp_path)
    assert uri and uri.startswith("pg://media/")
    assert store

    f.unlink()
    assert not f.exists()
    out = wsf.hydrate_workspace(uid, ctx, data_dir=tmp_path)
    assert out["restored"] == 1
    assert f.read_text(encoding="utf-8") == "hello session"

    cleared = wsf.clear_workspace_for_context(uid, ctx, data_dir=tmp_path)
    assert cleared["deleted_blobs"] == 1
    assert cleared["removed_files"] >= 1
    assert not f.exists()
    assert not store
    # Scratch memory must go too (not only promoted blobs).
    assert wsf.read_workspace_state(uid, data_dir=tmp_path) == {}


def test_sandbox_write_uses_docker_when_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import tools_workspace as ws

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    calls: list[tuple] = []

    def fake_ready() -> bool:
        return True

    def fake_write(user_id, container_rel, data: bytes) -> bool:
        calls.append((user_id, container_rel, data))
        root = ws.ensure_workspace(user_id, data_dir=tmp_path)
        dest = root / container_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        return True

    monkeypatch.setattr(ws, "_sandbox_container_running", fake_ready)
    monkeypatch.setattr(ws, "_sandbox_write_bytes", fake_write)
    monkeypatch.setattr(
        "infrastructure.postgres_db.postgres_enabled", lambda: False
    )

    out = ws.workspace_write(7, "scripts/a.py", "print(1)\n", data_dir=tmp_path)
    data = __import__("json").loads(out)
    assert data["ok"] is True
    assert data["path"] == "scripts/a.py"
    assert calls and calls[0][1] == "scripts/a.py"
    assert (ws.workspace_root(7, data_dir=tmp_path) / "scripts" / "a.py").read_text() == "print(1)\n"


def test_workspace_state_patch_and_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    from infrastructure import tools_workspace as ws
    from infrastructure import workspace_session_files as wsf

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr("infrastructure.postgres_db.postgres_enabled", lambda: False)

    uid = 77
    out = json.loads(
        ws.workspace_state_patch(
            uid, '{"era":{"4C":{"m3h":97}}}', data_dir=tmp_path, context_id=""
        )
    )
    assert out["ok"] is True
    state = wsf.read_workspace_state(uid, data_dir=tmp_path)
    assert state["era"]["4C"]["m3h"] == 97

    out2 = json.loads(
        ws.workspace_state_patch(
            uid, '{"era":{"5":{"m3h":183}}}', data_dir=tmp_path
        )
    )
    assert out2["ok"] is True
    state = wsf.read_workspace_state(uid, data_dir=tmp_path)
    assert state["era"]["4C"]["m3h"] == 97
    assert state["era"]["5"]["m3h"] == 183

    ws.workspace_write(
        uid, "scripts/content.md", "part1\n", data_dir=tmp_path, append=False
    )
    ws.workspace_write(
        uid, "scripts/content.md", "part2\n", data_dir=tmp_path, append=True
    )
    text = (ws.workspace_root(uid, data_dir=tmp_path) / "scripts" / "content.md").read_text()
    assert "part1" in text and "part2" in text


def test_plan_update_payload_unique_for_gc() -> None:
    import json

    from infrastructure import agent_planner as ap
    from infrastructure.context_compress import gc_turn_messages
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    ap.clear_all_for_user(55)
    plan = ap.plan_write(55, ["a", "b", "c"], turn_id="t1", task="task")
    assert plan
    p1 = ap.plan_update(55, 0, "done", evidence="e0", turn_id="t1")
    p2 = ap.plan_update(55, 1, "done", evidence="e1", turn_id="t1")
    assert p1 and p2
    r1 = ap._compact_plan_status(p1, step_id=0)
    r2 = ap._compact_plan_status(p2, step_id=1)
    assert r1["step_id"] == 0 and r2["step_id"] == 1
    assert r1 != r2

    msgs = [
        HumanMessage(content="hi"),
        AIMessage(content="", tool_calls=[{"name": "plan_update_", "id": "1", "args": {}}]),
        ToolMessage(content=json.dumps(r1, ensure_ascii=False), tool_call_id="1", name="plan_update_"),
        AIMessage(content="", tool_calls=[{"name": "plan_update_", "id": "2", "args": {}}]),
        ToolMessage(content=json.dumps(r2, ensure_ascii=False), tool_call_id="2", name="plan_update_"),
        AIMessage(content="", tool_calls=[{"name": "plan_update_", "id": "3", "args": {}}]),
        ToolMessage(content=json.dumps(r1, ensure_ascii=False), tool_call_id="3", name="plan_update_"),
        HumanMessage(content="more"),
    ]
    out = gc_turn_messages(msgs, protect_recent=2, tool_max_chars=900)
    superseded = sum(
        1
        for m in out
        if isinstance(m, ToolMessage) and "superseded" in str(m.content)
    )
    # Different step payloads must not all collapse; at most the true duplicate of r1.
    assert superseded <= 1


def test_clear_session_calls_workspace_clear(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import session_repo

    called: list[tuple] = []

    def fake_clear(user_id, context_id, *, data_dir=None):
        called.append((user_id, context_id))

    monkeypatch.setattr(
        "infrastructure.workspace_session_files.clear_workspace_for_context",
        fake_clear,
    )
    monkeypatch.setattr(session_repo, "_redis_clear", lambda *a, **k: None)
    monkeypatch.setattr(
        "infrastructure.postgres_db.postgres_enabled", lambda: False
    )

    session_repo.clear_session(99, "mode_4", data_dir=tmp_path)
    assert called == [(99, "mode_4")]


def test_wipe_clears_scratch_not_just_blobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import tools_workspace as ws
    from infrastructure import workspace_session_files as wsf

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_container_running", lambda: False)
    monkeypatch.setattr("infrastructure.postgres_db.postgres_enabled", lambda: False)

    uid = 55
    root = ws.ensure_workspace(uid, data_dir=tmp_path)
    (root / "scripts" / "state.json").write_text(
        '{"era":{"4C":{"m3h":97}}}', encoding="utf-8"
    )
    (root / "scripts" / "content.md").write_text("# draft\n", encoding="utf-8")
    (root / "downloads" / "report.docx").write_bytes(b"PK\x03\x04fake")

    out = wsf.clear_workspace_for_context(uid, "mode_4", data_dir=tmp_path)
    assert out["ok"] is True
    assert out["removed_files"] >= 1
    assert wsf.read_workspace_state(uid, data_dir=tmp_path) == {}
    assert not (root / "scripts" / "content.md").exists()
    assert not (root / "downloads" / "report.docx").exists()
    # Empty layout recreated for next turn.
    assert (root / "scripts").is_dir()
    assert (root / "downloads").is_dir()
