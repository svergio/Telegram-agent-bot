from __future__ import annotations

from pathlib import Path

import pytest


def test_office_intent() -> None:
    from infrastructure.deliverable_preview import office_intent, strip_harness_task_noise

    assert office_intent("сделай мини-реферат в docx")
    assert office_intent("нужен PDF отчёт")
    assert office_intent("файл-отчёт word по климату")
    assert not office_intent("сколько будет 2+2?")
    assert not office_intent(
        "Просто ответь в чат догрузив файлы отдельно не надо docx чисто сводку мне сам дай"
    )
    assert not office_intent(
        "Нужна реклама ERA.\n\n[Harness] Stop narrating. Emit tool_calls. текст/файл."
    )
    assert not office_intent(
        "Сделай объявления для Авито и ВК, креатив картинкой."
    )
    # SQL/ETL briefs mention Excel/tables/отчёт but are not Word/Excel deliverables.
    assert not office_intent(
        "Практическое задание: Enterprise Data Platform Hard Senior SQL. "
        "5 источников (ERP/PostgreSQL, Finance/Excel). "
        "SQL-модель: fact-таблицы + отчёт quality-layer. Streamlit dashboard."
    )
    assert office_intent("Сделай excel документ с таблицей продаж в xlsx")
    assert not office_intent(
        "E-Commerce Transaction Intelligence: CSV, Plotly dashboard.html, "
        "transform.py, analytics.csv, тесты pytest, output/"
    )
    # [CODING TASK] ban text used to flip office_intent — must be stripped.
    etl = "сделай ETL + 5 CSV + dashboard.html"
    poisoned = (
        etl
        + "\n\n[CODING TASK] ЗАПРЕЩЕНО: office-docs, content.md как продукт, "
        "docx/xlsx/pdf. Это не реферат."
    )
    assert "docx" in poisoned.lower()
    assert "реферат" in poisoned.lower()
    cleaned = strip_harness_task_noise(poisoned)
    assert "docx" not in cleaned.lower()
    assert "реферат" not in cleaned.lower()
    assert office_intent(poisoned) is False
    assert office_intent(etl) is False


def test_coding_task_media_tail_stripped() -> None:
    from infrastructure.deliverable_preview import (
        file_artifact_intent,
        office_intent,
        strip_harness_task_noise,
    )

    task = (
        "ETL + CSV + dashboard.html\n\n"
        "[MEDIA TASK] Это реклама/медиа: черновик в scripts/content.md "
        "docx только если явно просили"
    )
    cleaned = strip_harness_task_noise(task)
    assert "MEDIA" not in cleaned
    assert "content.md" not in cleaned
    assert office_intent(task) is False
    assert file_artifact_intent(task) is True


def test_heuristic_rejects_office_without_file() -> None:
    from infrastructure.deliverable_preview import heuristic_deliverable_check

    out = heuristic_deliverable_check(
        task="Сделай реферат по экологии в docx",
        answer="Вот краткое содержание работы по теме.",
        media_paths=[],
        previews=[],
    )
    assert out["ok"] is False
    assert "office_intent_no_file" in out["reasons"]


def test_heuristic_rejects_essay_without_csv_artifacts() -> None:
    from infrastructure.deliverable_preview import (
        file_artifact_intent,
        heuristic_deliverable_check,
    )

    task = (
        "E-Commerce: сгенерируй CSV customers/products, SQL-витрину, "
        "dashboard.html в downloads/ и output/"
    )
    assert file_artifact_intent(task)
    essay = ("1. Витрина (SQL)\nКлючевая идея: payments…\n" * 40).strip()
    out = heuristic_deliverable_check(
        task=task,
        answer=essay,
        media_paths=[],
        previews=[],
    )
    assert out["ok"] is False
    assert "artifact_intent_no_file" in out["reasons"]
    assert "essay_without_artifacts" in out["reasons"]


def test_heuristic_rejects_wall_of_text_no_file() -> None:
    from infrastructure.deliverable_preview import heuristic_deliverable_check

    essay = ("Параграф про экологию. " * 80).strip()
    out = heuristic_deliverable_check(
        task="файл-отчёт word по климату",
        answer=essay,
        media_paths=[],
        previews=[],
    )
    assert out["ok"] is False
    assert "office_wall_of_text_no_file" in out["reasons"]


def test_heuristic_rejects_tool_json_overflow() -> None:
    from infrastructure.deliverable_preview import heuristic_deliverable_check

    blob = (
        "from docx import Document\n"
        "doc = Document()\n"
        + ('para("x")\n' * 80)
        + "doc.save('downloads/out.docx')\n"
    )
    out = heuristic_deliverable_check(
        task="привет",
        answer=blob,
        media_paths=[],
        previews=[],
    )
    assert out["ok"] is False
    assert "tool_json_overflow" in out["reasons"]


def test_heuristic_accepts_short_answer_with_docx(tmp_path: Path) -> None:
    from docx import Document

    from infrastructure.deliverable_preview import (
        heuristic_deliverable_check,
        preview_media_list,
    )

    ws = tmp_path / "ws"
    dl = ws / "downloads"
    dl.mkdir(parents=True)
    path = dl / "report.docx"
    doc = Document()
    doc.add_heading("Мини-реферат", 0)
    doc.add_paragraph("Краткий текст про экологию РФ.")
    doc.save(str(path))

    previews = preview_media_list([str(path)], workspace=ws)
    assert previews and previews[0]["exists"]
    assert "эколог" in (previews[0].get("preview") or "").lower() or "реферат" in (
        previews[0].get("preview") or ""
    ).lower()

    out = heuristic_deliverable_check(
        task="Сделай реферат в docx",
        answer="Готов мини-реферат, файл report.docx.",
        media_paths=[str(path)],
        previews=previews,
    )
    assert out["ok"] is True
    assert out["office_files_ok"] >= 1


