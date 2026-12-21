from __future__ import annotations

import json
import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

from infrastructure import local_llm
from infrastructure.local_llm import (
    make_chat_openai,
    normalize_reasoning_effort,
    openai_client_kwargs,
    resolve_model_profile,
    strip_think,
)


@pytest.fixture
def captured_chat(monkeypatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr("langchain_openai.ChatOpenAI", FakeChatOpenAI)
    return captured


@pytest.mark.parametrize(
    ("model", "kwargs", "thinking", "effort"),
    [
        ("qwen4-coder", {}, False, "off"),
        ("qwen4-iq4", {}, False, "off"),
        ("qwen4-iq4-lora", {}, False, "off"),
        ("qwen4-35b-iq2", {"coding": True}, False, "off"),
        ("qwen4-35b-iq2", {"role": "code"}, False, "off"),
        ("inkling-2-mini", {}, True, "medium"),
        ("inkling-uncensored", {}, True, "medium"),
        ("agent-tools", {}, True, "medium"),
        ("qwen4-35b-iq2", {}, True, "low"),
        ("qwen4-35b-uncensored", {}, True, "low"),
        ("qwen4-35b-iq2", {"utility": True}, False, "off"),
        ("inkling-2-mini", {"utility": True}, False, "none"),
        ("qwen25-vl-7b", {}, False, None),
    ],
)
def test_resolve_model_profile(model, kwargs, thinking, effort) -> None:
    profile = resolve_model_profile(model, **kwargs)
    assert profile["thinking"] is thinking
    assert profile["reasoning_effort"] == effort


def test_profile_temperatures() -> None:
    assert resolve_model_profile("inkling-2-mini")["temperature"] == 1.0
    assert resolve_model_profile("qwen4-35b-uncensored")["temperature"] == 1.0
    assert "temperature" not in resolve_model_profile("qwen4-35b-iq2")
    assert "temperature" not in resolve_model_profile("qwen4-coder")


def test_chat_thinking_kill_switch(monkeypatch) -> None:
    monkeypatch.setenv("BOT_CHAT_THINKING", "0")
    profile = resolve_model_profile("qwen4-35b-iq2")
    assert profile == {"thinking": False, "reasoning_effort": "off", "effort": "off"}
    assert resolve_model_profile("inkling-2-mini")["reasoning_effort"] == "medium"


def test_effort_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("BOT_CHAT_REASONING_EFFORT", "high")
    monkeypatch.setenv("BOT_CODER_REASONING_EFFORT", "low")
    monkeypatch.setenv("BOT_INKLING_REASONING_EFFORT", "bogus")
    assert resolve_model_profile("qwen4-35b-iq2")["reasoning_effort"] == "high"
    assert resolve_model_profile("qwen4-coder") == {
        "thinking": True,
        "reasoning_effort": "low",
        "effort": "low",
    }
    assert resolve_model_profile("inkling-2-mini")["reasoning_effort"] == "medium"


def test_normalize_reasoning_effort_per_template() -> None:
    assert normalize_reasoning_effort("qwen4-35b-iq2", "medium") == "low"
    assert normalize_reasoning_effort("qwen4-coder", "none") == "off"
    assert normalize_reasoning_effort("qwen4-coder", "max") == "xhigh"
    assert normalize_reasoning_effort("inkling-2-mini", "off") == "none"
    assert normalize_reasoning_effort("inkling-2-mini", "xhigh") == "max"
    assert normalize_reasoning_effort("qwen25-vl-7b", "medium") is None
    assert normalize_reasoning_effort("qwen4-35b-iq2", None) is None


def test_openai_client_kwargs_sends_reasoning_effort_twice() -> None:
    kw = openai_client_kwargs(
        base_url="http://127.0.0.1:9/v1",
        api_key_override="k",
        thinking=True,
        reasoning_effort="medium",
    )
    body = kw["extra_body"]
    assert body["reasoning_effort"] == "medium"
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "medium"}


