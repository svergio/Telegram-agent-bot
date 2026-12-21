from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from config import paywall_admin_code, paywall_enabled
from domain import auth, user_profile
from infrastructure.tools_image import build_image_tools
from infrastructure.tools_internal import InternalToolsContext, build_internal_tools


@pytest.fixture(autouse=True)
def mock_user_rag_embed(monkeypatch):
    monkeypatch.setenv("USER_RAG_EMBED_BACKEND", "mock")


@pytest.fixture
def paywall_env(monkeypatch, enable_paywall_edition):
    monkeypatch.setenv("PAYWALL_LIMIT_SMART", "5")
    monkeypatch.setenv("PAYWALL_LIMIT_MAX", "3")
    monkeypatch.setenv("PAYWALL_LIMIT_IMAGES", "5")
    monkeypatch.setenv("PAYWALL_LIMIT_VIDEOS", "2")
    monkeypatch.setenv("PAYWALL_LIMIT_REMINDERS", "10")
    monkeypatch.setenv("PAYWALL_REF_BONUS_SMART", "2")
    monkeypatch.setenv("PAYWALL_REF_BONUS_MAX", "1")
    monkeypatch.setenv("PAYWALL_REF_BONUS_IMAGES", "2")
    monkeypatch.setenv("PAYWALL_VIP_MULT", "5")
    monkeypatch.setenv("PAYWALL_MAX_MULT", "20")
    monkeypatch.setenv("PAYWALL_WINDOW_HOURS", "5")
    monkeypatch.setenv("PAYWALL_MONTH_DAY_FACTOR", "15")
    monkeypatch.setenv("PAYWALL_ADMIN_CODE", "VIP_TEST_KEY")
    monkeypatch.setenv("OBSIDIAN_ADMIN_CODE", "OBS_TEST_KEY")
    assert paywall_enabled() is True


@pytest.fixture
def tmp_profiles(monkeypatch, tmp_path, paywall_env):
    path = tmp_path / "user_profiles.json"
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", path)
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


