from __future__ import annotations

import os

import pytest

# Force offline unit suite — never hit MainW / JEV / ngrok from developer .env.
os.environ["BOT_TOKEN"] = os.environ.get("BOT_TOKEN") or "test-token"
os.environ["PASSWORD"] = os.environ.get("PASSWORD") or "test-password"
os.environ["REGISTRATION_CODE"] = os.environ.get("REGISTRATION_CODE") or "test-password"
os.environ["ALLOW_PLAIN_INVITE"] = "1"
os.environ["HEADROOM_OFFLINE"] = "1"
os.environ["TELEGRAM_BOT_HEADROOM"] = "0"
os.environ["CODE_SANDBOX_REQUIRE"] = "0"
os.environ["CODE_SANDBOX_AUTO_START"] = "0"
os.environ["LOCAL_AUDIO_BACKEND"] = "openai"
os.environ["JEV_ENABLED"] = "0"
os.environ["OMLX_API_PROBE_TTL_SEC"] = "3600"
os.environ["OMLX_API_BASE_FORCE"] = "primary"
os.environ["OMLX_BASE_URL"] = "http://127.0.0.1:9/v1"
os.environ["OMLX_BASE_URL_FALLBACK"] = ""
os.environ["OMLX_API_PROBE_TIMEOUT_SEC"] = "0.05"
# File-backed stores in unit tests (no local Redis/Postgres required).
os.environ["REDIS_URL"] = ""
os.environ["DATABASE_URL"] = ""
# Avoid paywall limits from developer .env blocking tool unit tests.
os.environ["PAYWALL_ENABLED"] = "0"
os.environ["TOS_REQUIRED"] = "0"


@pytest.fixture(autouse=True)
def _no_live_llm(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Block accidental HTTP to LLM during unit tests (keep local_llm unit mocks intact)."""
    monkeypatch.setenv("JEV_ENABLED", "0")
    monkeypatch.setenv("OMLX_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("OMLX_BASE_URL_FALLBACK", "")
    try:
        import config as cfg

        monkeypatch.setattr(cfg, "probe_api_base", lambda *_a, **_k: False)
        monkeypatch.setattr(cfg, "jev_enabled", lambda: False)
    except Exception:
        # Optional: config may be unavailable in narrow test imports.
        pass
    node = request.node.nodeid
    skip_llm_stub = "test_local_models.py" in node or "test_prompt_cache.py" in node
    if not skip_llm_stub:
        try:
            import infrastructure.local_llm as local_llm

            monkeypatch.setattr(
                local_llm,
                "fetch_running_models",
                lambda *a, **k: {"ok": False, "ready": [], "error": "offline-tests"},
            )
        except Exception:
            # Optional: local_llm unused by some unit modules.
            pass
    try:
        import infrastructure.jev_client as jev_client

        monkeypatch.setattr(jev_client, "jev_enabled", lambda: False)
        if "test_jev_integration.py" not in node:
            monkeypatch.setattr(jev_client, "jev_can_run_without_thrash", lambda **_: False)
    except Exception:
        # Optional: jev_client unused by some unit modules.
        pass
    yield


@pytest.fixture
def enable_paywall_edition(monkeypatch: pytest.MonkeyPatch):
    """Force paywall edition even when CI matrix sets BOT_EDITION=personal."""
    monkeypatch.setenv("BOT_EDITION", "paywall")
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("ALLOW_PAYWALL_IMPORT_IN_PERSONAL", "1")
    from domain.access import reset_access_policy

    reset_access_policy()
    yield
    reset_access_policy()
