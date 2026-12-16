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
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    out = json.loads(ws.workspace_write(9, "notes.md", "# hi\n", data_dir=tmp_path))
    assert out["path"] == "scripts/notes.md"
    with pytest.raises(ValueError, match="extension"):
        ws.workspace_write(9, "run.exe", "x", data_dir=tmp_path)


def test_workspace_run_uses_docker_when_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: True)
    calls: list[tuple] = []

    def fake_sandbox(user_id, rel_path, *, timeout, ext, argv=""):
        calls.append((user_id, rel_path, timeout, ext, argv))
        return json.dumps({"ok": True, "stdout": "docker-ok", "backend": "docker"})

    monkeypatch.setattr(ws, "_run_script_sandbox", fake_sandbox)
    ws.workspace_write(42, "t.py", "print(1)\n", data_dir=tmp_path)
    raw = ws.workspace_run(42, "scripts/t.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["backend"] == "docker"
    assert calls and calls[0][1] == "scripts/t.py"


def test_workspace_run_local_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(42, "t.py", "print(9)\n", data_dir=tmp_path)
    raw = ws.workspace_run(42, "scripts/t.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert data["backend"] == "local"
    assert "9" in data["stdout"]


def test_workspace_bash_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    raw = ws.workspace_bash(1, "echo hello_sandbox", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert "hello_sandbox" in data["stdout"]
    assert data["backend"] == "local"


def test_sandbox_require_defaults_on_paywall(monkeypatch: pytest.MonkeyPatch) -> None:
    from domain.access import reset_access_policy

    monkeypatch.delenv("CODE_SANDBOX_REQUIRE", raising=False)
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("BOT_EDITION", "paywall")
    reset_access_policy()
    assert ws._sandbox_require() is True
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    monkeypatch.setenv("BOT_EDITION", "paywall")
    reset_access_policy()
    assert ws._sandbox_require() is True
    monkeypatch.setenv("BOT_EDITION", "personal")
    reset_access_policy()
    assert ws._sandbox_require() is False
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "1")
    assert ws._sandbox_require() is True
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setenv("PAYWALL_ENABLED", "1")
    monkeypatch.setenv("BOT_EDITION", "personal")
    reset_access_policy()
    assert ws._sandbox_require() is False


def test_sandbox_require_denies_local_run_and_bash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "1")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(3, "t.py", "print(1)\n", data_dir=tmp_path)
    run_out = ws.workspace_run(3, "scripts/t.py", data_dir=tmp_path)
    assert run_out.startswith("TOOL_ERROR")
    assert "sandbox unavailable" in run_out
    bash_out = ws.workspace_bash(3, "echo nohost", data_dir=tmp_path)
    assert bash_out.startswith("TOOL_ERROR")
    assert "sandbox unavailable" in bash_out


def test_local_env_whitelist_excludes_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("BOT_TOKEN", "secret-bot-token")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("PASSWORD", "invite-secret")
    env_map = ws._local_env(5, data_dir=tmp_path)
    assert "BOT_TOKEN" not in env_map
    assert "DATABASE_URL" not in env_map
    assert "PASSWORD" not in env_map
    assert "PATH" in env_map
    assert set(env_map).issubset(set(ws._LOCAL_ENV_WHITELIST))


def test_workspace_write_rejects_binary_deliverable_ext(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    for name in ("out.pdf", "report.docx", "sheet.xlsx"):
        out = ws.workspace_write(8, f"downloads/{name}", "fake-bytes", data_dir=tmp_path)
        assert out.startswith("TOOL_ERROR")
        assert "office-docs" in out
        assert "workspace_run" in out


def test_workspace_run_auto_attaches_new_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    script = (
        "from pathlib import Path\n"
        "Path('downloads').mkdir(exist_ok=True)\n"
        "Path('downloads/auto_report.txt').write_text('hello-file', encoding='utf-8')\n"
        "print('ok')\n"
    )
    ws.workspace_write(11, "make_dl.py", script, data_dir=tmp_path)
    raw = ws.workspace_run(11, "scripts/make_dl.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    attachments = data.get("media_attachments") or []
    assert attachments
    assert any(Path(p).name == "auto_report.txt" for p in attachments)
    assert Path(attachments[0]).is_file()


def test_workspace_bash_auto_attaches_new_downloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    raw = ws.workspace_bash(
        12,
        "printf 'payload' > downloads/from_bash.bin && echo PASS",
        data_dir=tmp_path,
    )
    data = json.loads(raw)
    assert data["exit_code"] == 0
    attachments = data.get("media_attachments") or []
    assert any(Path(p).name == "from_bash.bin" for p in attachments)
    assert Path(next(p for p in attachments if p.endswith("from_bash.bin"))).read_bytes() == b"payload"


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


def test_system_prompt_file_deliverable_rule() -> None:
    from application.mode_orchestrator import system_prompt_base_for_mode

    normal = system_prompt_base_for_mode(4, chat_max=False)
    maxed = system_prompt_base_for_mode(4, chat_max=True)
    for text in (normal, maxed):
        assert "2–4" in text or "2-4" in text
        assert "downloads/" in text
        assert "office-docs" in text
        assert ".pdf" in text or "PDF" in text
        assert "serena_repl" in text
        assert "plan_update_" in text
        assert "not a substitute" not in text.lower()