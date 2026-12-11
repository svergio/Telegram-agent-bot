from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_SKILL_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,62}$")
MAX_BODY_CHARS = 32_000
MAX_DESC_CHARS = 500


def _project_data_dir() -> Path:
    try:
        from config import data_dir

        return Path(data_dir())
    except Exception:
        return Path(__file__).resolve().parent.parent / "data"


def user_skills_root(data_dir: Path | None = None) -> Path:
    root = Path(data_dir) if data_dir is not None else _project_data_dir()
    return root / "user_skills"


def normalize_skill_name(name: str) -> str:
    raw = (name or "").strip().lower().replace(" ", "-")
    raw = re.sub(r"[^a-z0-9_-]+", "-", raw)
    raw = re.sub(r"-{2,}", "-", raw).strip("-_")
    if not raw or not _SKILL_NAME_RE.match(raw):
        raise ValueError(
            "skill name must be slug-safe: start with a-z, then a-z0-9_- (max 63)"
        )
    return raw


def _use_postgres() -> bool:
    try:
        from infrastructure.postgres_db import postgres_enabled

        return bool(postgres_enabled())
    except Exception:
        return False


def _skill_file_path(user_id: int, name: str, *, data_dir: Path | None = None) -> Path:
    return user_skills_root(data_dir) / str(int(user_id)) / name / "SKILL.md"


def _meta_path(user_id: int, name: str, *, data_dir: Path | None = None) -> Path:
    return user_skills_root(data_dir) / str(int(user_id)) / name / "meta.json"


def _events_path(*, data_dir: Path | None = None) -> Path:
    return user_skills_root(data_dir) / "events.jsonl"


def _write_skill_md(description: str, body: str) -> str:
    desc = (description or "").replace("\n", " ").strip()
    return f"---\ndescription: {desc}\n---\n\n{(body or '').strip()}\n"


def _parse_skill_md(text: str) -> tuple[str, str]:
    from infrastructure.bot_skills import _parse_frontmatter

    meta, body = _parse_frontmatter(text or "")
    return (meta.get("description") or "").strip(), (body or "").strip()


def record_event(
    user_id: int,
    skill_name: str,
    action: str,
    *,
    data_dir: Path | None = None,
) -> None:
    uid = int(user_id)
    name = (skill_name or "").strip() or "?"
    act = (action or "").strip().lower() or "unknown"
    if _use_postgres():
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    INSERT INTO user_skill_events (user_id, skill_name, action)
                    VALUES (%s, %s, %s)
                    """,
                    (uid, name, act),
                )
            return
        except Exception as exc:
            log.debug("user_skill_events postgres failed: %s", exc)
    path = _events_path(data_dir=data_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "user_id": uid,
            "skill_name": name,
            "action": act,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        log.debug("user_skill_events file failed: %s", exc)


def upsert_user_skill(
    user_id: int,
    name: str,
    *,
    description: str = "",
    body: str,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    uid = int(user_id)
    skill_name = normalize_skill_name(name)
    desc = (description or "").strip()[:MAX_DESC_CHARS]
    text = (body or "").strip()
    if not text:
        raise ValueError("skill body required")
    if len(text) > MAX_BODY_CHARS:
        raise ValueError(f"skill body too large (max {MAX_BODY_CHARS} chars)")
    if _use_postgres():
        from infrastructure.postgres_db import db_cursor

        with db_cursor(user_id=uid) as cur:
            cur.execute(
                """
                INSERT INTO user_skills (user_id, name, description, body, updated_at)
                VALUES (%s, %s, %s, %s, NOW())
                ON CONFLICT (user_id, name) DO UPDATE SET
                  description = EXCLUDED.description,
                  body = EXCLUDED.body,
                  updated_at = NOW()
                """,
                (uid, skill_name, desc, text),
            )
        record_event(uid, skill_name, "write", data_dir=data_dir)
        return {"user_id": uid, "name": skill_name, "description": desc, "source": "postgres"}

    path = _skill_file_path(uid, skill_name, data_dir=data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_write_skill_md(desc, text), encoding="utf-8")
    meta = {
        "user_id": uid,
        "name": skill_name,
        "description": desc,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _meta_path(uid, skill_name, data_dir=data_dir).write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    record_event(uid, skill_name, "write", data_dir=data_dir)
    return {**meta, "source": "file"}


def get_user_skill(
    user_id: int,
    name: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    uid = int(user_id)
    try:
        skill_name = normalize_skill_name(name)
    except ValueError:
        return None
    if _use_postgres():
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    SELECT name, description, body, updated_at
                    FROM user_skills
                    WHERE user_id = %s AND name = %s
                    """,
                    (uid, skill_name),
                )
                row = cur.fetchone()
            if not row:
                return None
            return {
                "user_id": uid,
                "name": row[0],
                "description": row[1] or "",
                "body": row[2] or "",
                "updated_at": row[3].isoformat() if hasattr(row[3], "isoformat") else str(row[3] or ""),
                "source": "postgres",
            }
        except Exception as exc:
            log.debug("get_user_skill postgres failed: %s", exc)
            return None

    path = _skill_file_path(uid, skill_name, data_dir=data_dir)
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    desc, body = _parse_skill_md(text)
    updated = ""
    meta_path = _meta_path(uid, skill_name, data_dir=data_dir)
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                updated = str(meta.get("updated_at") or "")
                if meta.get("description"):
                    desc = str(meta.get("description") or desc)
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "user_id": uid,
        "name": skill_name,
        "description": desc,
        "body": body,
        "updated_at": updated,
        "source": "file",
    }


