from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from infrastructure import agent_planner, jev_client
from infrastructure.jev_gates import (
    jev_filter_search_text,
    jev_image_prompt_audit,
    jev_verify_plan,
)
from interfaces.thinking_ui import ThinkingAnimator


def test_ask_many_chat_mode_keeps_identical_state_prefix(monkeypatch):
    monkeypatch.setenv("JEV_MODE", "chat")
    seen_states: list[str] = []

    def fake_one(*, state: str, qid: str, q: dict[str, Any], model: str, timeout: int):
        seen_states.append(state)
        return {"choice": "keep", "confidence": 1.0, "letter": "A"}

    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "_ask_one_chat", side_effect=fake_one),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
    ):
        resp = jev_client.ask_many(
            "STATE BODY",
            {
                "q1": {"type": "choice", "instructions": "x", "criteria": {"keep": "k", "junk": "j"}},
                "q2": {"type": "choice", "instructions": "y", "criteria": {"keep": "k", "junk": "j"}},
            },
        )
    assert not resp.get("disabled")
    assert seen_states == ["STATE BODY", "STATE BODY"]
    assert resp["answers"]["q1"]["choice"] == "keep"


def test_parse_letter_and_decode_types():
    assert jev_client.parse_letter_answer("B") == "B"
    assert jev_client.parse_letter_answer("answer: C please") == "C"
    scored = jev_client._decode_answer("score", "C", {"A": "0", "B": "1", "C": "2", "D": "3"})
    assert scored["score"] == 2.0
    noul = jev_client._decode_answer("noul", "A", {"A": "1.0", "B": "0.75", "C": "0.25", "D": "0.0"})
    assert noul["noul"] == 1.0


def test_run_jev_phase_no_thrash_when_already_ready():
    calls: list[str] = []

    def fake_prepare(model: str, **kwargs):
        calls.append(model)
        return {"ok": True}

    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
        patch.object(jev_client, "jev_can_run_without_thrash", return_value=True),
        patch("infrastructure.local_llm.prepare_swap_for_model", side_effect=fake_prepare),
    ):
        with jev_client.run_jev_phase(return_model="qwen4-35b-iq2", force=False) as meta:
            assert meta.get("rotated_in") is False
            assert meta.get("disabled") is not True
    # rotate back still happens when parent set
    assert calls == ["qwen4-35b-iq2"]


def test_run_jev_phase_force_rotates_in():
    calls: list[str] = []

    def fake_prepare(model: str, **kwargs):
        calls.append(model)
        return {"ok": True, "target": model}

    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
        patch.object(jev_client, "jev_can_run_without_thrash", return_value=False),
        patch("infrastructure.local_llm.prepare_swap_for_model", side_effect=fake_prepare),
    ):
        with jev_client.run_jev_phase(return_model="qwen4-35b-iq2", force=True) as meta:
            assert meta.get("rotated_in") is True
    assert calls[0] == "nemotron-decision"
    assert calls[-1] == "qwen4-35b-iq2"


def test_no_thrash_false_while_other_model_streams():
    from infrastructure import local_llm

    snap = {"ok": True, "ready": ["nemotron-decision"], "ids": ["nemotron-decision"]}
    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
        patch.object(local_llm, "fetch_running_models", return_value=snap),
    ):
        assert jev_client.jev_can_run_without_thrash(allow_if_unloaded=True) is True
        with local_llm.track_inflight("qwen4-35b-iq2"):
            assert jev_client.jev_can_run_without_thrash(allow_if_unloaded=True) is False
        with local_llm.track_inflight("nemotron-decision"):
            assert jev_client.jev_can_run_without_thrash(allow_if_unloaded=True) is True


def test_run_jev_phase_defers_while_other_model_inflight():
    from infrastructure import local_llm

    calls: list[str] = []
    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
        patch.object(jev_client, "jev_can_run_without_thrash", return_value=False),
        patch(
            "infrastructure.local_llm.prepare_swap_for_model",
            side_effect=lambda m, **k: calls.append(m) or {"ok": True},
        ),
    ):
        with local_llm.track_inflight("qwen4-35b-iq2"):
            with jev_client.run_jev_phase(return_model="qwen4-35b-iq2", force=False) as meta:
                assert meta["deferred"] == "inflight"
                assert meta["disabled"] is True
                assert meta["rotated_in"] is False
    assert calls == []


def test_run_jev_phase_force_waits_for_inflight_then_swaps():
    import threading

    from infrastructure import local_llm

    calls: list[str] = []
    release = threading.Event()

    def stream() -> None:
        with local_llm.track_inflight("qwen4-35b-iq2"):
            release.wait(2)

    t = threading.Thread(target=stream)
    t.start()
    threading.Timer(0.2, release.set).start()
    with (
        patch.object(jev_client, "jev_enabled", return_value=True),
        patch.object(jev_client, "jev_model", return_value="nemotron-decision"),
        patch.object(jev_client, "jev_can_run_without_thrash", return_value=False),
        patch(
            "infrastructure.local_llm.prepare_swap_for_model",
            side_effect=lambda m, **k: calls.append(m) or {"ok": True},
        ),
    ):
        with jev_client.run_jev_phase(return_model="qwen4-35b-iq2", force=True) as meta:
            assert meta["rotated_in"] is True
            assert not meta.get("deferred")
    t.join(2)
    assert calls == ["nemotron-decision", "qwen4-35b-iq2"]


