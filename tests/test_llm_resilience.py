import asyncio
import json
import os
import random
import time
import urllib.error

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")

from unittest.mock import patch

import httpx
import pytest

from infrastructure import llm_resilience as lr
from infrastructure.local_llm import fetch_running_models as _real_fetch_running_models

BASE = "http://primary.test:9292/v1"
FALLBACK = "http://fallback.test:9292/v1"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for name in list(os.environ):
        if name.startswith("LLM_") and name not in ("LLM_API_KEY",):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OMLX_TIMEOUT_SEC", "300")
    tracker = lr.LatencyTracker(None)
    lr.set_tracker(tracker)
    lr.forget_running()
    yield tracker
    lr.set_tracker(None)
    lr.forget_running()


def _policy(retries=2):
    return lr.RetryPolicy(max_retries=retries, backoff_base=0.01, backoff_max=0.02, rng=random.Random(1))


def _chat_request(model="qwen4-35b-iq2", *, stream=False, max_tokens=256, url=f"{BASE}/chat/completions"):
    body = {"model": model, "messages": [{"role": "user", "content": "hi " * 300}], "max_tokens": max_tokens}
    if stream:
        body["stream"] = True
    return httpx.Request("POST", url, json=body)


def test_unknown_model_falls_back_to_legacy_timeout(_isolated):
    assert lr.estimate_timeout("mystery-model", 5000, 512, cold=False) == 300.0


def test_disabled_adaptive_uses_legacy(monkeypatch):
    monkeypatch.setenv("LLM_ADAPTIVE_TIMEOUTS", "0")
    assert lr.estimate_timeout("qwen4-35b-iq2", 2000, 512, cold=False) == 300.0
    assert lr.adaptive_swap_wait("qwen4-35b-iq2", 180) == 180


def test_legacy_honors_provider_floor(monkeypatch):
    monkeypatch.setenv("OMLX_TIMEOUT_SEC", "60")
    assert lr.legacy_timeout_sec() == 120.0


def test_warm_small_request_hits_floor_and_scales_with_size():
    small = lr.estimate_timeout("qwen4-35b-iq2", 2000, 512, cold=False)
    big = lr.estimate_timeout("qwen4-35b-iq2", 60000, 4096, cold=False)
    huge = lr.estimate_timeout("qwen4-coder", 190000, 16000, cold=False)
    assert small == 60.0
    assert small < big < 600.0
    assert huge == 600.0


def test_cold_never_shorter_than_legacy():
    assert lr.estimate_timeout("qwen4-35b-iq2", 500, 128, cold=True) >= 300.0
    assert lr.estimate_timeout("qwen4-coder", 60000, 8192, cold=True) > lr.estimate_timeout(
        "qwen4-coder", 60000, 8192, cold=False
    )


def test_env_floor_and_cap(monkeypatch):
    monkeypatch.setenv("LLM_TIMEOUT_FLOOR_SEC", "20")
    monkeypatch.setenv("LLM_TIMEOUT_CAP_SEC", "90")
    assert lr.estimate_timeout("qwen4-35b-iq2", 500, 64, cold=False) == 20.0
    assert lr.estimate_timeout("qwen4-coder", 100000, 8192, cold=False) == 90.0


def test_baseline_matches_variant_names():
    t = lr.LatencyTracker(None)
    assert t.rate("inkling-2-mini-uncensored", "decode_tps") == lr.BASELINES["inkling-2-mini"]["decode_tps"]
    assert t.rate("nothing", "decode_tps") is None


def test_ewma_moves_toward_samples_and_clamps():
    t = lr.LatencyTracker(None, alpha=0.5)
    base = lr.BASELINES["qwen4-35b-iq2"]["decode_tps"]
    t.observe("qwen4-35b-iq2", decode_tps=base / 2)
    assert t.rate("qwen4-35b-iq2", "decode_tps") == pytest.approx(base * 0.75)
    t.observe("qwen4-35b-iq2", decode_tps=base * 100)
    assert t.rate("qwen4-35b-iq2", "decode_tps") <= base * 2
    t.observe("new-model", prefill_tps=500)
    assert t.rate("new-model", "prefill_tps") == 500


def test_slower_observations_lengthen_timeouts():
    t = lr.LatencyTracker(None, alpha=1.0)
    before = lr.estimate_timeout("qwen4-35b-iq2", 40000, 4096, cold=False, tracker=t)
    t.observe("qwen4-35b-iq2", prefill_tps=300, decode_tps=20)
    assert lr.estimate_timeout("qwen4-35b-iq2", 40000, 4096, cold=False, tracker=t) > before


