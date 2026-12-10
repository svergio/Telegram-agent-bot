from __future__ import annotations

import json

from langchain_core.messages import AIMessage

from infrastructure.agent_harness import (
    XML_TOOL_FALLBACK_RU,
    _extract_answer,
    _safe_user_answer,
    parse_xml_tool_calls,
    sandbox_result_failed,
    trace_has_sandbox_failures,
)
from infrastructure import bot_skills


def test_sandbox_result_failed_exit_zero_with_fail_stdout() -> None:
    raw = json.dumps(
        {
            "ok": True,
            "exit_code": 0,
            "stdout": "FAIL: nums1=[1, 3], nums2=[2] → 0.0 (expected 2.0)\n",
            "stderr": "",
        }
    )
    assert sandbox_result_failed(raw) is True
    ok = json.dumps({"ok": True, "exit_code": 0, "stdout": "PASS: all\n", "stderr": ""})
    assert sandbox_result_failed(ok) is False
    assert sandbox_result_failed(json.dumps({"ok": False, "exit_code": 1})) is True
    assert sandbox_result_failed("Traceback (most recent call last):\n  File") is True


def test_trace_has_sandbox_failures() -> None:
    trace = [
        {
            "tool": "workspace_run",
            "result": json.dumps(
                {"ok": True, "exit_code": 0, "stdout": "FAIL: x\n", "stderr": ""}
            ),
        }
    ]
    assert trace_has_sandbox_failures(trace) is True
    assert (
        trace_has_sandbox_failures(
            [
                {
                    "tool": "workspace_run",
                    "result": json.dumps(
                        {"ok": True, "exit_code": 0, "stdout": "PASS\n", "stderr": ""}
                    ),
                }
            ]
        )
        is False
    )


def test_parse_truncated_xml_plan_update() -> None:
    raw = (
        "<tool_call>\n"
        "<function=plan_update_>\n"
        "<parameter=step_id>\n"
        "1\n"
        "</parameter>\n"
        "<parameter=status>\n"
        "done\n"
        "</parameter>\n"
        "<parameter=evidence>\n"
        "Реализация написана, но есть ба"
    )
    calls = parse_xml_tool_calls(raw)
    assert len(calls) == 1
    assert calls[0]["name"] == "plan_update_"
    assert calls[0]["args"]["step_id"] == 1
    assert calls[0]["args"]["status"] == "done"
    assert "Реализация" in str(calls[0]["args"].get("evidence") or "")


def test_extract_answer_skips_raw_xml_tool_dump() -> None:
    msgs = [
        AIMessage(
            content=(
                "<tool_call>\n"
                "<function=plan_update_>\n"
                "<parameter=step_id>\n0\n</parameter>\n"
            )
        )
    ]
    assert _extract_answer(msgs) == ""
    assert _safe_user_answer("", msgs) == XML_TOOL_FALLBACK_RU
    assert _safe_user_answer("<tool_call>\n<function=x>\n", []) == XML_TOOL_FALLBACK_RU


def test_sandbox_coding_skill_allowlisted() -> None:
    names = {s["name"] for s in bot_skills.list_skills(chat_max=False)}
    assert "sandbox-coding" in names
    body = bot_skills.load_skill("sandbox-coding", chat_max=False)
    assert "workspace_run" in body
    assert "FAIL" in body
