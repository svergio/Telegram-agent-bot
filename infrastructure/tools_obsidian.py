from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

try:
    from langchain_core.tools import tool
except ImportError:
    def tool(func):  # type: ignore[misc]
        func.name = func.__name__
        func.description = (func.__doc__ or "").strip()

        def invoke(args: dict | None = None, config=None):
            args = args or {}
            return func(**args)

        func.invoke = invoke
        return func

from infrastructure import note_draft_repo
from infrastructure import second_brain_connector as sb
from infrastructure.second_brain_connector import (
    SecondBrainConnector,
    format_vault_rag_hits,
    get_connector,
    parse_embedded_images,
)


@dataclass
class ObsidianToolsContext:
    user_id: int
    connector: SecondBrainConnector | None = None
    drafts_dir: Any = None


def _connector(ctx: ObsidianToolsContext) -> SecondBrainConnector:
    if ctx.connector is not None:
        return ctx.connector
    return get_connector()


def commit_note_draft(draft_id: str, *, connector: SecondBrainConnector | None = None) -> dict[str, Any]:
    conn = connector or get_connector()
    return conn.commit_note_draft(draft_id)


def build_obsidian_tools(ctx: ObsidianToolsContext) -> list:
    uid = int(ctx.user_id)
    drafts_dir = ctx.drafts_dir

    @tool
    def vault_rag_search(query: str, k: int = 8) -> str:
        """Hybrid FTS+embedding search over curated second-brain vault index."""
        conn = _connector(ctx)
        hits = sb.vault_rag_search(query, k=k, db=conn.vault_rag_db)
        return format_vault_rag_hits(hits)

    @tool
    def vault_grep(pattern: str, path: str = "", max_hits: int = 40) -> str:
        """Regex search across vault markdown (skips Важно and _machine)."""
        conn = _connector(ctx)
        return sb.vault_grep(pattern, path=path, max_hits=max_hits, vault=conn.vault)

    @tool
    def obsidian_search(query: str, max_results: int = 10) -> str:
        """Obsidian simple search API (FS fallback)."""
        conn = _connector(ctx)
        status, body = conn.obsidian_search(query, max_results=max_results)
        return f"http={status}\n{body[:8000]}"

    @tool
    def obsidian_get(path: str) -> str:
        """Read a vault note by relative path."""
        conn = _connector(ctx)
        status, body = conn.obsidian_get(path)
        payload = {"http": status, "path": path.strip().lstrip("/"), "images": parse_embedded_images(body, conn.vault)}
        return f"http={status}\n{body[:12000]}\n\nmeta={json.dumps(payload, ensure_ascii=False)}"

    @tool
    def obsidian_list(path: str = "") -> str:
        """List files in a vault folder."""
        conn = _connector(ctx)
        status, body = conn.obsidian_list(path)
        return f"http={status}\n{body[:6000]}"

    @tool
    def prepare_note_draft(rel_path: str, title: str, content: str, tags: str = "") -> str:
        """Create or refresh a note draft awaiting Telegram confirmation (note_confirm callback)."""
        tag_list = [t.strip() for t in (tags or "").split(",") if t.strip()]
        pending = note_draft_repo.list_pending_for_user(uid, drafts_dir)
        if pending:
            draft = pending[0]
            draft.rel_path = rel_path.strip().lstrip("/")
            draft.title = (title or "").strip()
            draft.content = (content or "").strip()
            draft.tags = tag_list
            note_draft_repo.save_draft(draft, drafts_dir)
        else:
            draft = note_draft_repo.create_draft(
                uid,
                rel_path,
                title,
                content,
                tag_list,
                drafts_dir=drafts_dir,
            )
        preview = note_draft_repo.build_obsidian_markdown(draft)
        return json.dumps(
            {
                "draft_id": draft.draft_id,
                "rel_path": draft.rel_path,
                "preview": preview[:4000],
                "awaiting": "note_confirm",
            },
            ensure_ascii=False,
        )

    return [
        vault_rag_search,
        vault_grep,
        obsidian_search,
        obsidian_get,
        obsidian_list,
        prepare_note_draft,
    ]


def default_obsidian_tool_names() -> list[str]:
    return [
        "vault_rag_search",
        "vault_grep",
        "obsidian_search",
        "obsidian_get",
        "obsidian_list",
        "prepare_note_draft",
    ]