def test_observe_timings_thresholds():
    t = lr.LatencyTracker(None, alpha=1.0)
    t.observe_timings("m", {"prompt_n": 40, "prompt_per_second": 99, "predicted_n": 8, "predicted_per_second": 5})
    assert t.snapshot() == {}
    t.observe_timings(
        "m",
        {"prompt_n": 4000, "prompt_per_second": 1400, "predicted_n": 64, "predicted_per_second": 70,
         "prompt_ms": 2800, "predicted_ms": 900},
        wall_sec=15.0,
        cold=True,
    )
    snap = t.snapshot()["m"]
    assert snap["prefill_tps"] == 1400
    assert snap["decode_tps"] == 70
    assert snap["swap_sec"] == pytest.approx(11.3)


def test_tracker_persists_roundtrip(tmp_path):
    path = tmp_path / "state" / "llm.json"
    t = lr.LatencyTracker(path, alpha=1.0)
    t.observe("qwen4-coder", decode_tps=25, swap_sec=20)
    t.flush()
    data = json.loads(path.read_text())
    assert data["models"]["qwen4-coder"]["swap_sec"] == 20
    again = lr.LatencyTracker(path)
    assert again.rate("qwen4-coder", "decode_tps") == 25


def test_tracker_tolerates_missing_or_unwritable_state_dir(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    t = lr.LatencyTracker(blocker / "data" / "llm.json", alpha=1.0)
    assert t.snapshot() == {}
    t.observe("qwen4-coder", decode_tps=25)
    t.flush()
    assert t.rate("qwen4-coder", "decode_tps") == 25
    assert blocker.read_text() == "x"


def test_tracker_ignores_corrupt_state(tmp_path):
    path = tmp_path / "llm.json"
    path.write_text("{not json")
    assert lr.LatencyTracker(path).snapshot() == {}


def test_adaptive_swap_wait():
    assert lr.adaptive_swap_wait("qwen4-35b-iq2", 0) == 0
    assert lr.adaptive_swap_wait("mystery", 180) == 180
    assert 30 <= lr.adaptive_swap_wait("qwen4-35b-iq2", 180) < 180
    assert lr.adaptive_swap_wait("qwen4-35b-iq2", 20) == 20


class _StatusError(Exception):
    def __init__(self, status, msg="boom"):
        super().__init__(msg)
        self.status_code = status


@pytest.mark.parametrize(
    "exc,kind",
    [
        (httpx.ConnectError("refused"), "transport"),
        (httpx.ConnectTimeout("slow connect"), "transport"),
        (httpx.ReadTimeout("no bytes"), "timeout"),
        (httpx.RemoteProtocolError("dropped"), "transport"),
        (urllib.error.URLError(ConnectionRefusedError(61, "refused")), "transport"),
        (urllib.error.URLError(TimeoutError("timed out")), "timeout"),
        (urllib.error.HTTPError("u", 502, "bad gw", {}, None), "retryable_status"),
        (urllib.error.HTTPError("u", 400, "bad", {}, None), "fatal"),
        (_StatusError(503), "retryable_status"),
        (_StatusError(500), "fatal"),
        (_StatusError(503, "request exceeds the available context size"), "fatal"),
        (_StatusError(400, "context length exceeded"), "fatal"),
        (ValueError("x"), "fatal"),
    ],
)
def test_classify_error(exc, kind):
    assert lr.classify_error(exc) == kind


def test_classify_follows_cause_chain():
    try:
        try:
            raise httpx.ConnectError("refused")
        except httpx.ConnectError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert lr.classify_error(outer) == "transport"


def test_policy_delay_bounds_and_retry_after():
    pol = lr.RetryPolicy(max_retries=2, backoff_base=1.0, backoff_max=4.0, rng=random.Random(3))
    for attempt in range(5):
        d = pol.delay(attempt)
        cap = min(4.0, 2**attempt)
        assert cap / 2 <= d <= cap
    assert pol.delay(0, retry_after=2.5) == 2.5
    assert pol.delay(0, retry_after=99) == 4.0


def test_policy_retries_transport_then_raises():
    calls = []

    def fn():
        calls.append(1)
        raise httpx.ConnectError("down")

    with pytest.raises(httpx.ConnectError):
        _policy(2).run(fn, sleep=lambda s: None)
    assert len(calls) == 3


def test_policy_never_retries_fatal_and_limits_timeouts():
    calls = []

    def bad():
        calls.append(1)
        raise _StatusError(400)

    with pytest.raises(_StatusError):
        _policy(2).run(bad, sleep=lambda s: None)
    assert len(calls) == 1

    calls.clear()

    def slow():
        calls.append(1)
        raise httpx.ReadTimeout("t")

    with pytest.raises(httpx.ReadTimeout):
        _policy(3).run(slow, sleep=lambda s: None)
    assert len(calls) == 2


def test_policy_recovers_after_503():
    seq = [_StatusError(503), "ok"]

    def fn():
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    assert _policy().run(fn, sleep=lambda s: None) == "ok"


def test_with_failover_switches_base_on_transport():
    seen = []

    def call(base):
        seen.append(base)
        if base == BASE:
            raise httpx.ConnectError("down")
        return "fallback-ok"

    with patch.object(lr, "failover_api_base", return_value=FALLBACK) as fo:
        out = lr.with_failover(call, policy=_policy(1), base=BASE, sleep=lambda s: None)
    assert out == "fallback-ok"
    assert seen == [BASE, BASE, FALLBACK]
    fo.assert_called_once_with(BASE)


def test_with_failover_skips_non_transport(monkeypatch):
    def call(base):
        raise _StatusError(503)

    with patch.object(lr, "failover_api_base") as fo, pytest.raises(_StatusError):
        lr.with_failover(call, policy=_policy(1), base=BASE, sleep=lambda s: None)
    fo.assert_not_called()

    monkeypatch.setenv("LLM_FAILOVER", "0")

    def down(base):
        raise httpx.ConnectError("x")

    with patch.object(lr, "failover_api_base") as fo, pytest.raises(httpx.ConnectError):
        lr.with_failover(down, policy=_policy(0), base=BASE, sleep=lambda s: None)
    fo.assert_not_called()


def _transport(handler, **kw):
    kw.setdefault("policy", _policy())
    kw.setdefault("cold_probe", lambda model, base: False)
    return lr.ResilientTransport(httpx.MockTransport(handler), sleep=lambda s: None, **kw)


def test_transport_retries_503_then_succeeds():
    codes = [503, 200]
    seen = []

    def handler(request):
        seen.append(request.extensions.get("timeout"))
        return httpx.Response(codes.pop(0), json={"ok": True})

    with httpx.Client(transport=_transport(handler)) as client:
        resp = client.send(_chat_request())
    assert resp.status_code == 200
    assert len(seen) == 2
    assert seen[0]["read"] == 60.0
    assert seen[0]["connect"] == 10.0


def test_transport_does_not_retry_400_or_overflow_503():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(400, json={"error": "bad"})
        return httpx.Response(503, json={"error": {"message": "the request exceeds the available context size"}})

    with httpx.Client(transport=_transport(handler)) as client:
        assert client.send(_chat_request()).status_code == 400
        resp = client.send(_chat_request())
    assert resp.status_code == 503
    assert "context" in resp.text
    assert len(calls) == 2


def test_transport_timeout_retry_escalates_to_cold():
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        if len(seen) == 1:
            raise httpx.ReadTimeout("nothing yet", request=request)
        return httpx.Response(200, json={})

    with httpx.Client(transport=_transport(handler)) as client:
        assert client.send(_chat_request()).status_code == 200
    assert seen[0] == 60.0
    assert seen[1] >= 300.0


def test_transport_cold_probe_extends_timeout():
    seen = []

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    with httpx.Client(transport=_transport(handler, cold_probe=lambda m, b: True)) as client:
        client.send(_chat_request())
    assert seen[0] >= 300.0


def test_transport_leaves_non_chat_requests_alone():
    seen = []

    def handler(request):
        seen.append(request.extensions.get("timeout"))
        return httpx.Response(200, json={"data": []})

    with httpx.Client(transport=_transport(handler), timeout=7.0) as client:
        client.get(f"{BASE}/models")
    assert seen[0]["read"] == 7.0


def test_transport_failover_rewrites_base_after_exhausted_retries():
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "primary.test":
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json={})

    transport = _transport(handler, policy=_policy(1), failover=lambda failed: FALLBACK)
    with httpx.Client(transport=transport) as client:
        assert client.send(_chat_request()).status_code == 200
        client.send(_chat_request())
    assert hosts == ["primary.test", "primary.test", "fallback.test", "fallback.test"]


