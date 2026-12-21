"""Adaptive timeouts, retries and failover for the llama-swap LLM server."""

from __future__ import annotations

import json
import logging
import os
import random
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, TypeVar

from config import (
    api_base,
    failover_api_base,
    normalize_api_base,
    provider_timeout_sec,
)
from config import retry as rcfg

log = logging.getLogger(__name__)

T = TypeVar("T")

# Measured on mainwl (RTX 3080, llama-swap, -np 3); see docs/llm-speeds-mainwl.md.
BASELINES: dict[str, dict[str, float]] = {
    "qwen4-35b-iq2": {"prefill_tps": 1500.0, "decode_tps": 80.0, "swap_sec": 12.0},
    "qwen4-35b-uncensored": {"prefill_tps": 1450.0, "decode_tps": 80.0, "swap_sec": 11.0},
    "qwen4-coder": {"prefill_tps": 1080.0, "decode_tps": 32.0, "swap_sec": 15.0},
    "inkling-2-mini": {"prefill_tps": 1400.0, "decode_tps": 40.0, "swap_sec": 9.0},
}
RATE_KEYS = ("prefill_tps", "decode_tps", "swap_sec")

REQUEST_OVERHEAD_SEC = 2.0
DEFAULT_MAX_TOKENS = 2048
# Attention cost grows with KV length; at 24k ctx decode dropped ~15% vs 5k while prefill held (batching wins).
PREFILL_DECAY_TOKENS = 96000.0
DECODE_DECAY_TOKENS = 96000.0
MIN_PREFILL_SAMPLE_TOKENS = 512
MIN_DECODE_SAMPLE_TOKENS = 32
MAX_SWAP_SAMPLE_SEC = 300.0
RUNNING_CACHE_TTL_SEC = 10.0
TIMEOUT_RETRY_MAX = 1
SAVE_INTERVAL_SEC = 30.0

RETRY_STATUSES = frozenset({502, 503, 504})
_CONTEXT_OVERFLOW_RE = re.compile(
    r"exceed\w*.{0,40}context|context.{0,40}(exceed|overflow|too long|length)"
    r"|n_ctx|prompt is too long|too many tokens",
    re.IGNORECASE | re.DOTALL,
)
_TIMEOUT_NAMES = frozenset(
    {"APITimeoutError", "ReadTimeout", "WriteTimeout", "TimeoutException", "TimeoutError", "timeout"}
)
_TRANSPORT_NAMES = frozenset(
    {
        "APIConnectionError",
        "ConnectError",
        "ConnectTimeout",
        "PoolTimeout",
        "NetworkError",
        "RemoteProtocolError",
        "ReadError",
        "WriteError",
        "ConnectionError",
        "RemoteDisconnected",
        "IncompleteRead",
        "URLError",
    }
)
_CONNECT_PHASE_NAMES = frozenset({"ConnectError", "ConnectTimeout", "PoolTimeout"})


def legacy_timeout_sec() -> float:
    try:
        return float(max(120, int(provider_timeout_sec())))
    except Exception:
        return 300.0


def _baseline_for(model: str) -> dict[str, float] | None:
    mid = (model or "").strip().lower()
    if not mid:
        return None
    if mid in BASELINES:
        return BASELINES[mid]
    keys = [k for k in BASELINES if k in mid]
    return BASELINES[max(keys, key=len)] if keys else None


