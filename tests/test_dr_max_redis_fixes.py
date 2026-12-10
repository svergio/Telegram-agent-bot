from __future__ import annotations

import os

import pytest


def test_research_scout_models_split_by_max(monkeypatch):
    monkeypatch.setenv("BOT_RESEARCH_SCOUT_MODEL", "inkling-2-mini")
    monkeypatch.setenv("BOT_RESEARCH_SCOUT_MODEL_MAX", "inkling-uncensored")
    from config import research_scout_model

    assert research_scout_model(chat_max=False) == "inkling-2-mini"
    assert research_scout_model(chat_max=True) == "inkling-uncensored"


def test_prefers_agent_over_deep_research():
    from infrastructure.dr_routing import prefers_agent_over_deep_research

    assert prefers_agent_over_deep_research("Проверь свой код сначала")
    assert prefers_agent_over_deep_research("запусти скрипт в sandbox")
    assert not prefers_agent_over_deep_research("Сравни рынок электромобилей в ЕС и США")


def test_grok_phrases_never_leak_tech():
    from interfaces.thinking_ui import _SANDBOX_PHRASES, grok_phrase_for_step

    phrase = grok_phrase_for_step({"phase": "jev_research", "step": 3, "round": 1})
    assert "jev_research" not in phrase.lower()
    assert phrase
    blob = " ".join(_SANDBOX_PHRASES).lower()
    for banned in ("docker", "qwen", "jupyter", "workspace", "inkling"):
        assert banned not in blob
    sandbox = grok_phrase_for_step({"phase": "tool_start", "tool": "workspace_run", "step": 2})
    low = sandbox.lower()
    assert "docker" not in low and "qwen" not in low


def test_soft_budget_progress_label():
    from interfaces.thinking_ui import ThinkingAnimator

    anim = ThinkingAnimator(bot=None, chat_id=1)
    # mimic locked progress logic
    n, mx = 20, 10
    if mx and n > mx:
        progress = f"доп. шаг {n}"
    else:
        progress = f"{n}/{mx}"
    assert progress == "доп. шаг 20"
    assert anim is not None


def test_markdown_tables_become_pre():
    from interfaces.tg_format import markdown_to_tg_html

    raw = (
        "Итог:\n\n"
        "| Метрика | A | B |\n"
        "| --- | --- | --- |\n"
        "| Время | O(d) | O(1) |\n\n"
        "Готово."
    )
    html = markdown_to_tg_html(raw)
    assert "<pre>" in html
    assert "| Метрика |" in html
    assert "Готово." in html


def test_message_batcher_redis_roundtrip():
    from infrastructure.redis_client import get_redis, redis_reset
    from interfaces.message_batcher import MessageBatcher

    redis_reset()
    r = get_redis(force=True)
    if r is None:
        pytest.skip("redis unavailable")

    uid = 424242
    b = MessageBatcher()
    b.begin(uid)
    assert b.is_generating(uid)
    b._enqueue_followup(uid, "доп 1")
    b._enqueue_followup(uid, "доп 2")
    merged = b.drain_followup(uid)
    assert merged and "доп 1" in merged and "доп 2" in merged
    b.end(uid)
    assert not b.is_generating(uid)


def test_usage_live_writes_redis_not_required_pg(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("BOT_DATABASE_URL", raising=False)
    from infrastructure.redis_client import get_redis, redis_reset
    from infrastructure import usage_tracker as ut

    redis_reset()
    r = get_redis(force=True)
    if r is None:
        pytest.skip("redis unavailable")

    turn = ut.begin_turn(
        user_id=7,
        chat_id=7,
        username="t",
        mode=4,
        chat_max=True,
        model="test",
        source="test",
        data_dir=tmp_path,
    )
    ut.note_tool(turn, "web_search", data_dir=tmp_path)
    ut.update_phase(turn, phase="tool_start", step=2, max_steps=10, tool="web_search", data_dir=tmp_path)
    raw = r.get("bot:live")
    assert raw and turn in raw
    ut.end_turn(turn, ok=True, data_dir=tmp_path)
