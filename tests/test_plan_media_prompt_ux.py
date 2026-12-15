from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from infrastructure.agent_harness import _safe_user_answer, _strip_meta_test_report
from interfaces.keyboards import mode_intro
from interfaces.thinking_ui import ThinkingAnimator


def test_strip_meta_test_report():
    raw = (
        "Реклама AdamantAgent — умный помощник.\n\n"
        "| # | Тест | Результат |\n"
        "|---|---|---|\n"
        "| 1 | Vision-QA | PASS |\n"
        "3/3 PASS\n"
    )
    out = _strip_meta_test_report(raw)
    assert "AdamantAgent" in out
    assert "Vision-QA" not in out
    assert "PASS" not in out
    assert _safe_user_answer(raw, []) == out


def test_mode_intro_mentions_voice_photo_file():
    normal = mode_intro(4, chat_max=False)
    mx = mode_intro(4, chat_max=True)
    for text in (normal, mx):
        low = text.lower()
        assert "голос" in low
        assert "фото" in low
        assert "файл" in low
        assert "mode_4" not in low
        assert "qwen4" not in low
    assert "MAX" in mx or "полн" in mx.lower()


def test_plan_message_survives_tool_start_and_stop():
    bot = MagicMock()
    status_msg = MagicMock()
    status_msg.message_id = 10
    plan_msg = MagicMock()
    plan_msg.message_id = 20
    bot.send_message = AsyncMock(side_effect=[status_msg, plan_msg])
    bot.edit_message_text = AsyncMock()
    bot.delete_message = AsyncMock()
    bot.send_chat_action = AsyncMock()

    anim = ThinkingAnimator(bot, chat_id=1, debug_tools=False)

    async def _run() -> None:
        await anim.start()
        await anim.set_plan_checklist(
            [{"id": 0, "title": "Картинка", "status": "pending"}, {"id": 1, "title": "Текст"}]
        )
        assert anim._plan_message_id == 20
        await anim.on_step({"phase": "tool_start", "tool": "generate_image_qwen", "step": 1, "max_steps": 8})
        assert anim._mode == "think"
        assert anim._plan_message_id == 20
        body = anim._render()
        assert "План" not in body
        await anim.stop(delete_status=True)
        assert anim._status_message_id is None
        assert anim._plan_message_id == 20
        # Pending steps must not claim «Готово».
        assert anim._plan_done is False

    asyncio.run(_run())
    assert bot.delete_message.await_count >= 1
    edits = [
        (c.kwargs.get("text") if c.kwargs else None)
        or (c.args[2] if c.args and len(c.args) > 2 else "")
        for c in bot.edit_message_text.await_args_list
    ]
    assert not any("Готово" in (t or "") for t in edits)


def test_plan_gotovo_only_when_all_done():
    bot = MagicMock()
    status_msg = MagicMock()
    status_msg.message_id = 10
    plan_msg = MagicMock()
    plan_msg.message_id = 20
    bot.send_message = AsyncMock(side_effect=[status_msg, plan_msg])
    bot.edit_message_text = AsyncMock()
    bot.delete_message = AsyncMock()
    bot.send_chat_action = AsyncMock()

    anim = ThinkingAnimator(bot, chat_id=1, debug_tools=False)

    async def _run() -> None:
        await anim.start()
        await anim.set_plan_checklist(
            [
                {"id": 0, "title": "A", "status": "done"},
                {"id": 1, "title": "B", "status": "done"},
            ]
        )
        await anim.stop(delete_status=True)
        assert anim._plan_done is True

    asyncio.run(_run())
    edits = [
        (c.kwargs.get("text") if c.kwargs else None)
        or (c.args[2] if c.args and len(c.args) > 2 else "")
        for c in bot.edit_message_text.await_args_list
    ]
    assert any("Готово" in (t or "") for t in edits)


def test_apply_jev_plan_scores_only_reopens_failed_claims():
    from infrastructure import agent_planner

    agent_planner.plan_clear(77, turn_id="t-auto")
    agent_planner.plan_write(77, ["A", "B", "C"], turn_id="t-auto", task="task")
    agent_planner.plan_update(77, 0, "done", evidence="ok", turn_id="t-auto")
    agent_planner.plan_update(77, 2, "done", evidence="weak", turn_id="t-auto")
    gate = {
        "disabled": False,
        "ok": False,
        "failed_steps": [2],
        "step_scores": {"0": 0.9, "2": 0.1},
    }
    plan = agent_planner.apply_jev_plan_scores(77, gate, turn_id="t-auto")
    assert plan is not None
    # Never auto-mark pending B as done; only reopen rejected claim C.
    assert plan["steps"][0]["status"] == "done"
    assert plan["steps"][1]["status"] == "pending"
    assert plan["steps"][2]["status"] == "pending"
    agent_planner.plan_clear(77, turn_id="t-auto")
