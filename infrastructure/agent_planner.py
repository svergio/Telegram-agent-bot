from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import uuid
from pathlib import Path
from typing import Any, Callable  # noqa: F401 — Any used in signatures

log = logging.getLogger(__name__)

_EVIDENCE_PATH_RE = re.compile(
    r"(?:downloads|scripts|output|repos)/[^\s\"'`<>\]\)]+",
    re.IGNORECASE,
)
_EVIDENCE_PRODUCT_PATH_RE = re.compile(
    r"(?:downloads|output|repos)/[^\s\"'`<>\]\)]+",
    re.IGNORECASE,
)
_EVIDENCE_PASS_RE = re.compile(
    r"(?:workspace_run|pytest|unittest|\bPASS\b|exit_code\s*[:=]?\s*0|"
    r"\bexit\s*[:=]?\s*0\b|\bok\s*[:=]\s*true\b)",
    re.IGNORECASE,
)
_EVIDENCE_PR_URL_RE = re.compile(
    r"https?://(?:www\.)?(?:github\.com|gitlab\.com)/[^\s\"'`<>\]]+/"
    r"(?:pull|merge_requests)/\d+",
    re.IGNORECASE,
)
_PR_STEP_TITLE_RE = re.compile(
    r"(?i)\b(?:pr|mr|pull\s+request|merge\s+request|gh\s+pr|открой\s+pr|"
    r"создай\s+pr|open\s+pr)\b",
)
_MIN_EVIDENCE_FILE_BYTES = 1
_BANNED_EVIDENCE_NAMES = frozenset({"content.md"})
_BANNED_EVIDENCE_PREFIXES = ("inbox/",)


def step_title_requires_pr(title: str) -> bool:
    return bool(_PR_STEP_TITLE_RE.search(title or ""))


def evidence_satisfies_done(
    user_id: int | str,
    evidence: str,
    *,
    data_dir: Path | None = None,
    require_product_dirs: bool = True,
    require_pr_url: bool = False,
) -> tuple[bool, str]:
    """Filesystem-truth for plan_update_ done: real path on disk (not bare PASS).

    When require_product_dirs (default), downloads/|output/|repos/ count — scripts/
    alone is not enough to mark a deliverable step done. PR/MR URLs are accepted
    when a repos/<name> clone exists on disk.
    When require_pr_url (PR step title), only a github/gitlab pull URL counts —
    downloads/*.patch or repos/ paths alone are rejected.
    """
    ev = (evidence or "").strip()
    if not ev:
        return False, "empty evidence — pass a path under downloads/|output/|repos/"
    try:
        from infrastructure.tools_workspace import ensure_workspace

        root = ensure_workspace(user_id, data_dir=data_dir)
    except Exception as exc:  # noqa: BLE001
        return False, f"workspace unavailable: {exc}"

    pr_urls = _EVIDENCE_PR_URL_RE.findall(ev)
    if require_pr_url:
        if not pr_urls:
            return (
                False,
                "PR/MR step needs github.com/.../pull/N (or gitlab merge_requests/N) "
                "in evidence — patch/repos alone is not enough; use gh pr create",
            )
        repos_root = root / "repos"
        if repos_root.is_dir() and any(repos_root.iterdir()):
            return True, pr_urls[0]
        return False, "PR/MR URL given but no repos/<name> clone on disk"
    if pr_urls:
        repos_root = root / "repos"
        if repos_root.is_dir() and any(repos_root.iterdir()):
            return True, pr_urls[0]
        return False, "PR/MR URL given but no repos/<name> clone on disk"

    path_re = _EVIDENCE_PRODUCT_PATH_RE if require_product_dirs else _EVIDENCE_PATH_RE
    paths = [m.rstrip(".,);:") for m in path_re.findall(ev)]
    if not paths:
        if require_product_dirs and _EVIDENCE_PATH_RE.search(ev):
            return (
                False,
                "evidence must be under downloads/|output/|repos/ "
                "(scripts/ alone is not a deliverable)",
            )
        if _EVIDENCE_PASS_RE.search(ev):
            return (
                False,
                "PASS/workspace_run alone is not enough — include path "
                "downloads/|output/|repos/… that exists on disk",
            )
        return (
            False,
            "need existing path under downloads/|output/|repos/ in evidence",
        )
    found: list[str] = []
    missing: list[str] = []
    banned: list[str] = []
    for rel in paths:
        rel_n = rel.lstrip("./")
        low = rel_n.lower()
        if low.startswith(_BANNED_EVIDENCE_PREFIXES) or Path(rel_n).name.lower() in _BANNED_EVIDENCE_NAMES:
            banned.append(rel_n)
            continue
        p = (root / rel_n).resolve()
        try:
            p.relative_to(root.resolve())
        except ValueError:
            missing.append(rel_n)
            continue
        if p.is_file() and p.stat().st_size >= _MIN_EVIDENCE_FILE_BYTES:
            found.append(rel_n)
            continue
        # repos/<name> dir with .git (or any content) counts as clone evidence
        if rel_n.startswith("repos/") and p.is_dir():
            if (p / ".git").exists() or any(p.iterdir()):
                found.append(rel_n)
                continue
        missing.append(rel_n)
    if found:
        return True, found[0]
    if banned and not missing:
        return False, f"banned evidence paths (not content.md/inbox): {banned}"
    return False, f"paths not on disk or empty: {missing or banned}"

