from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from config import env

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(name_or_func=None, *args, **kwargs):  # type: ignore[misc]
        def decorator(func):
            name = name_or_func if isinstance(name_or_func, str) else func.__name__
            func.name = name
            func.description = (func.__doc__ or "").strip()

            def invoke(invoke_args: dict | None = None, config=None):
                invoke_args = invoke_args or {}
                return func(**invoke_args)

            func.invoke = invoke
            return func

        if callable(name_or_func):
            return decorator(name_or_func)
        return decorator

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.DOTALL)
_NAME_RE = re.compile(r"(?m)^name:\s*[\"']?([^\"'\n]+)[\"']?\s*$")

SKILLS_MODE4_NORMAL = (
    "telegram-web-research",
    "jupyter-python",
    "duckdb-analytics",
    "sdcpp-qwen-image",
    "sandbox-coding",
    "dev-coding-router",
    "agent-tool-discipline",
    "verification-before-completion",
    "csv-data-contract",
    "plotly-dashboard-html",
    "tdd-iron",
    "systematic-debugging",
    "spike",
    "simplify-code",
    "requesting-code-review",
    "subagent-driven-development",
    "office-docs",
    "frontend-design",
    "modern-web-guidance",
    "pstack-architect",
    "pstack-tdd",
    "pstack-principles",
    "pstack-clean-code",
    "sandbox-github",
)
SKILLS_MODE4_MAX = SKILLS_MODE4_NORMAL + ("sdcpp-anime-wai", "openosint")

PRELOAD_NORMAL = (
    "telegram-web-research",
    ("telegram-web-research", "SEARXNG_QUERY.md"),
    "sdcpp-qwen-image",
    ("sdcpp-qwen-image", "QWEN_PROMPT_PATTERNS.md"),
    ("sdcpp-qwen-image", "QWEN_PROMPT_CRAFT.md"),
    "office-docs",
    "jupyter-python",
    "sandbox-coding",
    "duckdb-analytics",
)
# Real skill bodies preloaded; anime only via load_skill on explicit anime/NSFW ask
PRELOAD_MAX = (
    "telegram-web-research",
    ("telegram-web-research", "SEARXNG_QUERY.md"),
    "sdcpp-qwen-image",
    ("sdcpp-qwen-image", "QWEN_PROMPT_PATTERNS.md"),
    ("sdcpp-qwen-image", "QWEN_PROMPT_CRAFT.md"),
    "sandbox-coding",
    "jupyter-python",
    "duckdb-analytics",
    "office-docs",
    ("office-docs", "OFFICE_RECIPES.md"),
    "openosint",
    ("openosint", "workflows.md"),
)
# Coding/ETL: short preload (budget). Hermes packs stay on allowlist via load_skill.
PRELOAD_CODING = (
    "dev-coding-router",
    "agent-tool-discipline",
    "sandbox-coding",
    ("sandbox-coding", "SKELETON_APPEND.md"),
    "verification-before-completion",
    "jupyter-python",
    "duckdb-analytics",
    "frontend-design",
    "telegram-web-research",
    ("telegram-web-research", "SEARXNG_QUERY.md"),
)
# MAX coding lead: same pack + GitHub clone/PR identity skill before delegate to coder
PRELOAD_CODING_MAX = PRELOAD_CODING + ("sandbox-github",)

# MAX code subagent (qwen4-coder): pstack pack + sandbox TDD
PRELOAD_CODER_MAX = (
    "pstack-architect",
    "pstack-tdd",
    "pstack-principles",
    "pstack-clean-code",
    "sandbox-coding",
    ("sandbox-coding", "SKELETON_APPEND.md"),
    "sandbox-github",
    "verification-before-completion",
    "dev-coding-router",
    "jupyter-python",
)


def skills_root() -> Path:
    from config import skills_root_path

    return skills_root_path()


def allowlist_for_profile(*, chat_max: bool = False) -> tuple[str, ...]:
    return SKILLS_MODE4_MAX if chat_max else SKILLS_MODE4_NORMAL


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    body = text or ""
    m = _FRONTMATTER_RE.match(body)
    meta: dict[str, str] = {}
    if not m:
        return meta, body
    block = m.group(1)
    nm = _NAME_RE.search(block)
    if nm:
        meta["name"] = nm.group(1).strip()
    for line in block.splitlines():
        if line.startswith("description:"):
            meta["description"] = line.split(":", 1)[1].strip().strip("\"'")
            break
    return meta, body[m.end() :].lstrip("\n")


def discover_skills() -> list[dict[str, Any]]:
    root = skills_root()
    if not root.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for skill_md in sorted(root.glob("*/SKILL.md")):
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        meta, _ = _parse_frontmatter(text)
        name = meta.get("name") or skill_md.parent.name
        out.append(
            {
                "name": name,
                "description": meta.get("description") or "",
                "path": str(skill_md),
                "dir": str(skill_md.parent),
            }
        )
    return out


