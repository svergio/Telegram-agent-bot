from __future__ import annotations

from pathlib import Path

import infrastructure.bot_skills as bot_skills
from infrastructure.admin_analytics import build_analytics
from infrastructure.user_skills_store import (
    get_user_skill,
    list_user_skills,
    upsert_user_skill,
)


def test_user_skill_upsert_load_list_isolation(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    import infrastructure.postgres_db as pg
    import infrastructure.user_skills_store as store

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    monkeypatch.setattr(store, "_use_postgres", lambda: False)
    monkeypatch.setattr(store, "_project_data_dir", lambda: tmp_path)

    upsert_user_skill(101, "my-recipe", description="cook", body="# Hello\n\nDo X.", data_dir=tmp_path)
    upsert_user_skill(202, "other-skill", description="secret", body="BODY-B", data_dir=tmp_path)

    a = get_user_skill(101, "my-recipe", data_dir=tmp_path)
    assert a is not None
    assert "Do X." in a["body"]
    assert get_user_skill(202, "my-recipe", data_dir=tmp_path) is None
    assert get_user_skill(101, "other-skill", data_dir=tmp_path) is None

    names_a = {s["name"] for s in list_user_skills(101, data_dir=tmp_path)}
    names_b = {s["name"] for s in list_user_skills(202, data_dir=tmp_path)}
    assert names_a == {"my-recipe"}
    assert names_b == {"other-skill"}


def test_write_skill_tool_isolation_and_merge(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    import infrastructure.postgres_db as pg
    import infrastructure.user_skills_store as store

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    monkeypatch.setattr(store, "_use_postgres", lambda: False)
    monkeypatch.setattr(store, "_project_data_dir", lambda: tmp_path)

    tools_a = {t.name: t for t in bot_skills.build_skill_tools(chat_max=False, user_id=11)}
    tools_b = {t.name: t for t in bot_skills.build_skill_tools(chat_max=False, user_id=22)}
    assert "write_skill" in tools_a
    assert "write_skill" in tools_b

    out = tools_a["write_skill"].invoke(
        {"name": "personal-note", "description": "mine", "body": "ONLY-USER-11"}
    )
    assert "OK wrote" in out
    assert "personal-note" in out

    loaded_a = tools_a["load_skill"].invoke({"name": "personal-note"})
    assert "ONLY-USER-11" in loaded_a
    loaded_b = tools_b["load_skill"].invoke({"name": "personal-note"})
    assert "TOOL_ERROR" in loaded_b or "not allowed" in loaded_b or "not found" in loaded_b

    listed = tools_a["list_skills"].invoke({})
    assert "personal-note" in listed
    assert "[user]" in listed


def test_analytics_shape_smoke(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    import json

    import infrastructure.postgres_db as pg
    import infrastructure.user_skills_store as store
    from domain import user_profile
    from infrastructure.usage_tracker import begin_turn, end_turn, note_tool

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    monkeypatch.setattr(store, "_use_postgres", lambda: False)
    monkeypatch.setattr(store, "_project_data_dir", lambda: tmp_path)

    profiles_path = tmp_path / "user_profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "profiles": {
                    "42": {
                        "user_id": 42,
                        "username": "alice",
                        "is_vip": True,
                        "referred_by": 7,
                        "referrals": [7, 8],
                        "daily_usage": {
                            "date": "2026-05-01",
                            "images": 3,
                            "smart_chat": 1,
                            "max_chat": 0,
                            "reminders": 2,
                        },
                    },
                    "7": {
                        "user_id": 7,
                        "username": "bob",
                        "is_vip": False,
                        "referrals": [42],
                        "daily_usage": {
                            "date": "2026-05-01",
                            "images": 1,
                            "smart_chat": 0,
                            "max_chat": 0,
                            "reminders": 0,
                        },
                    },
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", profiles_path)
    user_profile.reset_profile_store(
        user_profile.UserProfilesStore(redis_url=None, backend="file")
    )
    try:
        upsert_user_skill(42, "alice-skill", description="a", body="body", data_dir=tmp_path)
        tid = begin_turn(
            user_id=42,
            chat_id=1,
            username="alice",
            mode=4,
            chat_max=False,
            model="test",
            source="text",
            data_dir=tmp_path,
        )
        note_tool(tid, "load_skill", data_dir=tmp_path)
        note_tool(tid, "generate_image_qwen", data_dir=tmp_path)
        end_turn(tid, ok=True, tools=["load_skill", "generate_image_qwen"], data_dir=tmp_path)

        payload = build_analytics(
            data_dir=tmp_path,
            mainw={"status": "ok", "decision_ready": True},
            recent_limit=50,
        )
        assert "partners" in payload
        assert "quotas" in payload
        assert "tools" in payload
        assert "skills" in payload
        assert "resources" in payload
        assert "shop" in payload
        assert "user_usage" in payload
        assert "agents" in payload
        assert payload["quotas"]["vip"] >= 1
        assert payload["quotas"]["sums"]["images"] >= 3
        assert any(r["user_id"] == 7 for r in payload["partners"]["top_referrers"])
        assert payload["skills"]["user_authored"]["total"] >= 1
        assert payload["resources"]["mainw"]["status"] == "ok"
        tool_names = {t["name"] for t in payload["tools"]["top"]}
        assert "load_skill" in tool_names or "generate_image_qwen" in tool_names
        assert "disk" in payload["resources"]
        assert isinstance(payload["shop"].get("totals"), dict)
        assert isinstance(payload["user_usage"], list)
        assert isinstance(payload["agents"], list)
    finally:
        user_profile.reset_profile_store(None)


def test_layout_has_calendar_nav():
    layout = Path(__file__).resolve().parent.parent / "web" / "templates" / "layout.html"
    text = layout.read_text(encoding="utf-8")
    assert 'data-nav="/calendar"' in text
    assert ">Calendar<" in text
    assert 'data-nav="/"' in text
    assert "show_partners_nav" in text
    assert 'data-nav="/partners"' in text
    assert 'data-nav="/usage"' in text
    assert 'data-nav="/users"' in text
    assert 'data-nav="/jobs"' in text
    assert "adminFetch" in text


def test_partners_and_usage_pages_render(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr("web.api.WEB_ADMIN_TOKEN", "test-admin")
    monkeypatch.setattr("web.main.WEB_ADMIN_TOKEN", "test-admin")
    from fastapi.testclient import TestClient

    from config import bot_edition
    from web.main import app

    client = TestClient(app)
    headers = {"X-Admin-Token": "test-admin"}
    r1 = client.get("/partners", headers=headers)
    r2 = client.get("/usage", headers=headers)
    assert r2.status_code == 200
    assert "Who uses what" in r2.text or "Per-user usage matrix" in r2.text or "Tools" in r2.text
    if bot_edition() == "personal":
        assert r1.status_code == 404
    else:
        assert r1.status_code == 200
        assert "Top referrers" in r1.text


def test_analytics_api_route_smoke(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr("web.api.WEB_ADMIN_TOKEN", "test-admin")
    monkeypatch.setattr("web.main.WEB_ADMIN_TOKEN", "test-admin")
    from fastapi.testclient import TestClient

    from web.main import app

    monkeypatch.setattr(
        "infrastructure.admin_analytics.build_analytics",
        lambda **kwargs: {
            "partners": {"nodes": [], "edges": [], "top_referrers": [], "edge_count": 0},
            "quotas": {
                "vip": 0,
                "free": 0,
                "sums": {"images": 0, "smart_chat": 0, "max_chat": 0, "reminders": 0},
                "averages": {},
                "per_user_images": [],
            },
            "shop": {"totals": {}, "by_sku": [], "recent_ledger": [], "user_purchases": [], "gifts": [], "payouts": [], "accruals": []},
            "user_usage": [],
            "agents": [],
            "tools": {"top": [], "turns_scanned": 0},
            "skills": {
                "load_skill_turns": 0,
                "event_loads": [],
                "user_authored": {"total": 0, "authors": 0},
            },
            "resources": {"cpu_percent": 1.0, "ram": None, "disk": None, "mainw": {}},
        },
    )
    client = TestClient(app)
    r = client.get("/api/analytics", headers={"X-Admin-Token": "test-admin"})
    assert r.status_code == 200
    data = r.json()
    assert set(data) >= {"partners", "quotas", "tools", "skills", "resources", "shop", "user_usage", "agents"}
