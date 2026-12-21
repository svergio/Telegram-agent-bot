from __future__ import annotations

import contextvars
import contextvars
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from typing import Any, Callable

from config import (
    chat_model,
    coder_context_limit,
    coder_model,
    coder_subagent_max_steps,
    effective_subagent_parallel,
    env,
    subagent_max_steps,
    subagent_model,
)
from config.llm import llm_parallel_slots, llm_slot_context_limit
from infrastructure.turn_cancel import (
    TurnCancelledError,
    is_cancelled,
    raise_if_cancelled,
    register_cancel_wake_hook,
)
from infrastructure.turn_cancel import (
    TurnCancelledError,
    is_cancelled,
    raise_if_cancelled,
    register_cancel_wake_hook,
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
            "scrape_site",
            "browser_navigate",
            "browser_snapshot",
            "browser_click",
            "browser_screenshot",
            "jupyter_exec",
            "list_skills",
            "load_skill",
            "workspace_list",
            "workspace_grep",
            "workspace_read",
            "workspace_write",
            "workspace_edit",
            "workspace_state_patch",
            "workspace_run",
            "workspace_bash",
            "workspace_install",
            "workspace_download",
            "workspace_send",
            "serena_repl",
            "duckdb_query",
            "duckdb_schema",
            "plan_write_",
            "plan_update_",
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
        "You are a code subagent (Cloud-Coder). Reasoning is off: no long prose, "
        "act with tools. Context budget is one ~64k server slot shared with your "
        "tool outputs — keep reads/greps/run output compact (head/tail, targeted "
        "grep), never cat whole large files; let plan_write_ carry the plan instead "
        "of re-reading history. For non-trivial work: first "
        "plan_write_ with 3–6 SOLUTION milestones, then execute; plan_update_ with "
        "path evidence after each milestone; rewrite plan_write_ if scope grows. "
        "Loop: one small tool act "
        "(prefer serena_repl for multi-file create/edit; workspace_write for a "
        "single simple file; then workspace_run/jupyter_exec/duckdb_* / workspace_bash "
        "to verify) -> observe stdout/files -> fix if red. "
        "Follow preloaded pstack-architect (shape first), pstack-tdd (RED then GREEN), "
        "pstack-principles, pstack-clean-code, sandbox-github, "
        "verification-before-completion. If those skill bodies are missing from "
        "context, call load_skill(pstack-principles) and load_skill(sandbox-github) "
        "before inventing a pipeline. "
        "Git/repo tasks: work under repos/<name> (clone via workspace_bash if missing); "
        "branch feat/… or fix/…; TDD; commit with Co-authored-by trailer from "
        "$HOME/.adamat/commit-trailer.txt. "
        "After a successful git push to fork (or origin with Write): "
        "MUST run gh pr create --repo OWNER/REPO --base test "
        "--head CEC-AgentBot:<branch> before any format-patch. "
        "If git push origin returns 403 (no Write): "
        "gh repo fork OWNER/REPO --remote --remote-name fork → "
        "git push -u fork HEAD → "
        "gh pr create --repo OWNER/REPO --base test "
        "--head CEC-AgentBot:<branch>. "
        "format-patch / downloads/*.patch ONLY when gh pr create also fails — "
        "put stderr in plan_update_ evidence and mark that PR step failed "
        "(never mark PR step done with a patch path). "
        "Demo GIF / send_animation smoke: ask the parent lead to call generate_gif "
        "(MAX, ~2 min), or use a real .gif from the net (curl/fetch), jupyter assembly, "
        "or downloads/ fixture — NEVER generate_image_qwen (static png/webp only, not GIF). "
        "CSV/ETL/multi-file: skeleton ≤1.5k then append/s.edit chunks ≤1.5k — "
        "never one giant tool-arg. Chat code is NOT a deliverable; use tools. "
        "No content.md / office-docs as product. Docs via web_search/fetch only if required. "
        "No images. No deep_research. No delegate_subagent. No clarify_ask_ "
        "(parent lead clarifies). "
        "User artifacts: downloads/|output/ OR repos/<name> + PR URL. "
        "Final answer to parent: 2–4 sentence RU summary + PR URL "
        "(not a patch dump)."
    ),
}

_PATH_RE = re.compile(
    r"(?:downloads|scripts|inbox|output|repos)/[^\s\"'<>\]]+(?:\.[A-Za-z0-9]{1,12})?",
    re.IGNORECASE,
)


