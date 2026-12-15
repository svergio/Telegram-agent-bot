from __future__ import annotations

import json
from pathlib import Path

import pytest

from infrastructure import tools_workspace as ws


def test_jail_rejects_dotdot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    with pytest.raises(ValueError, match="escapes"):
        ws.resolve_in_workspace(7, "../etc/passwd", data_dir=tmp_path)
    with pytest.raises(ValueError, match="escapes"):
        ws.resolve_in_workspace(7, "scripts/../../x", data_dir=tmp_path)


def test_write_allowed_extensions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    out = json.loads(ws.workspace_write(7, "hello.py", "print(2+2)\n", data_dir=tmp_path))
    assert out["ok"] is True
    assert out["path"] == "scripts/hello.py"
    out_txt = json.loads(ws.workspace_write(7, "note.txt", "x", data_dir=tmp_path))
    assert out_txt["path"] == "scripts/note.txt"
    out_cpp = json.loads(
        ws.workspace_write(
            7,
            "median.cpp",
            '#include <iostream>\nint main(){std::cout<<2;}\n',
            data_dir=tmp_path,
        )
    )
    assert out_cpp["path"] == "scripts/median.cpp"
    out_sql = json.loads(
        ws.workspace_write(7, "model.sql", "SELECT 1;\n", data_dir=tmp_path)
    )
    assert out_sql["path"] == "scripts/model.sql"
    out_yml = json.loads(
        ws.workspace_write(7, "config.yaml", "a: 1\n", data_dir=tmp_path)
    )
    assert out_yml["path"] == "scripts/config.yaml"
    with pytest.raises(ValueError, match="extension"):
        ws.workspace_write(7, "nope.exe", "x", data_dir=tmp_path)
    dl = json.loads(
        ws.workspace_write(7, "downloads/ad.txt", "hello ad\n", data_dir=tmp_path)
    )
    assert dl["path"] == "downloads/ad.txt"
    assert dl["media_attachments"]
    sent = Path(dl["media_attachments"][0])
    assert sent.is_file()
    assert sent.read_text(encoding="utf-8").startswith("hello")
    assert sent.name == "ad.txt"
    outp = json.loads(
        ws.workspace_write(
            7, "output/dashboard.html", "<html>ok</html>\n", data_dir=tmp_path
        )
    )
    assert outp["path"] == "output/dashboard.html"
    root = ws.ensure_workspace(7, data_dir=tmp_path)
    assert (root / "output" / "dashboard.html").is_file()
    assert not (root / "scripts" / "dashboard.html").exists()
    dotted = json.loads(
        ws.workspace_write(
            7, "./output/a.csv", "a,b\n1,2\n", data_dir=tmp_path
        )
    )
    assert dotted["path"] == "output/a.csv"
    absish = json.loads(
        ws.workspace_write(
            7,
            f"/workspace/7/output/b.csv",
            "a,b\n1,2\n",
            data_dir=tmp_path,
        )
    )
    assert absish["path"] == "output/b.csv"
    bad = ws.workspace_write(
        7,
        "content.md",
        "#!/usr/bin/env python3\nprint(1)\n",
        data_dir=tmp_path,
    )
    assert "TOOL_ERROR" in bad
    seed = json.loads(
        ws.workspace_write(7, "seed.csv", "id\n1\n", data_dir=tmp_path)
    )
    assert seed["path"] == "scripts/seed.csv"
    assert "NOT delivered" in str(seed.get("hint") or "")
    huge = ws.workspace_write(
        7, "big.py", "x = 1\n" * 2000, data_dir=tmp_path
    )
    assert "TOOL_ERROR" in huge and "oneshot too large" in huge
    ok_append = json.loads(
        ws.workspace_write(
            7,
            "chunk.py",
            "def a():\n    return 1\n",
            data_dir=tmp_path,
            append=False,
        )
    )
    assert ok_append["path"] == "scripts/chunk.py"
    more = json.loads(
        ws.workspace_write(
            7,
            "chunk.py",
            "def b():\n    return 2\n",
            data_dir=tmp_path,
            append=True,
        )
    )
    assert more.get("append") is True


def test_list_fresh_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    root = ws.ensure_workspace(7, data_dir=tmp_path)
    before = time.time_ns()
    time.sleep(0.01)
    ws.workspace_write(7, "downloads/report.sql", "SELECT 1;\n", data_dir=tmp_path)
    fresh = ws.list_fresh_downloads(root, since_mtime_ns=before)
    assert any(p.endswith("report.sql") for p in fresh)
    stale = ws.list_fresh_downloads(root, since_mtime_ns=time.time_ns() + 10_000_000)
    assert stale == []