def test_heuristic_rejects_essay_despite_file(tmp_path: Path) -> None:
    from docx import Document

    from infrastructure.deliverable_preview import (
        heuristic_deliverable_check,
        preview_media_list,
    )

    ws = tmp_path / "ws"
    dl = ws / "downloads"
    dl.mkdir(parents=True)
    path = dl / "report.docx"
    doc = Document()
    doc.add_paragraph("body")
    doc.save(str(path))
    previews = preview_media_list([str(path)], workspace=ws)
    essay = ("Длинный абзац ответа. " * 100).strip()
    out = heuristic_deliverable_check(
        task="docx реферат",
        answer=essay,
        media_paths=[str(path)],
        previews=previews,
    )
    assert out["ok"] is False
    assert "chat_essay_despite_file" in out["reasons"]


def test_preview_broken_empty_docx(tmp_path: Path) -> None:
    from infrastructure.deliverable_preview import (
        heuristic_deliverable_check,
        preview_media_list,
    )

    ws = tmp_path / "ws"
    dl = ws / "downloads"
    dl.mkdir(parents=True)
    path = dl / "empty.docx"
    path.write_bytes(b"")
    previews = preview_media_list([str(path)], workspace=ws)
    out = heuristic_deliverable_check(
        task="нужен docx файл",
        answer="Файл готов.",
        media_paths=[str(path)],
        previews=previews,
    )
    assert out["ok"] is False
    assert "office_file_broken" in out["reasons"]


def test_jev_verify_deliverable_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    import infrastructure.jev_client as jc
    from infrastructure import jev_gates

    monkeypatch.setattr(jc, "jev_enabled", lambda: False)
    out = jev_gates.jev_verify_deliverable("task", "answer", "(no files)")
    assert out.get("disabled") is True
    assert out.get("ok") is True


def test_pg_media_preview_counts_as_file_ok():
    from unittest.mock import patch

    from infrastructure.deliverable_preview import (
        heuristic_deliverable_check,
        preview_one,
    )

    blob = {
        "media_id": "abc",
        "user_id": 1,
        "filename": "img.png",
        "mime_type": "image/png",
        "data": b"\x89PNG" + b"0" * 100,
        "meta": {},
        "uri": "pg://media/abc",
    }
    with patch("infrastructure.postgres_db.load_media_blob", return_value=blob):
        prev = preview_one("pg://media/abc")
    assert prev["exists"] is True
    out = heuristic_deliverable_check(
        task="сделай мем Держи",
        answer="Готово — мем с надписью ДЕРЖИ.",
        media_paths=["pg://media/abc"],
        previews=[prev],
    )
    assert out["ok"] is True
    assert out["files_ok"] >= 1


def test_deliverable_fail_fallback_keeps_usable_answer(tmp_path: Path) -> None:
    from infrastructure.agent_harness import (
        DELIVERABLE_GATE_FAIL_CODE_RU,
        DELIVERABLE_GATE_FAIL_RU,
        _deliverable_fail_fallback,
    )

    answer, media = _deliverable_fail_fallback(
        user_id=1,
        task="Enterprise Data Platform SQL with Excel source and fact-таблицы",
        answer="Собрал SQL-модель и пайплайн ETL. См. scripts/model.sql.",
        media_attachments=[],
        data_dir=tmp_path,
        want_office=True,
    )
    assert answer != DELIVERABLE_GATE_FAIL_RU
    assert "SQL-модель" in answer

    code_fail, _ = _deliverable_fail_fallback(
        user_id=1,
        task="E-Commerce CSV DuckDB Plotly dashboard.html",
        answer="",
        media_attachments=[],
        data_dir=tmp_path,
        want_office=False,
    )
    assert code_fail == DELIVERABLE_GATE_FAIL_CODE_RU
    assert "docx" not in code_fail.lower()

    salvaged, _ = _deliverable_fail_fallback(
        user_id=1,
        task="E-Commerce CSV DuckDB",
        answer=(
            "Готово: метрики посчитаны, см. downloads/analytics.csv.\n"
            "import os\nos.makedirs('/workspace/data')"
        ),
        media_attachments=[],
        data_dir=tmp_path,
        want_office=False,
    )
    assert "метрики" in salvaged
    assert "import os" not in salvaged


def test_collect_media_survives_repair_human_message(tmp_path: Path) -> None:
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from infrastructure.agent_harness import collect_media_attachments_current_turn

    prior = [HumanMessage(content="old")]
    turn = [
        HumanMessage(content="task"),
        AIMessage(content="", tool_calls=[{"name": "workspace_write", "args": {}, "id": "1"}]),
        ToolMessage(
            content='{"ok": true, "path": "downloads/model.sql", "media_attachments": ["downloads/model.sql"]}',
            tool_call_id="1",
        ),
        HumanMessage(content="[Deliverable Gate]: fix"),
        AIMessage(content="готово"),
    ]
    msgs = prior + turn
    paths = collect_media_attachments_current_turn(msgs, after_index=len(prior))
    assert any("model.sql" in p for p in paths)
    # Last-HumanMessage boundary would drop the ToolMessage — after_index must not.
    late_only = collect_media_attachments_current_turn(msgs)
    assert not any("model.sql" in p for p in late_only)