def test_transport_failover_expires_with_probe_ttl(monkeypatch):
    hosts = []
    primary_up = {"v": False}

    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "primary.test" and not primary_up["v"]:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json={})

    monkeypatch.setenv("OMLX_API_PROBE_TTL_SEC", "1")
    transport = _transport(handler, policy=_policy(0), failover=lambda failed: FALLBACK)
    with httpx.Client(transport=transport) as client:
        client.send(_chat_request())
        primary_up["v"] = True
        transport._core._rewrite = (BASE, FALLBACK, time.monotonic() - 5)
        client.send(_chat_request())
    assert hosts == ["primary.test", "fallback.test", "primary.test"]


def test_policy_from_env_overrides(monkeypatch):
    monkeypatch.setenv("LLM_RETRY_MAX", "4")
    pol = lr.RetryPolicy.from_env(timeout_retries=0)
    assert pol.max_retries == 4
    assert pol.should_retry("timeout", 0, 0) is False
    assert pol.should_retry("transport", 0, 0) is True


def test_shared_http_clients_is_singleton(monkeypatch):
    monkeypatch.setattr(lr, "_SHARED_CLIENTS", None)
    a = lr.shared_http_clients()
    assert lr.shared_http_clients() is a
    a[0].close()
    monkeypatch.setattr(lr, "_SHARED_CLIENTS", None)


