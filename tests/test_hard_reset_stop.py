from __future__ import annotations

import asyncio
import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")
os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "0")

from application import reminder_use_case
from infrastructure import reminder_repo
from infrastructure.media_jobs import wait_job
from infrastructure.session_repo import (
    CONTEXT_MODE_1,
    CONTEXT_MODE_4,
    CONTEXT_MODE_4_MAX,
    CONTEXT_MODE_OBSIDIAN,
    VOICE_NOTES_BUFFER_KEY,
    append_session_turn,
    load_session_messages,
)
from infrastructure.tools_subagent import reset_subagent_semaphore_for_tests, subagent_gate
from infrastructure.turn_cancel import (
    TurnCancelledError,
    cancel_user_turns,
    interruptible_sleep,
    raise_if_cancelled,
    reset_turn_cancel_for_tests,
    user_turn_scope,
)
from infrastructure.turn_recovery import list_pending, upsert_pending
from interfaces import telegram_handlers
from interfaces.message_batcher import MessageBatcher
from interfaces.turn_broker import TurnBroker
from langchain_core.messages import AIMessage, HumanMessage


@pytest.fixture(autouse=True)
def _clean_cancel_state():
    reset_turn_cancel_for_tests()
    reset_subagent_semaphore_for_tests()
    yield
    reset_turn_cancel_for_tests()
    reset_subagent_semaphore_for_tests()


def test_cancel_wakes_interruptible_sleep_and_isolates_next_turn():
    started = threading.Event()
    caught: list[BaseException] = []

    def _worker_first_turn():
        with user_turn_scope(101) as tok:
            started.set()
            try:
                interruptible_sleep(10.0)
            except BaseException as exc:  # noqa: BLE001
                caught.append(exc)
            assert tok.cancelled is True

    t = threading.Thread(target=_worker_first_turn, daemon=True)
    t.start()
    assert started.wait(timeout=2.0)
    t0 = time.monotonic()
    count = cancel_user_turns(101)
    t.join(timeout=1.0)
    elapsed = time.monotonic() - t0

    assert count == 1
    assert elapsed < 0.5
    assert len(caught) == 1 and isinstance(caught[0], TurnCancelledError)

    with user_turn_scope(101) as fresh:
        assert fresh.cancelled is False
        raise_if_cancelled(101)


def test_cancel_wakes_subagent_gate_waiter_immediately():
    gate = subagent_gate()
    assert gate.acquire_exclusive(timeout=1.0) is True
    entered = threading.Event()
    errors: list[BaseException] = []

    def _waiter():
        with user_turn_scope(202):
            entered.set()
            try:
                gate.acquire_shared(limit=2, timeout=20.0)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    try:
        t = threading.Thread(target=_waiter, daemon=True)
        t.start()
        assert entered.wait(timeout=2.0)
        time.sleep(0.05)
        t0 = time.monotonic()
        cancel_user_turns(202)
        t.join(timeout=1.0)
        assert (time.monotonic() - t0) < 0.5
        assert len(errors) == 1 and isinstance(errors[0], TurnCancelledError)
    finally:
        gate.release_exclusive()


def test_media_job_wait_aborts_immediately_on_stop(monkeypatch):
    monkeypatch.setattr(
        "infrastructure.media_jobs.get_job",
        lambda base, jid: {"id": jid, "status": "running"},
    )
    polling = threading.Event()
    errors: list[BaseException] = []

    def _poll_worker():
        with user_turn_scope(303):
            polling.set()
            try:
                wait_job("https://example.invalid/v1/jobs", "job-1", timeout_sec=30.0, poll_sec=10.0)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

    t = threading.Thread(target=_poll_worker, daemon=True)
    t.start()
    assert polling.wait(timeout=2.0)
    time.sleep(0.05)
    t0 = time.monotonic()
    cancel_user_turns(303)
    t.join(timeout=1.0)
    assert (time.monotonic() - t0) < 0.5
    assert len(errors) == 1 and isinstance(errors[0], TurnCancelledError)


def test_turn_broker_cancels_only_target_user_and_frees_slot():
    async def _scenario():
        broker = TurnBroker()
        u1_entered = asyncio.Event()
        u2_finished = asyncio.Event()

        async def _u1_coro():
            u1_entered.set()
            await asyncio.sleep(30.0)

        async def _u2_coro():
            u2_finished.set()
            return "u2-ok"

        t1 = asyncio.create_task(broker.run(11, _u1_coro, user_id=11))
        await u1_entered.wait()
        t1_queued = asyncio.create_task(broker.run(11, _u1_coro, user_id=11))
        t2 = asyncio.create_task(broker.run(22, _u2_coro, user_id=22))
        await asyncio.sleep(0.02)

        stats = broker.cancel_for_user(11, chat_id=11)
        assert stats["was_active"] == 1
        assert stats["cancelled_tasks"] == 2

        with pytest.raises(asyncio.CancelledError):
            await t1
        with pytest.raises(asyncio.CancelledError):
            await t1_queued

        res = await asyncio.wait_for(t2, timeout=1.0)
        assert res == "u2-ok"
        assert u2_finished.is_set()
        assert broker.busy is False
        assert broker.waiting == 0

    asyncio.run(_scenario())