_LOCK = threading.Lock()
_PLANS: dict[str, dict[str, Any]] = {}
_ON_CHANGE: contextvars.ContextVar[Callable[[dict[str, Any]], None] | None] = contextvars.ContextVar(
    "plan_on_change",
    default=None,
)


def _runtime_key(user_id: int | str, turn_id: str = "") -> str:
    return f"agent_plan:{_key(user_id, turn_id)}"


def _runtime_latest_key(user_id: int | str) -> str:
    return f"agent_plan:{int(user_id)}:latest"


def _is_subagent_turn(turn_id: str) -> bool:
    return str(turn_id or "").strip().startswith("subagent-")


def _persist_plan(plan: dict[str, Any]) -> None:
    try:
        # Lazy import keeps agent_planner usable without loading usage_tracker cycle at import time.
        from infrastructure.usage_tracker import _pg_set_runtime, _use_postgres

        if not _use_postgres(None):
            return
        uid = int(plan.get("user_id") or 0)
        tid = str(plan.get("turn_id") or "default")
        _pg_set_runtime(_runtime_key(uid, tid), plan)
        # Never let a child subagent plan overwrite the parent's :latest pointer.
        if not _is_subagent_turn(tid):
            _pg_set_runtime(_runtime_latest_key(uid), plan)
    except Exception:
        log.debug("plan persist skipped", exc_info=True)


def _load_persisted_plan(user_id: int | str, turn_id: str = "") -> dict[str, Any] | None:
    try:
        from infrastructure.usage_tracker import _pg_get_runtime, _use_postgres

        if not _use_postgres(None):
            return None
        tid = (turn_id or "").strip() or "default"
        raw = _pg_get_runtime(_runtime_key(user_id, tid))
        if isinstance(raw, dict) and raw.get("steps"):
            return dict(raw)
        # Subagent turns must not inherit/overwrite parent :latest.
        if _is_subagent_turn(tid):
            return None
        # Follow-up turn / cot_continue: reuse latest active plan for this user.
        latest = _pg_get_runtime(_runtime_latest_key(user_id))
        if isinstance(latest, dict) and latest.get("steps") and latest.get("active"):
            if _is_subagent_turn(str(latest.get("turn_id") or "")):
                return None
            plan = dict(latest)
            plan["turn_id"] = tid
            return plan
        return None
    except Exception:
        return None


