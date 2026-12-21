from __future__ import annotations

import base64
import contextvars
import ipaddress
import json
import os
import re
import socket
import ssl
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from config import PROJECT_ROOT, env, searxng_images_url

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(name_or_func=None, **_kwargs):  # type: ignore[misc]
        def _wrap(func):
            func.name = (
                name_or_func
                if isinstance(name_or_func, str) and name_or_func
                else func.__name__
            )
            func.description = (func.__doc__ or "").strip()

            def invoke(args: dict | None = None, config=None):
                args = args or {}
                return func(**args)

            func.invoke = invoke
            return func

        if callable(name_or_func):
            return _wrap(name_or_func)
        return _wrap

_SSL_INSECURE = ssl._create_unverified_context()
_USER_AGENT = "telegram-agent-bot/1.0"
def _media_temp_dir() -> Path:
    override = (os.getenv("TELEGRAM_BOT_MEDIA_DIR") or "").strip()
    if override:
        return Path(override).expanduser().resolve()
    try:
        from config import media_dir

        return media_dir()
    except Exception:
        return (PROJECT_ROOT / "data" / "tmp" / "media").resolve()

_SCRAPE_MODE_TOOL = {
    "get": "make_request",
    "fetch": "fetch",
    "stealth": "stealthy_fetch",
}


def searx_url() -> str:
    return (env("SEARXNG_URL", "http://127.0.0.1:4000") or "http://127.0.0.1:4000").rstrip("/")


def scrapling_mcp_url() -> str:
    return (
        env("SCRAPLING_MCP_URL", "http://127.0.0.1:8042/mcp") or "http://127.0.0.1:8042/mcp"
    ).rstrip("/")


def playwright_mcp_url() -> str:
    return (
        env("PLAYWRIGHT_MCP_URL", "http://127.0.0.1:8931/mcp")
        or "http://127.0.0.1:8931/mcp"
    ).rstrip("/")


def jupyter_mcp_url() -> str:
    return (
        env("JUPYTER_MCP_URL", "http://127.0.0.1:4040/mcp") or "http://127.0.0.1:4040/mcp"
    ).rstrip("/")


def duckdb_mcp_url() -> str:
    return (
        env("DUCKDB_MCP_URL", "http://127.0.0.1:4041/mcp") or "http://127.0.0.1:4041/mcp"
    ).rstrip("/")


def scrapling_cli_path() -> Path:
    from config import scrapling_bin_path

    return scrapling_bin_path()


def _mcp_auth_headers(base_url: str) -> dict[str, str]:
    if scrapling_mcp_url() in (base_url or "").rstrip("/"):
        token = env("SCRAPLING_MCP_AUTH_TOKEN", "")
        if token:
            return {"Authorization": f"Bearer {token}"}
    return {}


_MEDIA_USER_ID: contextvars.ContextVar[int] = contextvars.ContextVar("media_user_id", default=0)


def set_media_user_id(user_id: int) -> None:
    _MEDIA_USER_ID.set(int(user_id or 0))


def get_media_user_id() -> int:
    return int(_MEDIA_USER_ID.get() or 0)


def validate_public_http_url(url: str) -> str:
    """Return cleaned URL or raise ValueError if scheme/host is not publicly safe."""
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("only http(s) URLs allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("url host required")
    if host in {"localhost", "metadata.google.internal"} or host.endswith(".localhost"):
        raise ValueError("private/loopback hosts are blocked")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ValueError(f"cannot resolve host: {host}") from exc
    for info in infos:
        ip_raw = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_raw)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError("private/loopback IP targets are blocked")
    return raw


def _ensure_media_dir() -> Path:
    out = _media_temp_dir()
    out.mkdir(parents=True, exist_ok=True)
    return out


def _save_png_bytes(data: bytes, *, prefix: str = "plot", user_id: int | None = None) -> str:
    return _save_media_bytes(data, ".png", prefix=prefix, user_id=user_id)


