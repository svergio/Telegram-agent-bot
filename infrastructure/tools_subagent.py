from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Callable

from config import (
    chat_model,
    effective_subagent_parallel,
    subagent_max_steps,
    subagent_model,
)

log = logging.getLogger(__name__)

ROLES = frozenset({"research", "write", "code"})

_ROLE_TOOL_NAMES: dict[str, frozenset[str]] = {
    "research": frozenset(
        {
            "web_search",
            "image_search",
            "fetch_url",
            "scrape_site",
            "browser_navigate",
            "browser_snapshot",
            "browser_click",
            "browser_screenshot",
            "workspace_list",
            "workspace_read",
            "workspace_write",
            "serena_repl",
            "duckdb_query",
            "duckdb_schema",
        }
    ),
    "write": frozenset(
        {
            "web_search",
            "fetch_url",
            "workspace_list",
            "workspace_grep",
            "workspace_read",
            "workspace_write",
            "workspace_edit",
            "workspace_state_patch",
            "workspace_send",
            "serena_repl",
        }
    ),
    "code": frozenset(
        {
            "web_search",
            "fetch_url",
            "jupyter_exec",
            "workspace_list",
            "workspace_grep",
            "workspace_read",
            "workspace_write",
            "workspace_edit",
            "workspace_run",
            "workspace_bash",
            "workspace_install",
            "workspace_send",
            "serena_repl",
            "duckdb_query",
            "duckdb_schema",
        }
    ),
}

_ROLE_SYSTEM: dict[str, str] = {
    "research": (
        "You are a research subagent. Loop: brief think -> one small tool act "
        "(web_search/fetch/scrape/browser; serena_repl for multi-file notes; "
        "workspace_write for a simple note; duckdb_* for structured tables) -> "
        "observe result -> fix if wrong. Do not invent URLs. "
        "No images. No deep_research. No delegate_subagent. "
        "Put user-facing notes/tables in downloads/ (or output/). "
        "Final answer: compact facts + numbers + URLs + file paths. "
        "User-facing language may be Russian when summarizing."
    ),
    "write": (
        "You are a write subagent. Loop: brief think -> one small tool act "
        "(prefer serena_repl for multi-file/section edits; workspace_write/"
        "workspace_edit for simple drafts) -> observe -> fix if red. "
        "For ad/copy drafts you may use scripts/content.md; for coding/ETL parent "
        "tasks put artifacts in downloads/|output/ as .md/.csv/.html — never treat "
        "content.md as the coding product. Cite via fetch_url. "
        "No images. No deep_research. No delegate_subagent. "
        "Final answer: short summary + exact file paths. "
        "Draft body language: Russian when the task is RU."
    ),
    "code": (
        "You are a code subagent. Loop: brief think -> one small tool act "
        "(prefer serena_repl for multi-file create/edit; workspace_write for a "
        "single simple file; then workspace_run/jupyter_exec/duckdb_* to verify) -> "
        "observe stdout/files -> fix if red. "
        "CSV/ETL/multi-file: skeleton ≤1.5k then append/s.edit chunks ≤1.5k — "
        "never one giant tool-arg. Chat code is NOT a deliverable; use tools. "
        "No content.md / office-docs as product. Docs via web_search/fetch only if required. "
        "No images. No deep_research. No delegate_subagent. "
        "Put user artifacts in downloads/ (or output/). "
        "Final answer: run outcome + exact file paths "
        "(.py/.sql/.csv/.html/etc under scripts/, downloads/, or output/)."
    ),
}

_PATH_RE = re.compile(
    r"(?:downloads|scripts|inbox|output)/[^\s\"'<>\]]+\.[A-Za-z0-9]{1,8}",
    re.IGNORECASE,
)

_SEM_LOCK = threading.Lock()
_SEMS: dict[int, threading.BoundedSemaphore] = {}


def _emit(on_step: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]) -> None:
    if on_step is None:
        return
    try:
        on_step(payload)
    except Exception:  # noqa: BLE001
        log.debug("subagent on_step failed", exc_info=True)


def _semaphore(*, chat_max: bool = False) -> threading.BoundedSemaphore:
    n = effective_subagent_parallel(chat_max=bool(chat_max))
    with _SEM_LOCK:
        sem = _SEMS.get(n)
        if sem is None:
            sem = threading.BoundedSemaphore(n)
            _SEMS[n] = sem
        return sem


