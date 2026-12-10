from __future__ import annotations

import re

_AGENT_OVER_DR_RE = re.compile(
    r"(?is)("
    r"проверь\s+(свой\s+)?код|проверь\s+скрипт|запусти\s+(код|скрипт|тест)|"
    r"выполни\s+(код|скрипт)|прогони\s+(код|тест)|"
    r"check\s+(your\s+)?code|run\s+(the\s+)?(code|script|tests?)|"
    r"workspace_run|sandbox|песочниц|jupyter|"
    r"compile|скомпилиру|pytest|unit\s*test"
    r")"
)


def prefers_agent_over_deep_research(task_text: str) -> bool:
    body = (task_text or "").strip()
    if not body:
        return False
    head = body if len(body) <= 800 else body[:800]
    return bool(_AGENT_OVER_DR_RE.search(head))