class SubagentGate:
    """Readers/writer gate: role=code holds the GPU alone; research/write share it up to a cap."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._shared = 0
        self._exclusive = False
        self._exclusive_waiting = 0

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            return {
                "shared": self._shared,
                "exclusive": self._exclusive,
                "exclusive_waiting": self._exclusive_waiting,
            }

    def wake_waiters(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def acquire_shared(self, limit: int, timeout: float) -> bool:
        cap = max(1, int(limit))
        with self._cond:
            def _ready() -> bool:
                raise_if_cancelled()
                return not self._exclusive and not self._exclusive_waiting and self._shared < cap

            # Waiting code subagents block new readers so a stream of research/write cannot starve them.
            ok = self._cond.wait_for(_ready, timeout=max(0.0, timeout))
            if ok:
                self._shared += 1
            return ok

    def release_shared(self) -> None:
        with self._cond:
            self._shared = max(0, self._shared - 1)
            self._cond.notify_all()

    def acquire_exclusive(self, timeout: float) -> bool:
        with self._cond:
            self._exclusive_waiting += 1
            try:
                def _ready() -> bool:
                    raise_if_cancelled()
                    return not self._exclusive and self._shared == 0

                ok = self._cond.wait_for(_ready, timeout=max(0.0, timeout))
                if ok:
                    self._exclusive = True
                return ok
            finally:
                self._exclusive_waiting -= 1
                self._cond.notify_all()

    def release_exclusive(self) -> None:
        with self._cond:
            self._exclusive = False
            self._cond.notify_all()


_GATE_LOCK = threading.Lock()
_GATE = SubagentGate()
register_cancel_wake_hook(lambda: subagent_gate().wake_waiters())


def _emit(on_step: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]) -> None:
    if on_step is None:
        return
    try:
        on_step(payload)
    except Exception:  # noqa: BLE001
        log.debug("subagent on_step failed", exc_info=True)


def subagent_parallel_cap(*, chat_max: bool = False) -> int:
    # One server slot always stays with the lead; children share the remaining -np slots.
    return max(1, min(effective_subagent_parallel(chat_max=bool(chat_max)), llm_parallel_slots() - 1))


def subagent_gate_wait_sec(default: float) -> float:
    try:
        return max(0.0, float(env("BOT_SUBAGENT_GATE_WAIT_SEC", "") or default))
    except ValueError:
        return float(default)


def subagent_gate() -> SubagentGate:
    with _GATE_LOCK:
        return _GATE


def reset_subagent_semaphore_for_tests() -> None:
    global _GATE
    with _GATE_LOCK:
        _GATE = SubagentGate()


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


def resolve_child_model(role: str = "", *, chat_max: bool = False) -> str:
    """Pick child model. MAX code role → qwen4-coder; never Inkling."""
    normalized = normalize_role(role) if role else None
    if normalized == "code" and chat_max:
        chosen = (coder_model(chat_max=True) or "").strip()
        if chosen and "inkling" not in chosen.casefold():
            return chosen
    chosen = (subagent_model(chat_max=bool(chat_max)) or "").strip()
    lead = chat_model(chat_max=bool(chat_max))
    if not chosen:
        return lead
    if "inkling" in chosen.casefold():
        log.warning("BOT_SUBAGENT_MODEL looks like inkling (%s); using chat model %s", chosen, lead)
        return lead
    return chosen


def build_child_tools(
    role: str,
    *,
    user_id: int,
    chat_max: bool = False,
    task: str = "",
    turn_id: str = "",
    data_dir: Any = None,
    context_id: str = "",
) -> list[Any]:
    allowed = _ROLE_TOOL_NAMES.get(role) or frozenset()
    tools: list[Any] = []
    try:
        from infrastructure.tools_external import build_external_tools

        tools.extend(build_external_tools())
    except Exception:  # noqa: BLE001
        log.debug("external tools unavailable for subagent", exc_info=True)
    try:
        from infrastructure.tools_workspace import build_workspace_tools

        tools.extend(
            build_workspace_tools(
                user_id,
                chat_max=bool(chat_max),
                data_dir=data_dir,
                context_id=context_id,
            )
        )
    except Exception:  # noqa: BLE001
        log.debug("workspace tools unavailable for subagent", exc_info=True)
    try:
        from infrastructure.tools_serena import build_serena_tools

        tools.extend(
            build_serena_tools(user_id, data_dir=data_dir, context_id=context_id)
        )
    except Exception:  # noqa: BLE001
        log.debug("serena tools unavailable for subagent", exc_info=True)
    if role == "code":
        try:
            from infrastructure.bot_skills import build_skill_tools

            tools.extend(build_skill_tools(chat_max=bool(chat_max), user_id=user_id))
        except Exception:  # noqa: BLE001
            log.debug("skill tools unavailable for code subagent", exc_info=True)
        try:
            from infrastructure.agent_planner import build_plan_tools

            tid = (turn_id or "").strip() or f"subagent-code-{user_id}-{int(time.time())}"
            tools.extend(
                build_plan_tools(
                    user_id=user_id,
                    turn_id=tid,
                    task=(task or "").strip(),
                    data_dir=data_dir,
                )
            )
        except Exception:  # noqa: BLE001
            log.debug("plan tools unavailable for code subagent", exc_info=True)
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
    data_dir: Any = None,
) -> tuple[list[str], list[str]]:
    try:
        from infrastructure.tools_workspace import ensure_workspace, list_fresh_downloads

        root = ensure_workspace(user_id, data_dir=data_dir)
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


_SKILLS_MISSING_NUDGE = (
    "\n\n[SKILLS MISSING] Preload empty — call load_skill(pstack-principles) "
    "and load_skill(sandbox-github) now before coding."
)


def _build_code_system(*, chat_max: bool) -> str:
    base = _ROLE_SYSTEM["code"]
    if not chat_max:
        return base
    try:
        from infrastructure.bot_skills import PRELOAD_CODER_MAX, with_skills

        enriched = with_skills(
            base,
            PRELOAD_CODER_MAX,
            chat_max=True,
            max_chars=48_000,
        )
        if (
            not enriched
            or enriched.strip() == base.strip()
            or "pstack-architect" not in enriched
            or "sandbox-github" not in enriched
        ):
            log.error(
                "PRELOAD_CODER_MAX missing pstack/sandbox bodies "
                "(len_base=%s len_out=%s)",
                len(base),
                len(enriched or ""),
            )
            return base + _SKILLS_MISSING_NUDGE
        return enriched
    except Exception:  # noqa: BLE001
        log.exception("PRELOAD_CODER_MAX failed")
        return base + _SKILLS_MISSING_NUDGE


def run_subagent(
    role: str,
    task: str,
    *,
    user_id: int,
    chat_max: bool = False,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    data_dir: Any = None,
    context_id: str = "",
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

    lead_model = chat_model(chat_max=bool(chat_max))
    model = resolve_child_model(normalized, chat_max=bool(chat_max))
    heavy_coder = normalized == "code" and bool(chat_max)
    if heavy_coder:
        max_steps = coder_subagent_max_steps(chat_max=True)
        max_tokens = 4096
        enable_headroom = True
        ctx_limit: int | None = min(coder_context_limit(), llm_slot_context_limit())
        system = _build_code_system(chat_max=True)
    else:
        max_steps = subagent_max_steps()
        max_tokens = 1200
        enable_headroom = False
        ctx_limit = None
        system = _ROLE_SYSTEM[normalized]

    child_turn_id = f"subagent-{normalized}-{user_id}-{int(time.time())}"
    tools = build_child_tools(
        normalized,
        user_id=user_id,
        chat_max=bool(chat_max),
        task=brief,
        turn_id=child_turn_id,
        data_dir=data_dir,
        context_id=context_id,
    )
    child_task = (
        f"Role: {normalized}. Complete the task with tools and return a compact result.\n"
    )
    if heavy_coder:
        child_task += (
            "Non-trivial coding: start with plan_write_ (3–6 solution milestones), "
            "then tools; plan_update_ with path/PASS evidence under "
            "downloads/|output/|repos/ (or PR URL).\n"
        )
    child_task += f"Task:\n{brief}"
    timeout_sec = max(120.0, float(max_steps) * 40.0)
    turn_start_mtime_ns = time.time_ns()
    want_file_artifacts = False
    git_repo_task = False
    try:
        from application.mode_orchestrator import task_has_git_repo
        from infrastructure.deliverable_preview import file_artifact_intent

        git_repo_task = bool(task_has_git_repo(brief))
        want_file_artifacts = bool(file_artifact_intent(brief))
    except Exception:
        pass
    # Git clone/PR work lands in repos/ — do not require downloads/ unless asked.
    if git_repo_task and not want_file_artifacts:
        force_files = False
    else:
        force_files = bool(want_file_artifacts)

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
            max_tokens=max_tokens,
            on_step=_forward,
            enable_history=False,
            enable_headroom=enable_headroom,
            chat_max=bool(chat_max),
            context_limit=ctx_limit,
            force_files=force_files,
            data_dir=data_dir,
            turn_id=child_turn_id,
            coding=normalized == "code",
            role=normalized,
        )

    _emit(
        on_step,
        {
            "phase": "tool_start",
            "tool": "delegate_subagent",
            "detail": f"subagent:{normalized}",
        },
    )
    gate = subagent_gate()
    exclusive = normalized == "code"
    wait_sec = subagent_gate_wait_sec(timeout_sec)
    if exclusive:
        acquired = gate.acquire_exclusive(wait_sec)
    else:
        acquired = gate.acquire_shared(subagent_parallel_cap(chat_max=bool(chat_max)), wait_sec)
    if not acquired:
        busy = gate.snapshot()
        if exclusive:
            reason = f"{busy['shared']} research/write subagent(s) still running"
        else:
            reason = "a code subagent is running or queued" if (
                busy["exclusive"] or busy["exclusive_waiting"]
            ) else "all subagent slots busy"
        return {
            "ok": False,
            "error": (
                f"subagent gate timeout after {int(wait_sec)}s: {reason}; "
                "code subagents run alone — retry after the running subagents finish"
            ),
            "role": normalized,
            "summary": "",
            "files": [],
            "model": model,
        }

    swapped = False
    try:
        if heavy_coder and model and model != lead_model:
            try:
                from infrastructure.local_llm import prepare_swap_for_model, wait_other_models_idle

                if not wait_other_models_idle(model, timeout=60.0):
                    log.warning("coder swap to %s while other models still in flight", model)
                prepare_swap_for_model(model, wait_ready_sec=45.0)
                swapped = True
            except TurnCancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("coder swap to %s failed: %s", model, exc)

        ctx = contextvars.copy_context()
        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(ctx.run, _run)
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
    except TurnCancelledError:
        raise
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
        if swapped and lead_model and not is_cancelled(user_id):
            try:
                from infrastructure.local_llm import prepare_swap_for_model

                prepare_swap_for_model(lead_model, wait_ready_sec=30.0)
            except Exception as exc:  # noqa: BLE001
                log.warning("restore lead model %s failed: %s", lead_model, exc)
        try:
            from infrastructure import agent_planner

            agent_planner.plan_clear(user_id, turn_id=child_turn_id)
        except Exception:
            # best-effort: child plan must not leak into parent :latest
            log.debug("subagent plan_clear skipped", exc_info=True)
        if exclusive:
            gate.release_exclusive()
        else:
            gate.release_shared()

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
        data_dir=data_dir,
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
    data_dir: Any = None,
    context_id: str = "",
) -> list[Any]:
    try:
        from langchain_core.tools import tool
    except ImportError:  # pragma: no cover
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    max_mode = bool(chat_max)
    ddir = data_dir
    ctx = (context_id or "").strip()

    @tool
    def delegate_subagent(role: str, task: str) -> str:
        """Spawn a castrated subagent.

        Roles: research (search/scrape), write (essay/referat draft), code (sandbox).
        research/write run in parallel on the already-loaded chat model. The server has
        3 parallel slots (~64k ctx each): lead + concurrent subagents must stay <= 3, so
        spawn at most 2 at once. In MAX, role=code swaps the GPU to qwen4-coder
        (reasoning off, ~64k ctx, pstack skills, full sandbox). role=code always runs
        alone: it waits for running research/write children and blocks new ones until
        it finishes. Brief children compactly; they cannot see your history.
        Use for >=2 independent parallel workstreams or heavy coding; children have serena_repl.
        Parent may still edit sequentially via serena_repl/workspace_* — use BOTH
        appropriately. Keep images, deep_research, plan, clarify on the parent.
        Basic Python probes stay on jupyter_exec (parent), not this tool.
        Returns JSON: ok, role, summary, files.
        """
        result = run_subagent(
            role,
            task,
            user_id=uid,
            chat_max=max_mode,
            on_step=on_step,
            data_dir=ddir,
            context_id=ctx,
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