def _save_media_bytes(
    data: bytes,
    suffix: str,
    *,
    prefix: str = "media",
    user_id: int | None = None,
) -> str:
    ext = "." + (suffix or ".bin").lstrip(".").lower()
    uid = int(user_id if user_id is not None else get_media_user_id() or 0)
    force_file = (os.getenv("TELEGRAM_BOT_MEDIA_FORCE_FILE") or "").strip() in {"1", "true", "yes"}
    try:
        from infrastructure.postgres_db import postgres_enabled, save_media_blob

        if postgres_enabled() and uid > 0 and not force_file:
            return save_media_blob(
                user_id=uid,
                data=data,
                kind=prefix or "media",
                filename=f"{prefix}{ext}",
                mime_type=_MEDIA_MIME.get(ext) or "application/octet-stream",
            )
    except Exception:
        pass
    out_dir = _ensure_media_dir()
    fd, name = tempfile.mkstemp(suffix=ext, prefix=f"{prefix}_", dir=str(out_dir))
    os.close(fd)
    path = Path(name)
    path.write_bytes(data)
    return str(path)


_MEDIA_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
}


def _save_b64_image(data_b64: str, *, prefix: str = "plot", user_id: int | None = None) -> str | None:
    raw = (data_b64 or "").strip()
    if not raw:
        return None
    if raw.startswith("data:"):
        comma = raw.find(",")
        if comma >= 0:
            raw = raw[comma + 1 :]
    try:
        return _save_png_bytes(
            base64.b64decode(raw, validate=False),
            prefix=prefix,
            user_id=user_id,
        )
    except Exception:
        return None


def _pack_tool_result(text: str, *, media_attachments: list[str] | None = None) -> str:
    body = (text or "").strip()
    payload: dict[str, Any] = {}
    if media_attachments:
        clean = [p for p in media_attachments if p]
        if clean:
            payload["media_attachments"] = clean
    if body:
        payload["text"] = body
    if not payload:
        return ""
    if len(payload) == 1 and "text" in payload:
        return body
    return json.dumps(payload, ensure_ascii=False)


def mcp_http_call(
    base_url: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    timeout: int = 60,
) -> str:
    """Streamable-HTTP MCP tools/call with initialize handshake."""
    base = (base_url or "").rstrip("/")
    if not base:
        raise RuntimeError("mcp base_url required")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    headers.update(_mcp_auth_headers(base))
    session_id = ""

    def _post(payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal session_id
        body = json.dumps(payload).encode("utf-8")
        req_headers = dict(headers)
        if session_id:
            req_headers["Mcp-Session-Id"] = session_id
        req = urllib.request.Request(base, data=body, headers=req_headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout, context=_SSL_INSECURE) as resp:
            sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id") or ""
            if sid:
                session_id = sid
            raw = resp.read().decode("utf-8", errors="replace")
        text = raw
        if "data:" in raw:
            parts = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
            if parts:
                text = parts[-1]
        try:
            data = json.loads(text) if text.strip() else {}
        except json.JSONDecodeError:
            data = {"raw": text}
        return data if isinstance(data, dict) else {"result": data}

    _post(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "telegram-agent-bot", "version": "1.0"},
            },
        }
    )
    try:
        _post({"jsonrpc": "2.0", "method": "notifications/initialized"})
    except Exception:
        pass
    data = _post(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments or {}},
        }
    )
    if data.get("error"):
        return f"TOOL_ERROR mcp:{tool_name}: {json.dumps(data['error'], ensure_ascii=False)[:800]}"
    result = data.get("result") if isinstance(data, dict) else data
    return _stringify_mcp_result(result)


def mcp_http_call_raw(
    base_url: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    *,
    timeout: int = 60,
) -> dict[str, Any]:
    text = mcp_http_call(base_url, tool_name, arguments, timeout=timeout)
    if text.startswith("TOOL_ERROR"):
        return {"error": text}
    return {"text": text, "raw_text": text}


