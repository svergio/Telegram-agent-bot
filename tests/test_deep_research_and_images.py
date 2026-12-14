from __future__ import annotations

import json
import os
from typing import Any
from unittest.mock import MagicMock, patch

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")
os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "0")


def test_image_search_prefers_images_instance_then_fallback(monkeypatch) -> None:
    from infrastructure import tools_external as ext

    monkeypatch.setenv("SEARXNG_IMAGES_URL", "http://127.0.0.1:4002")
    monkeypatch.setenv("SEARXNG_URL", "http://127.0.0.1:4000")
    calls: list[str] = []

    def fake_json(url: str, *, timeout: float = 45.0):
        calls.append(url)
        if "4002" in url:
            raise OSError("images down")
        return {
            "results": [
                {
                    "title": "Cat",
                    "img_src": "https://cdn.example/cat.jpg",
                    "thumbnail_src": "https://cdn.example/cat_t.jpg",
                    "url": "https://example.com/cat",
                    "engine": "bing images",
                }
            ]
        }

    with patch.object(ext, "_http_get_json", side_effect=fake_json):
        out = ext.tool_image_search("cat", max_results=1)

    assert "4002" in calls[0]
    assert "4000" in calls[1]
    assert "categories=images" in calls[0]
    assert "https://cdn.example/cat.jpg" in out
    assert "Cat" in out


def test_image_search_registered_in_external_tools() -> None:
    from infrastructure.tools_external import build_external_tools, default_external_tool_names

    names = {t.name for t in build_external_tools()}
    assert "image_search" in names
    assert "image_search" in default_external_tool_names()


def test_config_helpers_images_and_scout(monkeypatch) -> None:
    monkeypatch.setenv("SEARXNG_IMAGES_URL", "http://127.0.0.1:4002")
    from config import research_scout_model, searxng_images_url

    assert searxng_images_url().endswith(":4002") or "4002" in searxng_images_url()
    assert research_scout_model()


