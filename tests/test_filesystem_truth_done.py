from __future__ import annotations

from pathlib import Path

from infrastructure import agent_planner
from infrastructure.agent_harness import (
    DELIVERABLE_GATE_FAIL_CODE_RU,
    DELIVERABLE_GATE_FAIL_RU,
    OPENCODE_ARTIFACTS_MISSING_HEADER,
    _deliverable_fail_fallback,
    filter_valid_turn_artifacts,
    opencode_missing_artifacts_message,
    turn_missing_required_artifacts,
)
from infrastructure.tools_workspace import ensure_workspace


def test_evidence_satisfies_done_requires_path_or_pass(tmp_path: Path) -> None:
    uid = 9001
    root = ensure_workspace(uid, data_dir=tmp_path)
    rel = "downloads/report.csv"
    (root / "downloads").mkdir(parents=True, exist_ok=True)
    (root / rel).write_text("a,b\n1,2\n", encoding="utf-8")

    ok, detail = agent_planner.evidence_satisfies_done(
        uid, "downloads/report.csv", data_dir=tmp_path
    )
    assert ok is True
    assert "report.csv" in detail

    ok2, msg2 = agent_planner.evidence_satisfies_done(
        uid, "workspace_run PASS exit_code 0", data_dir=tmp_path
    )
    assert ok2 is False
    assert "path" in msg2.lower() or "PASS" in msg2

    bad, msg = agent_planner.evidence_satisfies_done(uid, "I wrote the file", data_dir=tmp_path)
    assert bad is False
    assert "path" in msg.lower() or "PASS" in msg

    empty, _ = agent_planner.evidence_satisfies_done(uid, "", data_dir=tmp_path)
    assert empty is False

    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "content.md").write_text("# essay\n" * 20, encoding="utf-8")
    banned, bmsg = agent_planner.evidence_satisfies_done(
        uid, "scripts/content.md", data_dir=tmp_path
    )
    assert banned is False
    assert "downloads" in bmsg.lower() or "output" in bmsg.lower() or "scripts" in bmsg.lower()

    (root / "scripts" / "helper.py").write_text("print(1)\n", encoding="utf-8")
    scripts_only, smsg = agent_planner.evidence_satisfies_done(
        uid, "scripts/helper.py", data_dir=tmp_path
    )
    assert scripts_only is False
    assert "downloads" in smsg.lower() or "output" in smsg.lower()


def test_plan_update_tool_rejects_done_without_disk(tmp_path: Path) -> None:
    uid = 9002
    tools = agent_planner.build_plan_tools(
        user_id=uid, turn_id="t-fs", task="csv etl", data_dir=tmp_path
    )
    by_name = {getattr(t, "name", ""): t for t in tools}
    plan_write_ = by_name["plan_write_"]
    plan_update_ = by_name["plan_update_"]

    plan_write_.invoke({"steps": ["seed csv", "transform"]})
    refused = plan_update_.invoke(
        {"step_id": 0, "status": "done", "evidence": "looks good"}
    )
    assert str(refused).startswith("TOOL_ERROR")
    plan = agent_planner.get_plan(uid, turn_id="t-fs")
    assert plan
    assert plan["steps"][0]["status"] != "done"

    root = ensure_workspace(uid, data_dir=tmp_path)
    (root / "downloads").mkdir(parents=True, exist_ok=True)
    (root / "downloads" / "customers.csv").write_text("id\n1\n", encoding="utf-8")
    ok = plan_update_.invoke(
        {
            "step_id": 0,
            "status": "done",
            "evidence": "downloads/customers.csv",
        }
    )
    assert "TOOL_ERROR" not in str(ok)
    plan2 = agent_planner.get_plan(uid, turn_id="t-fs")
    assert plan2["steps"][0]["status"] == "done"


def test_turn_missing_artifacts_when_plan_done_but_downloads_empty(tmp_path: Path) -> None:
    uid = 9003
    ensure_workspace(uid, data_dir=tmp_path)
    assert turn_missing_required_artifacts(
        user_id=uid,
        data_dir=tmp_path,
        media_attachments=[],
        want_office=False,
        want_files=True,
        since_mtime_ns=0,
    )
    msg = opencode_missing_artifacts_message(want_office=False)
    assert OPENCODE_ARTIFACTS_MISSING_HEADER in msg
    assert "downloads/" in msg


def test_filter_valid_rejects_tiny_and_content_md(tmp_path: Path) -> None:
    uid = 9004
    root = ensure_workspace(uid, data_dir=tmp_path)
    dl = root / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    tiny = dl / "stub.csv"
    tiny.write_text("a\n", encoding="utf-8")
    content = root / "scripts" / "content.md"
    content.parent.mkdir(parents=True, exist_ok=True)
    content.write_text("# essay\n" + ("x" * 500), encoding="utf-8")
    good = dl / "out.csv"
    good.write_text("col1,col2\n" + ("1,2\n" * 120), encoding="utf-8")

    valid = filter_valid_turn_artifacts(
        [str(tiny), str(content), str(good)],
        want_office=False,
        want_files=True,
        since_mtime_ns=0,
    )
    assert str(good) in valid
    assert str(tiny) not in valid
    assert str(content) not in valid


def test_deliverable_fail_fallback_no_content_md_for_artifact_intent(tmp_path: Path) -> None:
    uid = 9005
    root = ensure_workspace(uid, data_dir=tmp_path)
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "content.md").write_text(
        "# fake deliverable\n" + ("para " * 40), encoding="utf-8"
    )
    fail, media = _deliverable_fail_fallback(
        user_id=uid,
        task="E-Commerce CSV DuckDB dashboard.html downloads",
        answer="",
        media_attachments=[],
        data_dir=tmp_path,
        want_office=False,
        want_files=True,
    )
    assert fail == DELIVERABLE_GATE_FAIL_CODE_RU
    assert media == []

    office_fail, _ = _deliverable_fail_fallback(
        user_id=uid,
        task="сделай docx реферат",
        answer="",
        media_attachments=[],
        data_dir=tmp_path,
        want_office=True,
        want_files=False,
    )
    assert office_fail == DELIVERABLE_GATE_FAIL_RU
