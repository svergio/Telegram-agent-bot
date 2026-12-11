from __future__ import annotations

from pathlib import Path

from domain import user_profile


def test_tos_accept_and_version_gate(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("TOS_REQUIRED", "1")
    monkeypatch.setenv("TOS_VERSION", "2026-12")
    import infrastructure.postgres_db as pg

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    profiles_path = tmp_path / "user_profiles.json"
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", profiles_path)
    user_profile.reset_profile_store(
        user_profile.UserProfilesStore(redis_url=None, backend="file")
    )
    try:
        assert user_profile.has_accepted_tos(55) is False
        row = user_profile.accept_tos(55)
        assert row.get("tos_version") == "2026-12"
        assert row.get("tos_accepted_at")
        assert user_profile.has_accepted_tos(55) is True

        monkeypatch.setenv("TOS_VERSION", "2027-01")
        # config.tos_version reads env each call
        assert user_profile.has_accepted_tos(55) is False
        user_profile.accept_tos(55, version="2027-01")
        assert user_profile.has_accepted_tos(55) is True
    finally:
        user_profile.reset_profile_store(None)


def test_tos_not_required_when_disabled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    monkeypatch.setenv("TOS_REQUIRED", "0")
    import infrastructure.postgres_db as pg

    monkeypatch.setattr(pg, "postgres_enabled", lambda: False)
    profiles_path = tmp_path / "user_profiles.json"
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", profiles_path)
    user_profile.reset_profile_store(
        user_profile.UserProfilesStore(redis_url=None, backend="file")
    )
    try:
        assert user_profile.has_accepted_tos(77) is True
    finally:
        user_profile.reset_profile_store(None)
