from __future__ import annotations

import contextvars
import json
import logging
import threading
import uuid
from typing import Any, Callable  # noqa: F401 — Any used in signatures

log = logging.getLogger(__name__)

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


def _persist_plan(plan: dict[str, Any]) -> None:
    try:
        from infrastructure.usage_tracker import _pg_set_runtime, _use_postgres

        if not _use_postgres(None):
            return
        uid = int(plan.get("user_id") or 0)
        tid = str(plan.get("turn_id") or "default")
        _pg_set_runtime(_runtime_key(uid, tid), plan)
        _pg_set_runtime(_runtime_latest_key(uid), plan)
    except Exception:
        log.debug("plan persist skipped", exc_info=True)


def _load_persisted_plan(user_id: int | str, turn_id: str = "") -> dict[str, Any] | None:
    try:
        from infrastructure.usage_tracker import _pg_get_runtime, _use_postgres

        if not _use_postgres(None):
            return None
        raw = _pg_get_runtime(_runtime_key(user_id, turn_id))
        if isinstance(raw, dict) and raw.get("steps"):
            return dict(raw)
        # Follow-up turn / cot_continue: reuse latest active plan for this user.
        latest = _pg_get_runtime(_runtime_latest_key(user_id))
        if isinstance(latest, dict) and latest.get("steps") and latest.get("active"):
            plan = dict(latest)
            plan["turn_id"] = (turn_id or "").strip() or "default"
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
) -> dict[str, Any]:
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
    )


def apply_jev_plan_scores(
    user_id: int | str,
    plan_gate: dict[str, Any] | None,
    *,
    turn_id: str = "",
) -> dict[str, Any] | None:
    """Mark confirmed steps done from JEV scores / whole-plan ok."""
    if not isinstance(plan_gate, dict) or plan_gate.get("disabled"):
        return get_plan(user_id, turn_id=turn_id)
    plan = get_plan(user_id, turn_id=turn_id)
    if not plan:
        return None
    scores = plan_gate.get("step_scores") or {}
    failed = {int(x) for x in (plan_gate.get("failed_steps") or [])}
    steps = list(plan.get("steps") or [])
    whole_ok = bool(plan_gate.get("ok")) and not failed
    for i, step in enumerate(steps):
        if i in failed:
            continue
        st = str(step.get("status") or "").strip().lower()
        if st == "done":
            continue
        try:
            score = float(scores.get(str(i))) if scores.get(str(i)) is not None else None
        except (TypeError, ValueError):
            score = None
        if whole_ok or (score is not None and score >= 0.5):
            plan_update(
                user_id,
                i,
                "done",
                evidence="jev_plan_gate",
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
) -> list[Any]:
    try:
        from langchain_core.tools import tool
    except ImportError:
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    tid = (turn_id or "").strip()
    task_s = (task or "").strip()
    if on_change is not None:
        set_plan_change_hook(on_change)

    @tool
    def plan_write_(steps: list[str] | str) -> str:
        """Create/replace the solution checklist for a hard multi-step user task.
        steps = milestones of SOLVING the problem itself (algorithm, cases, proof),
        not meta process («write file», «run sandbox», «answer user»).
        When ≥2 independent research/writing/coding workstreams exist, steps MUST
        literally include 'delegate_subagent(role=research|write|code)' — then CALL
        that tool. serena_repl is not a substitute. Parent keeps images/deep_research/
        final reply. Rewrite via plan_write_ again if scope grows."""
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
        if len(steps_list) >= 3 and "delegate_subagent" not in joined:
            out["nudge"] = (
                "HARD multi-step plan without delegate_subagent steps. "
                "Rewrite plan_write_ to assign research/write/code workstreams to "
                "delegate_subagent(role=...), then CALL that tool — do not solo via "
                "serena_repl/workspace_*."
            )
        return json.dumps(out, ensure_ascii=False)

    @tool
    def plan_update_(step_id: int, status: str, evidence: str = "") -> str:
        """Mark a solution-checklist step pending|in_progress|done|failed.
        evidence: short proof (e.g. test output / key invariant), not «I wrote a file»."""
        plan = plan_update(uid, int(step_id), status, evidence=evidence, turn_id=tid)
        if not plan:
            return json.dumps({"ok": False, "error": "no active plan"}, ensure_ascii=False)
        return json.dumps(
            _compact_plan_status(plan, step_id=int(step_id)),
            ensure_ascii=False,
        )

    return [plan_write_, plan_update_]
