from __future__ import annotations

import json
from pathlib import Path

from infrastructure.office_autosave import (
    CONTENT_REL,
    autosave_document_body,
    extract_overflow_document_body,
    looks_like_document_body,
    maybe_rewrite_oversized_workspace_tool_calls,
)
from langchain_core.messages import AIMessage


def test_extract_from_parse_error_last_read():
    blob = (
        'Failed to parse tool call arguments as JSON: parse error; '
        'last read: \'"# РЕФЕРАТ\\n\\n## Введение\\n\\n' + ("текст " * 200) + "'"
    )
    body = extract_overflow_document_body(blob)
    assert "РЕФЕРАТ" in body
    assert looks_like_document_body(body)


def test_autosave_writes_content_md(tmp_path: Path):
    body = "# РЕФЕРАТ\n\n## Введение\n\n" + ("абзац про экологию. " * 80)
    info = autosave_document_body(42, body, data_dir=tmp_path, ensure_builder=True)
    assert info["ok"] is True
    from infrastructure.tools_workspace import workspace_root

    root = workspace_root(42, data_dir=tmp_path)
    text = (root / CONTENT_REL).read_text(encoding="utf-8")
    assert "РЕФЕРАТ" in text
    build = (root / "scripts" / "build_doc.py").read_text(encoding="utf-8")
    assert "content.md" in build


def test_rewrite_drops_huge_workspace_write(tmp_path: Path):
    huge = "# Title\n\n" + ("line\n" * 400)
    msg = AIMessage(
        content="",
        tool_calls=[
            {
                "name": "workspace_write",
                "args": {"filename": "scripts/content.md", "content": huge},
                "id": "t1",
                "type": "tool_call",
            }
        ],
    )
    fixed, saved = maybe_rewrite_oversized_workspace_tool_calls(
        msg, user_id=7, data_dir=tmp_path
    )
    assert saved and saved.get("ok")
    assert fixed.tool_calls == []


def test_draft_autosave_skips_docx_builder(tmp_path: Path):
    from infrastructure.office_autosave import (
        autosave_document_body,
        draft_summary_ru,
        repair_nudge_after_autosave,
    )
    from infrastructure.tools_workspace import workspace_root

    body = "# Объявления ERA\n\n" + ("текст объявления. " * 80)
    info = autosave_document_body(
        9, body, data_dir=tmp_path, ensure_builder=False
    )
    assert info["ok"] is True
    assert info.get("mode") == "draft"
    assert info.get("draft_text")
    root = workspace_root(9, data_dir=tmp_path)
    assert (root / "scripts" / "content.md").is_file()
    assert not (root / "scripts" / "build_doc.py").exists()
    nudge = repair_nudge_after_autosave(info)
    assert "workspace_run" not in nudge
    assert "referat.docx" not in nudge
    assert "чат" in nudge.lower() or "chat" in nudge.lower()
    summary = draft_summary_ru(info)
    assert "эколог" not in summary.lower()
    assert "Объявления" in summary or "content.md" in summary


def test_deliverable_fail_fallback_keeps_media_and_draft(tmp_path: Path):
    from infrastructure.agent_harness import _deliverable_fail_fallback
    from infrastructure.office_autosave import autosave_document_body
    from infrastructure.tools_workspace import workspace_root

    body = "# ERA ads\n\n" + ("объявление монтажникам. " * 50)
    autosave_document_body(11, body, data_dir=tmp_path, ensure_builder=False)
    media = ["pg://media/abc123"]
    answer, out_media = _deliverable_fail_fallback(
        user_id=11,
        task="не надо docx просто в чат",
        answer="",
        media_attachments=media,
        data_dir=tmp_path,
        want_office=False,
    )
    assert "ERA" in answer or "объявление" in answer.lower()
    assert out_media == media
    assert (workspace_root(11, data_dir=tmp_path) / "scripts" / "content.md").is_file()
