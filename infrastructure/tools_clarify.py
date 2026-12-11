from __future__ import annotations

import json
import re
from typing import Any

from langchain_core.tools import tool

CLARIFY_TOOL_NAME = "clarify_ask_"

_QID_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")


def normalize_clarify_payload(
    summary: str,
    questions: list[Any] | str | None,
) -> dict[str, Any]:
    summ = (summary or "").strip()[:400]
    raw_q = questions
    if isinstance(raw_q, str):
        try:
            raw_q = json.loads(raw_q)
        except (json.JSONDecodeError, TypeError):
            raw_q = []
    if not isinstance(raw_q, list):
        raw_q = []
    out_q: list[dict[str, Any]] = []
    for i, item in enumerate(raw_q[:3]):
        if not isinstance(item, dict):
            continue
        qid = str(item.get("id") or f"q{i + 1}").strip()
        if not _QID_RE.match(qid):
            qid = f"q{i + 1}"
        text = str(item.get("text") or "").strip()[:300]
        if not text:
            continue
        opts_raw = item.get("options") or []
        if not isinstance(opts_raw, list):
            opts_raw = []
        options = [str(o).strip()[:64] for o in opts_raw if str(o).strip()][:4]
        if len(options) < 2:
            options = (options + ["Да", "Нет", "Не важно"])[:3]
        out_q.append({"id": qid, "text": text, "options": options})
    return {
        "status": "waiting_user",
        "paused": "clarify",
        "summary": summ or "Нужны уточнения",
        "questions": out_q,
    }


def parse_clarify_tool_result(raw: str | None) -> dict[str, Any] | None:
    try:
        data = json.loads(raw or "")
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("paused") != "clarify" and data.get("status") != "waiting_user":
        return None
    return normalize_clarify_payload(
        str(data.get("summary") or ""),
        data.get("questions"),
    )


def extract_clarify_from_trace(trace: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    for step in reversed(trace or []):
        if str(step.get("tool") or "") != CLARIFY_TOOL_NAME:
            continue
        parsed = parse_clarify_tool_result(str(step.get("result") or ""))
        if parsed and parsed.get("questions"):
            return parsed
    return None


def build_clarify_tools() -> list:
    @tool(CLARIFY_TOOL_NAME)
    def clarify_ask_(
        summary: str,
        questions: str,
    ) -> str:
        """Ask the user clarifying questions BEFORE guessing. Use when critical details
        are missing (style, audience, format, constraints, brand name, etc.).

        questions: JSON array of up to 3 objects:
          {"id":"q1","text":"...","options":["A","B","C"]}
        Each question needs 2–4 short options (Telegram buttons). User can also type custom.

        Call at most ONCE per user task. Never call again after the user already answered
        or skipped. Do not call other tools in the same step after this.
        After answers arrive, continue the real work (plan_write_ if multi-step) —
        do not re-ask the same questions.
        """
        payload = normalize_clarify_payload(summary, questions)
        if not payload["questions"]:
            return json.dumps(
                {"ok": False, "error": "need 1–3 questions with options"},
                ensure_ascii=False,
            )
        return json.dumps(payload, ensure_ascii=False)

    return [clarify_ask_]