def _clear_persisted_plan(user_id: int | str, turn_id: str = "") -> None:
    try:
        from infrastructure.usage_tracker import _pg_set_runtime, _use_postgres

        if not _use_postgres(None):
            return
        _pg_set_runtime(_runtime_key(user_id, turn_id), None)
        # Keep :latest until explicitly replaced; only clear if it matches this turn.
        latest = _pg_get_runtime(_runtime_latest_key(user_id))
        if isinstance(latest, dict):
            same = str(latest.get("turn_id") or "") == ((turn_id or "").strip() or "default")
            if same:
                _pg_set_runtime(_runtime_latest_key(user_id), None)
    except Exception:
        pass


def _compact_plan_status(plan: dict[str, Any], *, step_id: int | None = None) -> dict[str, Any]:
    steps = list(plan.get("steps") or [])
    done = sum(1 for s in steps if str(s.get("status") or "").lower() == "done")
    out: dict[str, Any] = {
        "ok": True,
        "plan_id": plan.get("plan_id"),
        "done_count": done,
        "total": len(steps),
        "steps": steps,
    }
    if step_id is not None and 0 <= int(step_id) < len(steps):
        step = steps[int(step_id)]
        out["step_id"] = int(step_id)
        out["status"] = step.get("status")
        out["evidence"] = step.get("evidence") or ""
    return out


def set_plan_change_hook(hook: Callable[[dict[str, Any]], None] | None) -> None:
    _ON_CHANGE.set(hook)


def _notify(plan: dict[str, Any]) -> None:
    hook = _ON_CHANGE.get()
    if hook is None:
        return
    try:
        hook(dict(plan))
    except Exception:
        pass


def _key(user_id: int | str, turn_id: str = "") -> str:
    tid = (turn_id or "").strip() or "default"
    return f"{int(user_id)}:{tid}"


def plan_write(
    user_id: int | str,
    steps: list[str],
    *,
    turn_id: str = "",
    task: str = "",
) -> dict[str, Any]:
    cleaned: list[dict[str, Any]] = []
    for raw in steps or []:
        title = str(raw or "").strip()
        if not title:
            continue
        cleaned.append(
            {
                "id": len(cleaned),
                "title": title[:200],
                "status": "pending",
                "evidence": "",
            }
        )
    if not cleaned:
        raise ValueError("steps required")
    plan = {
        "plan_id": uuid.uuid4().hex[:12],
        "user_id": int(user_id),
        "turn_id": (turn_id or "").strip() or "default",
        "task": (task or "").strip()[:2000],
        "steps": cleaned,
        "active": True,
    }
    with _LOCK:
        _PLANS[_key(user_id, turn_id)] = plan
    _persist_plan(plan)
    _notify(plan)
    return plan


def plan_update(
    user_id: int | str,
    step_id: int,
    status: str,
    *,
    evidence: str = "",
    turn_id: str = "",
) -> dict[str, Any] | None:
    st = str(status or "").strip().lower()
    if st not in {"pending", "in_progress", "done", "failed"}:
        st = "pending"
    with _LOCK:
        key = _key(user_id, turn_id)
        plan = _PLANS.get(key)
        if not plan:
            loaded = _load_persisted_plan(user_id, turn_id)
            if loaded:
                plan = loaded
                _PLANS[key] = plan
        if not plan:
            return None
        steps = list(plan.get("steps") or [])
        sid = int(step_id)
        if sid < 0 or sid >= len(steps):
            return None
        if st == "in_progress":
            for i, step in enumerate(steps):
                if step.get("status") == "in_progress" and i != sid:
                    step["status"] = "pending"
        steps[sid]["status"] = st
        if evidence:
            steps[sid]["evidence"] = str(evidence)[:500]
        plan["steps"] = steps
        _PLANS[key] = plan
        out = dict(plan)
    _persist_plan(out)
    _notify(out)
    return out