def reset_subagent_semaphore_for_tests() -> None:
    with _SEM_LOCK:
        _SEMS.clear()


def normalize_role(role: str) -> str | None:
    key = (role or "").strip().casefold()
    if key in ROLES:
        return key
    aliases = {
        "search": "research",
        "google": "research",
        "scout": "research",
        "essay": "write",
        "referat": "write",
        "draft": "write",
        "script": "code",
        "coding": "code",
    }
    return aliases.get(key)


def resolve_child_model(*, chat_max: bool = False) -> str:
    chosen = (subagent_model(chat_max=bool(chat_max)) or "").strip()
    lead = chat_model(chat_max=bool(chat_max))
    if not chosen:
        return lead
    if "inkling" in chosen.casefold():
        log.warning("BOT_SUBAGENT_MODEL looks like inkling (%s); using chat model %s", chosen, lead)
        return lead
    return chosen


def build_child_tools(role: str, *, user_id: int, chat_max: bool = False) -> list[Any]:
    allowed = _ROLE_TOOL_NAMES.get(role) or frozenset()
    tools: list[Any] = []
    try:
        from infrastructure.tools_external import build_external_tools

        tools.extend(build_external_tools())
    except Exception:  # noqa: BLE001
        log.debug("external tools unavailable for subagent", exc_info=True)
    try:
        from infrastructure.tools_workspace import build_workspace_tools

        tools.extend(build_workspace_tools(user_id, chat_max=bool(chat_max)))
    except Exception:  # noqa: BLE001
        log.debug("workspace tools unavailable for subagent", exc_info=True)
    try:
        from infrastructure.tools_serena import build_serena_tools

        tools.extend(build_serena_tools(user_id))
    except Exception:  # noqa: BLE001
        log.debug("serena tools unavailable for subagent", exc_info=True)
    return [t for t in tools if getattr(t, "name", "") in allowed]


