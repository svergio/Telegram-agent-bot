from __future__ import annotations

import hashlib

from application import auth_use_case
from domain import auth


def test_code_matches_ascii_and_non_ascii_attempt():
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


def test_registration_skips_russian_menu_when_not_waiting(monkeypatch):
    monkeypatch.setenv("REGISTRATION_CODE", "plain-code")
    monkeypatch.setenv("REGISTRATION_CODE_HASH", "")
    auth.waiting_for_registration.clear()
    ok, msg = auth_use_case.handle_registration_message(99, "4. Умный чат")
    assert ok is False
    assert msg == ""
