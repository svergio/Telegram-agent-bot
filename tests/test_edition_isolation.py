from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_personal_policy_unlimited(monkeypatch):
    monkeypatch.setenv("BOT_EDITION", "personal")
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    from domain.access import get_access_policy, reset_access_policy

    reset_access_policy()
    policy = get_access_policy()
    assert policy.edition == "personal"
    assert policy.paywall_active() is False
    assert policy.tos_required() is False
    assert policy.can_run(1, "smart_chat").ok is True
    assert policy.quota_snapshot(1) is None
    assert policy.template_globals()["show_partners_nav"] is False
    reset_access_policy()


def test_paywall_policy_active(monkeypatch):
    monkeypatch.setenv("BOT_EDITION", "paywall")
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    from domain.access import get_access_policy, reset_access_policy

    reset_access_policy()
    policy = get_access_policy()
    assert policy.edition == "paywall"
    assert policy.paywall_active() is True
    assert policy.template_globals()["show_partners_nav"] is True
    reset_access_policy()


def test_personal_subprocess_no_paywall_imports():
    script = r"""
import os
import sys
os.environ["BOT_EDITION"] = "personal"
os.environ["PAYWALL_ENABLED"] = "0"
os.environ["DATABASE_URL"] = ""
os.environ["REDIS_URL"] = ""
os.environ["BOT_TOKEN"] = "ci-dummy-token"
os.environ["REGISTRATION_CODE"] = "ci-dummy-code"
os.environ["ALLOW_PLAIN_INVITE"] = "1"
os.environ["CODE_SANDBOX_REQUIRE"] = "0"
os.environ["HEADROOM_OFFLINE"] = "1"

forbidden = (
    "domain.shop",
    "domain.shop_catalog",
    "domain.upsell",
    "infrastructure.policy_paywall",
)

from domain.access import get_access_policy, reset_access_policy
reset_access_policy()
policy = get_access_policy()
assert policy.can_run(1, "smart_chat").ok is True

import interfaces.telegram_handlers  # noqa: F401
import infrastructure.agent_harness  # noqa: F401

from fastapi.testclient import TestClient
import web.main as web_main

client = TestClient(web_main.app)
r = client.get("/partners", headers={"X-Admin-Token": "missing"})
# auth may 401/403, but route must exist only for paywall — personal → 404
assert r.status_code == 404, r.status_code

layout = open("web/templates/layout.html", encoding="utf-8").read()
assert "show_partners_nav" in layout

leaked = [m for m in forbidden if m in sys.modules]
assert not leaked, f"paywall modules imported in personal: {leaked}"
print("OK")
"""
    env = os.environ.copy()
    env["BOT_EDITION"] = "personal"
    env["PAYWALL_ENABLED"] = "0"
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        pytest.fail(
            f"personal isolation failed\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )
    assert "OK" in proc.stdout


def test_shop_import_guard_in_personal(monkeypatch):
    monkeypatch.setenv("BOT_EDITION", "personal")
    monkeypatch.delenv("ALLOW_PAYWALL_IMPORT_IN_PERSONAL", raising=False)
    # Fresh import path via subprocess avoids polluted sys.modules
    script = r"""
import os, sys
os.environ["BOT_EDITION"] = "personal"
os.environ.pop("ALLOW_PAYWALL_IMPORT_IN_PERSONAL", None)
try:
    import domain.shop  # noqa: F401
except RuntimeError as e:
    assert "personal edition" in str(e)
    print("OK")
    sys.exit(0)
sys.exit("shop import should have failed")
"""
    env = os.environ.copy()
    env["BOT_EDITION"] = "personal"
    env.pop("ALLOW_PAYWALL_IMPORT_IN_PERSONAL", None)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK" in proc.stdout