class LatencyTracker:
    def __init__(self, path: Path | None = None, *, alpha: float | None = None) -> None:
        self._path = path
        self._alpha = float(alpha if alpha is not None else rcfg.ewma_alpha())
        self._lock = threading.Lock()
        self._models: dict[str, dict[str, float]] = {}
        self._dirty = False
        self._last_save = 0.0
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.is_file():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return
        models = raw.get("models") if isinstance(raw, dict) else None
        if not isinstance(models, dict):
            return
        for mid, vals in models.items():
            if not isinstance(vals, dict):
                continue
            clean = {k: float(v) for k, v in vals.items() if k in RATE_KEYS and isinstance(v, (int, float)) and v > 0}
            if clean:
                self._models[str(mid)] = clean

    def snapshot(self) -> dict[str, dict[str, float]]:
        with self._lock:
            return {k: dict(v) for k, v in self._models.items()}

    def rate(self, model: str, key: str) -> float | None:
        mid = (model or "").strip()
        with self._lock:
            val = (self._models.get(mid) or {}).get(key)
        if val:
            return float(val)
        base = _baseline_for(mid)
        return float(base[key]) if base and base.get(key) else None

    def _clamp_sample(self, model: str, key: str, value: float) -> float:
        base = _baseline_for(model)
        if key == "swap_sec":
            return min(MAX_SWAP_SAMPLE_SEC, value)
        if base and base.get(key):
            # Bound one-off outliers (slot contention, tiny prompts) so they cannot swing timeouts wildly.
            return min(base[key] * 2.0, max(base[key] / 20.0, value))
        return value

    def observe(self, model: str, **samples: float | None) -> None:
        mid = (model or "").strip()
        if not mid:
            return
        with self._lock:
            cur = self._models.setdefault(mid, {})
            for key, value in samples.items():
                if key not in RATE_KEYS or value is None:
                    continue
                try:
                    v = float(value)
                except (TypeError, ValueError):
                    continue
                if v <= 0:
                    continue
                v = self._clamp_sample(mid, key, v)
                prev = cur.get(key)
                if prev is None:
                    base = _baseline_for(mid)
                    prev = base.get(key) if base else None
                cur[key] = v if prev is None else (self._alpha * v + (1.0 - self._alpha) * float(prev))
                self._dirty = True
        self._maybe_save()

    def observe_timings(self, model: str, timings: dict[str, Any], *, wall_sec: float = 0.0, cold: bool = False) -> None:
        if not isinstance(timings, dict):
            return

        def num(key: str) -> float:
            try:
                return float(timings.get(key) or 0.0)
            except (TypeError, ValueError):
                return 0.0

        samples: dict[str, float | None] = {}
        if num("prompt_n") >= MIN_PREFILL_SAMPLE_TOKENS:
            samples["prefill_tps"] = num("prompt_per_second") or None
        if num("predicted_n") >= MIN_DECODE_SAMPLE_TOKENS:
            samples["decode_tps"] = num("predicted_per_second") or None
        if cold and wall_sec > 0:
            overhead = wall_sec - (num("prompt_ms") + num("predicted_ms")) / 1000.0
            if overhead > REQUEST_OVERHEAD_SEC:
                samples["swap_sec"] = overhead
        if samples:
            self.observe(model, **samples)

    def _maybe_save(self, *, force: bool = False) -> None:
        if not self._path or not self._dirty:
            return
        now = time.monotonic()
        if not force and self._last_save and (now - self._last_save) < SAVE_INTERVAL_SEC:
            return
        data = {"version": 1, "updated": time.time(), "models": self.snapshot()}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(self._path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self._path)
            self._dirty = False
            self._last_save = now
        except Exception as exc:  # noqa: BLE001
            log.debug("llm_resilience save failed: %s", exc)

    def flush(self) -> None:
        self._maybe_save(force=True)


_TRACKER: LatencyTracker | None = None
_TRACKER_LOCK = threading.Lock()


def get_tracker() -> LatencyTracker:
    global _TRACKER
    with _TRACKER_LOCK:
        if _TRACKER is None:
            try:
                path = rcfg.resilience_state_path()
            except Exception:
                path = None
            _TRACKER = LatencyTracker(path)
        return _TRACKER


def set_tracker(tracker: LatencyTracker | None) -> None:
    global _TRACKER
    with _TRACKER_LOCK:
        _TRACKER = tracker


_RUNNING: dict[str, Any] = {"ts": 0.0, "ok": False, "ready": []}


def note_running(ready: list[str] | None, *, ok: bool = True) -> None:
    _RUNNING["ts"] = time.monotonic()
    _RUNNING["ok"] = bool(ok)
    _RUNNING["ready"] = [str(x) for x in (ready or [])]


def forget_running() -> None:
    _RUNNING["ts"] = 0.0


def is_cold(model: str, *, base_url: str = "", max_age: float = RUNNING_CACHE_TTL_SEC) -> bool:
    """Unknown /running state counts as cold so the long timeout wins."""
    from infrastructure.local_llm import fetch_running_models, model_id_matches

    fresh = _RUNNING["ts"] and (time.monotonic() - float(_RUNNING["ts"])) < max_age
    if not fresh:
        try:
            snap = fetch_running_models(base_url=base_url, timeout=3.0)
        except Exception:
            snap = {"ok": False}
        note_running(snap.get("ready") or [], ok=bool(snap.get("ok")))
    if not _RUNNING["ok"]:
        return True
    return not any(model_id_matches(r, model) for r in _RUNNING["ready"])


