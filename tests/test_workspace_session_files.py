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

    def fake_delete(user_id: int, context_id: str) -> int:
        keys = [
            k
            for k, v in store.items()
            if v["user_id"] == int(user_id) and (v["meta"] or {}).get("context_id") == context_id
        ]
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
    monkeypatch.setattr(wsf, "delete_media_blobs_for_context", fake_delete)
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
    assert cleared["removed_files"] == 1
    assert not f.exists()
    assert not store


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
