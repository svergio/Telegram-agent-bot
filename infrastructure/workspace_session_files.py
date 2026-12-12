from __future__ import annotations

import json
import logging
import mimetypes
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_ATTACH_MAX_BYTES = 45 * 1024 * 1024
STATE_REL = "scripts/state.json"
DRAFT_REL = "scripts/content.md"


def _mime_for(path: Path) -> str:
    guess, _ = mimetypes.guess_type(path.name)
    return guess or "application/octet-stream"


def _role_for_rel(rel: str) -> str:
    raw = (rel or "").replace("\\", "/")
    if raw.startswith("downloads/"):
        return "deliverable"
    return "work"


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, val in (patch or {}).items():
        if (
            key in out
            and isinstance(out[key], dict)
            and isinstance(val, dict)
        ):
            out[key] = _deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def read_workspace_state(
    user_id: int | str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    from infrastructure.tools_workspace import ensure_workspace

    root = ensure_workspace(user_id, data_dir=data_dir)
    path = root / STATE_REL
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def write_workspace_state(
    user_id: int | str,
    state: dict[str, Any],
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> dict[str, Any]:
    from infrastructure.tools_workspace import ensure_workspace, rebuild_index

    root = ensure_workspace(user_id, data_dir=data_dir)
    path = root / STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = state if isinstance(state, dict) else {}
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    path.write_text(text, encoding="utf-8")
    try:
        rebuild_index(user_id, data_dir=data_dir)
    except Exception:
        pass
    uri = None
    ctx = (context_id or "").strip()
    if ctx:
        uri = promote_workspace_file(
            user_id, ctx, path, data_dir=data_dir, role="work"
        )
    return {
        "ok": True,
        "path": STATE_REL,
        "bytes": path.stat().st_size,
        "keys": list(payload.keys())[:40],
        "pg_uri": uri,
    }


def patch_workspace_state(
    user_id: int | str,
    patch: dict[str, Any],
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> dict[str, Any]:
    if not isinstance(patch, dict) or not patch:
        return {"ok": False, "error": "patch must be a non-empty object"}
    current = read_workspace_state(user_id, data_dir=data_dir)
    merged = _deep_merge(current, patch)
    return write_workspace_state(
        user_id, merged, data_dir=data_dir, context_id=context_id
    )


def sync_workspace_file_to_pg(
    user_id: int | str,
    rel_or_path: str | Path,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
    role: str = "work",
) -> str | None:
    ctx = (context_id or "").strip()
    if not ctx:
        return None
    return promote_workspace_file(
        user_id, ctx, rel_or_path, data_dir=data_dir, role=role
    )


def read_draft_text(
    user_id: int | str,
    *,
    data_dir: Path | None = None,
    rel: str = DRAFT_REL,
) -> str:
    from infrastructure.tools_workspace import ensure_workspace

    root = ensure_workspace(user_id, data_dir=data_dir)
    path = root / (rel or DRAFT_REL)
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def promote_workspace_file(
    user_id: int | str,
    context_id: str,
    path: str | Path,
    *,
    data_dir: Path | None = None,
    role: str = "",
) -> str | None:
    """Save file bytes to media_blobs tagged with context_id; return pg:// URI or None."""
    from infrastructure.postgres_db import postgres_enabled, save_media_blob
    from infrastructure.tools_workspace import resolve_in_workspace, workspace_root

    if not postgres_enabled():
        return None
    ctx = (context_id or "").strip()
    if not ctx:
        return None
    try:
        target = Path(path)
        if target.is_symlink():
            return None
        if not target.is_file():
            target = resolve_in_workspace(user_id, str(path), data_dir=data_dir, must_exist=True)
        if target.is_symlink():
            return None
        root = workspace_root(user_id, data_dir=data_dir)
        try:
            rel = str(target.resolve().relative_to(root.resolve())).replace("\\", "/")
        except ValueError:
            return None
        size = target.stat().st_size
        if size <= 0 or size > _ATTACH_MAX_BYTES:
            return None
        data = target.read_bytes()
        uri = save_media_blob(
            user_id=int(user_id),
            data=data,
            kind="workspace_file",
            filename=target.name,
            mime_type=_mime_for(target),
            meta={
                "context_id": ctx,
                "rel_path": rel,
                "role": (role or _role_for_rel(rel)).strip() or "work",
            },
        )
        return uri
    except Exception as exc:  # noqa: BLE001
        log.debug("promote_workspace_file failed: %s", exc)
        return None


def promote_paths(
    user_id: int | str,
    context_id: str,
    paths: list[str],
    *,
    data_dir: Path | None = None,
) -> list[str]:
    out: list[str] = []
    for p in paths or []:
        uri = promote_workspace_file(user_id, context_id, p, data_dir=data_dir)
        out.append(uri or str(p))
    return out


def list_media_for_context(user_id: int, context_id: str) -> list[dict[str, Any]]:
    from infrastructure.postgres_db import db_cursor, postgres_enabled

    if not postgres_enabled():
        return []
    ctx = (context_id or "").strip()
    if not ctx:
        return []
    try:
        with db_cursor(user_id=int(user_id), is_admin=False) as cur:
            cur.execute(
                """
                SELECT media_id, filename, mime_type, data, meta, created_at
                FROM media_blobs
                WHERE user_id = %s
                  AND kind = 'workspace_file'
                  AND meta->>'context_id' = %s
                ORDER BY created_at ASC
                """,
                (int(user_id), ctx),
            )
            rows = cur.fetchall() or []
    except Exception as exc:  # noqa: BLE001
        log.debug("list_media_for_context failed: %s", exc)
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        meta = row[4] if isinstance(row[4], dict) else {}
        out.append(
            {
                "media_id": row[0],
                "filename": row[1],
                "mime_type": row[2],
                "data": bytes(row[3]) if row[3] is not None else b"",
                "meta": meta,
                "created_at": row[5],
                "uri": f"pg://media/{row[0]}",
            }
        )
    return out


def hydrate_workspace(
    user_id: int | str,
    context_id: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Restore workspace files for this context from media_blobs."""
    from infrastructure.tools_workspace import ensure_workspace

    ctx = (context_id or "").strip()
    root = ensure_workspace(user_id, data_dir=data_dir)
    if not ctx:
        return {"ok": True, "restored": 0, "skipped": 0}
    restored = 0
    skipped = 0
    items = list_media_for_context(int(user_id), ctx)
    newest_by_rel: dict[str, dict[str, Any]] = {}
    for item in items:
        meta = item.get("meta") or {}
        rel = str(meta.get("rel_path") or "").replace("\\", "/").lstrip("/")
        if not rel or ".." in rel.split("/"):
            skipped += 1
            continue
        newest_by_rel[rel] = item
    for rel, item in newest_by_rel.items():
        dest = (root / rel).resolve()
        try:
            dest.relative_to(root.resolve())
        except ValueError:
            skipped += 1
            continue
        if dest.is_symlink():
            skipped += 1
            continue
        data = item.get("data") or b""
        if not data:
            skipped += 1
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            restored += 1
        except OSError:
            skipped += 1
    return {"ok": True, "restored": restored, "skipped": skipped, "context_id": ctx}


def delete_media_blobs_for_context(user_id: int, context_id: str) -> int:
    from infrastructure.postgres_db import db_cursor, postgres_enabled

    if not postgres_enabled():
        return 0
    ctx = (context_id or "").strip()
    if not ctx:
        return 0
    try:
        with db_cursor(user_id=int(user_id), is_admin=False) as cur:
            cur.execute(
                """
                DELETE FROM media_blobs
                WHERE user_id = %s
                  AND meta->>'context_id' = %s
                """,
                (int(user_id), ctx),
            )
            return int(cur.rowcount or 0)
    except Exception as exc:  # noqa: BLE001
        log.warning("delete_media_blobs_for_context failed: %s", exc)
        return 0


def delete_media_blobs_for_user(user_id: int) -> int:
    """Drop all media_blobs for user — workspace is shared across contexts on disk."""
    from infrastructure.postgres_db import db_cursor, postgres_enabled

    if not postgres_enabled():
        return 0
    try:
        with db_cursor(user_id=int(user_id), is_admin=False) as cur:
            cur.execute(
                "DELETE FROM media_blobs WHERE user_id = %s",
                (int(user_id),),
            )
            return int(cur.rowcount or 0)
    except Exception as exc:  # noqa: BLE001
        log.warning("delete_media_blobs_for_user failed: %s", exc)
        return 0


def clear_workspace_for_context(
    user_id: int | str,
    context_id: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Wipe host+sandbox workspace and PG media_blobs for the user.

    Workspace layout is per-user (not per-context), so dialog reset must clear
    scripts/state.json, content.md, downloads — not only promoted media_blobs.
    """
    from infrastructure.tools_workspace import wipe_user_workspace

    ctx = (context_id or "").strip()
    wipe = wipe_user_workspace(user_id, data_dir=data_dir)
    deleted_blobs = delete_media_blobs_for_user(int(user_id))
    return {
        "ok": True,
        "context_id": ctx,
        "removed_files": int(wipe.get("removed_entries") or 0),
        "deleted_blobs": deleted_blobs,
        "sandbox_cleared": bool(wipe.get("sandbox_cleared")),
    }