def test_transport_records_server_timings(_isolated):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "model": "qwen4-coder",
                "timings": {"prompt_n": 5000, "prompt_per_second": 900.0, "predicted_n": 100,
                            "predicted_per_second": 30.0, "prompt_ms": 5500, "predicted_ms": 3300},
            },
        )

    with httpx.Client(transport=_transport(handler)) as client:
        resp = client.send(_chat_request("qwen4-coder"))
    assert resp.json()["model"] == "qwen4-coder"
    snap = _isolated.snapshot()["qwen4-coder"]
    assert snap["prefill_tps"] < lr.BASELINES["qwen4-coder"]["prefill_tps"]
    assert "swap_sec" not in snap


def test_transport_skips_body_for_streams(_isolated):
    def handler(request):
        return httpx.Response(200, content=b'data: {"timings": {"prompt_n": 9999}}\n\n')

    with httpx.Client(transport=_transport(handler)) as client:
        client.send(_chat_request(stream=True))
    assert _isolated.snapshot() == {}


def test_async_transport_retries_503():
    codes = [502, 200]

    def handler(request):
        return httpx.Response(codes.pop(0), json={})

    transport = lr.AsyncResilientTransport(
        httpx.MockTransport(handler), policy=_policy(), cold_probe=lambda m, b: False
    )

    async def run():
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.send(_chat_request())

    assert asyncio.run(run()).status_code == 200


def test_build_http_clients():
    sync_client, async_client = lr.build_http_clients(90)
    try:
        assert sync_client.timeout.read == 90
        assert sync_client.timeout.connect == 10
    finally:
        sync_client.close()
        asyncio.run(async_client.aclose())


def test_is_cold_uses_running_cache():
    from infrastructure import local_llm

    with patch.object(local_llm, "fetch_running_models", return_value={"ok": True, "ready": ["qwen4-35b-iq2"]}) as f:
        assert lr.is_cold("qwen4-35b-iq2") is False
        assert lr.is_cold("qwen4-35b-iq2") is False
        f.assert_called_once()
    lr.forget_running()
    with patch.object(local_llm, "fetch_running_models", side_effect=OSError("down")):
        assert lr.is_cold("qwen4-35b-iq2") is True
    lr.note_running(["qwen4-35b-iq2"])
    assert lr.is_cold("qwen4-coder") is True
    lr.note_running([], ok=False)
    assert lr.is_cold("qwen4-35b-iq2") is True


def test_fetch_running_models_notes_ready(monkeypatch):
    from infrastructure import local_llm

    monkeypatch.setattr(local_llm, "fetch_running_models", _real_fetch_running_models)
    with patch.object(local_llm, "_get_on_root", return_value={"ok": True, "data": {"running": [
        {"model": "qwen4-coder", "state": "ready"}, {"model": "qwen4-35b-iq2", "state": "starting"}]}}):
        snap = local_llm.fetch_running_models(base_url=BASE)
    assert snap["ready"] == ["qwen4-coder"]
    assert lr.is_cold("qwen4-coder") is False
    assert lr.is_cold("qwen4-35b-iq2") is True