def _skill_dir(name: str) -> Path | None:
    root = skills_root()
    direct = root / name
    if (direct / "SKILL.md").is_file():
        return direct
    for info in discover_skills():
        if info["name"] == name:
            return Path(info["dir"])
    return None


def list_skills(
    *,
    chat_max: bool = False,
    user_id: int | None = None,
) -> list[dict[str, str]]:
    allow = set(allowlist_for_profile(chat_max=chat_max))
    out: list[dict[str, str]] = [
        {
            "name": s["name"],
            "description": s["description"],
            "path": s["path"],
            "source": "host",
        }
        for s in discover_skills()
        if s["name"] in allow
    ]
    if user_id is None:
        return out
    seen = {s["name"] for s in out}
    try:
        from infrastructure.user_skills_store import list_user_skills

        for s in list_user_skills(int(user_id)):
            name = str(s.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            out.append(
                {
                    "name": name,
                    "description": str(s.get("description") or ""),
                    "path": "",
                    "source": "user",
                }
            )
    except Exception:
        pass
    return out


def search_danbooru_tags(
    query: str,
    *,
    chat_max: bool = False,
    limit: int = 24,
) -> str:
    """Search DANBOORU_GLOSSARY.md / COMMON by EN or RU keyword. MAX-only."""
    q = (query or "").strip().lower()
    if not q:
        return "TOOL_ERROR empty query"
    if not chat_max:
        return "TOOL_ERROR search_danbooru_tags only in MAX mode"
    d = _skill_dir("sdcpp-anime-wai")
    if d is None:
        return "TOOL_ERROR skill sdcpp-anime-wai not found"
    paths = [
        d / "references" / "DANBOORU_GLOSSARY.md",
        d / "references" / "DANBOORU_COMMON.md",
    ]
    hits: list[str] = []
    seen: set[str] = set()
    tokens = [t for t in re.split(r"\s+", q) if t]
    for path in paths:
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            low = line.lower()
            if not any(tok in low for tok in tokens):
                continue
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            key = text[:160]
            if key in seen:
                continue
            seen.add(key)
            hits.append(text)
            if len(hits) >= max(1, min(int(limit), 60)):
                break
        if len(hits) >= max(1, min(int(limit), 60)):
            break
    if not hits:
        return (
            f"(no glossary hit for query={query!r}) "
            "Do NOT search again with synonyms. Put this detail in the English scene sentence "
            "of generate_image_anime(prompt=...), and call the image tool now. "
            "Optional: load_skill(sdcpp-anime-wai, DANBOORU_GLOSSARY.md) once."
        )
    return "\n".join(hits)


def load_skill(
    name: str,
    *,
    ref: str = "",
    max_chars: int = 24_000,
    chat_max: bool = False,
    user_id: int | None = None,
) -> str:
    skill_name = (name or "").strip()
    if not skill_name:
        raise ValueError("skill name required")
    ref_name = (ref or "").strip().lstrip("./")

    if user_id is not None and not ref_name:
        try:
            from infrastructure.user_skills_store import get_user_skill, record_event

            owned = get_user_skill(int(user_id), skill_name)
        except Exception:
            owned = None
        if owned and owned.get("body"):
            title = owned.get("name") or skill_name
            body = f"# Skill `{title}` (user)\n\n{str(owned.get('body') or '').strip()}\n"
            if max_chars > 0 and len(body) > max_chars:
                body = body[: max_chars - 80].rstrip() + "\n\n[skill truncated]\n"
            try:
                record_event(int(user_id), skill_name, "load")
            except Exception:
                pass
            return body

    allow = set(allowlist_for_profile(chat_max=chat_max))
    if skill_name not in allow:
        raise PermissionError(f"skill not allowed in this mode: {skill_name}")
    d = _skill_dir(skill_name)
    if d is None:
        raise FileNotFoundError(f"skill not found: {skill_name}")
    if ref_name:
        candidates = [d / "references" / ref_name, d / ref_name]
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            raise FileNotFoundError(f"skill ref not found: {skill_name}/{ref_name}")
        try:
            path.resolve().relative_to(d.resolve())
        except ValueError as exc:
            raise PermissionError(f"ref outside skill dir: {ref_name}") from exc
        text = path.read_text(encoding="utf-8", errors="replace")
        body = f"# Skill `{skill_name}` reference `{ref_name}`\n\n{text}"
    else:
        text = (d / "SKILL.md").read_text(encoding="utf-8", errors="replace")
        meta, body_only = _parse_frontmatter(text)
        title = meta.get("name") or skill_name
        body = f"# Skill `{title}`\n\n{body_only.strip()}\n"
    if max_chars > 0 and len(body) > max_chars:
        body = body[: max_chars - 80].rstrip() + "\n\n[skill truncated]\n"
    if user_id is not None:
        try:
            from infrastructure.user_skills_store import record_event

            record_event(int(user_id), skill_name, "load")
        except Exception:
            pass
    return body


def write_user_skill(
    user_id: int,
    name: str,
    *,
    description: str = "",
    body: str,
) -> str:
    from infrastructure.user_skills_store import upsert_user_skill

    row = upsert_user_skill(
        int(user_id),
        name,
        description=description,
        body=body,
    )
    return (
        f"OK wrote user skill `{row.get('name')}` "
        f"(source={row.get('source')}; host packs unchanged)"
    )


def skills_catalog_block(*, chat_max: bool = False) -> str:
    skills = list_skills(chat_max=chat_max)
    if not skills:
        return ""
    lines = [
        "## Available agent skills",
        "Use `list_skills` / `load_skill` before specialized workflows (web, Jupyter, DuckDB, images).",
        "",
    ]
    for s in skills:
        desc = (s.get("description") or "").strip()
        if len(desc) > 180:
            desc = desc[:177] + "..."
        lines.append(f"- `{s['name']}`: {desc}" if desc else f"- `{s['name']}`")
    return "\n".join(lines)


def build_skills_append(
    names: list[str] | tuple[str, ...] | list[Any] | tuple[Any, ...],
    *,
    chat_max: bool = False,
    max_chars: int | None = None,
) -> str:
    if max_chars is None:
        max_chars = 22_000 if chat_max else 14_000
    allow = set(allowlist_for_profile(chat_max=chat_max))
    chunks: list[str] = []
    remaining = max_chars
    for item in names:
        ref = ""
        if isinstance(item, (tuple, list)) and item:
            name = str(item[0]).strip()
            ref = str(item[1]).strip() if len(item) > 1 else ""
        else:
            name = str(item).strip()
        if name not in allow or remaining <= 200:
            continue
        try:
            body = load_skill(name, ref=ref, max_chars=remaining, chat_max=chat_max)
        except (FileNotFoundError, ValueError, PermissionError):
            continue
        chunks.append(body)
        remaining -= len(body) + 4
    catalog = skills_catalog_block(chat_max=chat_max)
    parts: list[str] = []
    if catalog:
        parts.append(catalog)
    if chunks:
        parts.append("\n\n---\n\n".join(chunks))
    return "\n\n---\n\n".join(parts)


def with_skills(
    system: str,
    names: list[str] | tuple[str, ...] | list[Any] | tuple[Any, ...],
    *,
    chat_max: bool = False,
    max_chars: int | None = None,
) -> str:
    base = (system or "").rstrip()
    skills = build_skills_append(names, chat_max=chat_max, max_chars=max_chars)
    if not skills:
        log.error(
            "with_skills: empty append for names=%s chat_max=%s",
            [str(n) for n in names][:12],
            chat_max,
        )
        return base
    if not base:
        return skills
    return f"{base}\n\n---\n\n{skills}"


def build_skill_tools(*, chat_max: bool = False, user_id: int | None = None) -> list:
    chat_max_flag = bool(chat_max)
    uid = int(user_id) if user_id is not None else None

    @tool("list_skills")
    def list_skills_tool() -> str:
        """List allowed host skills plus this user's saved skills. Prefer preload; load_skill before specialized tools if missing."""
        skills = list_skills(chat_max=chat_max_flag, user_id=uid)
        if uid is not None:
            try:
                from infrastructure.user_skills_store import record_event

                record_event(uid, "*", "list")
            except Exception:
                pass
        if not skills:
            return "(no skills for this mode)"
        lines = []
        for s in skills:
            src = s.get("source") or "host"
            lines.append(f"{s['name']}\t{s.get('description') or ''}\t[{src}]")
        return "\n".join(lines)

    @tool("load_skill")
    def load_skill_tool(name: str, ref: str = "") -> str:
        """Load skill SKILL.md or references/*.md. User skills load first for this user_id; else host allowlist packs.
        Examples: sdcpp-anime-wai, sdcpp-qwen-image + QWEN_PROMPT_CRAFT.md, openosint, sandbox-coding."""
        try:
            return load_skill(
                name,
                ref=ref or "",
                chat_max=chat_max_flag,
                user_id=uid,
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR {type(exc).__name__}: {exc}"

    @tool("write_skill")
    def write_skill_tool(name: str, description: str, body: str) -> str:
        """Save a personal skill for this user only (Postgres or data/user_skills). Does not write host .agents/skills."""
        if uid is None:
            return "TOOL_ERROR write_skill requires user context"
        try:
            return write_user_skill(uid, name, description=description or "", body=body or "")
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR {type(exc).__name__}: {exc}"

    tools = [list_skills_tool, load_skill_tool, write_skill_tool]
    if chat_max_flag:

        @tool("search_danbooru_tags")
        def search_danbooru_tags_tool(query: str) -> str:
            """Search Danbooru glossary (EN/RU). Follow skill sdcpp-anime-wai: ≤2 searches then generate_image_anime."""
            return search_danbooru_tags(query, chat_max=True)

        tools.append(search_danbooru_tags_tool)
    return tools