def test_coder_off_not_overridden_by_caller_template() -> None:
    kw = openai_client_kwargs(
        base_url="http://127.0.0.1:9/v1",
        api_key_override="k",
        thinking=False,
        reasoning_effort="off",
        extra_body={"chat_template_kwargs": {"enable_thinking": True}},
    )
    tpl = kw["extra_body"]["chat_template_kwargs"]
    assert tpl["enable_thinking"] is False
    assert tpl["reasoning_effort"] == "off"


def test_no_effort_keeps_legacy_body() -> None:
    kw = openai_client_kwargs(base_url="http://127.0.0.1:9/v1", api_key_override="k")
    assert "reasoning_effort" not in kw["extra_body"]
    assert kw["extra_body"]["chat_template_kwargs"] == {"enable_thinking": False}


def test_make_chat_openai_profiles_reach_request_body(captured_chat) -> None:
    for model, wire, thinking in (
        ("qwen4-coder", "off", False),
        ("inkling-2-mini", "medium", True),
        ("qwen4-35b-iq2", "low", True),
    ):
        captured_chat.clear()
        profile = resolve_model_profile(model)
        make_chat_openai(
            model,
            thinking=profile["thinking"],
            reasoning_effort=profile["reasoning_effort"],
            prompt_cache_key="adamat:1:m4:n:x",
            enable_prompt_cache=True,
            base_url="http://127.0.0.1:9/v1",
            api_key_override="k",
        )
        body = captured_chat["extra_body"]
        assert body["reasoning_effort"] == wire
        assert body["chat_template_kwargs"]["reasoning_effort"] == wire
        assert body["chat_template_kwargs"]["enable_thinking"] is thinking
        assert body["cache_prompt"] is True
        assert captured_chat["model_kwargs"]["prompt_cache_key"] == "adamat:1:m4:n:x"


def test_make_chat_openai_maps_logical_effort(captured_chat) -> None:
    make_chat_openai("qwen4-35b-iq2", reasoning_effort="medium", base_url="http://127.0.0.1:9/v1")
    tpl = captured_chat["extra_body"]["chat_template_kwargs"]
    assert tpl == {"enable_thinking": True, "reasoning_effort": "low"}
    captured_chat.clear()
    make_chat_openai("qwen25-vl-7b", reasoning_effort="medium", base_url="http://127.0.0.1:9/v1")
    assert "reasoning_effort" not in captured_chat["extra_body"]


def test_harness_resolve_llm_uses_profile(monkeypatch) -> None:
    from infrastructure import agent_harness

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(local_llm, "make_chat_openai", lambda model, **kw: calls.append({"model": model, **kw}))
    agent_harness._resolve_llm(None, model="qwen4-coder", max_tokens=100)
    agent_harness._resolve_llm(None, model="qwen4-35b-iq2", max_tokens=100, coding=True)
    agent_harness._resolve_llm(None, model="qwen4-35b-iq2", max_tokens=100)
    agent_harness._resolve_llm(None, model="inkling-2-mini", max_tokens=100)
    assert [(c["thinking"], c["reasoning_effort"]) for c in calls] == [
        (False, "off"),
        (False, "off"),
        (True, "low"),
        (True, "medium"),
    ]
    assert calls[0]["temperature"] == 0.2
    assert calls[3]["temperature"] == 1.0


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("<think>plan</think>Ответ", "Ответ"),
        ("Ответ <think>a</think> тут", "Ответ  тут"),
        ("reasoning only</think>Ответ", "Ответ"),
        ("<think>truncated reasoning", ""),
        ("plain", "plain"),
    ],
)
def test_strip_think(raw, clean) -> None:
    assert strip_think(raw) == clean


def test_harness_extract_message_text_strips_think() -> None:
    from langchain_core.messages import AIMessage

    from infrastructure.agent_harness import extract_message_text

    assert extract_message_text(AIMessage(content="<think>x</think>Привет")) == "Привет"
    assert extract_message_text(AIMessage(content="<think>never closed")) == ""


