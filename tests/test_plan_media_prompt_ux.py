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
        assert anim._plan_done is True

    asyncio.run(_run())
    assert bot.delete_message.await_count >= 1
    edits = [
        (c.kwargs.get("text") if c.kwargs else None)
        or (c.args[2] if c.args and len(c.args) > 2 else "")
        for c in bot.edit_message_text.await_args_list
    ]
    assert any("Готово" in (t or "") for t in edits)
