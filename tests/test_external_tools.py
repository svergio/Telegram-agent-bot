from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")


def test_web_search_searx_success(monkeypatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:4000")
    payload = {
        "results": [
            {"title": "A", "url": "https://a.example", "content": "alpha"},
            {"title": "B", "url": "https://b.example", "content": "beta"},
        ]
    }

    def fake_json(url: str, *, timeout: float = 45.0):
        assert "127.0.0.1:4000/search" in url
        assert "format=json" in url
        return payload

    with patch.object(ext, "_http_get_json", side_effect=fake_json):
        out = ext.tool_web_search("hello", max_results=2)
    assert "https://a.example" in out
    assert "alpha" in out


def test_web_search_searx_fail_uses_ddg() -> None:
    from infrastructure import tools_external as ext

    def boom(url: str, *, timeout: float = 45.0):
        raise OSError("searx down")

    ddg_html = """
    <a class="result__a" href="https://ddg.example/page">DDG <b>Hit</b></a>
    """

    with patch.object(ext, "_http_get_json", side_effect=boom):
        with patch.object(ext, "_http_get_text", return_value=ddg_html):
            out = ext.tool_web_search("fallback query")
    assert "ddg fallback" in out.lower() or "DDG Hit" in out
    assert "https://ddg.example/page" in out


def test_mcp_http_call_parses_sse_payload() -> None:
    from infrastructure import tools_external as ext

    responses = [
        b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":"2024-11-05"}}\n\n',
        b'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/initialized"}\n\n',
        (
            b'event: message\ndata: '
            + json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {"content": [{"type": "text", "text": "hello mcp"}]},
                }
            ).encode()
            + b"\n\n"
        ),
    ]

    class FakeResp:
        def __init__(self, body: bytes):
            self._body = body
            self.headers = {}

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    calls: list[str] = []

    def fake_urlopen(req, timeout=60, context=None):
        calls.append(req.full_url if hasattr(req, "full_url") else req.get_full_url())
        return FakeResp(responses.pop(0))

    with patch("urllib.request.urlopen", side_effect=fake_urlopen):
        out = ext.mcp_http_call("http://127.0.0.1:8931/mcp", "take_snapshot", {})
    assert out == "hello mcp"
    assert len(calls) == 3


def test_scrape_site_calls_scrapling_mcp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    seen: dict[str, object] = {}

    def fake_mcp(base_url: str, tool_name: str, arguments: dict | None = None, *, timeout: int = 60):
        seen["base"] = base_url
        seen["tool"] = tool_name
        seen["args"] = arguments
        return "# Title\nbody"

    with patch.object(ext, "mcp_http_call", side_effect=fake_mcp):
        out = ext.tool_scrape_site("https://example.com", css_selector="article", mode="stealth")
    assert "Title" in out
    assert seen["tool"] == "stealthy_fetch"
    assert seen["args"]["css_selector"] == "article"


def test_browser_screenshot_writes_png(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_FORCE_FILE", "1")
    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    mcp_text = json.dumps({"outputs": [{"data": {"image/png": tiny_png_b64}}]})

    with patch.object(ext, "mcp_http_call", return_value=mcp_text):
        raw = ext.tool_browser_screenshot(full_page=False)

    data = json.loads(raw)
    assert len(data.get("media_attachments") or []) == 1
    path = Path(data["media_attachments"][0])
    assert path.is_file()
    assert path.suffix == ".png"
    assert path.stat().st_size > 10


def test_jupyter_exec_extracts_plot_png(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_FORCE_FILE", "1")
    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    mcp_text = json.dumps({"content": [{"output_type": "display_data", "data": {"image/png": tiny_png_b64}}]})

    with patch.object(ext, "mcp_http_call", return_value=mcp_text):
        raw = ext.tool_jupyter_exec("import matplotlib.pyplot as plt\nplt.plot([1,2,3])", timeout_sec=15)

    data = json.loads(raw)
    paths = data.get("media_attachments") or []
    assert len(paths) == 1
    assert Path(paths[0]).is_file()


def test_jupyter_exec_extracts_telegram_plot_b64(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_FORCE_FILE", "1")
    tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    mcp_text = f"TELEGRAM_PLOT_B64:{tiny_png_b64}\ndone\n"

    with patch.object(ext, "mcp_http_call", return_value=mcp_text) as mocked:
        raw = ext.tool_jupyter_exec("plt.plot([1,2]); plt.show()", timeout_sec=15)

    # Hook must wrap user code before MCP call.
    sent_code = mocked.call_args.args[2]["code"] if mocked.call_args.args else mocked.call_args.kwargs.get("arguments", {}).get("code", "")
    if not sent_code and mocked.call_args:
        sent_code = (mocked.call_args[0][2] or {}).get("code") or (mocked.call_args[1].get("arguments") or {}).get("code", "")
    # mcp_http_call(base, name, arguments)
    args = mocked.call_args[0][2] if mocked.call_args and len(mocked.call_args[0]) >= 3 else mocked.call_args.kwargs.get("arguments")
    assert args and "TELEGRAM_PLOT_B64" in args["code"]

    data = json.loads(raw)
    paths = data.get("media_attachments") or []
    assert len(paths) == 1
    assert Path(paths[0]).is_file()
    assert "TELEGRAM_PLOT_B64" not in (data.get("text") or "")
    assert "[plot saved:" in (data.get("text") or "")


def test_duckdb_query_and_schema_delegate_mcp() -> None:
    from infrastructure import tools_external as ext

    calls: list[tuple[str, str, dict | None]] = []

    def fake_mcp(base_url: str, tool_name: str, arguments: dict | None = None, *, timeout: int = 60):
        calls.append((base_url, tool_name, arguments))
        if tool_name == "execute_query":
            return "| n |\n| --- |\n| 1 |"
        return "tables: users"

    with patch.object(ext, "mcp_http_call", side_effect=fake_mcp):
        q = ext.tool_duckdb_query("SELECT 1 AS n")
        s = ext.tool_duckdb_schema("list_tables")

    assert "4041" in calls[0][0]
    assert calls[0][1] == "execute_query"
    assert calls[1][1] == "list_tables"
    assert "| 1 |" in q
    assert "users" in s


def test_build_external_tools_registers_expected_names() -> None:
    from infrastructure.tools_external import build_external_tools, default_external_tool_names

    names = {t.name for t in build_external_tools()}
    assert names == set(default_external_tool_names())


def test_html_to_text_strips_script_and_style() -> None:
    from infrastructure.tools_external import html_to_text

    raw = (
        "<html><head><style>body{color:red}</style>"
        "<script>alert('x')</script></head>"
        "<body><p>Hello <b>world</b></p>"
        "<script>evil()</script><noscript>hidden</noscript>"
        "</body></html>"
    )
    text = html_to_text(raw)
    assert "Hello" in text
    assert "world" in text
    assert "alert" not in text
    assert "evil" not in text
    assert "color:red" not in text
    assert "hidden" not in text


def test_tool_fetch_url_uses_html_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import tools_external as ext

    html = "<html><script>steal()</script><p>Visible text</p></html>"

    monkeypatch.setattr(ext, "_scrapling_fetch", lambda *a, **k: None)
    monkeypatch.setattr(ext, "_http_get_text", lambda *a, **k: html)
    out = ext.tool_fetch_url("https://example.com/page")
    assert "Visible text" in out
    assert "steal" not in out