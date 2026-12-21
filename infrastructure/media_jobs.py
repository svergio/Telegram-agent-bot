from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import PurePosixPath
from typing import Any, Callable

from config import chat_model
from config.media import (
    media_job_poll_sec,
    media_job_timeout_sec,
    media_jobs_enabled,
    media_jobs_key,
    media_jobs_url,
    media_jobs_url_fallback,
)
from infrastructure.llm_resilience import RetryPolicy
from infrastructure.local_llm import prepare_swap_for_model
from infrastructure.tools_external import _save_media_bytes
from infrastructure.turn_cancel import (
    TurnCancelledError,
    interruptible_sleep,
    raise_if_cancelled,
)

log = logging.getLogger(__name__)

BLOCKED_MESSAGE = "Запрос отклонён фильтром контента."
_TERMINAL = {"done", "failed", "blocked"}
_OPT_KEYS = (
    "rewrite",
    "duration",
    "size",
    "video_size",
    "voice",
    "lora",
    "video_lora",
    "seed",
    "guard",
    "callback_url",
)
_ACTIVE: dict[str, str] = {"base": ""}


class MediaJobsUnavailable(RuntimeError):
    pass


class MediaJobError(RuntimeError):
    pass


def _bases() -> list[str]:
    out: list[str] = []
    for base in (_ACTIVE.get("base") or "", media_jobs_url(), media_jobs_url_fallback()):
        b = (base or "").rstrip("/")
        if b and b not in out:
            out.append(b)
    return out


def _headers(*, json_body: bool = False) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    key = media_jobs_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _http(method: str, url: str, *, body: dict | None = None, timeout: float = 30.0) -> bytes:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url, data=data, headers=_headers(json_body=body is not None), method=method
    )

    def _call() -> bytes:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()

    # Connection errors and 502/503/504 only; a read timeout may mean the job is already queued.
    return RetryPolicy.from_env(timeout_retries=0).run(_call, sleep=time.sleep)


def _error_body(exc: urllib.error.HTTPError) -> str:
    try:
        return exc.read(1000).decode("utf-8", errors="replace")
    except Exception:
        return ""


def submit_job(payload: dict[str, Any]) -> tuple[str, str]:
    errors: list[str] = []
    for base in _bases():
        try:
            raw = _http("POST", base, body=payload, timeout=30.0)
        except urllib.error.HTTPError as exc:
            if exc.code == 404 or exc.code >= 500:
                errors.append(f"{base}: HTTP {exc.code}")
                continue
            raise MediaJobError(f"HTTP {exc.code}: {_error_body(exc)[:300]}") from exc
        except urllib.error.URLError as exc:
            errors.append(f"{base}: {type(exc).__name__}: {exc}")
            continue
        except TimeoutError as exc:
            # urllib wraps connect-phase failures in URLError; a bare timeout means the body was sent.
            raise MediaJobError(f"submit timed out (job may be queued): {exc}") from exc
        except OSError as exc:
            errors.append(f"{base}: {type(exc).__name__}: {exc}")
            continue
        try:
            job_id = str(json.loads(raw.decode("utf-8", errors="replace")).get("id") or "")
        except (ValueError, AttributeError):
            job_id = ""
        if not job_id:
            errors.append(f"{base}: no job id in response")
            continue
        _ACTIVE["base"] = base
        return base, job_id
    raise MediaJobsUnavailable("; ".join(errors) or "no media-jobs url configured")


def get_job(base: str, job_id: str) -> dict[str, Any]:
    raw = _http("GET", f"{base}/{urllib.parse.quote(job_id)}", timeout=20.0)
    data = json.loads(raw.decode("utf-8", errors="replace"))
    return data if isinstance(data, dict) else {}


