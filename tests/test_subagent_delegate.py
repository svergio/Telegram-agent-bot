from __future__ import annotations

import json
import os
import threading
import time
from typing import Any
from unittest.mock import patch

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")
os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "0")


def test_child_tool_allowlists_exclude_heavy() -> None:
    from infrastructure.tools_subagent import build_child_tools

    for role in ("research", "write", "code"):
        names = {t.name for t in build_child_tools(role, user_id=1, chat_max=False)}
        assert "generate_image_qwen" not in names
        assert "generate_image_anime" not in names
        assert "deep_research" not in names
        assert "delegate_subagent" not in names
        assert "openosint_run" not in names
        assert "clarify_ask_" not in names
        assert "serena_repl" in names
        if role != "code":
            assert "plan_write_" not in names

    research = {t.name for t in build_child_tools("research", user_id=1)}
    assert "web_search" in research
    assert "fetch_url" in research
    assert "serena_repl" in research
    assert "duckdb_query" in research
    assert "duckdb_schema" in research
    assert "workspace_run" not in research

    write = {t.name for t in build_child_tools("write", user_id=1)}
    assert "workspace_write" in write
    assert "web_search" in write
    assert "serena_repl" in write
    assert "jupyter_exec" not in write
    assert "duckdb_query" not in write

    code = {t.name for t in build_child_tools("code", user_id=1)}
    assert "workspace_run" in code
    assert "jupyter_exec" in code
    assert "serena_repl" in code
    assert "duckdb_query" in code
    assert "duckdb_schema" in code
    assert "plan_write_" in code
    assert "plan_update_" in code
    assert "list_skills" in code
    assert "load_skill" in code

    code_max = {t.name for t in build_child_tools("code", user_id=1, chat_max=True)}
    assert "workspace_bash" in code_max
    assert "workspace_install" in code_max
    assert "plan_write_" in code_max


