from __future__ import annotations

import io
import json
import threading
import time
import urllib.error
from typing import Any

import pytest

from infrastructure import jev_client

LIVE_RESPONSE = {
    "model": "/mnt/g/hf-gguf/swap-catalog/Nemotron-3.5-Decision-8B/NVIDIA-Nemotron-3.5-Decision-8B-Q6_K.gguf",
    "answers": {
        "intent": {
            "type": "choice",
            "choice": "reminder",
            "probabilities": {"reminder": 0.998, "web_fact": 0.0004, "general": 0.0013},
            "confidence": 0.997,
        },
        "rel": {
            "type": "score",
            "score": 2.92,
            "legend": {"0": "unclear", "1": "vague", "2": "mostly clear", "3": "fully clear"},
            "probabilities": {"0": 0.003, "1": 0.001, "2": 0.067, "3": 0.93},
            "confidence": 0.92,
        },
        "ok": {"type": "noul", "noul": 0.92},
    },
    "usage": {"input_tokens": 462, "output_tokens": 0},
}


class FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def read(self):
        return self._raw


@pytest.fixture
def systemone(monkeypatch):
    monkeypatch.setenv("JEV_MODE", "systemone")
    monkeypatch.setenv("JEV_MODEL", "nemotron-decision")
    monkeypatch.setenv("JEV_API_KEY", "sk-test")
    monkeypatch.setenv("JEV_BASE_URL", "")
    monkeypatch.setenv("JEV_CHAT_BASE_URL", "http://mainwl:9292/v1")
    monkeypatch.setattr(jev_client, "jev_enabled", lambda: True)
    calls: list[dict[str, Any]] = []
    responses: list[Any] = []

    def fake_urlopen(req, timeout=None):
        calls.append(
            {
                "url": req.full_url,
                "body": json.loads(req.data.decode()),
                "auth": req.get_header("Authorization"),
            }
        )
        nxt = responses.pop(0) if responses else LIVE_RESPONSE
        if isinstance(nxt, Exception):
            raise nxt
        return FakeResp(nxt)

    monkeypatch.setattr(jev_client.urllib.request, "urlopen", fake_urlopen)
    return calls, responses


QUESTIONS = {
    "intent": {
        "type": "choice",
        "instructions": "Primary domain intent:",
        "criteria": {"reminder": "Schedule", "web_fact": "Web", "general": "General"},
    },
    "rel": {"type": "score", "instructions": "How clear?", "criteria": ["unclear", "vague", "mostly clear", "fully clear"]},
    "ok": {"type": "noul", "instructions": "Reminder?", "criteria": {"true": "yes", "false": "no"}},
}


def test_ask_many_batches_one_systemone_post(systemone) -> None:
    calls, _ = systemone
    resp = jev_client.ask_many("User: remind me at 18:00", QUESTIONS)
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "http://mainwl:9292/v1/systemone"
    assert call["auth"] == "Bearer sk-test"
    assert call["body"]["model"] == "nemotron-decision"
    assert call["body"]["state"] == "User: remind me at 18:00"
    assert set(call["body"]["questions"]) == {"intent", "rel", "ok"}
    assert resp["mode"] == "systemone"
    assert resp["model"] == "nemotron-decision"
    answers = resp["answers"]
    assert answers["intent"]["choice"] == "reminder"
    assert answers["intent"]["confidence"] == pytest.approx(0.997)
    assert answers["intent"]["probabilities"]["reminder"] == pytest.approx(0.998)
    assert answers["rel"]["score"] == pytest.approx(2.92)
    assert answers["rel"]["legend"]["3"] == "fully clear"
    assert answers["ok"]["noul"] == pytest.approx(0.92)
    assert answers["ok"]["confidence"] == pytest.approx(0.84)
    assert resp["usage"]["input_tokens"] == 462


def test_choice_score_noul_wrappers_keep_shapes(systemone) -> None:
    out = jev_client.choice("s", "intent", "x", {"reminder": "a", "web_fact": "b", "general": "c"})
    assert out["choice"] == "reminder" and out["probabilities"]
    sc = jev_client.score("s", "rel", "x", ["a", "b", "c", "d"])
    assert sc["score"] == pytest.approx(2.92)
    nl = jev_client.noul("s", "ok", "x")
    assert nl["noul"] == pytest.approx(0.92)


def test_question_normalization_matches_server_schema() -> None:
    q = jev_client.systemone_question
    assert q({"type": "choice", "instructions": "i", "criteria": ["odd", "even"]})["criteria"] == {"0": "odd", "1": "even"}
    assert q({"type": "choice", "instructions": "i"})["criteria"] == {"yes": "Yes", "no": "No"}
    assert q({"type": "weird", "instructions": "i", "criteria": {"a": "A"}})["type"] == "choice"
    assert q({"type": "score", "instructions": "i", "criteria": {"lo": "L", "hi": "H"}})["criteria"] == ["L", "H"]
    assert q({"type": "score", "instructions": "i"})["criteria"] == ["0", "1", "2", "3"]
    assert q({"type": "score", "instructions": "i", "criteria": ["only"]})["criteria"] == ["only", "level 1"]
    assert "criteria" not in q({"type": "noul", "instructions": "i"})
    assert q({"type": "noul", "instructions": ""})["instructions"]