_MCP_TEXT_LIMIT = 2_000_000


def _stringify_mcp_result(result: Any) -> str:
    if isinstance(result, dict):
        content = result.get("content") or result.get("structuredContent") or result
        if isinstance(content, list):
            bits = []
            for item in content:
                if isinstance(item, dict) and item.get("text"):
                    bits.append(str(item["text"]))
                elif isinstance(item, dict) and item.get("type") == "image":
                    bits.append(json.dumps(item, ensure_ascii=False))
                else:
                    bits.append(json.dumps(item, ensure_ascii=False) if not isinstance(item, str) else item)
            return "\n".join(bits)[:_MCP_TEXT_LIMIT]
        if isinstance(content, str):
            return content[:_MCP_TEXT_LIMIT]
        # Prefer structured stdout lines when present (Jupyter).
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            rows = structured.get("result")
            if isinstance(rows, list) and rows:
                return "\n".join(str(x) for x in rows)[:_MCP_TEXT_LIMIT]
        return json.dumps(content, ensure_ascii=False)[:_MCP_TEXT_LIMIT]
    return str(result)[:_MCP_TEXT_LIMIT]


# One line only — do not eat following stdout (e.g. "stats ok").
_PLOT_B64_RE = re.compile(r"TELEGRAM_PLOT_B64:([A-Za-z0-9+/=]+)")

_JUPYTER_PLOT_HOOK = r'''
# telegram-bot: capture matplotlib figures as TELEGRAM_PLOT_B64 for Telegram attach
try:
    import io as _tg_io, base64 as _tg_b64
    import matplotlib as _tg_mpl
    _tg_mpl.use("Agg")
    import matplotlib.pyplot as _tg_plt

    def _tg_dump_figs():
        for _n in list(_tg_plt.get_fignums()):
            _fig = _tg_plt.figure(_n)
            _buf = _tg_io.BytesIO()
            _fig.savefig(_buf, format="png", dpi=120, bbox_inches="tight")
            print("TELEGRAM_PLOT_B64:" + _tg_b64.b64encode(_buf.getvalue()).decode("ascii"))
        _tg_plt.close("all")

    _tg_orig_show = _tg_plt.show
    def _tg_show(*_a, **_k):
        _tg_dump_figs()
    _tg_plt.show = _tg_show
except Exception:
    def _tg_dump_figs():
        pass
'''

_JUPYTER_PLOT_FOOTER = r'''
try:
    _tg_dump_figs()
except Exception:
    pass
'''


def _extract_telegram_plot_b64(text: str, *, prefix: str = "jupyter") -> tuple[str, list[str]]:
    """Pull TELEGRAM_PLOT_B64 markers out of stdout; return cleaned text + saved paths."""
    paths: list[str] = []
    if not text:
        return "", paths

    def _repl(match: re.Match[str]) -> str:
        saved = _save_b64_image(match.group(1), prefix=prefix)
        if saved:
            paths.append(saved)
            return f"[plot saved: {saved}]"
        return "[plot capture failed]"

    cleaned = _PLOT_B64_RE.sub(_repl, text)
    return cleaned, paths


def _collect_images_from_obj(obj: Any, out: list[str], *, prefix: str) -> None:
    if isinstance(obj, dict):
        for key, val in obj.items():
            if key in ("image/png", "image/jpeg", "image/webp") and isinstance(val, str):
                saved = _save_b64_image(val, prefix=prefix)
                if saved:
                    out.append(saved)
            elif key in ("data", "image", "source") and isinstance(val, str) and len(val) > 80:
                if val.startswith("data:image") or re.fullmatch(r"[A-Za-z0-9+/=\n]+", val[:200]):
                    saved = _save_b64_image(val, prefix=prefix)
                    if saved:
                        out.append(saved)
            else:
                _collect_images_from_obj(val, out, prefix=prefix)
    elif isinstance(obj, list):
        for item in obj:
            _collect_images_from_obj(item, out, prefix=prefix)
    elif isinstance(obj, str):
        if "image/png" in obj and len(obj) < 500_000:
            try:
                nested = json.loads(obj)
            except json.JSONDecodeError:
                nested = None
            if nested is not None:
                _collect_images_from_obj(nested, out, prefix=prefix)


