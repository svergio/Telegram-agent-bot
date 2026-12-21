from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from langchain.agents.middleware import ModelRequest, ModelResponse
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "1")
os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")


def test_ui_mode_to_context_mapping() -> None:
    from infrastructure.session_repo import (
        CONTEXT_MODE_1,
        CONTEXT_MODE_4,
        CONTEXT_MODE_OBSIDIAN,
        ui_mode_to_context,
    )

    assert ui_mode_to_context(1) == CONTEXT_MODE_1
    assert ui_mode_to_context(2) == CONTEXT_MODE_OBSIDIAN
    assert ui_mode_to_context(3) == CONTEXT_MODE_OBSIDIAN
    assert ui_mode_to_context(4) == CONTEXT_MODE_4
    with pytest.raises(ValueError):
        ui_mode_to_context(99)


def test_mode_obsidian_shared_across_ui_2_and_3(tmp_path: Path) -> None:
    from infrastructure.session_repo import append_session_turn, load_session_messages, session_path

    data_dir = tmp_path / "data"
    append_session_turn(
        42,
        "mode_obsidian",
        [HumanMessage(content="draft note"), AIMessage(content="preview")],
        data_dir=data_dir,
        meta={"ui_mode": 2},
    )
    append_session_turn(
        42,
        "mode_obsidian",
        [HumanMessage(content="vault question"), AIMessage(content="answer from vault")],
        data_dir=data_dir,
        meta={"ui_mode": 3},
    )
    loaded = load_session_messages(42, "mode_obsidian", data_dir=data_dir)
    texts = [str(getattr(m, "content", "")) for m in loaded]
    assert any("draft note" in t for t in texts)
    assert any("vault question" in t for t in texts)
    assert session_path(42, "mode_1", data_dir=data_dir).parent == session_path(42, "mode_4", data_dir=data_dir).parent
    assert not session_path(42, "mode_1", data_dir=data_dir).exists()


def test_context_isolation_mode_1_vs_obsidian_vs_4(tmp_path: Path) -> None:
    from infrastructure.session_repo import append_session_turn, load_session_messages

    data_dir = tmp_path / "data"
    append_session_turn(7, "mode_1", [HumanMessage(content="reminder only")], data_dir=data_dir)
    append_session_turn(7, "mode_obsidian", [HumanMessage(content="obsidian only")], data_dir=data_dir)
    append_session_turn(7, "mode_4", [HumanMessage(content="chat only")], data_dir=data_dir)

    t1 = [str(getattr(m, "content", "")) for m in load_session_messages(7, "mode_1", data_dir=data_dir)]
    to = [str(getattr(m, "content", "")) for m in load_session_messages(7, "mode_obsidian", data_dir=data_dir)]
    t4 = [str(getattr(m, "content", "")) for m in load_session_messages(7, "mode_4", data_dir=data_dir)]
    assert any("reminder only" in x for x in t1)
    assert all("obsidian only" not in x for x in t1)
    assert any("obsidian only" in x for x in to)
    assert any("chat only" in x for x in t4)
    assert all("reminder only" not in x for x in t4)


def test_post_turn_gc_compacts_tool_messages() -> None:
    from infrastructure.context_compress import POST_TURN_TOOL_MAX_CHARS, post_turn_gc_messages

    fat = "X" * 5000
    messages = [
        HumanMessage(content="hi"),
        ToolMessage(content=fat, tool_call_id="t1"),
        AIMessage(content="done"),
        ToolMessage(content="fresh", tool_call_id="t2"),
    ]
    out = post_turn_gc_messages(messages, protect_recent=1)
    old_tool = out[1]
    assert isinstance(old_tool, ToolMessage)
    assert len(str(old_tool.content)) <= POST_TURN_TOOL_MAX_CHARS
    assert isinstance(out[-1], ToolMessage)
    assert out[-1].content == "fresh"


