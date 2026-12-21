from __future__ import annotations

import threading
import time
from typing import Any
from unittest.mock import patch

import pytest

from infrastructure import local_llm
from infrastructure import tools_subagent as ts
from infrastructure.tools_subagent import SubagentGate


@pytest.fixture(autouse=True)
def _fresh_gate(monkeypatch):
    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "2")
    monkeypatch.setenv("LLM_PARALLEL_SLOTS", "3")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "4")
    monkeypatch.setenv("BOT_CODER_MODEL_MAX", "qwen4-coder")
    yield
    ts.reset_subagent_semaphore_for_tests()


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def test_gate_exclusive_waits_for_shared_and_blocks_new_shared() -> None:
    gate = SubagentGate()
    assert gate.acquire_shared(2, 0.1)
    got_exclusive = threading.Event()

    def writer() -> None:
        if gate.acquire_exclusive(2.0):
            got_exclusive.set()

    t = threading.Thread(target=writer)
    t.start()
    assert _wait_until(lambda: gate.snapshot()["exclusive_waiting"] == 1)
    assert not got_exclusive.is_set()
    # A queued code subagent blocks new research/write even though a shared slot is free.
    assert gate.acquire_shared(2, 0.05) is False
    gate.release_shared()
    assert got_exclusive.wait(2.0)
    t.join(2.0)
    assert gate.acquire_shared(2, 0.05) is False
    gate.release_exclusive()
    assert gate.acquire_shared(2, 0.05) is True
    gate.release_shared()
    assert gate.snapshot() == {"shared": 0, "exclusive": False, "exclusive_waiting": 0}


def test_gate_shared_cap_and_timeout_cleanup() -> None:
    gate = SubagentGate()
    assert gate.acquire_shared(2, 0.05)
    assert gate.acquire_shared(2, 0.05)
    assert gate.acquire_shared(2, 0.05) is False
    assert gate.acquire_exclusive(0.05) is False
    assert gate.snapshot() == {"shared": 2, "exclusive": False, "exclusive_waiting": 0}
    gate.release_shared()
    gate.release_shared()
    assert gate.acquire_exclusive(0.05) is True
    assert gate.acquire_exclusive(0.05) is False
    gate.release_exclusive()


def _recording_loop(intervals: list[tuple[str, float, float]], gates: dict[str, threading.Event]):
    lock = threading.Lock()

    def fake_loop(**kwargs: Any) -> dict[str, Any]:
        role = kwargs["role"]
        start = time.monotonic()
        gates[role].wait(3.0)
        with lock:
            intervals.append((role, start, time.monotonic()))
        return {"ok": True, "answer": "ok", "trace": [], "media_attachments": []}

    return fake_loop


def _overlaps(a: tuple[str, float, float], b: tuple[str, float, float]) -> bool:
    return a[1] < b[2] and b[1] < a[2]


def _run(role: str, results: dict[str, dict[str, Any]]) -> threading.Thread:
    t = threading.Thread(
        target=lambda: results.__setitem__(role, ts.run_subagent(role, "task", user_id=1, chat_max=True))
    )
    t.start()
    return t


def test_code_subagent_waits_for_running_research_and_write() -> None:
    intervals: list[tuple[str, float, float]] = []
    gates = {r: threading.Event() for r in ("research", "write", "code")}
    gates["code"].set()
    results: dict[str, dict[str, Any]] = {}
    with (
        patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=_recording_loop(intervals, gates)),
        patch.object(local_llm, "prepare_swap_for_model", return_value={"ok": True}),
        patch.object(local_llm, "wait_other_models_idle", return_value=True),
    ):
        readers = [_run("research", results), _run("write", results)]
        assert _wait_until(lambda: ts.subagent_gate().snapshot()["shared"] == 2)
        coder = _run("code", results)
        assert _wait_until(lambda: ts.subagent_gate().snapshot()["exclusive_waiting"] == 1)
        assert not any(i[0] == "code" for i in intervals)
        gates["research"].set()
        gates["write"].set()
        for t in [*readers, coder]:
            t.join(5.0)
    assert all(results[r]["ok"] for r in ("research", "write", "code"))
    code = next(i for i in intervals if i[0] == "code")
    assert not any(_overlaps(code, other) for other in intervals if other[0] != "code")


def test_research_and_write_wait_while_code_runs() -> None:
    intervals: list[tuple[str, float, float]] = []
    gates = {r: threading.Event() for r in ("research", "write", "code")}
    gates["research"].set()
    gates["write"].set()
    results: dict[str, dict[str, Any]] = {}
    with (
        patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=_recording_loop(intervals, gates)),
        patch.object(local_llm, "prepare_swap_for_model", return_value={"ok": True}),
        patch.object(local_llm, "wait_other_models_idle", return_value=True),
    ):
        coder = _run("code", results)
        assert _wait_until(lambda: ts.subagent_gate().snapshot()["exclusive"])
        readers = [_run("research", results), _run("write", results)]
        time.sleep(0.1)
        assert ts.subagent_gate().snapshot()["shared"] == 0
        gates["code"].set()
        for t in [coder, *readers]:
            t.join(5.0)
    assert all(results[r]["ok"] for r in ("research", "write", "code"))
    code = next(i for i in intervals if i[0] == "code")
    assert len(intervals) == 3
    assert not any(_overlaps(code, other) for other in intervals if other[0] != "code")


def test_gate_timeout_returns_clear_error(monkeypatch) -> None:
    monkeypatch.setenv("BOT_SUBAGENT_GATE_WAIT_SEC", "0.1")
    gates = {r: threading.Event() for r in ("research", "write", "code")}
    intervals: list[tuple[str, float, float]] = []
    results: dict[str, dict[str, Any]] = {}
    with (
        patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=_recording_loop(intervals, gates)),
        patch.object(local_llm, "prepare_swap_for_model", return_value={"ok": True}),
        patch.object(local_llm, "wait_other_models_idle", return_value=True),
    ):
        reader = _run("research", results)
        assert _wait_until(lambda: ts.subagent_gate().snapshot()["shared"] == 1)
        out = ts.run_subagent("code", "task", user_id=1, chat_max=True)
        assert out["ok"] is False
        assert "gate timeout" in out["error"] and "research/write" in out["error"]

        gates["research"].set()
        reader.join(5.0)

        gates["code"].clear()
        coder = _run("code", results)
        assert _wait_until(lambda: ts.subagent_gate().snapshot()["exclusive"])
        blocked = ts.run_subagent("write", "task", user_id=1, chat_max=True)
        assert blocked["ok"] is False
        assert "code subagent is running" in blocked["error"]
        gates["code"].set()
        coder.join(5.0)
    assert results["code"]["ok"] is True
    assert ts.subagent_gate().snapshot() == {"shared": 0, "exclusive": False, "exclusive_waiting": 0}
