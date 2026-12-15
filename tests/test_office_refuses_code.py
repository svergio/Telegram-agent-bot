from __future__ import annotations

from pathlib import Path

from infrastructure.code_autosave import SKELETON_APPEND_RULE, looks_like_code_data_blob
from infrastructure.office_autosave import (
    looks_like_document_body,
    try_autosave_from_blobs,
)


def test_python_etl_is_not_document() -> None:
    body = (
        "#!/usr/bin/env python3\n"
        '"""Generate CSV files."""\n'
        "import os, csv\n"
        "os.makedirs('output', exist_ok=True)\n"
        "customers = [('customer_id','name'), (101,'Ivan')]\n"
        + ("# pad\n" * 40)
    )
    assert looks_like_code_data_blob(body)
    assert looks_like_document_body(body) is False


def test_try_autosave_skips_code_blob(tmp_path: Path) -> None:
    blob = (
        "Failed to parse tool call arguments as JSON: last read: '\""
        "#!/usr/bin/env python3\\nimport os, csv\\n"
        "customers = [(\\\"a\\\",\\\"b\\\")]\\n"
        + ("x = 1\\n" * 50)
    )
    assert try_autosave_from_blobs(77, blob, data_dir=tmp_path, build=False) is None
    assert "skeleton" in SKELETON_APPEND_RULE.lower()