def test_mode4_registers_deep_research_tool() -> None:
    from application.mode_orchestrator import build_tools_for_mode, system_prompt_for_mode

    names = {t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp")}
    assert "deep_research" in names
    assert "delegate_subagent" in names
    assert "image_search" in names
    assert "deep_research" in system_prompt_for_mode(4)
    assert "deep_research" in system_prompt_for_mode(4, chat_max=True)
    assert "delegate_subagent" in system_prompt_for_mode(4)


def test_resolve_scout_falls_back_when_unavailable() -> None:
    from infrastructure import deep_research as dr

    with (
        patch.object(dr, "research_scout_model", return_value="inkling-2-mini"),
        patch.object(dr, "model_is_ready", return_value=False),
        patch.object(dr, "_list_api_models", return_value=["qwen4-35b-iq2"]),
    ):
        assert dr.resolve_scout_model("qwen4-35b-iq2") == "qwen4-35b-iq2"


def test_run_deep_research_rounds_emit_on_step() -> None:
    from infrastructure import deep_research as dr

    events: list[dict[str, Any]] = []

    class _Lead:
        def __init__(self) -> None:
            self.n = 0

        def invoke(self, _msgs):
            self.n += 1
            msg = MagicMock()
            if self.n == 1:
                msg.content = json.dumps(
                    {"directions": ["a", "b"], "scout_brief": "find facts"},
                    ensure_ascii=False,
                )
            elif self.n == 2:
                msg.content = json.dumps(
                    {"sufficient": True, "gaps": [], "next_brief": ""},
                    ensure_ascii=False,
                )
            else:
                msg.content = "Итог: факт [Источник](https://ex.example/a)"
            return msg

    scout_result = {
        "ok": True,
        "answer": "Карточка: title=A url=https://ex.example/a key_facts=1",
        "trace": [{"step": 1, "tool": "web_search", "args": "{}", "result": "https://ex.example/a"}],
        "media_attachments": ["/tmp/img.png"],
    }

    with (
        patch.object(dr, "chat_model", return_value="lead-model"),
        patch.object(dr, "resolve_scout_model", return_value="lead-model"),
        patch.object(dr, "make_chat_openai", side_effect=AssertionError("should use injected lead")),
        patch.object(dr, "_run_scout_round", return_value={
            "ok": True,
            "notes": scout_result["answer"],
            "trace": scout_result["trace"],
            "media_attachments": scout_result["media_attachments"],
            "urls": ["https://ex.example/a"],
        }),
        patch.object(dr, "prepare_swap_for_model", return_value={"ok": True}),
    ):
        out = dr.run_deep_research(
            "что такое X",
            user_id=7,
            chat_max=False,
            max_rounds=2,
            on_step=events.append,
            lead_llm=_Lead(),
            scout_llm=MagicMock(),
        )

    assert out["ok"] is True
    assert "Итог" in out["answer"]
    assert out["media_attachments"] == ["/tmp/img.png"]
    assert any(e.get("phase") == "research_round" for e in events)
    rr = next(e for e in events if e.get("phase") == "research_round")
    assert rr["round"] == 1
    assert rr["max_rounds"] == 2
    assert rr["sources_count"] >= 1


def test_run_deep_research_two_rounds_when_insufficient() -> None:
    from infrastructure import deep_research as dr

    class _Lead:
        def __init__(self) -> None:
            self.n = 0

        def invoke(self, _msgs):
            self.n += 1
            msg = MagicMock()
            # plan1, review1(insufficient), plan2, review2(force), synth
            if self.n in (1, 3):
                msg.content = json.dumps(
                    {"directions": [f"d{self.n}"], "scout_brief": f"brief{self.n}"},
                    ensure_ascii=False,
                )
            elif self.n == 2:
                msg.content = json.dumps(
                    {"sufficient": False, "gaps": ["need more"], "next_brief": "dig deeper"},
                    ensure_ascii=False,
                )
            elif self.n == 4:
                msg.content = json.dumps(
                    {"sufficient": False, "gaps": [], "next_brief": ""},
                    ensure_ascii=False,
                )
            else:
                msg.content = "Финальная сводка с цитатами"
            return msg

    scout_calls: list[str] = []

    def fake_scout(**kwargs):
        scout_calls.append(kwargs.get("brief") or "")
        return {
            "ok": True,
            "notes": f"notes for {kwargs.get('brief')}",
            "trace": [],
            "media_attachments": [],
            "urls": [f"https://ex.example/r{len(scout_calls)}"],
        }

    events: list[dict] = []
    with (
        patch.object(dr, "chat_model", return_value="lead"),
        patch.object(dr, "resolve_scout_model", return_value="lead"),
        patch.object(dr, "_run_scout_round", side_effect=fake_scout),
        patch.object(dr, "prepare_swap_for_model", return_value={"ok": True}),
    ):
        out = dr.run_deep_research(
            "topic",
            user_id=1,
            max_rounds=2,
            on_step=events.append,
            lead_llm=_Lead(),
        )

    assert out["ok"] is True
    assert len(scout_calls) == 2
    assert "dig deeper" in scout_calls[1]
    rounds = [e for e in events if e.get("phase") == "research_round"]
    assert [r["round"] for r in rounds] == [1, 2]


def test_build_scout_tools_filters_allowlist() -> None:
    from infrastructure import deep_research as dr

    class T:
        def __init__(self, name: str):
            self.name = name

    with (
        patch("infrastructure.tools_external.build_external_tools", return_value=[T("web_search"), T("duckdb_query")]),
        patch("infrastructure.tools_workspace.build_workspace_tools", return_value=[T("workspace_write"), T("workspace_list")]),
    ):
        names = {t.name for t in dr.build_scout_tools(user_id=1, chat_max=False)}
    assert names == {"web_search", "workspace_write"}


def test_searxng_images_compose_in_repo() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    tools = (root / "docker" / "docker-compose.tools.yml").read_text(encoding="utf-8")
    settings = (root / "docker" / "searxng" / "settings-images.yml").read_text(encoding="utf-8")
    assert "searxng-images:" in tools
    assert "bing images" in settings
    assert "image_proxy: true" in settings