def list_user_skills(
    user_id: int,
    *,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    uid = int(user_id)
    if _use_postgres():
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    SELECT name, description, updated_at
                    FROM user_skills
                    WHERE user_id = %s
                    ORDER BY name
                    """,
                    (uid,),
                )
                rows = cur.fetchall()
            return [
                {
                    "user_id": uid,
                    "name": r[0],
                    "description": r[1] or "",
                    "updated_at": r[2].isoformat() if hasattr(r[2], "isoformat") else str(r[2] or ""),
                    "source": "user",
                }
                for r in rows
            ]
        except Exception as exc:
            log.debug("list_user_skills postgres failed: %s", exc)
            return []

    root = user_skills_root(data_dir) / str(uid)
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        name = skill_md.parent.name
        try:
            text = skill_md.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        desc, _ = _parse_skill_md(text)
        out.append(
            {
                "user_id": uid,
                "name": name,
                "description": desc,
                "updated_at": "",
                "source": "user",
            }
        )
    return out


def count_user_skills(*, data_dir: Path | None = None) -> dict[str, Any]:
    if _use_postgres():
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute("SELECT COUNT(*) FROM user_skills")
                total = int(cur.fetchone()[0] or 0)
                cur.execute("SELECT COUNT(DISTINCT user_id) FROM user_skills")
                authors = int(cur.fetchone()[0] or 0)
            return {"total": total, "authors": authors, "source": "postgres"}
        except Exception as exc:
            log.debug("count_user_skills postgres failed: %s", exc)
    root = user_skills_root(data_dir)
    if not root.is_dir():
        return {"total": 0, "authors": 0, "source": "file"}
    total = 0
    authors = 0
    for user_dir in root.iterdir():
        if not user_dir.is_dir() or not user_dir.name.lstrip("-").isdigit():
            continue
        n = sum(1 for _ in user_dir.glob("*/SKILL.md"))
        if n:
            authors += 1
            total += n
    return {"total": total, "authors": authors, "source": "file"}


def skill_event_counts(
    *,
    limit: int = 50,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    if _use_postgres():
        try:
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute(
                    """
                    SELECT skill_name, COUNT(*) AS c
                    FROM user_skill_events
                    WHERE action = 'load'
                    GROUP BY skill_name
                    ORDER BY c DESC
                    LIMIT %s
                    """,
                    (max(1, min(int(limit), 200)),),
                )
                return [
                    {"name": r[0], "loads": int(r[1] or 0)}
                    for r in cur.fetchall()
                ]
        except Exception as exc:
            log.debug("skill_event_counts postgres failed: %s", exc)
    path = _events_path(data_dir=data_dir)
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            lines = []
        for line in lines:
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict) or obj.get("action") != "load":
                continue
            name = str(obj.get("skill_name") or "").strip()
            if not name:
                continue
            counts[name] = counts.get(name, 0) + 1
    ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0]))[: max(1, min(int(limit), 200))]
    return [{"name": n, "loads": c} for n, c in ranked]