def test_stop_command_performs_full_hard_reset(monkeypatch, tmp_path):
    monkeypatch.setattr(telegram_handlers, "_require_tos", AsyncMock(return_value=False))
    monkeypatch.setattr(
        telegram_handlers.auth_use_case,
        "ensure_mode_access",
        lambda _uid, _mode: (True, ""),
    )
    monkeypatch.setattr(
        "infrastructure.workspace_session_files.clear_workspace_for_context",
        lambda *_a, **_k: {"ok": True, "removed_files": 1, "deleted_blobs": 0, "sandbox_cleared": True},
    )

    uid = 777
    cid = 777
    for ctx in (CONTEXT_MODE_1, CONTEXT_MODE_OBSIDIAN, CONTEXT_MODE_4, CONTEXT_MODE_4_MAX):
        append_session_turn(
            uid,
            ctx,
            [HumanMessage(content="prev"), AIMessage(content="reply")],
            data_dir=tmp_path / "data",
        )
        assert len(load_session_messages(uid, ctx, data_dir=tmp_path / "data")) == 2

    reminders_dir = tmp_path / "reminders"
    reminders_dir.mkdir()
    future_rid = reminder_use_case.save_reminder_to_backend(
        reminders_dir,
        {
            "user_id": uid,
            "chat_id": cid,
            "trigger_at": "2099-01-01T12:00:00+03:00",
            "message": "future call",
            "kind": "reminder",
            "stopped": False,
            "sent_stages": [],
        },
        {"type": "test"},
        index_user_rag=False,
    )
    ringing_rid = reminder_use_case.save_reminder_to_backend(
        reminders_dir,
        {
            "user_id": uid,
            "chat_id": cid,
            "trigger_at": "2026-01-01T12:00:00+03:00",
            "message": "ringing now",
            "kind": "reminder",
            "stopped": False,
            "sent_stages": ["before_15m"],
        },
        {"type": "test"},
        index_user_rag=False,
    )

    turn_started = threading.Event()

    def _blocking_agent_turn(**_kwargs):
        turn_started.set()
        interruptible_sleep(30.0)
        raise AssertionError("should have been cancelled")

    monkeypatch.setattr(telegram_handlers, "run_agent_turn", _blocking_agent_turn)

    cfg = SimpleNamespace(
        PROJECT_ROOT=tmp_path,
        get_reminder_backend=lambda: reminders_dir,
    )
    broker = TurnBroker()
    batcher = MessageBatcher()
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=50)),
        edit_message_text=AsyncMock(),
        delete_message=AsyncMock(),
        send_chat_action=AsyncMock(),
    )
    user_data = {
        "ui_mode": 4,
        "chat_max": True,
        "deep_research": False,
        "pending_clarify": {"questions": [{"id": "q1"}]},
        "pending_cot_continue": {"turn_id": "t1"},
        "resume_turn_id": "t1",
        "state": "waiting_clarify_text",
        VOICE_NOTES_BUFFER_KEY: [{"ts": "now", "text": "hello"}],
    }
    context = SimpleNamespace(
        bot=bot,
        bot_data={"config": cfg, "turn_broker": broker, "message_batcher": batcher, "llm": object()},
        user_data=user_data,
    )
    reply_calls: list[tuple[str, dict]] = []

    async def _reply_text(text: str, **kw):
        reply_calls.append((text, kw))

    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=uid, username="tester"),
        effective_chat=SimpleNamespace(id=cid),
        message=SimpleNamespace(message_id=10, reply_text=_reply_text),
        callback_query=None,
    )

    upsert_pending(
        chat_id=cid,
        user_id=uid,
        task="stuck task",
        ui_mode=4,
        data_dir=tmp_path / "data",
    )

    async def _run():
        turn_task = asyncio.create_task(
            telegram_handlers._run_user_task(update, context, task="тяжёлый запрос")
        )
        for _ in range(50):
            if turn_started.is_set():
                break
            await asyncio.sleep(0.02)
        assert turn_started.is_set()
        assert batcher.is_generating(uid) is True
        user_data["deep_research"] = True
        batcher.prepare_incoming(uid, 4, "сообщение вдогонку")

        await telegram_handlers.stop(update, context)
        await asyncio.wait_for(turn_task, timeout=1.0)

    asyncio.run(_run())

    assert batcher.is_generating(uid) is False
    assert batcher.drain_followup(uid) is None
    assert broker.busy is False
    assert list_pending(data_dir=tmp_path / "data") == []

    for ctx in (CONTEXT_MODE_1, CONTEXT_MODE_OBSIDIAN, CONTEXT_MODE_4, CONTEXT_MODE_4_MAX):
        assert load_session_messages(uid, ctx, data_dir=tmp_path / "data") == []

    assert user_data.get("ui_mode") is None
    assert telegram_handlers.get_chat_max(user_data) is False
    assert telegram_handlers.get_deep_research(user_data) is False
    assert "last_user_task" not in user_data
    assert "pending_clarify" not in user_data
    assert "pending_cot_continue" not in user_data
    assert VOICE_NOTES_BUFFER_KEY not in user_data

    assert reminder_repo.load_reminder(reminders_dir, ringing_rid)["stopped"] is True
    assert reminder_repo.load_reminder(reminders_dir, future_rid)["stopped"] is False

    assert reply_calls, "expected mode menu reply from /stop"
    reply_text, _ = reply_calls[-1]
    assert "Хард-ресет выполнен: активный запрос и очередь остановлены" in reply_text