def get_plan(user_id: int | str, *, turn_id: str = "") -> dict[str, Any] | None:
    with _LOCK:
        plan = _PLANS.get(_key(user_id, turn_id))
        if plan:
            return dict(plan)
    loaded = _load_persisted_plan(user_id, turn_id)
    if loaded:
        with _LOCK:
            _PLANS[_key(user_id, turn_id)] = loaded
        return dict(loaded)
    return None


def plan_clear(user_id: int | str, *, turn_id: str = "") -> None:
    with _LOCK:
        _PLANS.pop(_key(user_id, turn_id), None)
    _clear_persisted_plan(user_id, turn_id)


def clear_all_for_user(user_id: int | str) -> None:
    prefix = f"{int(user_id)}:"
    with _LOCK:
        for key in list(_PLANS.keys()):
            if key.startswith(prefix):
                _PLANS.pop(key, None)
    try:
        from infrastructure.usage_tracker import _pg_set_runtime, _use_postgres

        if not _use_postgres(None):
            return
        _pg_set_runtime(_runtime_latest_key(user_id), None)
        _pg_set_runtime(_runtime_key(user_id, "default"), None)
    except Exception:
        log.debug("clear_all_for_user pg clear skipped", exc_info=True)


def format_trace_for_jev(trace: list[dict[str, Any]] | None) -> str:
    lines: list[str] = []
    for step in trace or []:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or step.get("name") or "").strip()
        if not tool:
            continue
        result = str(step.get("result") or "")[:240]
        err = str(step.get("error") or "")[:120]
        lines.append(f"- tool={tool} result={result} error={err}")
        if len(lines) >= 24:
            break
    return "\n".join(lines)


def verify_plan_completion_with_jev(
    user_id: int | str,
    *,
    turn_id: str = "",
    draft_answer: str = "",
    trace: list[dict[str, Any]] | None = None,
    return_model: str = "",
    only_step_ids: list[int] | None = None,
) -> dict[str, Any]:
    """JEV only for steps the agent claimed done (plan_update_), not every write."""
    plan = get_plan(user_id, turn_id=turn_id)
    if not plan:
        return {"disabled": True, "ok": True, "failed_steps": []}
    from infrastructure.jev_gates import jev_verify_plan

    return jev_verify_plan(
        str(plan.get("task") or ""),
        list(plan.get("steps") or []),
        format_trace_for_jev(trace),
        draft_answer,
        return_model=return_model,
        only_step_ids=only_step_ids,
    )


def apply_jev_plan_scores(
    user_id: int | str,
    plan_gate: dict[str, Any] | None,
    *,
    turn_id: str = "",
) -> dict[str, Any] | None:
    """Reopen agent-claimed done steps that JEV rejected. Never auto-mark pending→done."""
    if not isinstance(plan_gate, dict) or plan_gate.get("disabled"):
        return get_plan(user_id, turn_id=turn_id)
    plan = get_plan(user_id, turn_id=turn_id)
    if not plan:
        return None
    failed = {int(x) for x in (plan_gate.get("failed_steps") or [])}
    for i in failed:
        plan_update(
            user_id,
            i,
            "pending",
            evidence="jev_rejected_done_claim",
            turn_id=turn_id,
        )
    return get_plan(user_id, turn_id=turn_id)


def feedback_for_failed_steps(plan: dict[str, Any], failed: list[int]) -> str:
    titles = []
    steps = list(plan.get("steps") or [])
    for i in failed:
        if 0 <= i < len(steps):
            titles.append(f"{i}:{steps[i].get('title')}")
    joined = ", ".join(titles) or str(failed)
    return (
        f"[JEV Plan Gate]: Шаги {joined} не подтверждены результатами тулов. "
        "Доделай их перед ответом."
    )