def test_local_extract_does_not_fall_back_to_reasoning_after_think_only() -> None:
    from langchain_core.messages import AIMessage

    msg = AIMessage(content="<think>secret plan", additional_kwargs={"reasoning_content": "secret plan"})
    assert local_llm.extract_message_text(msg) == ""


def test_slot_context_limits(monkeypatch) -> None:
    from config import coder_context_limit
    from config.llm import llm_parallel_slots, llm_slot_context_limit
    from infrastructure.context_compress import headroom_model_limit

    monkeypatch.delenv("BOT_CODER_CONTEXT_LIMIT", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_HEADROOM_MODEL_LIMIT", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_HEADROOM_MODEL_LIMIT_MAX", raising=False)
    assert llm_parallel_slots() == 3
    assert llm_slot_context_limit() == 64_000
    assert coder_context_limit() == 64_000
    assert headroom_model_limit() == 56_000
    assert headroom_model_limit(chat_max=True) == 64_000

    monkeypatch.setenv("TELEGRAM_BOT_HEADROOM_MODEL_LIMIT", "100000")
    monkeypatch.setenv("TELEGRAM_BOT_HEADROOM_MODEL_LIMIT_MAX", "200000")
    assert headroom_model_limit() == 64_000
    assert headroom_model_limit(chat_max=True) == 64_000


@pytest.mark.parametrize("input_tokens", [500, 20_000, 50_000, 57_000, 70_000])
def test_dynamic_output_never_exceeds_slot(input_tokens) -> None:
    from infrastructure.context_compress import compute_dynamic_output_limit

    out = compute_dynamic_output_limit(32_000, input_tokens=input_tokens, context_limit=200_000)
    assert 1 <= out <= 32_768
    if input_tokens < 57_000:
        assert out + int(input_tokens * 1.10) <= 64_000


def test_dynamic_output_keeps_floor_when_room() -> None:
    from infrastructure.context_compress import compute_dynamic_output_limit

    assert compute_dynamic_output_limit(200, input_tokens=1_000, context_limit=56_000) == 1024
    assert compute_dynamic_output_limit(4096, input_tokens=1_000, context_limit=56_000) == 4096


def test_summary_call_uses_utility_profile(monkeypatch) -> None:
    from infrastructure import context_compress

    seen: dict[str, Any] = {}

    class FakeLLM:
        def invoke(self, _msgs):
            seen["inflight"] = local_llm.inflight_models()

            class R:
                content = "<think>hmm</think>- цель: тест"
                additional_kwargs: dict = {}
                response_metadata: dict = {}

            return R()

    def fake_make(model, **kw):
        seen.update(model=model, **kw)
        return FakeLLM()

    monkeypatch.setattr(local_llm, "make_chat_openai", fake_make)
    msgs = [{"role": "user", "content": "x" * 300}, {"role": "assistant", "content": "y" * 300}]
    out = context_compress.llm_summarize_messages(msgs, model="qwen4-35b-iq2")
    assert out == "- цель: тест"
    assert seen["thinking"] is False
    assert seen["reasoning_effort"] == "off"
    assert seen["inflight"] == {"qwen4-35b-iq2": 1}


def test_track_inflight_counts_and_gate() -> None:
    assert local_llm.inflight_models() == {}
    with local_llm.track_inflight("qwen4-35b-iq2"):
        with local_llm.track_inflight("qwen4-35b-iq2"):
            assert local_llm.inflight_models() == {"qwen4-35b-iq2": 2}
            assert local_llm.other_models_inflight("nemotron-decision") is True
            assert local_llm.other_models_inflight("qwen4-35b-iq2") is False
    assert local_llm.inflight_models() == {}
    assert local_llm.other_models_inflight("nemotron-decision") is False


def test_wait_other_models_idle() -> None:
    release = threading.Event()

    def hold() -> None:
        with local_llm.track_inflight("qwen4-coder"):
            release.wait(2)

    t = threading.Thread(target=hold)
    t.start()
    time.sleep(0.05)
    assert local_llm.wait_other_models_idle("nemotron-decision", timeout=0.1, poll=0.02) is False
    release.set()
    assert local_llm.wait_other_models_idle("nemotron-decision", timeout=2, poll=0.02) is True
    t.join(2)


