"""Offline/live smoke: ping LLM endpoints + exercise tools without Telegram.

Run (from bot root, .venv):

  .venv/bin/python tests/test_smoke_tools_live.py

Or via pytest:

  .venv/bin/pytest tests/test_smoke_tools_live.py -m live -v -s

Set SMOKE_LIVE=0 to skip (CI offline). Does not start CRM/Twenty/Miniflux.
Starts only docker/sandbox if bot-code-sandbox is down.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.live

SMOKE_UID = "smoke_live_999"
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _live_enabled() -> bool:
    raw = (os.environ.get("SMOKE_LIVE") or "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def _skip_if_offline() -> None:
    if not _live_enabled():
        pytest.skip("SMOKE_LIVE=0")


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    latency_ms: float | None = None
    soft: bool = False

    def line(self) -> str:
        status = "OK" if self.ok else ("SKIP" if self.soft else "FAIL")
        lat = f"{self.latency_ms:.0f}ms" if self.latency_ms is not None else "-"
        return f"{status:4}  {self.name:28}  {lat:>8}  {self.detail}"


@dataclass
class SmokeReport:
    models: list[CheckResult] = field(default_factory=list)
    tools: list[CheckResult] = field(default_factory=list)

    def hard_failures(self) -> list[CheckResult]:
        return [c for c in self.models + self.tools if not c.ok and not c.soft]


def _ssl_ctx() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> tuple[int, Any, float]:
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "telegram-bot-smoke/1.0"}
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    t0 = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            ms = (time.perf_counter() - t0) * 1000
            code = int(getattr(resp, "status", 200) or 200)
            try:
                return code, (json.loads(raw) if raw.strip() else {}), ms
            except json.JSONDecodeError:
                return code, {"raw": raw[:400]}, ms
    except urllib.error.HTTPError as exc:
        ms = (time.perf_counter() - t0) * 1000
        body_txt = exc.read().decode("utf-8", errors="replace")[:300]
        try:
            parsed: Any = json.loads(body_txt) if body_txt.strip() else {"raw": body_txt}
        except json.JSONDecodeError:
            parsed = {"raw": body_txt}
        return int(exc.code), parsed, ms
    except Exception as exc:
        ms = (time.perf_counter() - t0) * 1000
        return 0, {"error": str(exc)}, ms


def ping_model(model: str) -> list[CheckResult]:
    from config import api_base, api_key, omlx_request_headers

    base = api_base().rstrip("/")
    key = api_key() or "mainw"
    headers = dict(omlx_request_headers(base, api_key_override=key))
    out: list[CheckResult] = []

    code, data, ms = _http_json("GET", f"{base}/models", headers=headers, timeout=20)
    ids: list[str] = []
    if isinstance(data, dict):
        for item in data.get("data") or []:
            if isinstance(item, dict) and item.get("id"):
                ids.append(str(item["id"]))
    listed = model in ids or not ids
    out.append(
        CheckResult(
            name=f"models/{model}",
            ok=code == 200 and listed,
            latency_ms=ms,
            detail=f"HTTP {code}; listed={model in ids}; n={len(ids)}"
            if code
            else str((data or {}).get("error") or data),
        )
    )

    chat_body = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 2,
        "temperature": 0,
        "stream": False,
    }
    code2, data2, ms2 = _http_json(
        "POST",
        f"{base}/chat/completions",
        headers=headers,
        body=chat_body,
        timeout=120,
    )
    ok_chat = False
    detail = f"HTTP {code2}"
    if code2 == 200 and isinstance(data2, dict):
        choices = data2.get("choices") or []
        if choices:
            ok_chat = True
            msg = (choices[0].get("message") or {}).get("content")
            detail = f"HTTP 200; content={str(msg)[:40]!r}"
        else:
            detail = f"HTTP 200; no choices: {str(data2)[:120]}"
    elif isinstance(data2, dict):
        detail = f"HTTP {code2}: {(data2.get('error') or data2.get('raw') or data2)!s}"[:160]
    out.append(
        CheckResult(
            name=f"chat/{model}",
            ok=ok_chat,
            latency_ms=ms2,
            detail=detail,
        )
    )
    return out


def smoke_models() -> list[CheckResult]:
    from config import chat_model, research_scout_model

    results: list[CheckResult] = []
    seen: set[str] = set()
    for model in (chat_model(chat_max=False), research_scout_model()):
        m = (model or "").strip()
        if not m or m in seen:
            continue
        seen.add(m)
        results.extend(ping_model(m))
    return results


def smoke_workspace_docker() -> list[CheckResult]:
    from infrastructure import tools_workspace as ws

    results: list[CheckResult] = []
    t0 = time.perf_counter()
    ready = ws._sandbox_ready()
    results.append(
        CheckResult(
            name="sandbox_ready",
            ok=ready,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=f"container={ws._sandbox_container_name()}",
        )
    )
    if not ready:
        return results

    t0 = time.perf_counter()
    w = json.loads(
        ws.workspace_write(
            SMOKE_UID,
            "hello_smoke.py",
            "print('hello_docker_sandbox')\n",
        )
    )
    results.append(
        CheckResult(
            name="workspace_write",
            ok=bool(w.get("ok")),
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=str(w),
        )
    )

    t0 = time.perf_counter()
    run = json.loads(ws.workspace_run(SMOKE_UID, "scripts/hello_smoke.py", timeout_sec=30))
    ok_run = bool(run.get("ok")) and run.get("backend") == "docker" and "hello_docker_sandbox" in (
        run.get("stdout") or ""
    )
    results.append(
        CheckResult(
            name="workspace_run(docker)",
            ok=ok_run,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=f"backend={run.get('backend')} stdout={str(run.get('stdout') or run.get('error'))[:80]!r}",
        )
    )

    t0 = time.perf_counter()
    edit = json.loads(
        ws.workspace_edit(
            SMOKE_UID,
            "scripts/hello_smoke.py",
            "hello_docker_sandbox",
            "hello_edited",
        )
    )
    results.append(
        CheckResult(
            name="workspace_edit",
            ok=bool(edit.get("ok")),
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=str(edit),
        )
    )

    t0 = time.perf_counter()
    bash = json.loads(
        ws.workspace_bash(SMOKE_UID, "echo smoke_bash_ok", timeout_sec=20, chat_max=True)
    )
    ok_bash = bool(bash.get("ok")) and bash.get("backend") == "docker" and "smoke_bash_ok" in (
        bash.get("stdout") or ""
    )
    results.append(
        CheckResult(
            name="workspace_bash(docker)",
            ok=ok_bash,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=f"backend={bash.get('backend')} out={str(bash.get('stdout') or bash.get('error'))[:80]!r}",
        )
    )

    t0 = time.perf_counter()
    inst = json.loads(
        ws.workspace_install(SMOKE_UID, "six", manager="pip", chat_max=True)
    )
    ok_inst = bool(inst.get("ok")) and inst.get("backend") == "docker"
    results.append(
        CheckResult(
            name="workspace_install(six)",
            ok=ok_inst,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=f"backend={inst.get('backend')} rc_hint={str(inst.get('stderr') or inst.get('stdout') or '')[:100]!r}",
            soft=not ok_inst,
        )
    )
    return results


def smoke_searx() -> CheckResult:
    from infrastructure.tools_external import searx_url, tool_web_search
    from config import searxng_images_url

    t0 = time.perf_counter()
    try:
        text = tool_web_search("site:example.com example", max_results=2)
        ok = "http" in text.lower() or "result" in text.lower() or "example" in text.lower()
        detail = f"searx={searx_url()}; images={searxng_images_url()}; out={text[:100]!r}"
        return CheckResult(
            name="web_search/searx",
            ok=ok,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=detail,
            soft=not ok,
        )
    except Exception as exc:
        return CheckResult(
            name="web_search/searx",
            ok=False,
            latency_ms=(time.perf_counter() - t0) * 1000,
            detail=str(exc),
            soft=True,
        )


def smoke_openosint() -> CheckResult:
    from infrastructure.tools_openosint import openosint_base_url

    base = openosint_base_url()
    code, data, ms = _http_json("GET", f"{base}/api/health", timeout=8)
    ok = code == 200
    return CheckResult(
        name="openosint/health",
        ok=ok,
        latency_ms=ms,
        detail=f"HTTP {code} {str(data)[:120]}",
        soft=not ok,
    )


def smoke_mcp_health(name: str, url: str) -> CheckResult:
    code, data, ms = _http_json("GET", url, timeout=5)
    # MCP often returns 400/401/405/406 on bare GET — listening is enough
    listening = code in {200, 400, 401, 405, 406} or (
        code == 0 and "timed out" not in str(data).lower() and "refused" not in str(data).lower()
    )
    if code == 0:
        listening = False
    return CheckResult(
        name=name,
        ok=listening,
        latency_ms=ms,
        detail=f"HTTP {code} {str(data)[:80]}",
        soft=True,
    )


def run_all() -> SmokeReport:
    report = SmokeReport()
    report.models = smoke_models()
    report.tools.extend(smoke_workspace_docker())
    report.tools.append(smoke_searx())
    report.tools.append(smoke_openosint())
    from infrastructure.tools_external import playwright_mcp_url, scrapling_mcp_url

    report.tools.append(smoke_mcp_health("scrapling_mcp", scrapling_mcp_url()))
    report.tools.append(smoke_mcp_health("playwright_mcp", playwright_mcp_url()))
    return report


def format_report(report: SmokeReport) -> str:
    lines = [
        "=== Model pings ===",
        f"{'STAT':4}  {'name':28}  {'latency':>8}  detail",
    ]
    for c in report.models:
        lines.append(c.line())
    lines.append("")
    lines.append("=== Tool smoke ===")
    for c in report.tools:
        lines.append(c.line())
    fails = report.hard_failures()
    lines.append("")
    if fails:
        lines.append(f"HARD FAILURES ({len(fails)}):")
        for c in fails:
            lines.append(f"  - {c.name}: {c.detail}")
    else:
        lines.append("HARD FAILURES: none")
    return "\n".join(lines)


def test_smoke_models_alive() -> None:
    _skip_if_offline()
    results = smoke_models()
    assert results, "no models configured"
    hard = [c for c in results if not c.ok]
    assert not hard, format_report(SmokeReport(models=results))


def test_smoke_workspace_docker_backend() -> None:
    _skip_if_offline()
    results = smoke_workspace_docker()
    hard = [c for c in results if not c.ok and not c.soft]
    assert not hard, "\n".join(c.line() for c in results)
    run = next(c for c in results if c.name.startswith("workspace_run"))
    assert run.ok


def test_smoke_optional_services() -> None:
    _skip_if_offline()
    checks = [
        smoke_searx(),
        smoke_openosint(),
    ]
    from infrastructure.tools_external import playwright_mcp_url, scrapling_mcp_url

    checks.append(smoke_mcp_health("scrapling_mcp", scrapling_mcp_url()))
    checks.append(smoke_mcp_health("playwright_mcp", playwright_mcp_url()))
    # Soft: never fail pytest hard; surface via -s print
    for c in checks:
        print(c.line())


if __name__ == "__main__":
    os.chdir(_ROOT)
    if not _live_enabled():
        print("SMOKE_LIVE=0 — skipped")
        raise SystemExit(0)
    report = run_all()
    print(format_report(report))
    raise SystemExit(1 if report.hard_failures() else 0)
