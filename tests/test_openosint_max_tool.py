from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from application.mode_orchestrator import build_tools_for_mode
from infrastructure import tools_openosint as oo


def test_openosint_tools_only_in_max():
    normal = {
        t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp", chat_max=False)
    }
    mx = {t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp", chat_max=True)}
    assert "openosint_run" not in normal
    assert "openosint_list_tools" not in normal
    assert "openosint_run" in mx
    assert "openosint_list_tools" in mx


def test_openosint_daily_limit_when_paywall(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("OPENOSINT_DAILY_LIMIT", "2")
    monkeypatch.setattr(oo, "_usage_path", lambda: tmp_path / "openosint_daily.json")

    with patch.object(oo, "run_openosint", return_value="ok-dns"):
        tools = {t.name: t for t in oo.build_openosint_tools(user_id=42)}
        assert tools["openosint_run"].invoke(
            {"tool_name": "search_dns", "target": "a.com"}
        ) == "ok-dns"
        assert tools["openosint_run"].invoke(
            {"tool_name": "search_dns", "target": "b.com"}
        ) == "ok-dns"
        blocked = tools["openosint_run"].invoke(
            {"tool_name": "search_dns", "target": "c.com"}
        )
    assert "TOOL_ERROR" in blocked
    assert "daily limit" in blocked


def test_openosint_no_limit_when_paywall_off(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    monkeypatch.setenv("OPENOSINT_DAILY_LIMIT", "1")
    monkeypatch.setattr(oo, "_usage_path", lambda: tmp_path / "openosint_daily.json")
    calls = {"n": 0}

    def fake_run(*_a, **_k):
        calls["n"] += 1
        return f"ok-{calls['n']}"

    with patch.object(oo, "run_openosint", side_effect=fake_run):
        tools = {t.name: t for t in oo.build_openosint_tools(user_id=7)}
        for _ in range(3):
            out = tools["openosint_run"].invoke(
                {"tool_name": "search_dns", "target": "example.com"}
            )
            assert out.startswith("ok-")
    assert calls["n"] == 3


def test_passive_allowlist_rejects_active():
    out = oo.openosint_run("search_email", "a@b.c")
    assert "TOOL_ERROR" in out
    assert "not allowed" in out


def test_openosint_run_http_ok(monkeypatch):
    monkeypatch.setenv("OPENOSINT_URL", "http://127.0.0.1:8085")

    def fake_http(method, url, *, body=None, timeout=130):
        assert method == "POST"
        assert url.endswith("/api/run/search_dns")
        assert body == {"input": "example.com", "timeout": 60}
        return 200, {"status": "ok", "output": "A records…", "tool": "search_dns", "elapsed": 0.1}

    with patch.object(oo, "_http_json", side_effect=fake_http):
        out = oo.openosint_run("search_dns", "example.com", timeout=60)
    assert out == "A records…"


def test_openosint_run_falls_back_to_docker(monkeypatch):
    monkeypatch.setenv("OPENOSINT_URL", "http://127.0.0.1:8085")
    monkeypatch.setenv("OPENOSINT_CONTAINER", "openosint-openosint-1")

    def boom(*_a, **_k):
        raise ConnectionError("connection refused")

    fake_proc = MagicMock()
    fake_proc.returncode = 0
    fake_proc.stdout = json.dumps({"tool": "search_whois", "ok": True})
    fake_proc.stderr = ""

    with (
        patch.object(oo, "_http_json", side_effect=boom),
        patch.object(oo.subprocess, "run", return_value=fake_proc) as run_mock,
    ):
        out = oo.openosint_run("search_whois", "example.com", timeout=30)

    assert run_mock.called
    cmd = run_mock.call_args[0][0]
    assert cmd[:4] == ["docker", "exec", "openosint-openosint-1", "openosint"]
    assert "whois" in cmd
    assert "example.com" in cmd
    assert "ok" in out


def test_openosint_run_both_paths_down(monkeypatch):
    monkeypatch.setenv("OPENOSINT_URL", "http://127.0.0.1:8085")

    def boom_http(*_a, **_k):
        raise ConnectionError("down")

    with (
        patch.object(oo, "_http_json", side_effect=boom_http),
        patch.object(oo.subprocess, "run", side_effect=FileNotFoundError("docker")),
    ):
        out = oo.openosint_run("search_dns", "example.com")
    assert "TOOL_ERROR openosint unavailable" in out


def test_openosint_list_tools_names():
    tools = {t.name: t for t in oo.build_openosint_tools(user_id=1)}
    assert set(tools) == {"openosint_run", "openosint_list_tools"}
    with patch.object(oo, "openosint_health", return_value={"_http_status": 200, "version": "x"}):
        text = tools["openosint_list_tools"].invoke({})
    assert "search_dns" in text
    assert "up" in text