def test_resolve_child_model_rejects_inkling(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    monkeypatch.setenv("BOT_CHAT_MODEL", "qwen4-35b-iq2")
    monkeypatch.setenv("BOT_SUBAGENT_MODEL", "inkling-2-mini")
    assert ts.resolve_child_model(chat_max=False) == "qwen4-35b-iq2"

    monkeypatch.setenv("BOT_SUBAGENT_MODEL", "")
    assert ts.resolve_child_model(chat_max=False) == "qwen4-35b-iq2"


def test_resolve_child_model_code_max_uses_qwen4_coder(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    monkeypatch.setenv("BOT_CHAT_MODEL", "qwen4-35b-iq2")
    monkeypatch.setenv("BOT_CHAT_MODEL_MAX", "qwen4-35b-uncensored")
    monkeypatch.setenv("BOT_CODER_MODEL_MAX", "qwen4-coder")
    monkeypatch.delenv("BOT_SUBAGENT_MODEL", raising=False)

    assert ts.resolve_child_model("code", chat_max=True) == "qwen4-coder"
    assert ts.resolve_child_model("code", chat_max=False) != "qwen4-coder"
    assert "qwen4-coder" not in ts.resolve_child_model("research", chat_max=True).casefold()
    assert "qwen4-coder" not in ts.resolve_child_model("write", chat_max=True).casefold()


def test_mode4_registers_delegate_subagent() -> None:
    from application.mode_orchestrator import build_tools_for_mode, system_prompt_for_mode

    names = {t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp")}
    assert "delegate_subagent" in names
    prompt = system_prompt_for_mode(4)
    assert "delegate_subagent" in prompt
    assert "delegate_subagent" in system_prompt_for_mode(4, chat_max=True)


def test_mode4_opencode_loop_prompt_keywords() -> None:
    from application.mode_orchestrator import system_prompt_base_for_mode

    for chat_max in (False, True):
        text = system_prompt_base_for_mode(4, chat_max=chat_max)
        assert "plan_write_" in text
        assert "plan_update_" in text
        assert "serena_repl" in text
        assert "s.fs" in text and "s.edit" in text and "s.shell" in text and "s.lsp" in text
        assert "think briefly" in text
        assert "observe" in text.lower()
        assert "pending" in text.lower()
        assert "not a substitute" not in text.lower()
        assert "OpenCode loop" in text
        assert "skeleton" in text.lower()
        assert "append" in text.lower()
        assert "OFFICE vs CODE" in text or "office vs code" in text.lower()
        assert "sandbox-coding" in text
        assert "<tool_call>" in text
        assert "downloads/" in text


def test_run_subagent_returns_summary_json(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "2")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "6")

    def fake_loop(**kwargs: Any) -> dict[str, Any]:
        assert kwargs.get("enable_history") is False
        assert kwargs.get("enable_headroom") is False
        assert "inkling" not in str(kwargs.get("model") or "").casefold()
        names = {getattr(t, "name", "") for t in (kwargs.get("tools") or [])}
        assert "generate_image_qwen" not in names
        assert "deep_research" not in names
        return {
            "ok": True,
            "answer": "Done. Saved downloads/referat.md",
            "trace": [],
            "media_attachments": [],
        }

    with patch(
        "infrastructure.agent_harness.run_bot_agent_loop",
        side_effect=fake_loop,
    ):
        out = ts.run_subagent(
            "write",
            "напиши реферат про LLM",
            user_id=42,
            chat_max=False,
        )

    assert out["ok"] is True
    assert out["role"] == "write"
    assert "downloads/referat.md" in out["files"]
    assert "Done" in out["summary"]


def test_subagent_semaphore_caps_parallel(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "1")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "4")

    active = 0
    max_active = 0
    lock = threading.Lock()

    def fake_loop(**_kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.15)
        with lock:
            active -= 1
        return {"ok": True, "answer": "ok", "trace": [], "media_attachments": []}

    with patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=fake_loop):
        threads: list[threading.Thread] = []
        results: list[dict[str, Any]] = []

        def worker() -> None:
            results.append(
                ts.run_subagent("research", "find X", user_id=1, chat_max=True)
            )

        for _ in range(3):
            t = threading.Thread(target=worker)
            threads.append(t)
            t.start()
        for t in threads:
            t.join(timeout=10)

    assert len(results) == 3
    assert all(r.get("ok") for r in results)
    assert max_active == 1


def test_config_subagent_helpers(monkeypatch) -> None:
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "3")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "12")
    monkeypatch.setenv("BOT_CHAT_MODEL", "qwen4-35b-iq2")
    monkeypatch.delenv("BOT_SUBAGENT_MODEL", raising=False)
    from config import (
        effective_subagent_parallel,
        subagent_max_parallel,
        subagent_max_steps,
        subagent_model,
    )

    assert subagent_max_parallel() == 3
    assert effective_subagent_parallel(chat_max=False) == 1
    assert effective_subagent_parallel(chat_max=True) == 3
    assert subagent_max_steps() == 12
    assert subagent_model() == "qwen4-35b-iq2"


def test_normal_mode_subagent_parallel_is_one(monkeypatch) -> None:
    from infrastructure import tools_subagent as ts

    ts.reset_subagent_semaphore_for_tests()
    monkeypatch.setenv("BOT_SUBAGENT_MAX_PARALLEL", "4")
    monkeypatch.setenv("BOT_SUBAGENT_MAX_STEPS", "4")

    active = 0
    max_active = 0
    lock = threading.Lock()

    def fake_loop(**_kwargs: Any) -> dict[str, Any]:
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.12)
        with lock:
            active -= 1
        return {"ok": True, "answer": "ok", "trace": [], "media_attachments": []}

    with patch("infrastructure.agent_harness.run_bot_agent_loop", side_effect=fake_loop):
        threads = [
            threading.Thread(
                target=lambda: ts.run_subagent(
                    "research", "x", user_id=1, chat_max=False
                )
            )
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

    assert max_active == 1