def test_missing_answer_maps_to_none(systemone) -> None:
    _, responses = systemone
    responses.append({"answers": {"intent": {"choice": "general", "confidence": 0.5}}})
    resp = jev_client.ask_many("s", QUESTIONS)
    assert resp["answers"]["intent"]["choice"] == "general"
    assert resp["answers"]["rel"]["score"] is None
    assert resp["answers"]["ok"]["noul"] is None
    assert resp["answers"]["ok"]["error"] == "missing answer"


def test_clip_state_fits_decision_context(systemone) -> None:
    calls, _ = systemone
    state = "HEAD-MARK " + ("слово " * 6000) + " TAIL-MARK"
    jev_client.ask_many(state, QUESTIONS)
    sent = calls[0]["body"]["state"]
    q_chars = len(json.dumps(calls[0]["body"]["questions"], ensure_ascii=False))
    assert len(sent) + q_chars <= (8192 - 512) * 2
    assert sent.startswith("HEAD-MARK")
    assert sent.endswith("TAIL-MARK")
    assert "[state clipped]" in sent


def test_short_state_not_clipped(systemone) -> None:
    calls, _ = systemone
    jev_client.ask_many("short state", QUESTIONS)
    assert calls[0]["body"]["state"] == "short state"


def test_too_large_retries_with_shorter_state(systemone) -> None:
    calls, responses = systemone
    err = urllib.error.HTTPError(
        "http://mainwl:9292/v1/systemone",
        500,
        "server_error",
        {},
        io.BytesIO(b'{"error":{"message":"input (9124 tokens) is too large to process"}}'),
    )
    responses.extend([err, LIVE_RESPONSE])
    resp = jev_client.ask_many("x" * 12_000, QUESTIONS)
    assert len(calls) == 2
    assert len(calls[1]["body"]["state"]) < len(calls[0]["body"]["state"])
    assert resp["answers"]["intent"]["choice"] == "reminder"


def test_http_error_marks_every_question(systemone) -> None:
    _, responses = systemone
    responses.append(
        urllib.error.HTTPError("u", 400, "bad", {}, io.BytesIO(b'{"error":{"message":"criteria must be"}}'))
    )
    resp = jev_client.ask_many("s", QUESTIONS)
    assert "error" in resp
    assert all("error" in a for a in resp["answers"].values())


def test_systemone_calls_are_serialized(systemone, monkeypatch) -> None:
    active = 0
    max_active = 0
    lock = threading.Lock()

    def slow_urlopen(req, timeout=None):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.1)
        with lock:
            active -= 1
        return FakeResp(LIVE_RESPONSE)

    monkeypatch.setattr(jev_client.urllib.request, "urlopen", slow_urlopen)
    threads = [threading.Thread(target=jev_client.ask_many, args=("s", QUESTIONS)) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert max_active == 1


def test_chat_mode_fallback_uses_chat_completions(systemone, monkeypatch) -> None:
    calls, responses = systemone
    monkeypatch.setenv("JEV_MODE", "chat")
    responses.append({"choices": [{"message": {"content": "A"}}]})
    resp = jev_client.ask_many("s", {"intent": QUESTIONS["intent"]})
    assert calls[0]["url"].endswith("/chat/completions")
    assert resp["mode"] == "chat_completions"
    assert resp["answers"]["intent"]["choice"] == "reminder"


def test_explicit_systemone_base_url(systemone, monkeypatch) -> None:
    calls, _ = systemone
    monkeypatch.setenv("JEV_BASE_URL", "https://mainwl.example/v1/systemone")
    jev_client.ask_many("s", QUESTIONS)
    assert calls[0]["url"] == "https://mainwl.example/v1/systemone"


@pytest.mark.parametrize("alias", ["openjev-2", "openjev", "jev", "decision", "nemotron"])
def test_legacy_jev_aliases_map_to_nemotron(monkeypatch, alias) -> None:
    monkeypatch.setenv("JEV_MODEL", alias)
    assert jev_client.jev_model() == "nemotron-decision"


def test_jev_defaults(monkeypatch) -> None:
    from config import jev_model as cfg_jev_model
    from config.llm import jev_context_limit, jev_mode

    monkeypatch.delenv("JEV_MODEL", raising=False)
    monkeypatch.delenv("LOCAL_JEV_MODEL", raising=False)
    monkeypatch.delenv("LOCAL_OPENJEV_MODEL", raising=False)
    monkeypatch.delenv("JEV_MODE", raising=False)
    assert cfg_jev_model() == "nemotron-decision"
    assert jev_mode() == "systemone"
    assert jev_context_limit() == 8192


def test_filter_search_gate_end_to_end_with_systemone(systemone) -> None:
    from infrastructure.jev_gates import jev_filter_search_text

    _, responses = systemone
    responses.append(
        {
            "answers": {
                "s0": {"type": "choice", "choice": "keep", "confidence": 0.9},
                "s1": {"type": "choice", "choice": "junk", "confidence": 0.8},
            }
        }
    )
    text = "- Good docs\n  https://example.org/docs\n- Spam mirror\n  https://bad.seo/x"
    out = jev_filter_search_text("fastapi", text, force=True)
    assert "Good docs" in out
    assert "Spam mirror" not in out