def estimate_timeout(
    model: str,
    input_tokens: int,
    max_tokens: int,
    *,
    cold: bool,
    tracker: LatencyTracker | None = None,
) -> float:
    legacy = legacy_timeout_sec()
    if not rcfg.adaptive_timeouts_enabled():
        return legacy
    tr = tracker or get_tracker()
    pp = tr.rate(model, "prefill_tps")
    tg = tr.rate(model, "decode_tps")
    if not pp or not tg:
        return legacy
    n_in = max(0, int(input_tokens or 0))
    n_out = max(1, int(max_tokens or 0) or DEFAULT_MAX_TOKENS)
    pp_eff = pp / (1.0 + n_in / PREFILL_DECAY_TOKENS)
    tg_eff = tg / (1.0 + n_in / DECODE_DECAY_TOKENS)
    safety = rcfg.timeout_safety_factor()
    # max_tokens is already a worst case for decode, so it gets half the contention factor.
    decode_safety = max(1.0, safety / 2.0)
    expected = (REQUEST_OVERHEAD_SEC + n_in / pp_eff) * safety + (n_out / tg_eff) * decode_safety
    sec = min(rcfg.timeout_cap_sec(), max(rcfg.timeout_floor_sec(), expected))
    if cold:
        # A cold request may queue behind another model's job (image/video) before the swap even starts.
        swap = tr.rate(model, "swap_sec") or 0.0
        sec = max(sec + swap * safety, legacy)
    return round(sec, 1)


def as_httpx_timeout(read_sec: float) -> Any:
    import httpx

    connect = min(rcfg.connect_timeout_sec(), float(read_sec))
    return httpx.Timeout(float(read_sec), connect=connect, pool=connect)


def adaptive_swap_wait(model: str, requested: float, *, tracker: LatencyTracker | None = None) -> float:
    """Soft budget for swap readiness; callers keep `requested` as the hard cap while a load is in progress."""
    req = float(requested or 0.0)
    if req <= 0 or not rcfg.adaptive_timeouts_enabled():
        return req
    est = (tracker or get_tracker()).rate(model, "swap_sec")
    if not est:
        return req
    wait = max(rcfg.swap_wait_floor_sec(), est * rcfg.timeout_safety_factor() + REQUEST_OVERHEAD_SEC)
    return round(min(req, wait), 1)


def _iter_causes(exc: BaseException):
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        reason = getattr(cur, "reason", None)
        nxt = cur.__cause__ or cur.__context__
        if isinstance(reason, BaseException) and id(reason) not in seen:
            nxt = reason
        cur = nxt


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and 100 <= val < 600:
            return val
    resp = getattr(exc, "response", None)
    val = getattr(resp, "status_code", None)
    return val if isinstance(val, int) else None


def looks_like_context_overflow(text: str) -> bool:
    return bool(_CONTEXT_OVERFLOW_RE.search(text or ""))


def classify_error(exc: BaseException) -> str:
    """Return transport | timeout | retryable_status | fatal."""
    if looks_like_context_overflow(str(exc)):
        return "fatal"
    status = _status_of(exc)
    if status is not None:
        return "retryable_status" if status in RETRY_STATUSES else "fatal"
    for cur in _iter_causes(exc):
        names = {c.__name__ for c in type(cur).__mro__}
        if "URLError" in names and isinstance(getattr(cur, "reason", None), BaseException):
            continue
        if names & _CONNECT_PHASE_NAMES:
            return "transport"
        if names & _TIMEOUT_NAMES:
            return "timeout"
        if names & _TRANSPORT_NAMES:
            return "transport"
    return "fatal"