def _extract_files(*texts: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for m in _PATH_RE.finditer(text or ""):
            path = m.group(0).strip()
            key = path.casefold()
            if key not in seen:
                seen.add(key)
                out.append(path)
    return out


def _merge_fresh_downloads(
    user_id: int,
    *,
    since_mtime_ns: int,
    files: list[str],
    media: list[str],
) -> tuple[list[str], list[str]]:
    try:
        from infrastructure.tools_workspace import ensure_workspace, list_fresh_downloads

        root = ensure_workspace(user_id)
        fresh = list_fresh_downloads(root, since_mtime_ns=since_mtime_ns)
    except Exception:  # noqa: BLE001
        log.debug("subagent fresh downloads harvest skipped", exc_info=True)
        return files, media
    if not fresh:
        return files, media
    files_out = list(files)
    media_out = list(media)
    seen_files = {p.casefold() for p in files_out}
    seen_media = {p.casefold() for p in media_out}
    for path in fresh:
        key = path.casefold()
        if key not in seen_files:
            seen_files.add(key)
            files_out.append(path)
        if key not in seen_media:
            seen_media.add(key)
            media_out.append(path)
    return files_out, media_out


def run_subagent(
    role: str,
    task: str,
    *,
    user_id: int,
    chat_max: bool = False,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    normalized = normalize_role(role)
    brief = (task or "").strip()
    if normalized is None:
        return {
            "ok": False,
            "error": f"unknown role {role!r}; use research|write|code",
            "role": (role or "").strip(),
            "summary": "",
            "files": [],
        }
    if not brief:
        return {
            "ok": False,
            "error": "task required",
            "role": normalized,
            "summary": "",
            "files": [],
        }

    from infrastructure.agent_harness import run_bot_agent_loop

    model = resolve_child_model(chat_max=bool(chat_max))
    max_steps = subagent_max_steps()
    tools = build_child_tools(normalized, user_id=user_id, chat_max=bool(chat_max))
    system = _ROLE_SYSTEM[normalized]
    child_task = (
        f"Role: {normalized}. Complete the task with tools and return a compact result.\n"
        f"Task:\n{brief}"
    )
    timeout_sec = max(120.0, float(max_steps) * 40.0)
    turn_start_mtime_ns = time.time_ns()

    def _forward(step: dict[str, Any]) -> None:
        if not isinstance(step, dict):
            return
        phase = step.get("phase")
        if phase in {"tool_start", "tool_done", "tool_result", "over_budget", "llm"}:
            payload = dict(step)
            payload["detail"] = f"subagent:{normalized}" + (
                f":{payload.get('detail')}" if payload.get("detail") else ""
            )
            _emit(on_step, payload)

    def _run() -> dict[str, Any]:
        return run_bot_agent_loop(
            user_id=user_id,
            ui_mode=4,
            task=child_task,
            tools=tools,
            llm=None,
            model=model,
            system_prompt=system,
            max_steps=max_steps,
            on_step=_forward,
            enable_history=False,
            enable_headroom=False,
            chat_max=bool(chat_max),
        )

    _emit(
        on_step,
        {
            "phase": "tool_start",
            "tool": "delegate_subagent",
            "detail": f"subagent:{normalized}",
        },
    )
    sem = _semaphore(chat_max=bool(chat_max))
    acquired = sem.acquire(timeout=timeout_sec)
    if not acquired:
        return {
            "ok": False,
            "error": "subagent semaphore timeout",
            "role": normalized,
            "summary": "",
            "files": [],
            "model": model,
        }
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(_run)
            try:
                result = fut.result(timeout=timeout_sec)
            except FuturesTimeout:
                return {
                    "ok": False,
                    "error": f"subagent timed out after {int(timeout_sec)}s",
                    "role": normalized,
                    "summary": "",
                    "files": [],
                    "model": model,
                }
    except Exception as exc:  # noqa: BLE001
        log.exception("subagent failed role=%s", normalized)
        return {
            "ok": False,
            "error": str(exc) or "subagent failed",
            "role": normalized,
            "summary": "",
            "files": [],
            "model": model,
        }
    finally:
        sem.release()

    answer = str(result.get("answer") or "").strip()
    media = [str(p) for p in (result.get("media_attachments") or []) if str(p).strip()]
    trace_bits: list[str] = []
    for step in result.get("trace") or []:
        if isinstance(step, dict):
            trace_bits.append(str(step.get("result") or ""))
            trace_bits.append(str(step.get("args") or ""))
    files = _extract_files(answer, *trace_bits, *media)
    for path in media:
        if path not in files:
            files.append(path)
    files, media = _merge_fresh_downloads(
        user_id,
        since_mtime_ns=turn_start_mtime_ns,
        files=files,
        media=media,
    )
    summary = answer[:4000]
    _emit(
        on_step,
        {
            "phase": "tool_done",
            "tool": "delegate_subagent",
            "detail": f"subagent:{normalized}",
        },
    )
    return {
        "ok": bool(result.get("ok")),
        "role": normalized,
        "summary": summary,
        "files": files,
        "model": model,
        "error": result.get("error"),
        "media_attachments": media,
    }


def build_subagent_tools(
    *,
    user_id: int,
    chat_max: bool = False,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> list[Any]:
    try:
        from langchain_core.tools import tool
    except ImportError:  # pragma: no cover
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    max_mode = bool(chat_max)

    @tool
    def delegate_subagent(role: str, task: str) -> str:
        """Spawn a castrated subagent on the same chat model (not Inkling).

        Roles: research (search/scrape), write (essay/referat draft), code (sandbox script).
        Use for >=2 independent parallel workstreams; children have serena_repl too.
        Parent may still edit sequentially via serena_repl/workspace_* — use BOTH
        appropriately. Keep images, deep_research, plan, clarify on the parent.
        Returns JSON: ok, role, summary, files.
        """
        result = run_subagent(
            role,
            task,
            user_id=uid,
            chat_max=max_mode,
            on_step=on_step,
        )
        payload = {
            "ok": bool(result.get("ok")),
            "role": result.get("role"),
            "summary": result.get("summary") or "",
            "files": result.get("files") or [],
            "model": result.get("model"),
        }
        if result.get("error"):
            payload["error"] = result.get("error")
        text = json.dumps(payload, ensure_ascii=False)
        files = list(result.get("files") or [])
        media_extra = [str(p) for p in (result.get("media_attachments") or []) if str(p).strip()]
        mediaish = []
        seen: set[str] = set()
        for p in [*files, *media_extra]:
            s = str(p)
            key = s.casefold()
            if key in seen:
                continue
            if s.startswith("pg://") or "downloads/" in s.replace("\\", "/") or "/output/" in s.replace("\\", "/"):
                seen.add(key)
                mediaish.append(s)
        if mediaish:
            return json.dumps(
                {"text": text, "media_attachments": mediaish},
                ensure_ascii=False,
            )
        return text

    return [delegate_subagent]
