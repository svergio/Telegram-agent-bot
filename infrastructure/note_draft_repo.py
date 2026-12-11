from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DRAFTS_DIR = PROJECT_ROOT / "data" / "note_drafts"


@dataclass
class NoteDraft:
    draft_id: str
    user_id: int
    rel_path: str
    title: str
    content: str
    tags: list[str] = field(default_factory=list)
    extra_prompts: list[str] = field(default_factory=list)
    status: str = "pending"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def merged_body(self) -> str:
        parts = [self.content.strip()]
        for p in self.extra_prompts:
            t = (p or "").strip()
            if t:
                parts.append(t)
        return "\n\n".join(parts)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NoteDraft:
        return cls(
            draft_id=str(data["draft_id"]),
            user_id=int(data["user_id"]),
            rel_path=str(data.get("rel_path") or ""),
            title=str(data.get("title") or ""),
            content=str(data.get("content") or ""),
            tags=list(data.get("tags") or []),
            extra_prompts=list(data.get("extra_prompts") or []),
            status=str(data.get("status") or "pending"),
            created_at=float(data.get("created_at") or time.time()),
            updated_at=float(data.get("updated_at") or time.time()),
        )


def _draft_path(draft_id: str, drafts_dir: Path | None = None) -> Path:
    root = drafts_dir or DRAFTS_DIR
    safe = draft_id.replace("/", "_").replace("..", "_")
    return root / f"{safe}.json"


def _pg_drafts(drafts_dir: Path | None) -> bool:
    if drafts_dir is not None:
        return False
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


def save_draft(draft: NoteDraft, drafts_dir: Path | None = None) -> None:
    draft.updated_at = time.time()
    if _pg_drafts(drafts_dir):
        from infrastructure.postgres_db import db_cursor

        with db_cursor(user_id=int(draft.user_id)) as cur:
            cur.execute(
                """
                INSERT INTO note_drafts (draft_id, user_id, status, updated_at, data)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                ON CONFLICT (draft_id) DO UPDATE SET
                  user_id = EXCLUDED.user_id,
                  status = EXCLUDED.status,
                  updated_at = EXCLUDED.updated_at,
                  data = EXCLUDED.data
                """,
                (
                    draft.draft_id,
                    int(draft.user_id),
                    draft.status,
                    float(draft.updated_at),
                    json.dumps(draft.to_dict(), ensure_ascii=False),
                ),
            )
        return
    root = drafts_dir or DRAFTS_DIR
    root.mkdir(parents=True, exist_ok=True)
    _draft_path(draft.draft_id, root).write_text(
        json.dumps(draft.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_draft(draft_id: str, drafts_dir: Path | None = None) -> NoteDraft | None:
    if _pg_drafts(drafts_dir):
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute("SELECT data FROM note_drafts WHERE draft_id = %s", (draft_id,))
            row = cur.fetchone()
        if not row:
            return None
        try:
            data = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            return NoteDraft.from_dict(data)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            return None
    path = _draft_path(draft_id, drafts_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return NoteDraft.from_dict(data)
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def list_pending_for_user(user_id: int, drafts_dir: Path | None = None) -> list[NoteDraft]:
    if _pg_drafts(drafts_dir):
        from infrastructure.postgres_db import db_cursor

        with db_cursor(user_id=int(user_id)) as cur:
            cur.execute(
                """
                SELECT data FROM note_drafts
                WHERE user_id = %s AND status = 'pending'
                ORDER BY updated_at DESC
                """,
                (int(user_id),),
            )
            rows = cur.fetchall()
        out: list[NoteDraft] = []
        for row in rows:
            try:
                data = row[0] if isinstance(row[0], dict) else json.loads(row[0])
                out.append(NoteDraft.from_dict(data))
            except Exception:
                continue
        return out
    root = drafts_dir or DRAFTS_DIR
    if not root.is_dir():
        return []
    out = []
    for path in root.glob("*.json"):
        try:
            draft = NoteDraft.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            continue
        if draft.user_id == user_id and draft.status == "pending":
            out.append(draft)
    out.sort(key=lambda d: d.updated_at, reverse=True)
    return out


def create_draft(
    user_id: int,
    rel_path: str,
    title: str,
    content: str,
    tags: list[str] | None = None,
    *,
    draft_id: str | None = None,
    drafts_dir: Path | None = None,
) -> NoteDraft:
    draft = NoteDraft(
        draft_id=draft_id or uuid.uuid4().hex[:12],
        user_id=int(user_id),
        rel_path=rel_path.strip().lstrip("/"),
        title=(title or "").strip(),
        content=(content or "").strip(),
        tags=list(tags or []),
    )
    save_draft(draft, drafts_dir)
    return draft


def merge_extra_prompt(
    draft_id: str,
    extra: str,
    *,
    drafts_dir: Path | None = None,
) -> NoteDraft | None:
    draft = load_draft(draft_id, drafts_dir)
    if draft is None or draft.status != "pending":
        return None
    text = (extra or "").strip()
    if text:
        draft.extra_prompts.append(text)
    save_draft(draft, drafts_dir)
    return draft


def mark_status(draft_id: str, status: str, drafts_dir: Path | None = None) -> NoteDraft | None:
    draft = load_draft(draft_id, drafts_dir)
    if draft is None:
        return None
    draft.status = status
    save_draft(draft, drafts_dir)
    return draft


def _yaml_scalar(value: str) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    text = text.replace('"', "'")
    return f'"{text}"'


def build_obsidian_markdown(draft: NoteDraft) -> str:
    body = draft.merged_body()
    safe_tags = []
    for raw in draft.tags or []:
        tag = str(raw or "").replace("\r", " ").replace("\n", " ").strip()
        if not tag or ":" in tag or tag.startswith("-"):
            continue
        safe_tags.append(tag[:64])
    tag_line = ""
    if safe_tags:
        tag_line = "tags:\n" + "\n".join(f"  - {_yaml_scalar(t)}" for t in safe_tags)
    lines = ["---"]
    if draft.title:
        lines.append(f"title: {_yaml_scalar(draft.title)}")
    if tag_line:
        lines.append(tag_line)
    lines.append("---")
    lines.append("")
    title = str(draft.title or "").replace("\r", " ").replace("\n", " ").strip()
    if title and not body.lstrip().startswith("#"):
        lines.append(f"# {title}")
        lines.append("")
    lines.append(body)
    return "\n".join(lines).strip() + "\n"