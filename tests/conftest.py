from __future__ import annotations

import pytest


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