def build_plan_tools(
    *,
    user_id: int,
    turn_id: str = "",
    task: str = "",
    on_change: Callable[[dict[str, Any]], None] | None = None,
    data_dir: Path | None = None,
) -> list[Any]:
    try:
        from langchain_core.tools import tool
    except ImportError:
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    tid = (turn_id or "").strip()
    task_s = (task or "").strip()
    ddir = data_dir
    if on_change is not None:
        set_plan_change_hook(on_change)

    @tool
    def plan_write_(steps: list[str] | str) -> str:
        """Create/replace the solution checklist for a hard multi-step user task.
        steps = milestones of SOLVING the problem itself (algorithm, cases, proof),
        not meta process («write file», «run sandbox», «answer user»).
        When ≥2 independent parallel research/writing/coding workstreams exist,
        steps SHOULD literally include 'delegate_subagent(role=research|write|code)'
        — then CALL that tool. serena_repl remains the preferred multi-file editor
        for sequential parent work (children also have serena). Use BOTH for their
        roles. Parent keeps images/deep_research/final reply. Rewrite via
        plan_write_ again if scope grows."""
        if isinstance(steps, str):
            try:
                parsed = json.loads(steps)
                steps_list = parsed if isinstance(parsed, list) else [steps]
            except json.JSONDecodeError:
                steps_list = [s.strip() for s in steps.split("\n") if s.strip()]
        else:
            steps_list = list(steps or [])
        plan = plan_write(uid, steps_list, turn_id=tid, task=task_s)
        out = _compact_plan_status(plan)
        joined = " ".join(str(s) for s in steps_list).lower()
        parallel_hints = sum(
            1
            for token in (
                "research",
                "write",
                "code",
                "schema",
                "seed",
                "html",
                "ads",
                "parallel",
                "workstream",
            )
            if token in joined
        )
        if (
            len(steps_list) >= 3
            and "delegate_subagent" not in joined
            and parallel_hints >= 2
        ):
            out["nudge"] = (
                "Plan looks like ≥2 independent parallel workstreams without "
                "delegate_subagent(role=research|write|code). Name those steps and "
                "CALL delegate_subagent. Keep serena_repl / workspace_* for "
                "sequential multi-file editing — use BOTH appropriately."
            )
        return json.dumps(out, ensure_ascii=False)

    @tool
    def plan_update_(step_id: int, status: str, evidence: str = "") -> str:
        """Mark a solution-checklist step pending|in_progress|done|failed.
        Call done ONLY when that milestone is finished with real evidence
        (path under downloads/|output/|repos/ on disk, or github PR URL with clone).
        Empty or prose-only evidence is rejected — step stays pending.
        evidence: path / PR URL, not «I will write a file»."""
        st = str(status or "").strip().lower()
        if st == "done":
            require_pr = False
            cur = get_plan(uid, turn_id=tid)
            if cur:
                steps_cur = list(cur.get("steps") or [])
                sid = int(step_id)
                if 0 <= sid < len(steps_cur):
                    require_pr = step_title_requires_pr(
                        str(steps_cur[sid].get("title") or "")
                    )
            ok_ev, detail = evidence_satisfies_done(
                uid,
                evidence,
                data_dir=ddir,
                require_pr_url=require_pr,
            )
            if not ok_ev:
                return (
                    f"TOOL_ERROR plan_update_: cannot mark done — {detail}. "
                    "Create the file/clone first, then "
                    "plan_update_(id, 'done', evidence='downloads/foo.csv') "
                    "or evidence='repos/app/src/x.py' / PR URL."
                )
        plan = plan_update(uid, int(step_id), st, evidence=evidence, turn_id=tid)
        if not plan:
            return json.dumps({"ok": False, "error": "no active plan"}, ensure_ascii=False)
        out = _compact_plan_status(plan, step_id=int(step_id))
        if st == "done":
            out["jev_note"] = (
                "done claim recorded with disk/PASS evidence; JEV may still reopen "
                "weak claims. Weak evidence → step reopens to pending."
            )
        return json.dumps(out, ensure_ascii=False)

    return [plan_write_, plan_update_]