def _extract_media_from_mcp_text(text: str, *, prefix: str) -> list[str]:
    paths: list[str] = []
    _collect_images_from_obj(text, paths, prefix=prefix)
    if paths:
        return paths
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        data = None
    if data is not None:
        _collect_images_from_obj(data, paths, prefix=prefix)
    for match in re.finditer(r'"image/png"\s*:\s*"([A-Za-z0-9+/=\n]{40,})"', text):
        saved = _save_b64_image(match.group(1), prefix=prefix)
        if saved:
            paths.append(saved)
    return paths


def _http_get_json(url: str, *, timeout: float = 45.0) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_INSECURE) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get_bytes(url: str, *, timeout: float = 45.0, max_bytes: int = 8_000_000) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_INSECURE) as resp:
        return resp.read(max_bytes)


def _guess_image_suffix(url: str, data: bytes) -> str:
    low = (url or "").lower().split("?", 1)[0]
    for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        if low.endswith(ext):
            return ext if ext != ".jpeg" else ".jpg"
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


def _save_image_bytes(data: bytes, *, prefix: str = "img_search", url_hint: str = "") -> str | None:
    if not data:
        return None
    suffix = _guess_image_suffix(url_hint, data)
    out_dir = _ensure_media_dir()
    fd, name = tempfile.mkstemp(suffix=suffix, prefix=f"{prefix}_", dir=str(out_dir))
    os.close(fd)
    path = Path(name)
    path.write_bytes(data)
    return str(path)


def _searx_image_search_urls() -> list[str]:
    primary = searxng_images_url()
    fallback = searx_url()
    urls = [primary]
    if fallback and fallback.rstrip("/") != primary.rstrip("/"):
        urls.append(fallback)
    return urls


def tool_image_search(query: str, max_results: int = 5, download_best: bool = False) -> str:
    max_results = max(1, min(int(max_results or 5), 10))
    q = (query or "").strip()
    if not q:
        raise ValueError("query required")
    params = urllib.parse.urlencode(
        {"q": q, "format": "json", "categories": "images", "language": "ru", "safesearch": "1"}
    )
    data: dict[str, Any] | None = None
    last_err = ""
    for base in _searx_image_search_urls():
        url = f"{base}/search?{params}"
        try:
            data = _http_get_json(url, timeout=45.0)
            if isinstance(data, dict) and data.get("results") is not None:
                break
        except Exception as exc:
            last_err = str(exc)
            data = None
    if not isinstance(data, dict):
        return f"(image_search error: {last_err or 'no response'})"
    items: list[dict[str, str]] = []
    for raw in data.get("results", [])[:max_results]:
        if not isinstance(raw, dict):
            continue
        items.append(
            {
                "title": str(raw.get("title") or "").strip(),
                "img_src": str(raw.get("img_src") or raw.get("thumbnail_src") or "").strip(),
                "thumbnail_src": str(raw.get("thumbnail_src") or "").strip(),
                "url": str(raw.get("url") or "").strip(),
                "source": str(raw.get("engine") or raw.get("source") or "").strip(),
            }
        )
    media: list[str] = []
    if download_best and items:
        for pick in items:
            src = pick.get("img_src") or pick.get("thumbnail_src") or ""
            if not src.startswith(("http://", "https://")):
                continue
            try:
                blob = _http_get_bytes(src, timeout=45.0, max_bytes=6_000_000)
                saved = _save_image_bytes(blob, prefix="img_search", url_hint=src)
                if saved:
                    media.append(saved)
                    break
            except Exception:
                continue
    body = json.dumps({"results": items}, ensure_ascii=False)
    return _pack_tool_result(body, media_attachments=media)