def wait_job(
    base: str,
    job_id: str,
    *,
    timeout_sec: float | None = None,
    poll_sec: float | None = None,
    sleep: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    timeout = float(timeout_sec if timeout_sec is not None else media_job_timeout_sec())
    poll = float(poll_sec if poll_sec is not None else media_job_poll_sec())
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {"id": job_id, "status": "queued"}
    poll_errors = 0
    while True:
        raise_if_cancelled()
        try:
            last = get_job(base, job_id)
            poll_errors = 0
        except TurnCancelledError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            poll_errors += 1
            log.warning("media job poll failed id=%s err=%s", job_id, exc)
            if poll_errors >= 5:
                raise MediaJobError(f"poll failed: {exc}") from exc
        if str(last.get("status") or "") in _TERMINAL:
            return last
        if time.monotonic() >= deadline:
            return {**last, "status": "timeout"}
        (sleep or interruptible_sleep)(poll)


def _file_names(result: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for section in ("files", "urls"):
        items = result.get(section)
        if not isinstance(items, dict):
            continue
        for key, val in items.items():
            raw = val[0] if isinstance(val, list) and val else val
            path = urllib.parse.urlparse(str(raw or "")).path
            name = urllib.parse.unquote(PurePosixPath(path).name)
            if name:
                out[str(key)] = name
    return out


def download_job_file(base: str, job_id: str, name: str) -> bytes:
    url = (
        f"{base}/{urllib.parse.quote(job_id)}/files/"
        f"{urllib.parse.quote(PurePosixPath(name).name)}"
    )
    return _http("GET", url, timeout=120.0)


_PRIMARY_KEYS = {
    "image": ("image",),
    "gif": ("gif", "video"),
    "video": ("video_voice", "video"),
}


def _warm_chat(chat_max: bool) -> dict[str, Any]:
    try:
        return prepare_swap_for_model(chat_model(chat_max=chat_max), wait_ready_sec=180.0)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_media_job(
    job_type: str,
    style: str,
    prompt: str,
    *,
    chat_max: bool = False,
    user_id: int = 0,
    warm_chat: bool = True,
    sleep: Callable[[float], None] | None = None,
    **opts: Any,
) -> dict[str, Any]:
    if not media_jobs_enabled():
        return {"ok": False, "unavailable": True, "error": "media-jobs disabled"}
    payload: dict[str, Any] = {
        "type": job_type,
        "style": style,
        "prompt": (prompt or "").strip()[:2000],
    }
    for key in _OPT_KEYS:
        val = opts.get(key)
        if val is not None and val != "" and val != []:
            payload[key] = val
    raise_if_cancelled()
    t0 = time.monotonic()
    try:
        base, job_id = submit_job(payload)
    except TurnCancelledError:
        raise
    except MediaJobsUnavailable as exc:
        log.warning("media-jobs unavailable: %s", exc)
        return {"ok": False, "unavailable": True, "error": str(exc)}
    except MediaJobError as exc:
        return {"ok": False, "error": str(exc)}
    log.info("media job submitted id=%s type=%s style=%s base=%s", job_id, job_type, style, base)
    out: dict[str, Any] = {"job_id": job_id, "type": job_type, "style": style}
    try:
        job = wait_job(base, job_id, sleep=sleep)
    except MediaJobError as exc:
        out.update(ok=False, status="error", error=str(exc))
        return _finish(out, t0, chat_max, warm_chat)
    status = str(job.get("status") or "")
    out["status"] = status
    if status == "blocked":
        log.warning("media job blocked id=%s error=%s", job_id, job.get("error"))
        out.update(ok=False, blocked=True, error=BLOCKED_MESSAGE)
        return _finish(out, t0, chat_max, warm_chat)
    if status != "done":
        err = job.get("error")
        msg = err.get("message") if isinstance(err, dict) else err
        out.update(ok=False, error=f"media job {status}: {str(msg or '')[:300]}".strip())
        return _finish(out, t0, chat_max, warm_chat)
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    names = _file_names(result)
    wanted = next(
        (k for k in _PRIMARY_KEYS.get(job_type, (job_type,)) if k in names),
        None,
    )
    if not wanted:
        out.update(ok=False, error=f"no {job_type} file in result", files=sorted(names))
        return _finish(out, t0, chat_max, warm_chat)
    name = names[wanted]
    raise_if_cancelled()
    try:
        data = download_job_file(base, job_id, name)
    except TurnCancelledError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        out.update(ok=False, error=f"download failed: {type(exc).__name__}: {exc}")
        return _finish(out, t0, chat_max, warm_chat)
    suffix = PurePosixPath(name).suffix or ".bin"
    path = _save_media_bytes(data, suffix, prefix=job_type, user_id=int(user_id or 0) or None)
    out.update(ok=True, media_attachments=[path], file_kind=wanted)
    texts = result.get("texts") if isinstance(result.get("texts"), dict) else {}
    if texts.get("image_prompt"):
        out["prompt_used"] = str(texts["image_prompt"])[:600]
    if isinstance(result.get("timings"), dict):
        out["timings"] = result["timings"]
    return _finish(out, t0, chat_max, warm_chat)


def _finish(out: dict[str, Any], t0: float, chat_max: bool, warm_chat: bool) -> dict[str, Any]:
    out["elapsed_ms"] = int((time.monotonic() - t0) * 1000)
    if warm_chat:
        out["swap_out"] = _warm_chat(chat_max)
    return out