@pytest.fixture
def tmp_auth_file(monkeypatch, tmp_path):
    path = tmp_path / "authorized_users.json"
    monkeypatch.setattr(auth, "AUTHORIZED_USERS_FILE", path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    store = auth.AuthorizedUsersStore(redis_url=None, backend="file")
    auth.reset_authorized_store(store)
    yield path
    auth.reset_authorized_store(None)


def test_effective_limits_base_no_daily_referral_bonus(tmp_profiles):
    prof = user_profile.get_or_create_profile(100)
    limits = user_profile.effective_limits(prof)
    assert limits == {
        "smart_chat": 5,
        "max_chat": 3,
        "images": 5,
        "videos": 2,
        "reminders": 10,
    }
    user_profile.apply_referral(200, 100)
    prof = user_profile.get_or_create_profile(100)
    # referral no longer adds daily limits; one-time boost on trial
    limits = user_profile.effective_limits(prof)
    assert limits["smart_chat"] == 5
    user_profile.mark_referral_trial(200)
    prof = user_profile.get_or_create_profile(100)
    assert prof["quota_state"]["bonus_pool"]["smart_chat"] == 2


def test_apply_referral_guards(tmp_profiles):
    assert user_profile.apply_referral(1, 1) is False
    user_profile.apply_referral(2, 1)
    assert user_profile.apply_referral(2, 3) is False
    user_profile.apply_referral(3, 2)
    assert user_profile.apply_referral(2, 3) is False


def test_paywall_disabled_unlimited(tmp_profiles, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    prof = user_profile.get_or_create_profile(50)
    for _ in range(20):
        user_profile.consume_quota(50, "smart_chat")
    limits = user_profile.effective_limits(prof)
    assert limits["smart_chat"] is None
    ok, _ = user_profile.check_quota(50, "smart_chat")
    assert ok is True


def test_vip_admin_code(tmp_profiles, tmp_auth_file):
    ok, msg = user_profile.redeem_code(7, "VIP_TEST_KEY")
    assert ok is True
    assert "VIP" in msg
    prof = user_profile.get_or_create_profile(7)
    assert prof["is_vip"] is True
    limits = user_profile.effective_limits(prof)
    assert limits["smart_chat"] == 25
    assert all(v is not None for v in limits.values())


def test_obsidian_admin_code_unlocks_auth(tmp_profiles, tmp_auth_file):
    ok, msg = user_profile.redeem_code(8, "OBS_TEST_KEY")
    assert ok is True
    assert "заметок" in msg.lower()
    prof = user_profile.get_or_create_profile(8)
    assert prof["obsidian_unlocked"] is True
    assert auth.get_authorized_store().is_authorized(8) is True


def test_toggle_debug_requires_elite(tmp_profiles):
    ok, state = user_profile.toggle_debug_tools(9)
    assert ok is False
    user_profile.redeem_code(9, "VIP_TEST_KEY")
    ok, state = user_profile.toggle_debug_tools(9)
    assert ok is True
    assert state is True
    ok, state = user_profile.toggle_debug_tools(9)
    assert ok is True
    assert state is False


def test_consume_and_check_quota(tmp_profiles):
    from domain.user_profile import _empty_window_5h

    ok, _ = user_profile.check_quota(11, "images")
    assert ok is True
    user_profile.consume_quota(11, "images")
    ok, err = user_profile.check_quota(11, "images")
    assert ok is False
    assert err
    ok, _ = user_profile.reset_window_5h(11, paid=False)
    assert ok is True
    for _ in range(4):
        prof = user_profile.get_or_create_profile(11)
        prof["quota_state"]["window_5h"] = _empty_window_5h()
        user_profile.get_profile_store().put(prof)
        ok, _ = user_profile.check_quota(11, "images")
        assert ok is True
        user_profile.consume_quota(11, "images")
    prof = user_profile.get_or_create_profile(11)
    prof["quota_state"]["window_5h"] = _empty_window_5h()
    user_profile.get_profile_store().put(prof)
    ok, err = user_profile.check_quota(11, "images")
    assert ok is False
    assert err


def test_image_tool_quota(tmp_profiles, monkeypatch):
    tools = {t.name: t for t in build_image_tools(chat_max=False, user_id=12)}
    gen = tools["generate_image_qwen"]
    fake = {"ok": True, "media_attachments": ["/tmp/x.png"]}
    from domain.user_profile import _empty_window_5h

    with patch(
        "infrastructure.tools_image.generate_image",
        return_value=fake,
    ):
        for i in range(5):
            prof = user_profile.get_or_create_profile(12)
            prof["quota_state"]["window_5h"] = _empty_window_5h()
            user_profile.get_profile_store().put(prof)
            out = json.loads(gen.invoke({"prompt": f"p{i}"}))
            assert out.get("ok") is True
        prof = user_profile.get_or_create_profile(12)
        prof["quota_state"]["window_5h"] = _empty_window_5h()
        user_profile.get_profile_store().put(prof)
        blocked = json.loads(gen.invoke({"prompt": "one more"}))
    assert blocked.get("ok") is False
    assert "лимит" in (blocked.get("error") or "").lower()


def test_video_tool_quota(tmp_profiles):
    tools = {t.name: t for t in build_image_tools(chat_max=True, user_id=14)}
    gen = tools["generate_video"]
    fake = {"ok": True, "media_attachments": ["/tmp/x.mp4"], "status": "done"}
    from domain.user_profile import _empty_window_5h

    with patch("infrastructure.tools_image.run_media_job", return_value=fake) as job:
        for i in range(2):
            prof = user_profile.get_or_create_profile(14)
            prof["quota_state"]["window_5h"] = _empty_window_5h()
            user_profile.get_profile_store().put(prof)
            out = json.loads(gen.invoke({"prompt": f"mature female, 1girl, dancing {i}"}))
            assert out.get("ok") is True
        prof = user_profile.get_or_create_profile(14)
        prof["quota_state"]["window_5h"] = _empty_window_5h()
        user_profile.get_profile_store().put(prof)
        blocked = json.loads(gen.invoke({"prompt": "mature female, 1girl, waving"}))
    assert blocked.get("ok") is False
    assert "лимит" in (blocked.get("error") or "").lower()
    assert job.call_count == 2
    prof = user_profile.get_or_create_profile(14)
    assert user_profile.remaining_quotas(prof)["images"]["used"] == 0
    assert user_profile.remaining_quotas(prof)["videos"]["used"] == 2

def test_reminder_tool_quota(tmp_profiles, tmp_path):
    rem_dir = tmp_path / "reminders"
    rem_dir.mkdir()
    ctx = InternalToolsContext(user_id=13, chat_id=1, backend=rem_dir)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    trigger = "2099-12-31T12:00:00+03:00"
    from domain.user_profile import _empty_window_5h

    for n in range(10):
        prof = user_profile.get_or_create_profile(13)
        prof["quota_state"]["window_5h"] = _empty_window_5h()
        user_profile.get_profile_store().put(prof)
        out = json.loads(
            tools["create_timer"].invoke({"seconds": 60, "message": f"t{n}"})
        )
        assert out.get("ok") is True
    prof = user_profile.get_or_create_profile(13)
    prof["quota_state"]["window_5h"] = _empty_window_5h()
    user_profile.get_profile_store().put(prof)
    blocked = json.loads(
        tools["create_timer"].invoke({"seconds": 60, "message": "overflow"})
    )
    assert blocked.get("ok") is False
    out = json.loads(
        tools["create_reminder"].invoke({"trigger_at": trigger, "message": "x"})
    )
    assert out.get("ok") is False


def test_paywall_admin_code_fallback_password(monkeypatch):
    import config

    monkeypatch.delenv("PAYWALL_ADMIN_CODE", raising=False)
    monkeypatch.setattr(config, "PASSWORD", "sekret-pass")
    assert config.paywall_admin_code() == "sekret-pass_vip"


def test_tariff_and_ref_link_helpers(tmp_profiles):
    prof = user_profile.get_or_create_profile(42, "demo")
    assert user_profile.tariff_label(prof, short=True) == "FREE"
    assert "Free" in user_profile.tariff_label(prof)
    assert user_profile.format_quota_badge(prof, "smart_chat") == "5/5"
    assert prof.get("ref_link_created") is False
    user_profile.ensure_ref_link_created(42)
    prof = user_profile.get_or_create_profile(42)
    assert prof.get("ref_link_created") is True
    link = user_profile.referral_link(42, "testCalndar222bot")
    assert link.endswith("start=ref_42")
    user_profile.redeem_code(42, "VIP_TEST_KEY")
    prof = user_profile.get_or_create_profile(42)
    assert user_profile.tariff_label(prof, short=True) == "VIP"
    assert user_profile.format_limits_compact(prof) == "25/25·15/15·25/25"
