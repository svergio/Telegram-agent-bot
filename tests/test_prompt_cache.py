from __future__ import annotations

from langchain_core.messages import AIMessage
from langchain_core.messages.ai import InputTokenDetails, UsageMetadata

from infrastructure.local_llm import (
    build_prompt_cache_key,
    extract_prompt_cache_stats,
    openai_client_kwargs,
)


def test_build_prompt_cache_key_stable():
    a = build_prompt_cache_key(42, 4, chat_max=True, model="qwen4-35b-uncensored", prefix="adamat")
    b = build_prompt_cache_key(42, 4, chat_max=True, model="qwen4-35b-uncensored", prefix="adamat")
    assert a == b
    assert a == "adamat:42:m4:max:qwen4-35b-uncensored"
    n = build_prompt_cache_key(42, 4, chat_max=False, model="qwen4-35b-iq2", prefix="adamat")
    assert n == "adamat:42:m4:n:qwen4-35b-iq2"


def test_openai_client_kwargs_cache_prompt_and_key(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "1")
    kw = openai_client_kwargs(
        base_url="http://127.0.0.1:9/v1",
        api_key_override="test",
        prompt_cache_key="adamat:1:m4:n:x",
        enable_prompt_cache=True,
    )
    body = kw.get("extra_body") or {}
    assert body.get("cache_prompt") is True
    assert (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False
    assert (kw.get("model_kwargs") or {}).get("prompt_cache_key") == "adamat:1:m4:n:x"


def test_openai_client_kwargs_cache_disabled(monkeypatch):
    monkeypatch.setenv("PROMPT_CACHE_ENABLED", "0")
    kw = openai_client_kwargs(
        base_url="http://127.0.0.1:9/v1",
        api_key_override="test",
        prompt_cache_key="adamat:1:m4:n:x",
        enable_prompt_cache=False,
    )
    body = kw.get("extra_body") or {}
    assert "cache_prompt" not in body
    assert "prompt_cache_key" not in (kw.get("model_kwargs") or {})


def test_extract_prompt_cache_stats_from_usage_metadata():
    um = UsageMetadata(
        input_tokens=2000,
        output_tokens=50,
        total_tokens=2050,
        input_token_details=InputTokenDetails(cache_read=1800),
    )
    msg = AIMessage(content="ok", usage_metadata=um)
    stats = extract_prompt_cache_stats(msg)
    assert stats["cached_tokens"] == 1800
    assert stats["prompt_tokens"] == 2000
    assert stats["completion_tokens"] == 50


def test_make_chat_openai_receives_prompt_cache_key(monkeypatch):
    captured: dict = {}

    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(
        "langchain_openai.ChatOpenAI",
        FakeChatOpenAI,
    )
    from infrastructure.local_llm import make_chat_openai

    make_chat_openai(
        "qwen-test",
        prompt_cache_key="adamat:9:m4:max:qwen-test",
        enable_prompt_cache=True,
        base_url="http://127.0.0.1:9/v1",
        api_key_override="k",
    )
    assert captured.get("model") == "qwen-test"
    assert (captured.get("extra_body") or {}).get("cache_prompt") is True
    assert (captured.get("model_kwargs") or {}).get("prompt_cache_key") == (
        "adamat:9:m4:max:qwen-test"
    )
