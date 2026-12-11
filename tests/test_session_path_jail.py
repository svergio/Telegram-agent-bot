from __future__ import annotations

from pathlib import Path

import pytest

from infrastructure.session_repo import (
    CONTEXT_MODE_4,
    _assert_under_sessions_root,
    clear_session,
    session_path,
    sessions_root,
)


def test_session_path_stays_under_root(tmp_path: Path):
    path = session_path(42, CONTEXT_MODE_4, data_dir=tmp_path)
    root = sessions_root(tmp_path).resolve()
    assert path.resolve().relative_to(root)
    assert path.name == f"{CONTEXT_MODE_4}.jsonl"


def test_assert_under_sessions_root_rejects_escape(tmp_path: Path):
    outsider = tmp_path / "outside.jsonl"
    outsider.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes"):
        _assert_under_sessions_root(outsider, data_dir=tmp_path)


def test_clear_session_unlinks_jailed_path(tmp_path: Path):
    path = session_path(9, CONTEXT_MODE_4, data_dir=tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"role":"user"}\n', encoding="utf-8")
    clear_session(9, CONTEXT_MODE_4, data_dir=tmp_path)
    assert not path.is_file()