def test_inflight_middleware_wraps_model_call() -> None:
    from infrastructure.agent_harness import InflightMiddleware

    mw = InflightMiddleware(model_name="inkling-2-mini")
    seen: list[dict[str, int]] = []
    mw.wrap_model_call(object(), lambda _req: seen.append(local_llm.inflight_models()) or "resp")
    assert seen == [{"inkling-2-mini": 1}]
    assert local_llm.inflight_models() == {}


def test_decision_warmup_uses_systemone(monkeypatch) -> None:
    urls: list[str] = []
    bodies: list[dict[str, Any]] = []

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return None

        def read(self, *_a):
            return b"{}"

    def fake_urlopen(req, timeout=None, context=None):
        urls.append(req.full_url)
        bodies.append(json.loads(req.data.decode()))
        return FakeResp()

    monkeypatch.setenv("JEV_MODEL", "openjev-2")
    with patch.object(local_llm.urllib.request, "urlopen", side_effect=fake_urlopen):
        assert local_llm._warmup_chat_completion("nemotron-decision", base_url="http://h:9292/v1")["ok"]
        assert local_llm._warmup_chat_completion("qwen4-coder", base_url="http://h:9292/v1")["ok"]
    assert urls == ["http://h:9292/v1/systemone", "http://h:9292/v1/chat/completions"]
    assert set(bodies[0]) == {"model", "state", "questions"}


def test_subagent_parallel_cap(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "8")
    assert ts.subagent_parallel_cap(chat_max=True) == 2
    assert ts.subagent_parallel_cap(chat_max=False) == 1
    monkeypatch.setenv("LLM_PARALLEL_SLOTS", "1")
    assert ts.subagent_parallel_cap(chat_max=True) == 1
    monkeypatch.setenv("LLM_PARALLEL_SLOTS", "6")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "2")
    assert ts.subagent_parallel_cap(chat_max=True) == 2


def test_subagent_semaphore_respects_slot_cap(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "8")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "4")
    active = 0
    max_active = 0
    lock = threading.Lock()

    def fake_loop(**_kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return {"ok": True, "answer": "ok", "trace": [], "media_attachments": []}

    with patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=fake_loop):
        threads = [
            threading.Thread(target=ts.run_subagent, args=("research", "find"), kwargs={"user_id": 1, "chat_max": True})
            for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
    ts.reset_subagent_semaphore_for_tests()
    assert max_active == 2


def test_code_subagent_runs_without_thinking_on_slot(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_CODER_MODEL_MAX", "qwen4-coder")
    monkeypatch.setenv("BOT_CODER_CONTEXT_LIMIT", "200000")
    seen: list[dict[str, Any]] = []

    def fake_loop(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return {"ok": True, "answer": "ok", "trace": [], "media_attachments": []}

    with (
        patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=fake_loop),
        patch.object(local_llm, "prepare_swap_for_model", return_value={"ok": True}),
    ):
        ts.run_subagent("code", "build etl", user_id=1, chat_max=True)
        ts.run_subagent("research", "find", user_id=1, chat_max=True)
    assert seen[0]["coding"] is True and seen[0]["role"] == "code"
    assert seen[0]["context_limit"] == 64_000
    assert seen[1]["coding"] is False and seen[1]["role"] == "research"


def test_code_role_prompt_mentions_slot_budget() -> None:
    from infrastructure.tools_subagent import _ROLE_SYSTEM, build_subagent_tools

    code = _ROLE_SYSTEM["code"]
    assert "brief think" not in code
    assert "64k" in code
    assert "200k" not in code
    assert "generate_gif" in code
    assert "NEVER generate_image_qwen (static png/webp only, not GIF)" in code
    doc = build_subagent_tools(user_id=1)[0].description
    assert "200k" not in doc
    assert "3 parallel slots" in doc