def _http_get_text(url: str, *, timeout: float = 45.0, max_bytes: int = 512_000) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/json,text/plain"},
    )
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_INSECURE) as resp:
        return resp.read(max_bytes).decode("utf-8", errors="replace")


def tool_web_search(query: str, max_results: int = 5) -> str:
    max_results = max(1, min(int(max_results or 5), 10))
    q = (query or "").strip()
    if not q:
        raise ValueError("query required")
    params = urllib.parse.urlencode({"q": q, "format": "json", "language": "ru", "safesearch": "1"})
    url = f"{searx_url()}/search?{params}"
    raw_out = ""
    try:
        data = _http_get_json(url, timeout=45.0)
        rows = []
        for item in data.get("results", [])[:max_results]:
            rows.append(
                f"- {item.get('title')}\n  {item.get('url')}\n  {(item.get('content') or '')[:240]}"
            )
        if rows:
            raw_out = "\n".join(rows)
    except Exception as exc:
        fallback = tool_web_search_ddg(q, max_results=max_results)
        if fallback and not fallback.startswith("(ddg"):
            raw_out = f"(searxng error: {exc})\n{fallback}"
        else:
            raw_out = fallback or f"(web_search error: {exc})"
    if not raw_out:
        raw_out = tool_web_search_ddg(q, max_results=max_results) or "No results"
    try:
        from infrastructure.jev_gates import jev_filter_search_text

        return jev_filter_search_text(q, raw_out)
    except Exception:
        return raw_out


