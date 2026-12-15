from __future__ import annotations

from application.mode_orchestrator import build_tools_for_mode, task_needs_plan


def test_etl_with_tests_is_coding_not_creative() -> None:
    flags = task_needs_plan(
        "Сделай ETL + 5 CSV + dashboard.html, проверь тестами",
        {"disabled": True},
    )
    assert flags["coding_hits"] >= 2
    assert flags["creative_hits"] < 2
    assert flags["need_plan"] is True


def test_python_fastapi_counts_as_coding() -> None:
    flags = task_needs_plan(
        "напиши FastAPI сервис на python с функцией health",
        {"disabled": True},
    )
    assert flags["coding_hits"] >= 2


def test_coding_tail_has_no_office_words() -> None:
    """Simulate mode_orchestrator append; intent strip must neutralize office markers."""
    from infrastructure.deliverable_preview import office_intent, strip_harness_task_noise

    user = "сделай ETL + 5 CSV + dashboard.html"
    tail = (
        "\n[CODING TASK] Preloaded: sandbox-coding. "
        "Product = files on disk via tools; not a text report instead of files."
    )
    agent_task = user + tail
    assert office_intent(agent_task) is False
    assert "docx" not in strip_harness_task_noise(agent_task).lower()
    assert "реферат" not in strip_harness_task_noise(agent_task).lower()


def test_file_artifact_output_dir_and_language() -> None:
    from infrastructure.deliverable_preview import file_artifact_intent

    assert file_artifact_intent("положи всё в output/") is True
    assert file_artifact_intent("сгенерируй csv и дашборд") is True
    assert file_artifact_intent("привет") is False


def test_clarify_block_strips_clarify_tool() -> None:
    tools = build_tools_for_mode(
        4,
        user_id=1,
        chat_id=1,
        backend="/tmp",
        clarify_block=True,
        task="x\n\n[clarify] Уточнения пользователя:\n- a: b",
    )
    names = {getattr(t, "name", "") for t in tools}
    assert "clarify_ask_" not in names