def _retry_after_sec(headers: Any) -> float | None:
    try:
        raw = headers.get("retry-after") if headers is not None else None
        return float(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


@dataclass
class RetryPolicy:
    max_retries: int = 2
    backoff_base: float = 1.0
    backoff_max: float = 15.0
    timeout_retries: int = TIMEOUT_RETRY_MAX
    rng: random.Random = field(default_factory=random.Random)

    @classmethod
    def from_env(cls, **overrides: Any) -> RetryPolicy:
        kw: dict[str, Any] = {
            "max_retries": rcfg.retry_max(),
            "backoff_base": rcfg.retry_backoff_base_sec(),
            "backoff_max": rcfg.retry_backoff_max_sec(),
        }
        kw.update(overrides)
        return cls(**kw)

    def delay(self, attempt: int, retry_after: float | None = None) -> float:
        if retry_after is not None and retry_after >= 0:
            return min(self.backoff_max, retry_after)
        cap = min(self.backoff_max, self.backoff_base * (2 ** max(0, attempt)))
        return cap / 2.0 + self.rng.uniform(0.0, cap / 2.0)

    def should_retry(self, kind: str, attempt: int, timeouts: int) -> bool:
        if kind not in ("transport", "timeout", "retryable_status") or attempt >= self.max_retries:
            return False
        return kind != "timeout" or timeouts < self.timeout_retries

    def run(
        self,
        fn: Callable[[], T],
        *,
        sleep: Callable[[float], None] = time.sleep,
        on_retry: Callable[[int, BaseException, float], None] | None = None,
    ) -> T:
        from infrastructure.turn_cancel import (
            TurnCancelledError,
            interruptible_sleep,
            raise_if_cancelled,
        )

        wait_fn = interruptible_sleep if sleep is time.sleep else sleep
        attempt = 0
        timeouts = 0
        while True:
            raise_if_cancelled()
            try:
                return fn()
            except TurnCancelledError:
                raise
            except Exception as exc:
                kind = classify_error(exc)
                if not self.should_retry(kind, attempt, timeouts):
                    raise
                headers = getattr(getattr(exc, "response", None), "headers", None) or getattr(exc, "headers", None)
                wait = self.delay(attempt, _retry_after_sec(headers))
                attempt += 1
                timeouts += kind == "timeout"
                forget_running()
                if on_retry is not None:
                    on_retry(attempt, exc, wait)
                log.warning("llm retry %d/%d after %s (%s), sleep %.1fs", attempt, self.max_retries, kind, exc, wait)
                wait_fn(wait)


def with_failover(
    call: Callable[[str], T],
    *,
    policy: RetryPolicy | None = None,
    base: str = "",
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """`call(base_url)` with retries; on exhausted transport failures, re-probe and retry once on the other base."""
    pol = policy or RetryPolicy.from_env()
    first = normalize_api_base(base or api_base())
    try:
        return pol.run(lambda: call(first), sleep=sleep)
    except Exception as exc:
        if not rcfg.failover_enabled() or classify_error(exc) != "transport":
            raise
        nxt = failover_api_base(first)
        if not nxt or nxt == first:
            raise
        log.warning("llm failover %s -> %s after %s", first, nxt, exc)
        return call(nxt)


@dataclass
class _ChatRequestInfo:
    model: str = ""
    stream: bool = False
    input_tokens: int = 0
    max_tokens: int = 0
    is_chat: bool = False


def _estimate_tokens(payload: dict[str, Any]) -> int:
    chars = 0
    for key in ("messages", "tools"):
        val = payload.get(key)
        if val:
            chars += len(json.dumps(val, ensure_ascii=False))
    return chars // 3


def _chat_request_info(request: Any) -> _ChatRequestInfo:
    path = str(getattr(getattr(request, "url", None), "path", "") or "")
    if request.method != "POST" or not path.endswith("/chat/completions"):
        return _ChatRequestInfo()
    try:
        payload = json.loads(request.content or b"{}")
    except Exception:
        return _ChatRequestInfo(is_chat=True)
    if not isinstance(payload, dict):
        return _ChatRequestInfo(is_chat=True)
    max_tokens = payload.get("max_completion_tokens") or payload.get("max_tokens") or 0
    try:
        max_tokens = int(max_tokens)
    except (TypeError, ValueError):
        max_tokens = 0
    return _ChatRequestInfo(
        model=str(payload.get("model") or ""),
        stream=bool(payload.get("stream")),
        input_tokens=_estimate_tokens(payload),
        max_tokens=max_tokens,
        is_chat=True,
    )


def _base_of(url: str) -> str:
    idx = url.find("/v1/")
    return url[: idx + 3] if idx >= 0 else ""


class _TransportCore:
    def __init__(
        self,
        *,
        policy: RetryPolicy | None,
        tracker: LatencyTracker | None,
        cold_probe: Callable[[str, str], bool] | None,
        failover: Callable[[str], str] | None,
    ) -> None:
        self.policy = policy or RetryPolicy.from_env()
        self._tracker = tracker
        self._cold_probe = cold_probe or (lambda model, base: is_cold(model, base_url=base))
        self._failover = failover or failover_api_base
        self._rewrite: tuple[str, str, float] | None = None

    @property
    def tracker(self) -> LatencyTracker:
        return self._tracker or get_tracker()

    def _active_rewrite(self) -> tuple[str, str, float] | None:
        rw = self._rewrite
        if rw is None:
            return None
        try:
            from config import api_base_probe_ttl_sec

            ttl = float(api_base_probe_ttl_sec())
        except Exception:
            ttl = 300.0
        # Expire with the api-base probe cache so a recovered primary is used again.
        if ttl > 0 and time.monotonic() - rw[2] > ttl:
            self._rewrite = None
            return None
        return rw

    def prepare(self, request: Any, info: _ChatRequestInfo, *, escalate: bool) -> tuple[Any, bool]:
        import httpx

        url = str(request.url)
        rw = self._active_rewrite()
        if rw and url.startswith(rw[0]):
            url = rw[1] + url[len(rw[0]) :]
        extensions = dict(request.extensions)
        cold = False
        if info.is_chat and info.model and rcfg.adaptive_timeouts_enabled():
            try:
                cold = escalate or self._cold_probe(info.model, _base_of(url))
            except Exception:
                cold = True
            read = estimate_timeout(info.model, info.input_tokens, info.max_tokens, cold=cold, tracker=self.tracker)
            connect = min(rcfg.connect_timeout_sec(), read)
            extensions["timeout"] = {"connect": connect, "read": read, "write": max(30.0, connect), "pool": connect}
        if url == str(request.url) and extensions == request.extensions:
            return request, cold
        headers = [(k, v) for k, v in request.headers.items() if k.lower() != "host"]
        return httpx.Request(request.method, url, headers=headers, content=request.content, extensions=extensions), cold

    def try_failover(self, request: Any) -> bool:
        if not rcfg.failover_enabled():
            return False
        old = normalize_api_base(_base_of(str(request.url)))
        if not old:
            return False
        try:
            new = normalize_api_base(self._failover(old))
        except Exception:
            return False
        if not new or new == old:
            return False
        log.warning("llm transport failover %s -> %s", old, new)
        self._rewrite = (old, new, time.monotonic())
        return True

    def observe(self, info: _ChatRequestInfo, body: bytes, wall_sec: float, cold: bool) -> None:
        try:
            data = json.loads(body or b"{}")
        except Exception:
            return
        if isinstance(data, dict) and isinstance(data.get("timings"), dict):
            self.tracker.observe_timings(
                str(data.get("model") or info.model), data["timings"], wall_sec=wall_sec, cold=cold
            )


def _response_is_overflow(body: bytes) -> bool:
    return looks_like_context_overflow(body[:4000].decode("utf-8", errors="ignore"))


def _rebuilt_response(resp: Any, body: bytes, request: Any) -> Any:
    import httpx

    headers = [(k, v) for k, v in resp.headers.items() if k.lower() not in ("content-encoding", "content-length")]
    return httpx.Response(resp.status_code, headers=headers, content=body, request=request)


try:
    import httpx as _httpx

    class ResilientTransport(_httpx.BaseTransport):
        """Per-HTTP-request retry/timeout/failover, so tool calls are never re-executed."""

        def __init__(
            self,
            inner: Any | None = None,
            *,
            policy: RetryPolicy | None = None,
            tracker: LatencyTracker | None = None,
            cold_probe: Callable[[str, str], bool] | None = None,
            failover: Callable[[str], str] | None = None,
            sleep: Callable[[float], None] = time.sleep,
        ) -> None:
            self._inner = inner or _httpx.HTTPTransport()
            self._core = _TransportCore(policy=policy, tracker=tracker, cold_probe=cold_probe, failover=failover)
            self._sleep = sleep

        def handle_request(self, request: Any) -> Any:
            from infrastructure.turn_cancel import (
                TurnCancelledError,
                interruptible_sleep,
                raise_if_cancelled,
            )

            wait_fn = interruptible_sleep if self._sleep is time.sleep else self._sleep
            core = self._core
            info = _chat_request_info(request)
            attempt = timeouts = 0
            failed_over = False
            while True:
                raise_if_cancelled()
                req, cold = core.prepare(request, info, escalate=timeouts > 0)
                t0 = time.monotonic()
                try:
                    resp = self._inner.handle_request(req)
                except TurnCancelledError:
                    raise
                except Exception as exc:
                    kind = classify_error(exc)
                    if core.policy.should_retry(kind, attempt, timeouts):
                        wait = core.policy.delay(attempt)
                        attempt += 1
                        timeouts += kind == "timeout"
                        forget_running()
                        log.warning("llm http retry %d after %s: %s", attempt, kind, exc)
                        wait_fn(wait)
                        continue
                    if kind == "transport" and not failed_over and core.try_failover(req):
                        failed_over = True
                        continue
                    raise
                if resp.status_code in RETRY_STATUSES and attempt < core.policy.max_retries:
                    body = resp.read()
                    resp.close()
                    if not _response_is_overflow(body):
                        wait = core.policy.delay(attempt, _retry_after_sec(resp.headers))
                        attempt += 1
                        forget_running()
                        log.warning("llm http retry %d after HTTP %d", attempt, resp.status_code)
                        wait_fn(wait)
                        continue
                    return _rebuilt_response(resp, body, req)
                if info.is_chat and not info.stream and resp.status_code == 200:
                    body = resp.read()
                    core.observe(info, body, time.monotonic() - t0, cold)
                return resp

        def close(self) -> None:
            self._inner.close()

    class AsyncResilientTransport(_httpx.AsyncBaseTransport):
        def __init__(
            self,
            inner: Any | None = None,
            *,
            policy: RetryPolicy | None = None,
            tracker: LatencyTracker | None = None,
            cold_probe: Callable[[str, str], bool] | None = None,
            failover: Callable[[str], str] | None = None,
        ) -> None:
            self._inner = inner or _httpx.AsyncHTTPTransport()
            self._core = _TransportCore(policy=policy, tracker=tracker, cold_probe=cold_probe, failover=failover)

        async def handle_async_request(self, request: Any) -> Any:
            import asyncio

            core = self._core
            info = _chat_request_info(request)
            attempt = timeouts = 0
            failed_over = False
            while True:
                req, cold = await asyncio.to_thread(core.prepare, request, info, escalate=timeouts > 0)
                t0 = time.monotonic()
                try:
                    resp = await self._inner.handle_async_request(req)
                except Exception as exc:
                    kind = classify_error(exc)
                    if core.policy.should_retry(kind, attempt, timeouts):
                        wait = core.policy.delay(attempt)
                        attempt += 1
                        timeouts += kind == "timeout"
                        forget_running()
                        await asyncio.sleep(wait)
                        continue
                    if kind == "transport" and not failed_over and await asyncio.to_thread(core.try_failover, req):
                        failed_over = True
                        continue
                    raise
                if resp.status_code in RETRY_STATUSES and attempt < core.policy.max_retries:
                    body = await resp.aread()
                    await resp.aclose()
                    if not _response_is_overflow(body):
                        wait = core.policy.delay(attempt, _retry_after_sec(resp.headers))
                        attempt += 1
                        forget_running()
                        await asyncio.sleep(wait)
                        continue
                    return _rebuilt_response(resp, body, req)
                if info.is_chat and not info.stream and resp.status_code == 200:
                    body = await resp.aread()
                    core.observe(info, body, time.monotonic() - t0, cold)
                return resp

        async def aclose(self) -> None:
            await self._inner.aclose()

except ImportError:  # pragma: no cover
    ResilientTransport = None  # type: ignore[assignment,misc]
    AsyncResilientTransport = None  # type: ignore[assignment,misc]


def build_http_clients(timeout_sec: float | None = None) -> tuple[Any, Any]:
    """Sync + async httpx clients for ChatOpenAI(http_client=..., http_async_client=...)."""
    import httpx

    to = as_httpx_timeout(timeout_sec or legacy_timeout_sec())
    return (
        httpx.Client(transport=ResilientTransport(), timeout=to),
        httpx.AsyncClient(transport=AsyncResilientTransport(), timeout=to),
    )


_SHARED_CLIENTS: tuple[Any, Any] | None = None


def shared_http_clients() -> tuple[Any, Any]:
    """Process-wide clients: one connection pool and one failover state for every ChatOpenAI."""
    global _SHARED_CLIENTS
    with _TRACKER_LOCK:
        if _SHARED_CLIENTS is None:
            _SHARED_CLIENTS = build_http_clients()
        return _SHARED_CLIENTS