def test_filter_search_drops_junk_when_jev_answers():
    text = (
        "- Good docs\n  https://example.org/docs\n  FastAPI docs\n"
        "- Spam mirror\n  https://bad.seo/fastapi\n  buy now"
    )

    def fake_ask(state: str, questions: dict[str, Any], **kwargs):
        return {
            "answers": {
                "s0": {"choice": "keep"},
                "s1": {"choice": "junk"},
            }
        }

    with (
        patch("infrastructure.jev_client.jev_enabled", return_value=True),
        patch("infrastructure.jev_client.jev_can_run_without_thrash", return_value=True),
        patch("infrastructure.jev_client.ask_many", side_effect=fake_ask),
    ):
        out = jev_filter_search_text("fastapi", text, force=True)
    assert "Good docs" in out
    assert "Spam mirror" not in out


def test_plan_write_update_clear_and_gate_feedback():
    agent_planner.plan_clear(42, turn_id="t1")
    plan = agent_planner.plan_write(42, ["A", "B"], turn_id="t1", task="do stuff")
    assert len(plan["steps"]) == 2
    agent_planner.plan_update(42, 0, "done", evidence="ok", turn_id="t1")
    cur = agent_planner.get_plan(42, turn_id="t1")
    assert cur["steps"][0]["status"] == "done"
    fb = agent_planner.feedback_for_failed_steps(cur, [1])
    assert "JEV Plan Gate" in fb
    assert "1:B" in fb
    agent_planner.plan_clear(42, turn_id="t1")
    assert agent_planner.get_plan(42, turn_id="t1") is None


def test_verify_plan_marks_failed_steps():
    from contextlib import contextmanager

    def fake_ask(state: str, questions: dict[str, Any], **kwargs):
        return {
            "answers": {
                "goal_satisfied": {"noul": 0.25},
                "step_0_done": {"noul": 1.0},
                "step_1_done": {"noul": 0.0},
            }
        }

    @contextmanager
    def fake_phase(**kwargs):
        yield {"rotated_in": True}

    with (
        patch("infrastructure.jev_client.jev_enabled", return_value=True),
        patch("infrastructure.jev_client.ask_many", side_effect=fake_ask),
        patch("infrastructure.jev_client.run_jev_phase", side_effect=fake_phase),
    ):
        out = jev_verify_plan(
            "task",
            [{"title": "one", "status": "done"}, {"title": "two", "status": "done"}],
            "TRACE tool=web_search",
            "I did everything",
            return_model="qwen",
        )
    assert out["ok"] is False
    assert out["failed_steps"] == [1]

    with (
        patch("infrastructure.jev_client.jev_enabled", return_value=True),
        patch("infrastructure.jev_client.ask_many", side_effect=fake_ask),
        patch("infrastructure.jev_client.run_jev_phase", side_effect=fake_phase),
    ):
        skipped = jev_verify_plan(
            "task",
            [
                {"title": "one", "status": "pending"},
                {"title": "two", "status": "pending"},
            ],
            "TRACE tool=workspace_write",
            "essay without closing steps",
            return_model="qwen",
        )
    assert skipped.get("disabled") is True
    assert skipped.get("skipped") == "no_claimed_done_steps"


def test_thinking_animator_plan_checklist_render():
    edits: list[str] = []

    class FakeBot:
        async def send_chat_action(self, **kwargs):
            return None

        async def send_message(self, **kwargs):
            class Msg:
                message_id = 1

            edits.append(kwargs.get("text") or "")
            return Msg()

        async def edit_message_text(self, **kwargs):
            edits.append(kwargs.get("text") or "")

        async def delete_message(self, **kwargs):
            return None

    async def _run():
        anim = ThinkingAnimator(FakeBot(), chat_id=1, debug_tools=False)
        await anim.start(initial_text="start")
        await anim.set_plan_checklist(
            [
                {"id": 0, "title": "Find sources", "status": "done"},
                {"id": 1, "title": "Check code", "status": "in_progress"},
                {"id": 2, "title": "Answer", "status": "pending"},
            ]
        )
        body = edits[-1]
        assert "План" in body
        assert "☑" in body
        assert "…" in body or "Check code" in body
        assert "☐" in body
        await anim.mark_plan_step(1, "done")
        assert "☑" in edits[-1]
        await anim.stop(delete_status=True, keep_log=False)

    asyncio.run(_run())


def test_image_prompt_audit_safety_gate():
    def fake_ask(state: str, questions: dict[str, Any], **kwargs):
        return {
            "answers": {
                "prompt_fit": {"score": 3.0},
                "safety_ok": {"noul": 0.0},
                "missing_detail": {"choice": "none"},
            }
        }

    with (
        patch("infrastructure.jev_client.jev_enabled", return_value=True),
        patch("infrastructure.jev_client.jev_can_run_without_thrash", return_value=True),
        patch("infrastructure.jev_client.ask_many", side_effect=fake_ask),
    ):
        out = jev_image_prompt_audit("x", "y", engine="anime")
    assert out["safety_ok"] is False
