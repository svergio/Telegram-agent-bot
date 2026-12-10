from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from typing import Any, Callable

from config import PROJECT_ROOT, env

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(func):  # type: ignore[misc]
        func.name = func.__name__
        func.description = (func.__doc__ or "").strip()

        def invoke(args: dict | None = None, config=None):
            args = args or {}
            return func(**args)

        func.invoke = invoke
        return func


# Passive HTTP tools exposed by OpenOSINT POST /api/run/{name}. Active/noisy tools
# (search_email, search_username, scrape_url, …) stay off unless OPENOSINT_ALLOW_ACTIVE=1
# on the OpenOSINT side — we still refuse them here for MAX safety.
PASSIVE_TOOLS: frozenset[str] = frozenset(
    {
        "generate_dorks",
        "search_breach",
        "search_whois",
        "search_rdap",
        "search_ip",
        "search_ip2location",
        "search_abuseipdb",
        "search_github",
        "search_paste",
        "search_censys",
        "search_shodan",
        "search_gdelt_geo",
        "search_dorks_live",
        "search_footprint",
        "search_dns",
        "search_virustotal",
    }
)

# docker exec CLI subcommand for the same logical tool (openosint <cmd> TARGET).
# breach/paste are HTTP-only (no standalone CLI subcommand).
_CLI_BY_TOOL: dict[str, str] = {
    "generate_dorks": "dorks",
    "search_whois": "whois",
    "search_rdap": "rdap",
    "search_ip": "ip",
    "search_ip2location": "ip2location",
    "search_abuseipdb": "abuseipdb",
    "search_github": "github",
    "search_censys": "censys",
    "search_shodan": "shodan",
    "search_gdelt_geo": "gdelt",
    "search_dorks_live": "search-dorks-live",
    "search_footprint": "footprint",
    "search_dns": "dns",
    "search_virustotal": "virustotal",
}

_DEFAULT_CONTAINER = "openosint-openosint-1"
_RESULT_MAX = 12_000


def openosint_base_url() -> str:
    return (
        env("OPENOSINT_URL", "http://127.0.0.1:8085") or "http://127.0.0.1:8085"
    ).rstrip("/")


def openosint_container_name() -> str:
    return env("OPENOSINT_CONTAINER", _DEFAULT_CONTAINER) or _DEFAULT_CONTAINER


def openosint_repo_dir() -> str:
    raw = env("OPENOSINT_REPO", "")
    if raw:
        return str(raw)
    return str(PROJECT_ROOT.parent.parent / "local-llm-agent" / "tools" / "OpenOSINT")


def _clip(text: str, limit: int = _RESULT_MAX) -> str:
    body = (text or "").strip()
    if len(body) <= limit:
        return body
    return body[:limit] + "\n…(truncated)"


def _http_json(
    method: str,
    url: str,
    *,
    body: dict[str, Any] | None = None,
    timeout: int = 130,
) -> tuple[int, Any]:
    data = None
    headers = {"Accept": "application/json", "User-Agent": "telegram-reminders-bot/openosint"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = int(getattr(resp, "status", 200) or 200)
            try:
                return code, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return code, {"raw": raw}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        try:
            payload = json.loads(raw) if raw else {"output": str(exc)}
        except json.JSONDecodeError:
            payload = {"output": raw or str(exc)}
        return int(exc.code), payload
    except urllib.error.URLError as exc:
        raise ConnectionError(f"OpenOSINT HTTP unreachable at {url}: {exc}") from exc


def openosint_health() -> dict[str, Any]:
    code, payload = _http_json("GET", f"{openosint_base_url()}/api/health", timeout=8)
    if isinstance(payload, dict):
        out = dict(payload)
        out["_http_status"] = code
        return out
    return {"_http_status": code, "raw": payload}


def openosint_run_http(
    tool_name: str,
    target: str,
    *,
    timeout: int = 120,
) -> str:
    name = (tool_name or "").strip()
    value = (target or "").strip()
    if not name:
        return "TOOL_ERROR openosint: tool_name required"
    if name not in PASSIVE_TOOLS:
        return (
            f"TOOL_ERROR openosint: tool {name!r} not allowed in MAX "
            f"(passive only: {', '.join(sorted(PASSIVE_TOOLS))})"
        )
    if not value:
        return "TOOL_ERROR openosint: target/input required"
    timeout = max(15, min(int(timeout or 120), 300))
    code, payload = _http_json(
        "POST",
        f"{openosint_base_url()}/api/run/{name}",
        body={"input": value, "timeout": timeout},
        timeout=timeout + 15,
    )
    if not isinstance(payload, dict):
        return _clip(f"TOOL_ERROR openosint HTTP {code}: {payload}")
    status = str(payload.get("status") or "")
    output = payload.get("output")
    if output is None:
        output = payload.get("error") or payload
    text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
    if code >= 400 or status in ("error", "disabled_in_passive_mode"):
        missing = payload.get("missing_keys")
        extra = f" missing_keys={missing}" if missing else ""
        return _clip(f"TOOL_ERROR openosint {name} HTTP {code} status={status}{extra}: {text}")
    return _clip(text)


def openosint_run_docker_exec(
    tool_name: str,
    target: str,
    *,
    timeout: int = 120,
) -> str:
    name = (tool_name or "").strip()
    value = (target or "").strip()
    if name not in PASSIVE_TOOLS:
        return f"TOOL_ERROR openosint docker: tool {name!r} not allowed"
    cli = _CLI_BY_TOOL.get(name)
    if not cli:
        return f"TOOL_ERROR openosint docker: no CLI mapping for {name!r}"
    if not value:
        return "TOOL_ERROR openosint docker: target required"
    timeout = max(15, min(int(timeout or 120), 300))
    container = openosint_container_name()
    cmd = ["docker", "exec", container, "openosint", "--json", cli, value]
    if cli != "dorks":
        cmd.extend(["-t", str(timeout)])
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + 20,
            check=False,
        )
    except FileNotFoundError:
        return "TOOL_ERROR openosint docker: docker binary not found"
    except subprocess.TimeoutExpired:
        return f"TOOL_ERROR openosint docker: timed out after {timeout}s"
    out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    if proc.returncode != 0:
        return _clip(
            f"TOOL_ERROR openosint docker exit={proc.returncode} "
            f"(is container {container!r} up?): {out or 'no output'}"
        )
    return _clip(out or "OK (empty output)")