def test_ensure_workspace_dirs_and_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    root = ws.ensure_workspace(7, data_dir=tmp_path)
    for sub in ("scripts", "downloads", "inbox", "output", ".serena"):
        assert (root / sub).is_dir()
    mode = root.stat().st_mode & 0o777
    assert mode == 0o777
    assert (root / ".serena").stat().st_mode & 0o777 == 0o777


def test_harvest_output_and_root_deliverables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    root = ws.ensure_workspace(7, data_dir=tmp_path)
    before = time.time_ns()
    time.sleep(0.01)
    (root / "output" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (root / "output" / "analysis.py").write_text("print(1)\n", encoding="utf-8")
    (root / "summary.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "scripts" / "not_harvested.py").write_text("x=1\n", encoding="utf-8")
    (root / "skip.py").write_text("print('root py skipped')\n", encoding="utf-8")

    harvested = ws.harvest_workspace_deliverables(root, since_mtime_ns=before)
    names = {Path(p).name for p in harvested}
    assert "chart.png" in names
    assert "analysis.py" in names
    assert "summary.csv" in names
    assert "not_harvested.py" not in names
    assert "skip.py" not in names
    assert (root / "downloads" / "chart.png").is_file()
    assert (root / "downloads" / "summary.csv").is_file()

    fresh = ws.list_fresh_downloads(root, since_mtime_ns=before)
    assert any(p.endswith("chart.png") for p in fresh)
    assert any(p.endswith("summary.csv") for p in fresh)

    snap = ws._snapshot_downloads(root)
    time.sleep(0.01)
    (root / "output" / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\nchanged")
    changed = ws._changed_download_paths(root, snap)
    assert any(Path(p).name.startswith("chart") for p in changed)


def test_run_cpp_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    if not shutil.which("g++"):
        pytest.skip("g++ not available")
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    src = (
        "#include <iostream>\n"
        "int main(){ std::cout << \"cpp_ok\\n\"; return 0; }\n"
    )
    ws.workspace_write(7, "hello.cpp", src, data_dir=tmp_path)
    raw = ws.workspace_run(7, "scripts/hello.cpp", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert "cpp_ok" in data["stdout"]


def test_list_grep_read_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    ws.workspace_write(7, "a.py", "alpha unique_token_xyz\n", data_dir=tmp_path)
    listing = ws.workspace_list(7, data_dir=tmp_path)
    assert "scripts/a.py" in listing
    hits = ws.workspace_grep(7, "unique_token_xyz", path_glob="scripts/*", data_dir=tmp_path)
    assert "scripts/a.py" in hits
    body = ws.workspace_read(7, "scripts/a.py", data_dir=tmp_path)
    assert "unique_token_xyz" in body


def test_run_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(7, "sum.py", "print(2+2)\n", data_dir=tmp_path)
    raw = ws.workspace_run(7, "scripts/sum.py", data_dir=tmp_path)
    data = json.loads(raw)
    assert data["ok"] is True
    assert "4" in data["stdout"]


def test_run_js(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    monkeypatch.setattr(ws, "_sandbox_ready", lambda: False)
    ws.workspace_write(7, "sum.js", "console.log(2+2)\n", data_dir=tmp_path)
    raw = ws.workspace_run(7, "scripts/sum.js", data_dir=tmp_path)
    data = json.loads(raw)
    if raw.startswith("TOOL_ERROR") or data.get("ok") is False and "node" in str(data).lower():
        pytest.skip("node not available")
    assert data["ok"] is True
    assert "4" in data["stdout"]


def test_send_packs_media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv("CODE_SANDBOX_REQUIRE", "0")
    ws.workspace_write(7, "hi.py", "print('hi')\n", data_dir=tmp_path)
    packed = ws.workspace_send(7, "scripts/hi.py", data_dir=tmp_path)
    data = json.loads(packed)
    paths = data.get("media_attachments") or []
    assert paths and Path(paths[0]).is_file()
    assert Path(paths[0]).name == "hi.py"


def test_save_user_document_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    saved = ws.save_user_document(7, "note.txt", b"hello inbox", data_dir=tmp_path)
    assert saved.is_file()
    assert saved.parent.name == "inbox"
    listing = ws.workspace_list(7, data_dir=tmp_path)
    assert "inbox/note.txt" in listing


def test_download_rejects_file_scheme(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    out = ws.workspace_download(7, "file:///etc/passwd", data_dir=tmp_path)
    assert "TOOL_ERROR" in out


def test_build_workspace_tool_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    tools = ws.build_workspace_tools(7, data_dir=tmp_path)
    names = {t.name for t in tools}
    assert names == {
        "workspace_list",
        "workspace_grep",
        "workspace_read",
        "workspace_write",
        "workspace_edit",
        "workspace_run",
        "workspace_download",
        "workspace_send",
        "workspace_state_patch",
    }
