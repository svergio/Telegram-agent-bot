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
