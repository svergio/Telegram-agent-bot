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

from application import reminder_use_case
from domain.access import get_access_policy
from infrastructure import reminder_repo, user_rag


@dataclass
class InternalToolsContext:
    user_id: int
    chat_id: int | None
    backend: Path | Any
    llm_client: Any | None = None


def _ctx_from(runtime: dict[str, Any] | None) -> InternalToolsContext | None:
    if not runtime:
        return None
    ctx = runtime.get("internal_tools_ctx")
    return ctx if isinstance(ctx, InternalToolsContext) else None


def build_internal_tools(ctx: InternalToolsContext) -> list:
    uid = int(ctx.user_id)
    chat_id = ctx.chat_id
    backend = ctx.backend

    @tool
    def calendar_now() -> str:
        """Current date/time in Europe/Moscow (ISO, weekday, ISO week)."""
        payload = reminder_use_case.calendar_now_payload()
        return json.dumps(payload, ensure_ascii=False)

    def _reminder_quota_error() -> str | None:
        gate = get_access_policy().can_run(uid, "reminders")
        if gate.ok:
            return None
        return gate.message or "Дневной лимит напоминаний исчерпан."

    @tool
    def create_reminder(trigger_at: str, message: str) -> str:
        """Create a scheduled reminder (ISO trigger_at in the future, Europe/Moscow)."""
        blocked = _reminder_quota_error()
        if blocked:
            return json.dumps({"ok": False, "error": blocked}, ensure_ascii=False)
        try:
            rec = reminder_use_case.create_reminder_at(
                trigger_at,
                message,
                user_id=uid,
                chat_id=chat_id,
            )
        except ValueError as exc:
            return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)
        rid = reminder_use_case.save_reminder_to_backend(
            backend,
            rec,
            {"type": "tool", "name": "create_reminder", "text": message},
            index_user_rag=True,
        )
        get_access_policy().consume(uid, "reminders")
        return json.dumps(
            {"ok": True, "id": rid, "kind": rec["kind"], "trigger_at": rec["trigger_at"]},
            ensure_ascii=False,
        )

    @tool
    def create_timer(seconds: int, message: str) -> str:
        """Start a countdown timer (seconds until notification)."""
        blocked = _reminder_quota_error()
        if blocked:
            return json.dumps({"ok": False, "error": blocked}, ensure_ascii=False)
        rec = reminder_use_case.create_timer(
            seconds,
            message,
            user_id=uid,
            chat_id=chat_id,
        )
        rid = reminder_use_case.save_reminder_to_backend(
            backend,
            rec,
            {"type": "tool", "name": "create_timer", "text": message},
            index_user_rag=True,
        )
        get_access_policy().consume(uid, "reminders")
        return json.dumps(
            {
                "ok": True,
                "id": rid,
                "kind": rec["kind"],
                "trigger_at": rec["trigger_at"],
                "timer_seconds": rec.get("timer_seconds"),
            },
            ensure_ascii=False,
        )

    @tool
    def list_reminders(active_only: bool = False) -> str:
        """List reminders/timers for the current user."""
        rows = reminder_use_case.list_user_reminders(backend, uid, active_only=active_only)
        slim = [
            {
                "id": r.get("id"),
                "kind": r.get("kind") or "reminder",
                "trigger_at": r.get("trigger_at"),
                "message": r.get("message"),
                "stopped": bool(r.get("stopped")),
                "sent_stages": r.get("sent_stages") or [],
            }
            for r in rows
        ]
        return json.dumps(slim, ensure_ascii=False)

    @tool
    def cancel_reminder(reminder_id: str) -> str:
        """Stop notifications for a reminder or timer by id."""
        ok = reminder_use_case.cancel_reminder(backend, reminder_id, user_id=uid)
        return json.dumps({"id": reminder_id, "cancelled": ok}, ensure_ascii=False)

    @tool
    def reschedule_reminder(reminder_id: str, trigger_at: str) -> str:
        """Move an existing reminder/timer to a new future ISO trigger_at; clears sent stages."""
        try:
            payload = reminder_use_case.reschedule_reminder(
                backend,
                reminder_id,
                trigger_at,
                user_id=uid,
            )
        except ValueError as exc:
            return json.dumps(
                {"ok": False, "id": reminder_id, "error": str(exc)},
                ensure_ascii=False,
            )
        payload["ok"] = True
        return json.dumps(payload, ensure_ascii=False)

    @tool
    def user_memory_search(query: str, k: int = 6) -> str:
        """Hybrid search over this user's chat history and indexed reminders."""
        hits = user_rag.search(uid, query, k=k)
        return user_rag.format_hits(hits)

    return [
        calendar_now,
        create_reminder,
        create_timer,
        list_reminders,
        cancel_reminder,
        reschedule_reminder,
        user_memory_search,
    ]


def default_tool_names() -> list[str]:
    return [
        "calendar_now",
        "create_reminder",
        "create_timer",
        "list_reminders",
        "cancel_reminder",
        "reschedule_reminder",
        "user_memory_search",
    ]