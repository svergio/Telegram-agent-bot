from __future__ import annotations

import os

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")
os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "0")


def test_coder_config_helpers(monkeypatch) -> None:
    monkeypatch.setenv("BOT_CODER_MODEL_MAX", "qwen4-coder")
    monkeypatch.setenv("BOT_CODER_CONTEXT_LIMIT", "200000")
    monkeypatch.setenv("BOT_CHAT_MODEL", "qwen4-35b-iq2")
    monkeypatch.delenv("BOT_SUBAGENT_MODEL", raising=False)
    from config import coder_context_limit, coder_model, coder_subagent_max_steps

    assert coder_model(chat_max=True) == "qwen4-coder"
    assert coder_model(chat_max=False) == "qwen4-35b-iq2"
    assert coder_context_limit() == 200_000
    assert coder_subagent_max_steps(chat_max=True) == 20
    monkeypatch.delenv("BOT_CODER_CONTEXT_LIMIT")
    assert coder_context_limit() == 64_000


def test_coding_tier_heuristics() -> None:
    from application.mode_orchestrator import task_has_git_repo, task_needs_plan

    basic = task_needs_plan("посчитай сумму numpy массива в jupyter")
    assert basic["coding_tier"] in {"jupyter_basic", "complex_coder", "none"}

    heavy = task_needs_plan(
        "сделай ETL pipeline transform.py + pytest + plotly dashboard csv"
    )
    assert heavy["coding_tier"] == "complex_coder"
    assert heavy["need_plan"] is True

    with_triage = task_needs_plan(
        "напиши скрипт",
        {"coding_tier": "jupyter_basic", "domain_intent": "code_exec"},
    )
    assert with_triage["coding_tier"] == "jupyter_basic"

    git_msg = (
        "посмотри https://github.com/svergio/Telegram-agent-bot и почини баг в sandbox"
    )
    assert task_has_git_repo(git_msg) is True
    git_plan = task_needs_plan(git_msg)
    assert git_plan["git_repo"] is True
    assert git_plan["coding_tier"] == "complex_coder"
    assert git_plan["need_plan"] is True
    assert git_plan["coding_hits"] >= 2

    # JEv saying jupyter must not win over an explicit repo URL
    override = task_needs_plan(
        git_msg,
        {"coding_tier": "jupyter_basic", "domain_intent": "code_exec"},
    )
    assert override["coding_tier"] == "complex_coder"
    assert override["git_repo"] is True


def test_git_repo_steering_text_in_max_path(monkeypatch) -> None:
    """MAX path must inject clone→scout→coder when user pastes a GitHub URL."""
    from application import mode_orchestrator as mo

    captured: dict = {}

    def fake_loop(**kwargs):
        captured["task"] = kwargs.get("task") or ""
        captured["system_prompt"] = kwargs.get("system_prompt") or ""
        captured["coding"] = kwargs.get("coding")
        return {
            "ok": True,
            "answer": "ok",
            "steps": [],
            "media_paths": [],
            "session_reset": False,
        }

    monkeypatch.setattr(mo, "run_bot_agent_loop", fake_loop)
    monkeypatch.setattr(
        mo,
        "build_tools_for_mode",
        lambda *a, **k: [],
    )

    class _Backend:
        pass

    mo.run_agent_turn(
        user_id=1,
        ui_mode=4,
        task="Вот репо https://github.com/owner/demo — разберись и сделай PR",
        chat_id=1,
        backend=_Backend(),
        chat_max=True,
    )
    task = captured["task"]
    assert "[GIT REPO -> CLONE SCOUT THEN CODE]" in task
    assert "git clone" in task
    assert 'delegate_subagent(role="code"' in task
    assert "qwen4-coder" in task
    assert "sandbox-github" in task
    assert captured["coding"] is True


def test_complex_coding_max_prompt_uses_slot_budget(monkeypatch) -> None:
    from application import mode_orchestrator as mo

    captured: dict = {}

    def fake_loop(**kwargs):
        captured.update(kwargs)
        return {"ok": True, "answer": "ok", "steps": [], "media_paths": [], "session_reset": False}

    monkeypatch.setattr(mo, "run_bot_agent_loop", fake_loop)
    monkeypatch.setattr(mo, "build_tools_for_mode", lambda *a, **k: [])

    class _Backend:
        pass

    mo.run_agent_turn(
        user_id=1,
        ui_mode=4,
        task="сделай ETL pipeline transform.py + pytest + plotly dashboard csv",
        chat_id=1,
        backend=_Backend(),
        chat_max=True,
    )
    assert "[COMPLEX CODING -> QWEN4-CODER]" in captured["task"]
    assert "200k" not in captured["task"]
    assert "~64k" in captured["task"]
    assert captured["coding"] is True


def test_workspace_run_timeouts_and_args() -> None:
    from infrastructure import tools_workspace as tw

    assert tw._clip_run_timeout(999, chat_max=True) == 300
    assert tw._clip_bash_timeout(999, chat_max=True) == 300
    assert tw._safe_cli_args("a b 'c d'") == "a b 'c d'"
    try:
        tw._safe_cli_args("unterminated '")
        assert False, "expected ValueError"
    except ValueError:
        pass
