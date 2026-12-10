from __future__ import annotations

import asyncio
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "1")
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")


def test_grok_phrase_maps_tools_without_raw_names() -> None:
    from interfaces.thinking_ui import grok_phrase_for_step

    p = grok_phrase_for_step({"phase": "tool_start", "tool": "workspace_grep", "step": 3})
    assert "workspace_grep" not in p
    # sandbox lane phrases (no raw tool names)
    low = p.lower()
    assert any(x in low for x in ("песочниц", "скрипт", "код", "тест", "считаю", "проверяю"))

    p2 = grok_phrase_for_step({"phase": "tool_start", "tool": "web_search", "step": 1})
    assert "web_search" not in p2
    assert "сет" in p2.lower()

    p3 = grok_phrase_for_step(
        {
            "phase": "research_round",
            "round": 2,
            "max_rounds": 3,
            "sources_count": 5,
        }
    )
    assert ("2/3" in p3) or ("этап 2 из 3" in p3.lower()) or ("2 из 3" in p3)
    assert "5" in p3


def test_thinking_animator_grok_render_hides_tool_ids() -> None:
    from interfaces.thinking_ui import ThinkingAnimator

    bot = MagicMock()
    anim = ThinkingAnimator(bot, chat_id=1, debug_tools=False)
    anim._mode = "think"
    anim._grok_phrase = "Ищу информацию в сети"
    anim._progress = "2/14"
    body = anim._render()
    assert "workspace_grep" not in body
    assert "Ищу информацию" in body
    assert "тулы:" not in body


def test_thinking_animator_debug_shows_tool_stack() -> None:
    from interfaces.thinking_ui import ThinkingAnimator

    bot = MagicMock()
    anim = ThinkingAnimator(bot, chat_id=1, debug_tools=True)
    anim._mode = "think"
    anim._grok_phrase = "Ищу информацию в сети"
    anim._progress = "2/14"
    anim._debug_stack = ["web_search(yandex cloud)"]
    anim._current_debug_line = "web_search(yandex cloud)"
    body = anim._render()
    assert "web_search" in body
    assert "тулы:" in body


def test_over_budget_sends_and_stop_deletes_notice() -> None:
    from interfaces.thinking_ui import ThinkingAnimator, _OVERTIME_NOTICE_TEXT

    async def _run() -> None:
        status_msg = MagicMock(message_id=100)
        overtime_msg = MagicMock(message_id=200)
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=[status_msg, overtime_msg])
        bot.edit_message_text = AsyncMock()
        bot.delete_message = AsyncMock()
        bot.send_chat_action = AsyncMock()

        anim = ThinkingAnimator(bot, chat_id=42, debug_tools=False)
        await anim.start()
        await anim.on_step(
            {
                "phase": "over_budget",
                "step": 15,
                "soft_limit": 14,
                "hard_limit": 28,
                "max_steps": 14,
            }
        )
        assert anim._overtime_notice_id == 200
        sent_texts = [
            (c.kwargs.get("text") or (c.args[1] if len(c.args) > 1 else ""))
            for c in bot.send_message.call_args_list
        ]
        assert _OVERTIME_NOTICE_TEXT in sent_texts

        anim._status_message_id = 100
        await anim.stop_and_delete(delete_status=True)
        deleted_ids = set()
        for c in bot.delete_message.call_args_list:
            deleted_ids.add(c.kwargs.get("message_id", c.args[1] if len(c.args) > 1 else None))
        assert 100 in deleted_ids
        assert 200 in deleted_ids

    asyncio.run(_run())


def test_tool_budget_soft_allows_past_soft_hard_stops() -> None:
    from infrastructure.agent_harness import TOOL_BUDGET_LANDING_MSG, ToolBudgetMiddleware

    captured: dict[str, Any] = {}

    def handler(request: ModelRequest) -> ModelResponse:
        captured["tool_choice"] = request.tool_choice
        captured["messages"] = list(request.messages or [])
        return ModelResponse(result=[AIMessage(content="final")])

    fake_tools: list[Any] = [{"type": "function", "function": {"name": "calendar_now"}}]
    model = FakeListChatModel(responses=["final"])
    base_msgs = [
        HumanMessage(content="go"),
        AIMessage(content="", tool_calls=[{"id": "c1", "name": "calendar_now", "args": {}}]),
        ToolMessage(content="ok", tool_call_id="c1"),
    ]

    mw = ToolBudgetMiddleware(max_tool_steps=2, counter={"n": 3})
    req = ModelRequest(model=model, messages=list(base_msgs), tools=list(fake_tools))
    mw.wrap_model_call(req, handler)
    assert captured.get("tool_choice") != "none"

    events: list[dict] = []

    def on_step(payload: dict) -> None:
        events.append(payload)

    mw2 = ToolBudgetMiddleware(max_tool_steps=2, counter={"n": 3}, on_step=on_step)
    mw2._maybe_emit_over_budget(3)
    assert any(e.get("phase") == "over_budget" for e in events)

    counter_hard = {"n": 4}
    mw3 = ToolBudgetMiddleware(max_tool_steps=2, counter=counter_hard)
    captured.clear()
    mw3.wrap_model_call(req, handler)
    assert captured["tool_choice"] == "none"
    assert TOOL_BUDGET_LANDING_MSG in str(captured["messages"][-1].content)


def test_doom_loop_still_hard_stops_before_hard_limit() -> None:
    from infrastructure.agent_harness import DOOM_LOOP_LANDING_MSG, ToolBudgetMiddleware

    captured: dict[str, Any] = {}

    def handler(request: ModelRequest) -> ModelResponse:
        captured["tool_choice"] = request.tool_choice
        captured["messages"] = list(request.messages or [])
        return ModelResponse(result=[AIMessage(content="final")])

    fake_tools: list[Any] = [{"type": "function", "function": {"name": "calendar_now"}}]
    model = FakeListChatModel(responses=["final"])
    base_msgs = [HumanMessage(content="go")]

    counter = {"n": 1, "doom_loop": 1}
    mw = ToolBudgetMiddleware(max_tool_steps=10, counter=counter)
    req = ModelRequest(model=model, messages=list(base_msgs), tools=list(fake_tools))
    mw.wrap_model_call(req, handler)
    assert captured["tool_choice"] == "none"
    assert DOOM_LOOP_LANDING_MSG in str(captured["messages"][-1].content)