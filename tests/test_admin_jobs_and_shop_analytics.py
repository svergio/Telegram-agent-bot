from __future__ import annotations

import json
from pathlib import Path

from infrastructure.admin_analytics import build_analytics
from infrastructure.admin_inspector import assert_no_content_leak, build_users_overview
from infrastructure.usage_tracker import begin_turn, end_turn, note_tool, read_live, update_phase


def test_active_turns_and_tool_counts(tmp_path: Path):
    tid = begin_turn(
        user_id=11,
        chat_id=22,
        username="ops",
        mode=4,
        chat_max=False,
        model="test-model",
        source="text",
        data_dir=tmp_path,
    )
    update_phase(tid, phase="llm", step=1, max_steps=10, data_dir=tmp_path)
    note_tool(tid, "web_search", data_dir=tmp_path)
    live = read_live(data_dir=tmp_path)
    assert live is not None
    assert live.get("turn_id") == tid
    assert isinstance(live.get("active_turns"), list)
    assert any(t.get("turn_id") == tid for t in live["active_turns"])
    assert (live.get("tool_counts") or {}).get("web_search", 0) >= 1
    event = end_turn(tid, ok=True, tools=["list_skills"], data_dir=tmp_path)
    assert event is not None
    assert "tool_counts" in event
    assert "phase_history" in event
    assert_no_content_leak(event)
    assert_no_content_leak(live)


def test_shop_and_user_usage_analytics(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    import infrastructure.postgres_db as pg
    from domain import user_profile

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    profiles_path = tmp_path / "user_profiles.json"
    profiles_path.write_text(
        json.dumps(
            {
                "profiles": {
                    "42": {
                        "user_id": 42,
                        "username": "alice",
                        "is_vip": True,
                        "balance_rub": 100,
                        "vip_until": "2099-01-01T00:00:00+03:00",
                        "daily_usage": {
                            "date": "2026-05-01",
                            "images": 2,
                            "smart_chat": 1,
                            "max_chat": 0,
                            "reminders": 0,
                        },
                        "quota_state": {
                            "purchased_packs": {"smart_chat": 20, "images": 0, "max_chat": 0, "reminders": 0},
                            "bonus_pool": {"smart_chat": 1, "images": 0, "max_chat": 0, "reminders": 0},
                            "monthly_usage": {"month": "2026-05", "smart_chat": 1, "images": 2, "max_chat": 0, "reminders": 0},
                            "window_5h": {"started_at": "2026-05-01T10:00:00+03:00", "smart_chat": 1, "images": 1, "max_chat": 0, "reminders": 0},
                        },
                        "partner_state": {
                            "balance_rub": 12.5,
                            "shop_ledger": [
                                {
                                    "ts": "2026-05-01T12:00:00+03:00",
                                    "sku": "sub_vip_30",
                                    "amount": -540,
                                    "note": "Adamat VIP",
                                    "balance_after": 100,
                                },
                                {
                                    "ts": "2026-05-01T11:00:00+03:00",
                                    "sku": "topup_540",
                                    "amount": 540,
                                    "note": "demo topup",
                                    "balance_after": 640,
                                },
                            ],
                            "accruals": [
                                {
                                    "ts": "2026-05-01T13:00:00+03:00",
                                    "from_user": 7,
                                    "payment": 540,
                                    "bonus": 54,
                                    "rate": 10,
                                }
                            ],
                            "payouts": [],
                            "gift_codes": [],
                        },
                    }
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", profiles_path)
    user_profile.reset_profile_store(user_profile.UserProfilesStore(redis_url=None, backend="file"))
    try:
        tid = begin_turn(
            user_id=42,
            chat_id=1,
            username="alice",
            mode=4,
            chat_max=True,
            model="max-model",
            source="text",
            data_dir=tmp_path,
        )
        note_tool(tid, "generate_image_anime", data_dir=tmp_path)
        end_turn(tid, ok=True, tools=["generate_image_anime"], data_dir=tmp_path)

        users = build_users_overview(data_dir=tmp_path)
        u = next(x for x in users if x["user_id"] == 42)
        assert u["tariff"] in ("VIP", "MAX")
        assert "shop_summary" in u
        assert u["shop_summary"]["spent_rub"] >= 540
        assert u.get("quota_windows")

        payload = build_analytics(data_dir=tmp_path, recent_limit=50)
        assert "shop" in payload
        assert "user_usage" in payload
        assert "agents" in payload
        assert payload["shop"]["totals"]["spent_rub"] >= 540
        assert payload["shop"]["totals"]["topup_rub"] >= 540
        assert any(r["sku"] == "sub_vip_30" for r in payload["shop"]["by_sku"])
        assert any(r["user_id"] == 42 for r in payload["user_usage"])
        assert_no_content_leak(payload)
    finally:
        user_profile.reset_profile_store(None)


def test_jobs_overview_api(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr("web.api.WEB_ADMIN_TOKEN", "test-admin")
    monkeypatch.setattr("web.main.WEB_ADMIN_TOKEN", "test-admin")
    monkeypatch.setattr(
        "web.api.reminder_repo.list_reminders",
        lambda backend: [
            {
                "id": "r1",
                "message": "call mom",
                "user_name": "bob",
                "user_id": 9,
                "created_at": "2026-05-01T10:00:00",
                "trigger_at": "2026-05-01T12:00:00",
                "sent_stages": ["5min_before"],
                "stopped": False,
            }
        ],
    )
    from fastapi.testclient import TestClient

    from web.main import app

    client = TestClient(app)
    headers = {"X-Admin-Token": "test-admin"}
    r = client.get("/api/jobs?limit=20", headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert isinstance(data, dict)
    assert "live_turns" in data
    assert "queue" in data
    assert "recent_turns" in data
    assert "reminders" in data
    assert "summary" in data
    assert data["reminders"]
    legacy = client.get("/api/jobs?legacy=1", headers=headers)
    assert legacy.status_code == 200
    assert isinstance(legacy.json(), list)
    page = client.get("/jobs", headers=headers)
    assert page.status_code == 200
    assert "Live agents" in page.text or "Agent Activity" in page.text