def _swap_env(monkeypatch, *, running, warm, budget):
    from infrastructure import local_llm

    warm_calls = []

    def fake_warm(model, **kw):
        warm_calls.append(kw["timeout"])
        return warm.pop(0) if len(warm) > 1 else warm[0]

    monkeypatch.setattr(local_llm, "_warmup_chat_completion", fake_warm)
    monkeypatch.setattr(local_llm, "fetch_running_models", running)
    monkeypatch.setattr(local_llm, "swap_unload_model", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(lr, "adaptive_swap_wait", lambda model, req: budget)
    monkeypatch.setattr(lr.RetryPolicy, "from_env", classmethod(lambda cls: _policy(2)))
    return local_llm, warm_calls


def test_prepare_swap_records_duration_when_ready(monkeypatch, _isolated):
    states = iter([{"ok": True, "ready": ["comfy-video"], "ids": ["comfy-video"]}])

    def running(**kw):
        return next(states, {"ok": True, "ready": ["qwen4-35b-iq2"], "ids": ["qwen4-35b-iq2"]})

    local_llm, warm_calls = _swap_env(monkeypatch, running=running, warm=[{"ok": True}], budget=5.0)
    out = local_llm.prepare_swap_for_model("qwen4-35b-iq2", base_url=BASE, wait_ready_sec=180.0)
    assert out["ready_after"] is True
    assert out["wait_budget_sec"] == 5.0
    assert warm_calls[0] > 170
    assert "swap_sec" in _isolated.snapshot()["qwen4-35b-iq2"]


def test_prepare_swap_retries_retryable_warmup(monkeypatch):
    states = iter([{"ok": True, "ready": [], "ids": []}])

    def running(**kw):
        return next(states, {"ok": True, "ready": ["qwen4-coder"], "ids": ["qwen4-coder"]})

    warm = [{"ok": False, "retryable": True, "error": "HTTP 502"}, {"ok": True}]
    local_llm, warm_calls = _swap_env(monkeypatch, running=running, warm=warm, budget=5.0)
    out = local_llm.prepare_swap_for_model("qwen4-coder", base_url=BASE, wait_ready_sec=10.0)
    assert len(warm_calls) == 2
    assert out["warmup"]["ok"] is True
    assert out["ready_after"] is True


def test_prepare_swap_gives_up_at_soft_budget_when_not_loading(monkeypatch):
    def running(**kw):
        return {"ok": True, "ready": [], "ids": []}

    warm = [{"ok": False, "retryable": False, "error": "HTTP 404"}]
    local_llm, _ = _swap_env(monkeypatch, running=running, warm=warm, budget=0.3)
    t0 = time.monotonic()
    out = local_llm.prepare_swap_for_model("qwen4-coder", base_url=BASE, wait_ready_sec=5.0)
    assert time.monotonic() - t0 < 2.0
    assert out["ok"] is False
    assert out["ready_after"] is False


def test_prepare_swap_keeps_waiting_while_loading(monkeypatch):
    def running(**kw):
        return {"ok": True, "ready": [], "ids": ["qwen4-coder"]}

    local_llm, _ = _swap_env(monkeypatch, running=running, warm=[{"ok": True}], budget=0.2)
    t0 = time.monotonic()
    out = local_llm.prepare_swap_for_model("qwen4-coder", base_url=BASE, wait_ready_sec=1.2)
    assert time.monotonic() - t0 >= 1.1
    assert out["ready_after"] is False
    assert out["ok"] is True


def test_warmup_marks_retryable(monkeypatch):
    from infrastructure import local_llm

    def boom(*a, **k):
        raise urllib.error.HTTPError("u", 503, "loading", {}, None)

    monkeypatch.setattr(local_llm.urllib.request, "urlopen", boom)
    out = local_llm._warmup_chat_completion("qwen4-coder", base_url=BASE, timeout=1.0)
    assert out["ok"] is False and out["retryable"] is True

    def bad(*a, **k):
        raise urllib.error.HTTPError("u", 400, "bad", {}, None)

    monkeypatch.setattr(local_llm.urllib.request, "urlopen", bad)
    assert local_llm._warmup_chat_completion("qwen4-coder", base_url=BASE, timeout=1.0)["retryable"] is False


def test_config_failover_api_base(monkeypatch):
    import config

    monkeypatch.setenv("OMLX_BASE_URL", BASE)
    monkeypatch.setenv("OMLX_BASE_URL_FALLBACK", FALLBACK)
    monkeypatch.delenv("OMLX_API_BASE_FORCE", raising=False)
    monkeypatch.delenv("LLM_API_BASE_FORCE", raising=False)
    probed = []

    def probe(base, timeout=None):
        probed.append(base)
        return base == FALLBACK

    monkeypatch.setattr(config, "probe_api_base", probe)
    try:
        assert config.failover_api_base(BASE) == FALLBACK
        assert probed == [FALLBACK]
        assert config.api_base_meta()["source"] == "failover"
        assert config.api_base() == FALLBACK
        monkeypatch.setattr(config, "probe_api_base", lambda base, timeout=None: False)
        assert config.failover_api_base(FALLBACK) == FALLBACK
    finally:
        config.invalidate_api_base_cache()
