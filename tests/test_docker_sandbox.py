from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from infrastructure import tools_workspace as ws


def test_sandbox_container_running_false_without_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "_docker_bin", lambda: None)
    assert ws._sandbox_container_running() is False


def test_sandbox_container_running_inspect_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "_docker_bin", lambda: "/usr/bin/docker")

    def fake_run(cmd, **kwargs):
        assert cmd[:3] == ["/usr/bin/docker", "inspect", "-f"]
        return MagicMock(returncode=0, stdout="true\n", stderr="")

    monkeypatch.setattr(ws.subprocess, "run", fake_run)
    assert ws._sandbox_container_running() is True


def test_ensure_sandbox_skips_when_auto_start_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ws, "_sandbox_container_running", lambda: False)
    monkeypatch.setattr(ws, "_docker_bin", lambda: "/usr/bin/docker")
    monkeypatch.setenv("CODE_SANDBOX_AUTO_START", "0")
    assert ws._ensure_sandbox_container() is False


def test_workspace_edit_unique_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(9, "patch.py", "alpha\nbeta\n", data_dir=tmp_path)
    out = json.loads(ws.workspace_edit(9, "scripts/patch.py", "beta", "BETA", data_dir=tmp_path))
    assert out["ok"] is True
    body = ws.workspace_read(9, "scripts/patch.py", data_dir=tmp_path)
    assert "BETA" in body and "beta" not in body


def test_workspace_edit_rejects_ambiguous(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    ws.workspace_write(9, "dup.py", "x\nx\n", data_dir=tmp_path)
    with pytest.raises(ValueError, match="matches 2"):
        ws.workspace_edit(9, "scripts/dup.py", "x", "y", data_dir=tmp_path)


def test_workspace_write_allows_md_and_rejects_exe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    out = json.loads(ws.workspace_write(9, "notes.md", "# hi\n", data_dir=tmp_path))
    assert out["path"] == "scripts/notes.md"
    with pytest.raises(ValueError, match="extension"):
        ws.workspace_write(9, "run.exe", "x", data_dir=tmp_path)


def test_workspace_run_uses_docker_when_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: True)
    calls: list[tuple] = []

    def fake_sandbox(user_id, rel_path, *, timeout, ext):
        calls.append((user_id, rel_path, timeout, ext))
        return json.dumps({"ok": True, "stdout": "docker-ok", "backend": "docker"})

    monkeypatch.setattr(ws, "_run_script_sandbox", fake_sandbox)
    ws.workspace_write(42, "t.py", "print(1)\n", data_dir=tmp_path)
    raw = ws.workspace_run(42, "scripts/t.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["backend"] == "docker"
    assert calls and calls[0][1] == "scripts/t.py"


def test_workspace_run_local_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(42, "t.py", "print(9)\n", data_dir=tmp_path)
    raw = ws.workspace_run(42, "scripts/t.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert data["backend"] == "local"
    assert "9" in data["stdout"]


def test_workspace_bash_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    raw = ws.workspace_bash(1, "echo hello_sandbox", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert "hello_sandbox" in data["stdout"]
    assert data["backend"] == "local"


def test_workspace_bash_docker_exec(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: True)

    def fake_exec(user_id, bash_body, *, timeout):
        assert "echo via docker" in bash_body
        return MagicMock(returncode=0, stdout="via-docker\n", stderr="")

    monkeypatch.setattr(ws, "_docker_exec_bash", fake_exec)
    raw = ws.workspace_bash(1, "echo via docker", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["backend"] == "docker"
    assert "via-docker" in data["stdout"]


def test_build_workspace_tools_max_includes_bash_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    normal = {t.name for t in ws.build_workspace_tools(1, data_dir=tmp_path, chat_max=False)}
    maxed = {t.name for t in ws.build_workspace_tools(1, data_dir=tmp_path, chat_max=True)}
    assert "workspace_bash" not in normal
    assert "workspace_install" not in normal
    assert {"workspace_bash", "workspace_install"}.issubset(maxed)
    assert "workspace_edit" in normal and "workspace_edit" in maxed


def test_container_workdir_matches_uid() -> None:
    assert ws._container_workdir(59468662) == "/workspace/59468662"
    assert ws._container_workdir("bad/id") == "/workspace/bad_id"