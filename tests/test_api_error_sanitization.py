from __future__ import annotations

import sys
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from web import api


def test_mainw_health_hides_exception_detail():
    with patch.dict(sys.modules, {"infrastructure.local_llm": None}):
        out = api._mainw_health()
    assert out["status"] == "error"
    assert out["detail"] == api._CLIENT_ERR
    assert "secret" not in out["detail"]


def test_stack_hides_exception_detail():
    with patch.dict(sys.modules, {"infrastructure.context_compress": None}):
        with pytest.raises(HTTPException) as ei:
            api.get_stack()
    assert ei.value.status_code == 500
    assert ei.value.detail == api._CLIENT_ERR
    assert "traceback" not in str(ei.value.detail).lower()


def test_db_reset_hides_exception_detail(monkeypatch):
    import infrastructure.postgres_db as pg

    monkeypatch.setattr(pg, "postgres_enabled", lambda: True)
    monkeypatch.setattr(
        pg,
        "truncate_all_tables",
        lambda: (_ for _ in ()).throw(RuntimeError("pg-conn-string-leak")),
    )
    with pytest.raises(HTTPException) as ei:
        api.db_reset()
    assert ei.value.status_code == 500
    assert "pg-conn" not in str(ei.value.detail)
    assert ei.value.detail == api._CLIENT_ERR


def test_bot_restart_hides_exception_detail(tmp_path, monkeypatch):
    script = tmp_path / "restart.sh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setattr(api, "resolve_bot_restart_script", lambda: script)

    class FakeRequest:
        client = type("C", (), {"host": "127.0.0.1"})()

    with patch("subprocess.Popen", side_effect=OSError("cannot spawn secret-path")):
        with pytest.raises(HTTPException) as ei:
            api.bot_restart(FakeRequest())  # type: ignore[arg-type]
    assert ei.value.status_code == 500
    assert "secret-path" not in str(ei.value.detail)
    assert ei.value.detail == api._CLIENT_ERR
