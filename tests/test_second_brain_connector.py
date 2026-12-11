import json
from pathlib import Path

import pytest

from infrastructure import note_draft_repo, second_brain_connector as sb
from infrastructure.tools_obsidian import ObsidianToolsContext, build_obsidian_tools, commit_note_draft


@pytest.fixture(autouse=True)
def mock_vault_rag_embed(monkeypatch):
    monkeypatch.setenv("VAULT_RAG_EMBED_BACKEND", "mock")


@pytest.fixture
def mini_vault(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "Life").mkdir()
    (vault / "Life" / "note-a.md").write_text("hello alpha widget\n", encoding="utf-8")
    (vault / "Важно").mkdir()
    (vault / "Важно" / "secret.md").write_text("protected content\n", encoding="utf-8")
    assets = vault / "Raw" / "assets"
    assets.mkdir(parents=True)
    img = assets / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    (vault / "Life" / "with-img.md").write_text(
        "see ![[Raw/assets/pic.png|400]] here\n",
        encoding="utf-8",
    )
    return vault


@pytest.fixture
def drafts_dir(tmp_path):
    d = tmp_path / "drafts"
    d.mkdir()
    return d


@pytest.fixture
def rag_db(tmp_path):
    return tmp_path / "vault-rag.db"


def test_assert_obsidian_writable_blocks_vazhno():
    with pytest.raises(PermissionError):
        sb.assert_obsidian_writable("Важно/Health/x.md")


def test_parse_embedded_images(mini_vault):
    text = (mini_vault / "Life" / "with-img.md").read_text(encoding="utf-8")
    paths = sb.parse_embedded_images(text, mini_vault)
    assert len(paths) == 1
    assert paths[0].endswith("Raw/assets/pic.png")


def test_vault_grep_skips_vazhno(mini_vault):
    out = sb.vault_grep("protected", vault=mini_vault)
    assert out == "(no matches)"
    out2 = sb.vault_grep("alpha", vault=mini_vault)
    assert "Life/note-a.md" in out2


def test_note_draft_merge_extra_prompt(drafts_dir):
    draft = note_draft_repo.create_draft(
        7,
        "Life/new.md",
        "Title",
        "First paragraph.",
        ["tag1"],
        drafts_dir=drafts_dir,
    )
    updated = note_draft_repo.merge_extra_prompt(draft.draft_id, "Second user message.", drafts_dir=drafts_dir)
    assert updated is not None
    body = updated.merged_body()
    assert "First paragraph." in body
    assert "Second user message." in body
    md = note_draft_repo.build_obsidian_markdown(updated)
    assert 'title: "Title"' in md
    assert "tag1" in md


def test_commit_note_draft_fs_and_rag_upsert(mini_vault, drafts_dir, rag_db, monkeypatch):
    calls: list[tuple[str, bytes | None]] = []

    def fake_request(method, path, **kwargs):
        calls.append((method, kwargs.get("body")))
        raise RuntimeError("REST down")

    conn = sb.SecondBrainConnector(
        vault=mini_vault,
        vault_rag_db=rag_db,
        request_fn=fake_request,
        drafts_dir=drafts_dir,
    )
    draft = note_draft_repo.create_draft(
        1,
        "Life/bot-note.md",
        "Bot Note",
        "Body from bot.",
        drafts_dir=drafts_dir,
    )
    result = conn.commit_note_draft(draft.draft_id)
    assert result["ok"] is True
    written = mini_vault / "Life" / "bot-note.md"
    assert written.is_file()
    assert "Body from bot." in written.read_text(encoding="utf-8")
    stored = note_draft_repo.load_draft(draft.draft_id, drafts_dir)
    assert stored.status == "committed"
    upsert = sb.vault_rag_upsert_file(mini_vault, "Life/bot-note.md", db=rag_db)
    assert upsert.get("status") in {"indexed", "skipped"}


def test_obsidian_get_rest_mock(mini_vault, rag_db):
    def fake_get(method, path, **kwargs):
        if method == "GET" and path.startswith("/vault/"):
            return 200, "rest body"
        raise RuntimeError("unexpected")

    conn = sb.SecondBrainConnector(vault=mini_vault, vault_rag_db=rag_db, request_fn=fake_get)
    status, body = conn.obsidian_get("Life/note-a.md")
    assert status == 200
    assert body == "rest body"


def test_obsidian_get_fs_fallback(mini_vault, rag_db):
    def fail_request(*_a, **_k):
        raise RuntimeError("offline")

    conn = sb.SecondBrainConnector(vault=mini_vault, vault_rag_db=rag_db, request_fn=fail_request)
    status, body = conn.obsidian_get("Life/note-a.md")
    assert status == 200
    assert "alpha" in body


def test_prepare_note_draft_tool(mini_vault, drafts_dir, rag_db):
    conn = sb.SecondBrainConnector(vault=mini_vault, vault_rag_db=rag_db, drafts_dir=drafts_dir)
    tools = {t.name: t for t in build_obsidian_tools(ObsidianToolsContext(user_id=3, connector=conn, drafts_dir=drafts_dir))}
    raw = tools["prepare_note_draft"].invoke(
        {"rel_path": "Life/draft.md", "title": "T", "content": "C", "tags": "a,b"}
    )
    payload = json.loads(raw)
    assert payload["draft_id"]
    assert "preview" in payload
    pending = note_draft_repo.list_pending_for_user(3, drafts_dir)
    assert len(pending) == 1


def test_commit_helper_via_tools_module(mini_vault, drafts_dir, rag_db):
    conn = sb.SecondBrainConnector(vault=mini_vault, vault_rag_db=rag_db, drafts_dir=drafts_dir)
    draft = note_draft_repo.create_draft(2, "Life/x.md", "X", "Y", drafts_dir=drafts_dir)

    def fail_request(*_a, **_k):
        raise RuntimeError("offline")

    conn._request = fail_request  # noqa: SLF001
    out = commit_note_draft(draft.draft_id, connector=conn)
    assert out["ok"] is True
    assert (mini_vault / "Life" / "x.md").is_file()