def run_openosint(
    tool_name: str,
    target: str,
    *,
    timeout: int = 120,
) -> str:
    """Call Docker OpenOSINT: HTTP /api/run first, then docker exec fallback."""
    try:
        return openosint_run_http(tool_name, target, timeout=timeout)
    except ConnectionError as http_exc:
        try:
            docker_out = openosint_run_docker_exec(tool_name, target, timeout=timeout)
        except Exception as docker_exc:
            return (
                "TOOL_ERROR openosint unavailable — start compose in "
                f"{openosint_repo_dir()} (host port via OPENOSINT_URL, default "
                f"{openosint_base_url()}). HTTP: {http_exc}; docker: {docker_exc}"
            )
        if (docker_out or "").startswith("TOOL_ERROR"):
            return (
                "TOOL_ERROR openosint unavailable — start compose in "
                f"{openosint_repo_dir()} (host port via OPENOSINT_URL, default "
                f"{openosint_base_url()}). HTTP: {http_exc}; docker: {docker_out}"
            )
        return docker_out


# Back-compat alias used by tests / callers.
openosint_run = run_openosint


def _wrap(name: str, fn: Callable[..., str]) -> Callable[..., str]:
    def inner(**kwargs: Any) -> str:
        try:
            return fn(**kwargs)
        except Exception as exc:
            return f"TOOL_ERROR {type(exc).__name__}: {exc}"

    inner.__name__ = name
    inner.__doc__ = fn.__doc__ or name
    return inner


def build_openosint_tools() -> list:
    """MAX-only OpenOSINT tools (passive). Reach Docker web on OPENOSINT_URL."""

    @tool
    def openosint_run(tool_name: str, target: str, timeout: int = 120) -> str:
        """Passive OpenOSINT lookup (Docker HTTP, docker-exec fallback).
        Follow skill openosint (+ workflows): cite every finding; passive only; no invented data.
        tool_name: search_dns, search_whois, search_rdap, search_ip, generate_dorks,
        search_gdelt_geo, search_footprint, search_github, search_virustotal, …
        target: domain / IP / query. Active tools refused. Down → TOOL_ERROR.
        """
        return _wrap("openosint_run", run_openosint)(
            tool_name=tool_name,
            target=target,
            timeout=timeout,
        )

    @tool
    def openosint_list_tools() -> str:
        """List passive OpenOSINT tools. Follow skill openosint; call before recon if unsure container is up."""
        try:
            health = openosint_health()
            ok = int(health.get("_http_status") or 0) == 200
            status = "up" if ok else f"down/status={health.get('_http_status')}"
        except Exception as exc:
            status = f"unreachable ({exc})"
        lines = [
            f"OpenOSINT HTTP {openosint_base_url()} → {status}",
            f"container fallback: {openosint_container_name()}",
            "passive tools:",
            ", ".join(sorted(PASSIVE_TOOLS)),
        ]
        return "\n".join(lines)

    return [openosint_run, openosint_list_tools]


def default_openosint_tool_names() -> list[str]:
    return ["openosint_run", "openosint_list_tools"]
