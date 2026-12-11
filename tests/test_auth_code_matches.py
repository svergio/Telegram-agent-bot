from __future__ import annotations

import hashlib

from application import auth_use_case
from domain import auth


def test_code_matches_ascii_and_non_ascii_attempt(monkeypatch):
    monkeypatch.setenv("ALLOW_PLAIN_INVITE", "1")
    assert auth.code_matches("secret", expected_plain="secret") is True
    assert auth.code_matches("wrong", expected_plain="secret") is False
    # Russian menu / chat must not raise (hmac.compare_digest str path is ASCII-only).
    assert auth.code_matches("4. Умный чат", expected_plain="secret") is False
    assert auth.code_matches("привет", expected_plain="secret") is False


def test_code_matches_hash():
    plain = "invite-42"
    digest = hashlib.sha256(plain.encode("utf-8")).hexdigest()
    assert auth.code_matches(plain, expected_hash=f"sha256:{digest}") is True
    assert auth.code_matches("4. Умный чат", expected_hash=digest) is False


def test_plain_invite_blocked_without_allow(monkeypatch):
    monkeypatch.delenv("ALLOW_PLAIN_INVITE", raising=False)
    monkeypatch.delenv("ENV", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert auth.allow_plain_invite() is False
    assert auth.code_matches("secret", expected_plain="secret") is False


def test_plain_invite_allowed_in_dev_env(monkeypatch):
    monkeypatch.delenv("ALLOW_PLAIN_INVITE", raising=False)
    monkeypatch.setenv("ENV", "development")
    assert auth.allow_plain_invite() is True
    assert auth.code_matches("secret", expected_plain="secret") is True


def test_hash_primary_ignores_plain(monkeypatch):
    monkeypatch.setenv("ALLOW_PLAIN_INVITE", "1")
    digest = hashlib.sha256(b"hashed-invite").hexdigest()
    assert (
        auth.code_matches(
            "hashed-invite",
            expected_plain="other-plain",
            expected_hash=f"sha256:{digest}",
        )
        is True
    )
    assert (
        auth.code_matches(
            "other-plain",
            expected_plain="other-plain",
            expected_hash=f"sha256:{digest}",
        )
        is False
    )


def test_registration_skips_russian_menu_when_not_waiting(monkeypatch):
    monkeypatch.setenv("REGISTRATION_CODE", "plain-code")
    monkeypatch.setenv("REGISTRATION_CODE_HASH", "")
    monkeypatch.setenv("ALLOW_PLAIN_INVITE", "1")
    auth.waiting_for_registration.clear()
    ok, msg = auth_use_case.handle_registration_message(99, "4. Умный чат")
    assert ok is False
    assert msg == ""
