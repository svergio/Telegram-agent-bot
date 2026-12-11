from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from infrastructure import tools_external
from infrastructure.second_brain_connector import is_protected_vault_rel, normalize_vault_rel
from infrastructure.tools_workspace import resolve_in_workspace, workspace_root
from web import api as web_api
from web.main import app


def test_require_admin_compare_digest(monkeypatch):
    monkeypatch.setattr(web_api, "WEB_ADMIN_TOKEN", "secret-token")

    class Req:
        query_params = {}
        cookies = {}
        client = type("C", (), {"host": "127.0.0.1"})()

    import asyncio

    with pytest.raises(HTTPException) as ei:
        asyncio.run(web_api.require_admin(Req(), x_admin_token="wrong"))
    assert ei.value.status_code == 403


def test_validate_public_http_url_blocks_loopback():
    with pytest.raises(ValueError):
        tools_external.validate_public_http_url("http://127.0.0.1:8088/api/logs")
    with pytest.raises(ValueError):
        tools_external.validate_public_http_url("http://localhost/x")
    with pytest.raises(ValueError):
        tools_external.validate_public_http_url("file:///etc/passwd")


def test_protected_vault_rel_normalizes_traversal():
    assert is_protected_vault_rel("Notes/../Важно/secret.md") is True
    assert is_protected_vault_rel(".obsidian/plugins/x.json") is True
    assert normalize_vault_rel("a/../b/c") == "b/c"


def test_workspace_rejects_symlink_escape(tmp_path, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    root = workspace_root(42)
    root.mkdir(parents=True, exist_ok=True)
    secret = tmp_path / "secret.txt"
    secret.write_text("leak", encoding="utf-8")
    link = root / "downloads"
    link.mkdir(parents=True, exist_ok=True)
    target = link / "leaked.txt"
    target.symlink_to(secret)
    with pytest.raises(ValueError):
        resolve_in_workspace(42, "downloads/leaked.txt", must_exist=True)


def test_bonus_pool_usable_when_window_full(tmp_profiles_bonus):
    from domain import user_profile

    prof = user_profile.get_or_create_profile(7)
    qs = prof.setdefault("quota_state", {})
    qs["bonus_pool"] = {"smart_chat": 2, "max_chat": 0, "images": 0, "reminders": 0}
    qs["window_5h"] = {
        "started_at": qs.get("window_5h", {}).get("started_at") or "",
        "smart_chat": 99,
        "max_chat": 0,
        "images": 0,
        "reminders": 0,
    }
    user_profile.get_profile_store().put(prof)
    ok, _ = user_profile.check_quota(7, "smart_chat")
    assert ok is True
    user_profile.consume_quota(7, "smart_chat")
    prof = user_profile.get_or_create_profile(7)
    assert int(prof["quota_state"]["bonus_pool"]["smart_chat"]) == 1
    # window must not increase when spending bonus
    assert int(prof["quota_state"]["window_5h"]["smart_chat"]) == 99


@pytest.fixture
def tmp_profiles_bonus(monkeypatch, tmp_path):
    from domain import user_profile

    path = tmp_path / "user_profiles.json"
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", path)
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("PAYWALL_LIMIT_SMART", "5")
    monkeypatch.setenv("PAYWALL_WINDOW_HOURS", "5")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(
        "infrastructure.postgres_db.postgres_enabled",
        lambda: False,
        raising=False,
    )
    store = user_profile.UserProfilesStore(redis_url=None, backend="file")
    user_profile.reset_profile_store(store)
    yield path
    user_profile.reset_profile_store(None)


def test_admin_api_requires_token(monkeypatch):
    monkeypatch.setattr("web.api.WEB_ADMIN_TOKEN", "tok123")
    monkeypatch.setattr("web.main.WEB_ADMIN_TOKEN", "tok123")
    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 403
    r = client.get("/api/health", headers={"X-Admin-Token": "tok123"})
    assert r.status_code == 200


def test_deliverable_preview_cyrillic_decode():
    from infrastructure.deliverable_preview import _what_i_see_from_trace

    blob = json.dumps({"what_i_see": "Привет мир"}, ensure_ascii=False)
    out = _what_i_see_from_trace([{"result": blob}], "img.png")
    assert "Привет" in out