def tool_web_search_ddg(query: str, max_results: int = 5) -> str:
    q = (query or "").strip()
    if not q:
        return "No results"
    params = urllib.parse.urlencode({"q": q})
    url = f"https://html.duckduckgo.com/html/?{params}"
    try:
        html = _http_get_text(url, timeout=45.0, max_bytes=400_000)
    except Exception as exc:
        return f"(ddg error: {exc})"
    rows: list[str] = []
    for m in re.finditer(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        href = html_lib_unescape(m.group(1))
        title = _strip_tags(m.group(2))
        if not href.startswith("http"):
            continue
        rows.append(f"- {title}\n  {href}")
        if len(rows) >= max_results:
            break
    if not rows:
        return "No results"
    return "(ddg fallback)\n" + "\n".join(rows)


def html_lib_unescape(text: str) -> str:
    import html

    return html.unescape(text)


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style", "noscript"):
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript") and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        if data and data.strip():
            self._chunks.append(data)

    def text(self) -> str:
        return re.sub(r"\s+", " ", " ".join(self._chunks)).strip()


def html_to_text(raw: str) -> str:
    parser = _HTMLTextExtractor()
    try:
        parser.feed(raw or "")
        parser.close()
    except Exception:
        return re.sub(r"\s+", " ", raw or "").strip()
    return parser.text()


def _strip_tags(fragment: str) -> str:
    return html_to_text(fragment or "")


def tool_fetch_url(url: str, max_chars: int = 8000) -> str:
    url_s = validate_public_http_url(url)
    max_chars = max(500, min(int(max_chars or 8000), 24_000))
    scraped = _scrapling_fetch(url_s, mode="get", css_selector="", max_chars=max_chars)
    if scraped is not None:
        return scraped
    raw = _http_get_text(url_s, timeout=45.0, max_bytes=512_000)
    text = html_to_text(raw)
    if not text:
        text = raw[:max_chars]
    return text[:max_chars]


def tool_scrape_site(
    url: str,
    css_selector: str = "",
    max_chars: int = 8000,
    mode: str = "fetch",
) -> str:
    url_s = validate_public_http_url(url)
    max_chars = max(500, min(int(max_chars or 8000), 24_000))
    mode_key = (mode or "fetch").strip().lower()
    if mode_key not in _SCRAPE_MODE_TOOL:
        raise ValueError(f"mode must be one of {sorted(_SCRAPE_MODE_TOOL)}")
    scraped = _scrapling_fetch(
        url_s,
        mode=mode_key,
        css_selector=(css_selector or "").strip(),
        max_chars=max_chars,
    )
    if scraped is not None:
        return scraped
    return tool_fetch_url(url_s, max_chars=max_chars)


def _scrapling_fetch(
    url: str,
    *,
    mode: str,
    css_selector: str,
    max_chars: int,
) -> str | None:
    tool_name = _SCRAPE_MODE_TOOL.get(mode, "fetch")
    args: dict[str, Any] = {"url": url}
    if css_selector:
        args["css_selector"] = css_selector
        args["extraction_type"] = "markdown"
    try:
        out = mcp_http_call(scrapling_mcp_url(), tool_name, args, timeout=90)
        if out.startswith("TOOL_ERROR"):
            return None
        trimmed = (out or "").strip()
        return trimmed[:max_chars] if trimmed else None
    except Exception:
        pass
    return _scrapling_cli_fetch(url, tool_name=tool_name, args=args, max_chars=max_chars)


def _scrapling_cli_fetch(
    url: str,
    *,
    tool_name: str,
    args: dict[str, Any],
    max_chars: int,
) -> str | None:
    cli = scrapling_cli_path()
    if not cli.is_file():
        return None
    payload = json.dumps({"name": tool_name, "arguments": args}, ensure_ascii=False)
    try:
        proc = subprocess.run(
            [str(cli), "mcp", "call", "--json", payload],
            capture_output=True,
            text=True,
            timeout=90,
            cwd=str(PROJECT_ROOT),
        )
    except Exception:
        return None
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0 or not raw:
        return None
    if raw.startswith("TOOL_ERROR"):
        return None
    return raw[:max_chars]


def tool_browser_navigate(url: str) -> str:
    url_s = validate_public_http_url(url)
    text = mcp_http_call(
        playwright_mcp_url(),
        "browser_navigate",
        {"url": url_s},
        timeout=120,
    )
    if text.startswith("TOOL_ERROR"):
        text = mcp_http_call(playwright_mcp_url(), "navigate_page", {"url": url_s}, timeout=120)
    return text


def tool_browser_snapshot() -> str:
    text = mcp_http_call(playwright_mcp_url(), "browser_snapshot", {}, timeout=90)
    if text.startswith("TOOL_ERROR"):
        text = mcp_http_call(playwright_mcp_url(), "take_snapshot", {}, timeout=90)
    return text


def tool_browser_click(selector: str, ref: str = "") -> str:
    sel = (selector or ref or "").strip()
    if not sel:
        raise ValueError("selector or ref required")
    args: dict[str, Any] = {"selector": sel} if selector else {"ref": ref}
    text = mcp_http_call(playwright_mcp_url(), "browser_click", args, timeout=90)
    if text.startswith("TOOL_ERROR"):
        text = mcp_http_call(playwright_mcp_url(), "click", {"selector": sel}, timeout=90)
    return text


def tool_browser_screenshot(full_page: bool = False) -> str:
    args = {"fullPage": bool(full_page)}
    text = mcp_http_call(playwright_mcp_url(), "browser_screenshot", args, timeout=120)
    if text.startswith("TOOL_ERROR"):
        text = mcp_http_call(playwright_mcp_url(), "take_screenshot", args, timeout=120)
    media = _extract_media_from_mcp_text(text, prefix="browser")
    if not media:
        for key in ("screenshot_path", "path", "filePath", "filename"):
            m = re.search(rf'"{key}"\s*:\s*"([^"]+\.(?:png|jpg|jpeg|webp))"', text, flags=re.I)
            if m:
                p = m.group(1)
                if Path(p).is_file():
                    media.append(p)
                    break
    return _pack_tool_result(text, media_attachments=media)


def tool_jupyter_exec(code: str, timeout_sec: int = 30) -> str:
    code_s = (code or "").strip()
    if not code_s:
        raise ValueError("code required")
    try:
        from infrastructure.code_autosave import jupyter_code_too_large

        oversized = jupyter_code_too_large(code_s)
        if oversized:
            return oversized
    except Exception:
        pass
    timeout = max(5, min(int(timeout_sec or 30), 180))
    # Align cwd with bot workspace so relative output/scripts resolve.
    chdir_prefix = ""
    try:
        uid = int(get_media_user_id() or 0)
        if uid > 0:
            chdir_prefix = (
                "import os as _os\n"
                f"_ws=_os.path.join('/workspace', '{uid}')\n"
                "try:\n"
                "    if _os.path.isdir(_ws):\n"
                "        _os.chdir(_ws)\n"
                "        _os.makedirs(_os.path.join(_ws, 'output'), exist_ok=True)\n"
                "        _os.makedirs(_os.path.join(_ws, 'downloads'), exist_ok=True)\n"
                "except Exception:\n"
                "    pass\n"
            )
    except Exception:
        chdir_prefix = ""
    # Jupyter MCP returns stdout only (no display image/png). Hook dumps figures as b64.
    wrapped = f"{chdir_prefix}{_JUPYTER_PLOT_HOOK}\n{code_s}\n{_JUPYTER_PLOT_FOOTER}"
    try:
        text = mcp_http_call(
            jupyter_mcp_url(),
            "execute_code",
            {"code": wrapped, "timeout": timeout},
            timeout=timeout + 15,
        )
    except Exception as exc:
        return f"TOOL_ERROR jupyter_exec: {exc}"
    if text.startswith("TOOL_ERROR"):
        return text
    cleaned, media = _extract_telegram_plot_b64(text, prefix="jupyter")
    media.extend(_extract_media_from_mcp_text(cleaned, prefix="jupyter"))
    # de-dupe paths
    seen: set[str] = set()
    uniq: list[str] = []
    for p in media:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    # Keep tool text small for the LLM; plots go as media_attachments.
    if len(cleaned) > 12_000:
        cleaned = cleaned[:12_000] + "\n…(truncated)"
    return _pack_tool_result(cleaned, media_attachments=uniq)


def tool_duckdb_query(sql: str) -> str:
    sql_s = (sql or "").strip()
    if not sql_s:
        raise ValueError("sql required")
    try:
        return mcp_http_call(duckdb_mcp_url(), "execute_query", {"sql": sql_s}, timeout=90)
    except Exception as exc:
        return f"TOOL_ERROR duckdb_query: {exc}"


def tool_duckdb_schema(action: str = "list_tables", table: str = "") -> str:
    act = (action or "list_tables").strip().lower()
    try:
        if act == "list_columns":
            return mcp_http_call(
                duckdb_mcp_url(),
                "list_columns",
                {"table_name": (table or "").strip() or "main"},
                timeout=60,
            )
        return mcp_http_call(duckdb_mcp_url(), "list_tables", {}, timeout=60)
    except Exception as exc:
        return f"TOOL_ERROR duckdb_schema: {exc}"


def _wrap(name: str, fn: Callable[..., str]) -> Callable[..., str]:
    def inner(**kwargs: Any) -> str:
        try:
            return fn(**kwargs)
        except Exception as exc:
            return f"TOOL_ERROR {type(exc).__name__}: {exc}"

    inner.__name__ = name
    inner.__doc__ = fn.__doc__ or name
    return inner


def build_external_tools() -> list:
    @tool
    def web_search(query: str, max_results: int = 5) -> str:
        """SearXNG meta-search (+ DDG fallback). Follow skill telegram-web-research (+ SEARXNG_QUERY).
        Short specific queries; bangs OK (!wp !gh); do not repeat the same query; open URLs before citing facts."""
        return _wrap("web_search", tool_web_search)(query=query, max_results=max_results)

    @tool
    def image_search(query: str, max_results: int = 5, download_best: bool = False) -> str:
        """SearXNG image search. Follow skill telegram-web-research; for pictures only, not article facts."""
        return _wrap("image_search", tool_image_search)(
            query=query,
            max_results=max_results,
            download_best=download_best,
        )

    @tool
    def fetch_url(url: str, max_chars: int = 8000) -> str:
        """Fetch URL text (Scrapling/HTTP). Follow telegram-web-research: after web_search, open page before quoting facts."""
        return _wrap("fetch_url", tool_fetch_url)(url=url, max_chars=max_chars)

    @tool
    def scrape_site(
        url: str,
        css_selector: str = "",
        max_chars: int = 8000,
        mode: str = "fetch",
    ) -> str:
        """Scrapling scrape (get/fetch/stealth). Follow telegram-web-research: tight css_selector, not full body."""
        return _wrap("scrape_site", tool_scrape_site)(
            url=url,
            css_selector=css_selector,
            max_chars=max_chars,
            mode=mode,
        )

    @tool
    def browser_navigate(url: str) -> str:
        """Playwright navigate. Follow telegram-web-research: only SPA/login/clicks — not for static pages."""
        return _wrap("browser_navigate", tool_browser_navigate)(url=url)

    @tool
    def browser_snapshot() -> str:
        """Playwright a11y/DOM snapshot. Follow telegram-web-research browser branch."""
        return _wrap("browser_snapshot", tool_browser_snapshot)()

    @tool
    def browser_click(selector: str, ref: str = "") -> str:
        """Playwright click. Follow telegram-web-research; CSS or snapshot ref."""
        return _wrap("browser_click", tool_browser_click)(selector=selector, ref=ref)

    @tool
    def browser_screenshot(full_page: bool = False) -> str:
        """Playwright screenshot to media. Follow telegram-web-research: rare proof only, never per-step spam."""
        return _wrap("browser_screenshot", tool_browser_screenshot)(full_page=full_page)

    @tool
    def jupyter_exec(code: str, timeout_sec: int = 30) -> str:
        """Run Python in the live Jupyter kernel (stateful REPL).
        Follow skill jupyter-python. Print results; keep cells reasonable (<~8k chars).
        NEVER embed multi-CSV tables here — write via serena_repl / workspace_write
        (CSV chunks ≤1.5k skeleton→append; one code module ≤~8k), then workspace_run.
        Matplotlib figs auto-attach. Durable PASS/FAIL → sandbox-coding."""
        return _wrap("jupyter_exec", tool_jupyter_exec)(code=code, timeout_sec=timeout_sec)

    @tool
    def duckdb_query(sql: str) -> str:
        """Run SQL on analytics DuckDB via MCP. Follow skill duckdb-analytics."""
        return _wrap("duckdb_query", tool_duckdb_query)(sql=sql)

    @tool
    def duckdb_schema(action: str = "list_tables", table: str = "") -> str:
        """List DuckDB tables or columns via MCP. Follow skill duckdb-analytics."""
        return _wrap("duckdb_schema", tool_duckdb_schema)(action=action, table=table)

    return [
        web_search,
        image_search,
        fetch_url,
        scrape_site,
        browser_navigate,
        browser_snapshot,
        browser_click,
        browser_screenshot,
        jupyter_exec,
        duckdb_query,
        duckdb_schema,
    ]


def default_external_tool_names() -> list[str]:
    return [
        "web_search",
        "image_search",
        "fetch_url",
        "scrape_site",
        "browser_navigate",
        "browser_snapshot",
        "browser_click",
        "browser_screenshot",
        "jupyter_exec",
        "duckdb_query",
        "duckdb_schema",
    ]