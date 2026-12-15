from __future__ import annotations

import json
from pathlib import Path

import pytest

from infrastructure import tools_serena as serena


def test_harvest_output_to_downloads_local(tmp_path: Path) -> None:
    root = tmp_path / "ws" / "7"
    out = root / "output"
    out.mkdir(parents=True)
    src = out / "report.csv"
    src.write_text("a,b\n1,2\n", encoding="utf-8")
    (out / "skip.bin").write_bytes(b"\x00\x01")

    copied = serena._harvest_output_to_downloads_local(root)
    dest = root / "downloads" / "report.csv"
    assert dest.is_file()
    assert dest.read_text(encoding="utf-8").startswith("a,b")
    assert any(Path(p).name == "report.csv" for p in copied)
    assert not (root / "downloads" / "skip.bin").exists()

    again = serena._harvest_output_to_downloads_local(root)
    assert again == []


def test_harvest_nested_output(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    nested = root / "output" / "plots"
    nested.mkdir(parents=True)
    (nested / "chart.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    copied = serena._harvest_output_to_downloads_local(root)
    assert (root / "downloads" / "plots" / "chart.png").is_file()
    assert len(copied) == 1


def test_merge_serena_media_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    root = tmp_path / "ws" / "7"
    dl = root / "downloads"
    dl.mkdir(parents=True)
    path = dl / "out.html"
    path.write_text("<html></html>", encoding="utf-8")

    raw = serena._merge_serena_media(
        "done",
        root,
        [str(path.resolve())],
        user_id=7,
        context_id="",
        data_dir=tmp_path,
    )
    data = json.loads(raw)
    assert data["ok"] is True
    assert "done" in data["output"]
    assert "[workspace files updated: downloads/out.html]" in data["output"]
    assert data["media_attachments"]
    assert Path(data["media_attachments"][0]).name == "out.html"


def test_merge_serena_media_no_change_keeps_text(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    assert serena._merge_serena_media("plain", root, [], user_id=1, context_id="", data_dir=None) == "plain"


def test_ensure_serena_workspace(tmp_path: Path) -> None:
    root = tmp_path / "u1"
    root.mkdir()
    serena_dir = serena._ensure_serena_workspace(root)
    assert serena_dir == root / ".serena"
    assert serena_dir.is_dir()
    assert (root / "output").is_dir()
    assert (root / "downloads").is_dir()


def test_union_changed_paths_includes_harvest(tmp_path: Path) -> None:
    root = tmp_path / "ws"
    dl = root / "downloads"
    dl.mkdir(parents=True)
    before = {}
    extra = dl / "from_harvest.sql"
    extra.write_text("SELECT 1;\n", encoding="utf-8")
    paths = serena._union_changed_paths(root, before, [str(extra.resolve())])
    assert any(Path(p).name == "from_harvest.sql" for p in paths)


def test_serena_repl_docstring_opencode() -> None:
    tools = serena.build_serena_tools(1)
    assert tools
    doc = (tools[0].description or tools[0].__doc__ or "")
    assert "s.fs.create_text_file" in doc
    assert "s.edit.replace_content" in doc
    assert "s.lsp.find_symbol" in doc
    assert "s.shell.execute_shell_command" in doc
    assert "LSP only" not in doc
    assert "greenfield" not in doc.lower()