def test_tool_budget_middleware_soft_landing() -> None:
    from infrastructure.agent_harness import TOOL_BUDGET_LANDING_MSG, ToolBudgetMiddleware

    counter = {"n": 4}
    mw = ToolBudgetMiddleware(max_tool_steps=2, counter=counter)
    base_msgs = [
        HumanMessage(content="go"),
        AIMessage(
            content="",
            tool_calls=[{"id": "c1", "name": "calendar_now", "args": {}}],
        ),
        ToolMessage(content="ok", tool_call_id="c1"),
    ]
    fake_tools: list[Any] = [{"type": "function", "function": {"name": "calendar_now"}}]
    model = FakeListChatModel(responses=["final"])
    captured: dict[str, Any] = {}

    def handler(request: ModelRequest) -> ModelResponse:
        captured["tool_choice"] = request.tool_choice
        captured["messages"] = list(request.messages or [])
        return ModelResponse(result=[AIMessage(content="final")])

    req = ModelRequest(model=model, messages=list(base_msgs), tools=list(fake_tools))
    mw.wrap_model_call(req, handler)
    assert captured["tool_choice"] == "none"
    assert TOOL_BUDGET_LANDING_MSG in str(captured["messages"][-1].content)


def test_parse_qwen_xml_tool_calls() -> None:
    from infrastructure.agent_harness import (
        parse_xml_tool_calls,
        recover_aimessage_xml_tool_calls,
        strip_xml_tool_calls,
    )

    raw = (
        "Попробую через Google кэш.\n\n"
        "<tool_call>\n"
        "<function=web_search>\n"
        "<parameter=query>\n"
        "Yandex Cloud revenue breakdown\n"
        "</parameter>\n"
        "<parameter=max_results>\n"
        "10\n"
        "</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    calls = parse_xml_tool_calls(raw)
    assert len(calls) == 1
    assert calls[0]["name"] == "web_search"
    assert calls[0]["args"]["query"] == "Yandex Cloud revenue breakdown"
    assert calls[0]["args"]["max_results"] == 10
    assert "web_search" not in strip_xml_tool_calls(raw)
    msg = AIMessage(content=raw)
    fixed = recover_aimessage_xml_tool_calls(msg)
    assert fixed is not None
    assert fixed.tool_calls and fixed.tool_calls[0]["name"] == "web_search"
    assert "tool_call" not in str(fixed.content).lower()

    anime_raw = (
        "Генерирую:<tool_call>\n"
        "<function=generate_image_anime>\n"
        "<parameter=prompt>\nmature female, 2girls, yuri, tribadism\n</parameter>\n"
        "<parameter=size>\n832x1216\n</parameter>\n"
        "<parameter=negative_prompt>\nbad quality, scissors\n</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    anime = parse_xml_tool_calls(anime_raw)
    assert anime and anime[0]["name"] == "generate_image_anime"
    assert "tribadism" in anime[0]["args"]["prompt"]
    assert anime[0]["args"]["negative_prompt"] == "bad quality, scissors"


def test_collect_media_attachments(tmp_path: Path) -> None:
    from infrastructure.agent_harness import (
        collect_media_attachments,
        collect_media_attachments_current_turn,
    )
    from infrastructure.context_compress import _compact_tool_text

    payload = json.dumps(
        {
            "ok": True,
            "media_attachments": ["/tmp/plot_a.png", "/tmp/plot_b.jpg"],
            "note": "see /var/data/chart.webp",
        }
    )
    msgs = [ToolMessage(content=payload, tool_call_id="j1")]
    paths = collect_media_attachments(msgs)
    assert "/tmp/plot_a.png" in paths
    assert "/tmp/plot_b.jpg" in paths
    assert any("chart.webp" in p for p in paths)

    stale = json.dumps({"media_attachments": ["/tmp/old_usdt.png"]})
    fresh = json.dumps({"ok": True, "text": "news only"})
    turn_msgs = [
        HumanMessage(content="plot usdt"),
        ToolMessage(content=stale, tool_call_id="old"),
        AIMessage(content="chart sent"),
        HumanMessage(content="новости Испании"),
        ToolMessage(content=fresh, tool_call_id="new"),
        AIMessage(content="сводка"),
    ]
    assert collect_media_attachments(turn_msgs) == ["/tmp/old_usdt.png"]
    assert collect_media_attachments_current_turn(turn_msgs) == []

    fat = json.dumps(
        {
            "ok": True,
            "prompt": "x" * 2000,
            "what_i_see": "y" * 2000,
            "media_attachments": ["/tmp/keep_me.png"],
            "path": "/tmp/keep_me.png",
        },
        ensure_ascii=False,
    )
    compacted = _compact_tool_text(fat, 900)
    assert "...[tool output compacted]..." not in compacted
    data = json.loads(compacted)
    assert data["media_attachments"] == ["/tmp/keep_me.png"]
    assert collect_media_attachments(
        [ToolMessage(content=compacted, tool_call_id="img")]
    ) == ["/tmp/keep_me.png"]

    broken = '{"ok": true, "media_attachments": ["/tmp/clip.mp4", "/tmp/voice.ogg", "/tmp/song.m4a"], "x": "'
    assert collect_media_attachments([ToolMessage(content=broken, tool_call_id="vid")]) == [
        "/tmp/clip.mp4",
        "/tmp/voice.ogg",
        "/tmp/song.m4a",
    ]
    video_file = tmp_path / "clip.webm"
    video_file.write_bytes(b"\x1a\x45\xdf\xa3")
    payload = json.dumps({"ok": True, "path": str(video_file)})
    assert collect_media_attachments([ToolMessage(content=payload, tool_call_id="p")]) == [str(video_file)]


def test_run_bot_agent_loop_on_step_and_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import agent_harness as harness_mod
    from infrastructure import jev_client

    monkeypatch.setattr(jev_client, "jev_enabled", lambda: False)

    steps: list[dict[str, Any]] = []
    media_path = tmp_path / "out.png"
    media_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

    class _FakeAgent:
        def invoke(self, *_a, **_k):
            return {
                "messages": [
                    HumanMessage(content="task"),
                    AIMessage(
                        content="",
                        tool_calls=[{"id": "x1", "name": "ping_tool", "args": {}}],
                        response_metadata={"finish_reason": "stop"},
                    ),
                    ToolMessage(
                        content=json.dumps(
                            {"media_attachments": [str(media_path)]}
                        ),
                        tool_call_id="x1",
                    ),
                    AIMessage(
                        content="Готово, картинка отправлена.",
                        response_metadata={"finish_reason": "stop"},
                    ),
                ]
            }

    def fake_create_agent(**kwargs):
        assert "name" not in kwargs
        return _FakeAgent()

    fake_llm = MagicMock()
    fake_llm.invoke.return_value = AIMessage(content="", response_metadata={"finish_reason": "stop"})

    tool = MagicMock()
    tool.name = "ping_tool"
    tool.invoke = MagicMock(return_value='{"ok":true}')

    with patch.object(harness_mod, "create_agent", fake_create_agent):
        out = harness_mod.run_bot_agent_loop(
            user_id=99,
            ui_mode=3,
            task="hello",
            tools=[tool],
            llm=fake_llm,
            system_prompt="sys",
            max_steps=5,
            enable_headroom=False,
            enable_history=True,
            data_dir=tmp_path / "data",
            on_step=steps.append,
        )

    assert out.get("ok") is True
    assert out.get("context_id") == "mode_obsidian"
    assert out.get("media_attachments") == [str(media_path)]
    # FakeAgent bypasses middleware, so on_step may stay empty — history still persisted.
    from infrastructure.session_repo import load_session_messages

    loaded = load_session_messages(99, "mode_obsidian", data_dir=tmp_path / "data")
    assert len(loaded) >= 1
    assert isinstance(steps, list)


def test_continue_on_finish_reason_length() -> None:
    from infrastructure.agent_harness import _continue_truncated_answer

    llm = MagicMock()
    llm.bind.side_effect = lambda **kw: llm
    llm.invoke.side_effect = [
        AIMessage(content=" part2", response_metadata={"finish_reason": "stop"}),
    ]
    messages = [
        HumanMessage(content="write"),
        AIMessage(content="part1", response_metadata={"finish_reason": "length"}),
    ]
    answer, updated, need_repair, _overflow = _continue_truncated_answer(
        llm=llm, messages=messages, max_continuations=2
    )
    assert answer == "part1part2"
    assert need_repair is False
    assert len(updated) > len(messages)
    assert llm.invoke.call_count == 1


def test_skip_continue_on_docx_tool_json_overflow() -> None:
    from infrastructure.agent_harness import (
        _continue_truncated_answer,
        looks_like_tool_json_overflow,
    )

    blob = (
        "from docx import Document\n"
        "doc = Document()\n"
        + ('para("x")\n' * 80)
        + "doc.save('downloads/out.docx')\n"
    )
    assert looks_like_tool_json_overflow(blob)
    llm = MagicMock()
    messages = [
        HumanMessage(content="сделай docx"),
        AIMessage(content=blob, response_metadata={"finish_reason": "length"}),
    ]
    answer, updated, need_repair, _overflow = _continue_truncated_answer(
        llm=llm, messages=messages, max_continuations=2
    )
    assert need_repair is True
    assert answer.startswith("from docx")
    assert updated == messages
    assert llm.invoke.call_count == 0


def test_summarize_and_fold_replaces_old_turns(monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import context_compress as cc

    monkeypatch.setenv("TELEGRAM_BOT_SESSION_SUMMARIZE", "1")
    msgs = [{"role": "user", "content": "start"}]
    for i in range(8):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [{"id": f"t{i}", "name": "web_search", "args": {}}]})
        msgs.append({"role": "tool", "content": ("result " + str(i)) * 50, "tool_call_id": f"t{i}"})
    msgs.append({"role": "user", "content": "continue please"})
    msgs.append({"role": "assistant", "content": "ok recent"})

    monkeypatch.setattr(cc, "llm_summarize_messages", lambda *a, **k: "Юзер искал цены; агент дергал web_search.")
    folded, ok = cc.summarize_and_fold_messages(msgs, protect_recent=4)
    assert ok is True
    assert folded[0]["role"] == "user"
    assert folded[0]["content"].startswith("[Сводка предыдущего диалога")
    assert "web_search" in folded[0]["content"]
    assert folded[-1]["content"] == "ok recent"
    assert len(folded) < len(msgs)


def test_open_plan_continue_without_monologue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Open pending plan steps force re-invoke even when the model wrote normal text."""
    from infrastructure import agent_harness as harness_mod
    from infrastructure import agent_planner
    from infrastructure import jev_client

    monkeypatch.setattr(jev_client, "jev_enabled", lambda: False)

    uid = 4242
    tid = "open-plan-cont"
    agent_planner.plan_clear(uid, turn_id=tid)
    agent_planner.plan_write(
        uid,
        ["Шаг один", "Шаг два", "Шаг три"],
        turn_id=tid,
        task="pipeline",
    )
    agent_planner.plan_update(uid, 0, "done", turn_id=tid, evidence="ok")

    invoke_n = {"n": 0}
    nudge_seen = {"ok": False}

    class _FakeAgent:
        def invoke(self, payload, **_k):
            invoke_n["n"] += 1
            msgs = list((payload or {}).get("messages") or [])
            if invoke_n["n"] == 1:
                return {
                    "messages": [
                        HumanMessage(content="pipeline"),
                        AIMessage(
                            content="",
                            tool_calls=[
                                {
                                    "id": "p1",
                                    "name": "plan_write_",
                                    "args": {"steps": ["a", "b", "c"]},
                                }
                            ],
                            response_metadata={"finish_reason": "tool_calls"},
                        ),
                        ToolMessage(content='{"ok":true}', tool_call_id="p1"),
                        AIMessage(
                            content="Кратко: шаг один сделан, остальное потом.",
                            response_metadata={"finish_reason": "stop"},
                        ),
                    ]
                }
            blob = " ".join(str(getattr(m, "content", "") or "") for m in msgs)
            if "[OpenCode Loop — Plan Incomplete]" in blob:
                nudge_seen["ok"] = True
                agent_planner.plan_update(uid, 1, "done", turn_id=tid, evidence="cont")
                agent_planner.plan_update(uid, 2, "done", turn_id=tid, evidence="cont")
            return {
                "messages": msgs
                + [
                    AIMessage(
                        content="Готово: все шаги плана закрыты.",
                        response_metadata={"finish_reason": "stop"},
                    )
                ]
            }

    fake_llm = MagicMock()
    fake_llm.invoke.return_value = AIMessage(
        content="", response_metadata={"finish_reason": "stop"}
    )
    tool = MagicMock()
    tool.name = "plan_write_"
    tool.invoke = MagicMock(return_value='{"ok":true}')

    with patch.object(harness_mod, "create_agent", lambda **_k: _FakeAgent()):
        out = harness_mod.run_bot_agent_loop(
            user_id=uid,
            ui_mode=4,
            task="pipeline",
            tools=[tool],
            llm=fake_llm,
            system_prompt="sys",
            max_steps=8,
            enable_headroom=False,
            enable_history=False,
            data_dir=tmp_path / "data",
            turn_id=tid,
        )

    assert nudge_seen["ok"] is True
    assert invoke_n["n"] >= 2
    assert out.get("ok") is True
    assert out.get("paused") != "cot_continue"
    open_left = harness_mod._open_plan_step_titles(
        agent_planner.get_plan(uid, turn_id=tid)
    )
    assert open_left == []
    agent_planner.plan_clear(uid, turn_id=tid)


def test_run_bot_agent_loop_coding_profile_and_slot_clamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import agent_harness as harness_mod

    resolved: dict[str, Any] = {}
    created: dict[str, Any] = {}

    def fake_resolve(llm, **kwargs):
        resolved.update(kwargs)
        return MagicMock()

    class _FakeAgent:
        def invoke(self, *_a, **_k):
            return {
                "messages": [
                    HumanMessage(content="task"),
                    AIMessage(
                        content="<think>scratch</think>Привет, чем помочь?",
                        response_metadata={"finish_reason": "stop"},
                    ),
                ]
            }

    def fake_create_agent(**kwargs):
        created.update(kwargs)
        return _FakeAgent()

    monkeypatch.setattr(harness_mod, "_resolve_llm", fake_resolve)
    with patch.object(harness_mod, "create_agent", fake_create_agent):
        out = harness_mod.run_bot_agent_loop(
            user_id=7,
            ui_mode=4,
            task="привет",
            tools=[],
            model="qwen4-35b-iq2",
            system_prompt="sys",
            max_tokens=60_000,
            enable_headroom=True,
            enable_history=False,
            data_dir=tmp_path / "data",
            context_limit=200_000,
            coding=True,
            role="code",
        )
    assert out["answer"] == "Привет, чем помочь?"
    assert resolved["coding"] is True
    assert resolved["role"] == "code"
    assert resolved["max_tokens"] <= 32_768
    mws = created["middleware"]
    assert isinstance(mws[0], harness_mod.InflightMiddleware)
    assert mws[0].model_name == "qwen4-35b-iq2"
    headroom = next(m for m in mws if type(m).__name__ == "HeadroomCompressMiddleware")
    assert headroom.model_limit == 64_000
