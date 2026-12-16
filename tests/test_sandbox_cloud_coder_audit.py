from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")
os.environ.setdefault("HEADROOM_OFFLINE", "1")
os.environ.setdefault("TELEGRAM_BOT_HEADROOM", "0")


def test_workspace_subdirs_include_repos() -> None:
    from infrastructure import tools_workspace as tw

    assert "repos" in tw._WORKSPACE_SUBDIRS


def test_wipe_user_workspace_removes_readonly_git_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)
    root = tw.ensure_workspace(42, data_dir=tmp_path)
    pack = root / "repos" / "demo" / ".git" / "objects" / "pack" / "pack-1.pack"
    pack.parent.mkdir(parents=True, exist_ok=True)
    pack.write_bytes(b"pack")
    pack.chmod(0o444)
    (root / "scripts" / "a.py").write_text("print(1)\n", encoding="utf-8")

    out = tw.wipe_user_workspace(42, data_dir=tmp_path)
    assert out["ok"] is True
    assert not pack.exists()
    assert (root / "repos").is_dir()
    assert (root / "scripts").is_dir()


def test_workspace_write_nested_repos_and_index_skips_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_ready", lambda: False)
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)

    raw = tw.workspace_write(
        7,
        "repos/demo/src/main.py",
        "print('hi')\n",
        data_dir=tmp_path,
    )
    data = json.loads(raw)
    assert data["ok"] is True
    assert data["path"] == "repos/demo/src/main.py"
    root = tw.ensure_workspace(7, data_dir=tmp_path)
    assert (root / "repos/demo/src/main.py").is_file()

    git_obj = root / "repos/demo/.git/objects/x"
    git_obj.parent.mkdir(parents=True, exist_ok=True)
    git_obj.write_text("obj", encoding="utf-8")
    entries = tw.rebuild_index(7, data_dir=tmp_path)
    paths = [e["path"] for e in entries]
    assert "repos/demo/src/main.py" in paths
    assert not any(".git/" in p for p in paths)
    assert any(e.get("source") == "repos" for e in entries if e["path"].startswith("repos/"))


def test_evidence_accepts_repos_and_pr_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import agent_planner as ap
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)
    root = tw.ensure_workspace(9, data_dir=tmp_path)
    target = root / "repos" / "demo" / "src" / "a.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x=1\n", encoding="utf-8")
    (root / "repos" / "demo" / ".git").mkdir(parents=True, exist_ok=True)

    ok, detail = ap.evidence_satisfies_done(
        9, "repos/demo/src/a.py", data_dir=tmp_path
    )
    assert ok is True
    assert detail == "repos/demo/src/a.py"

    ok2, detail2 = ap.evidence_satisfies_done(
        9,
        "opened https://github.com/owner/demo/pull/12",
        data_dir=tmp_path,
    )
    assert ok2 is True
    assert "pull/12" in detail2


def test_clear_all_for_user_clears_pg_latest(monkeypatch: pytest.MonkeyPatch) -> None:
    from infrastructure import agent_planner as ap

    store: dict[str, object] = {}

    def fake_set(key, val):
        if val is None:
            store.pop(key, None)
        else:
            store[key] = val

    def fake_get(key):
        return store.get(key)

    monkeypatch.setattr(
        "infrastructure.usage_tracker._use_postgres", lambda _x=None: True
    )
    monkeypatch.setattr("infrastructure.usage_tracker._pg_set_runtime", fake_set)
    monkeypatch.setattr("infrastructure.usage_tracker._pg_get_runtime", fake_get)

    ap.plan_write(55, ["a", "b"], turn_id="t1", task="x")
    assert store.get(ap._runtime_latest_key(55))
    assert store.get(ap._runtime_key(55, "t1"))
    ap.clear_all_for_user(55)
    assert store.get(ap._runtime_latest_key(55)) is None


def test_subagent_plan_does_not_overwrite_latest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from infrastructure import agent_planner as ap

    store: dict[str, object] = {}

    def fake_set(key, val):
        if val is None:
            store.pop(key, None)
        else:
            store[key] = val

    def fake_get(key):
        return store.get(key)

    monkeypatch.setattr(
        "infrastructure.usage_tracker._use_postgres", lambda _x=None: True
    )
    monkeypatch.setattr("infrastructure.usage_tracker._pg_set_runtime", fake_set)
    monkeypatch.setattr("infrastructure.usage_tracker._pg_get_runtime", fake_get)

    ap.plan_write(77, ["parent"], turn_id="turn-parent", task="p")
    ap.plan_write(77, ["child"], turn_id="subagent-code-77-1", task="c")
    latest = store.get(ap._runtime_latest_key(77))
    assert isinstance(latest, dict)
    assert latest.get("turn_id") == "turn-parent"
    assert store.get(ap._runtime_key(77, "subagent-code-77-1"))


def test_harness_blocks_strip_git_repo_tag() -> None:
    from infrastructure.deliverable_preview import (
        file_artifact_intent,
        strip_harness_task_noise,
    )

    noisy = (
        "посмотри https://github.com/owner/demo\n\n"
        "[GIT REPO -> CLONE SCOUT THEN CODE] clone to repos/ then "
        "downloads/|output/ via workspace_write"
    )
    cleaned = strip_harness_task_noise(noisy)
    assert "CLONE SCOUT" not in cleaned
    # Without harness noise, bare github URL alone is not a file-artifact ask
    assert file_artifact_intent(cleaned) is False


def test_force_files_false_for_git_only_max(monkeypatch: pytest.MonkeyPatch) -> None:
    from application import mode_orchestrator as mo

    captured: dict = {}

    def fake_loop(**kwargs):
        captured["force_files"] = kwargs.get("force_files")
        captured["task"] = kwargs.get("task") or ""
        return {
            "ok": True,
            "answer": "ok",
            "steps": [],
            "media_attachments": [],
            "trace": [],
        }

    monkeypatch.setattr(mo, "run_bot_agent_loop", fake_loop)
    monkeypatch.setattr(mo, "build_tools_for_mode", lambda *a, **k: [])

    class _Backend:
        pass

    mo.run_agent_turn(
        user_id=1,
        ui_mode=4,
        task="Вот https://github.com/owner/demo — разберись и сделай PR",
        chat_id=1,
        backend=_Backend(),
        chat_max=True,
    )
    assert captured.get("force_files") is False
    assert "[GIT REPO -> CLONE SCOUT THEN CODE]" in captured["task"]
    assert "ЗАПРЕЩЕНО лиду" in captured["task"]
    assert 'delegate_subagent(role="code"' in captured["task"]


def test_git_prompt_with_py_and_patch_fallback_not_file_artifact() -> None:
    from infrastructure.deliverable_preview import (
        file_artifact_intent,
        git_repo_deliverable_intent,
        heuristic_deliverable_check,
    )

    task = (
        "Репозиторий: https://github.com/svergio/Telegram-agent-bot\n"
        "правь interfaces/telegram_handlers.py — send_animation для .gif.\n"
        "Если push/PR невозможны — downloads/Telegram-agent-bot.patch.\n"
        "Открой PR в ветку test."
    )
    assert git_repo_deliverable_intent(task) is True
    assert file_artifact_intent(task) is False

    heur = heuristic_deliverable_check(
        task=task,
        answer=(
            "Fork готов: https://github.com/CEC-AgentBot/Telegram-agent-bot\n"
            "PR: https://github.com/svergio/Telegram-agent-bot/pull/26"
        ),
        media_paths=[],
        previews=[],
    )
    assert heur["ok"] is True
    assert "artifact_intent_no_file" not in heur["reasons"]


def test_deliverable_snapshot_keys_include_repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import agent_harness as ah
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)
    root = tw.ensure_workspace(9, data_dir=tmp_path)
    repo_file = root / "repos" / "demo" / "src" / "main.py"
    repo_file.parent.mkdir(parents=True, exist_ok=True)
    repo_file.write_text("print(1)\n", encoding="utf-8")
    git_head = root / "repos" / "demo" / ".git" / "HEAD"
    git_head.parent.mkdir(parents=True, exist_ok=True)
    git_head.write_text("ref: refs/heads/main\n", encoding="utf-8")
    pack = root / "repos" / "demo" / ".git" / "objects" / "pack" / "x.pack"
    pack.parent.mkdir(parents=True, exist_ok=True)
    pack.write_bytes(b"pack")

    mw = ah.ToolBudgetMiddleware(
        max_tool_steps=10,
        counter={},
        user_id=9,
        data_dir=tmp_path,
    )
    keys = mw._deliverable_snapshot_keys()
    joined = " ".join(keys)
    assert "repos/demo/src/main.py" in joined
    assert "repos/demo/.git/HEAD" in joined
    assert "x.pack" not in joined


def test_lead_repos_edit_redirect_before_delegate() -> None:
    from langchain_core.messages import ToolMessage

    from infrastructure import agent_harness as ah

    mw = ah.ToolBudgetMiddleware(
        max_tool_steps=10,
        counter={},
        chat_max=True,
        turn_id="turn-lead",
        has_delegate_subagent=True,
    )

    class _Req:
        tool_call = {
            "name": "workspace_edit",
            "id": "c1",
            "args": {"path": "repos/demo/src/main.py", "content": "x"},
        }

    out = mw.wrap_tool_call(_Req(), handler=lambda _r: ToolMessage(content="ok", tool_call_id="c1"))
    assert isinstance(out, ToolMessage)
    assert "TOOL_REDIRECT" in str(out.content)
    assert "delegate_subagent" in str(out.content)


def test_lead_repos_edit_allowed_after_delegate_code() -> None:
    from langchain_core.messages import ToolMessage

    from infrastructure import agent_harness as ah

    mw = ah.ToolBudgetMiddleware(
        max_tool_steps=10,
        counter={},
        chat_max=True,
        turn_id="turn-lead",
        has_delegate_subagent=True,
    )
    mw._saw_delegate_code = True

    class _Req:
        tool_call = {
            "name": "workspace_edit",
            "id": "c2",
            "args": {"path": "repos/demo/src/main.py", "content": "x"},
        }

    out = mw.wrap_tool_call(
        _Req(),
        handler=lambda _r: ToolMessage(content="edited", tool_call_id="c2", name="workspace_edit"),
    )
    assert isinstance(out, ToolMessage)
    assert str(out.content) == "edited"


def test_pr_required_rejects_patch_only_accepts_pr_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure.deliverable_preview import (
        git_task_has_valid_outcome,
        git_task_requires_pr,
        heuristic_deliverable_check,
    )
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)
    root = tw.ensure_workspace(11, data_dir=tmp_path)
    patch = root / "downloads" / "Telegram-agent-bot.patch"
    patch.parent.mkdir(parents=True, exist_ok=True)
    patch.write_text("diff\n", encoding="utf-8")
    (root / "repos" / "Telegram-agent-bot" / ".git").mkdir(parents=True, exist_ok=True)

    task = (
        "https://github.com/svergio/Telegram-agent-bot — открой PR в ветку test. "
        "Если push/PR невозможны — downloads/Telegram-agent-bot.patch"
    )
    assert git_task_requires_pr(task) is True
    assert (
        git_task_has_valid_outcome(
            answer="Готово, вот downloads/Telegram-agent-bot.patch",
            media_paths=["downloads/Telegram-agent-bot.patch"],
            workspace=root,
            task=task,
        )
        is False
    )
    heur_bad = heuristic_deliverable_check(
        task=task,
        answer="Сделано, патч: downloads/Telegram-agent-bot.patch",
        media_paths=["downloads/Telegram-agent-bot.patch"],
        previews=[{"name": "Telegram-agent-bot.patch", "ext": ".patch", "exists": True, "size_bytes": 10}],
        workspace=root,
    )
    assert heur_bad["ok"] is False
    assert "git_pr_url_missing" in heur_bad["reasons"]

    heur_ok = heuristic_deliverable_check(
        task=task,
        answer=(
            "Добавил send_animation для GIF. "
            "PR: https://github.com/svergio/Telegram-agent-bot/pull/99"
        ),
        media_paths=[],
        previews=[],
        workspace=root,
    )
    assert heur_ok["ok"] is True
    assert "git_pr_url_missing" not in heur_ok["reasons"]


def test_plan_pr_step_requires_pr_url_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from infrastructure import agent_planner as ap
    from infrastructure import tools_workspace as tw

    monkeypatch.setenv("TELEGRAM_BOT_WORKSPACE_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(tw, "_sandbox_container_running", lambda: False)
    root = tw.ensure_workspace(12, data_dir=tmp_path)
    (root / "repos" / "demo" / ".git").mkdir(parents=True, exist_ok=True)
    (root / "downloads").mkdir(parents=True, exist_ok=True)
    (root / "downloads" / "x.patch").write_text("p\n", encoding="utf-8")

    assert ap.step_title_requires_pr("Open PR into test") is True
    bad, msg = ap.evidence_satisfies_done(
        12,
        "downloads/x.patch",
        data_dir=tmp_path,
        require_pr_url=True,
    )
    assert bad is False
    assert "pull" in msg.lower() or "pr" in msg.lower()

    ok, detail = ap.evidence_satisfies_done(
        12,
        "https://github.com/owner/demo/pull/3",
        data_dir=tmp_path,
        require_pr_url=True,
    )
    assert ok is True
    assert "pull/3" in detail


def test_coder_preload_includes_pstack_and_sandbox_github() -> None:
    from infrastructure.bot_skills import PRELOAD_CODER_MAX, with_skills
    from infrastructure.tools_subagent import _ROLE_SYSTEM, _build_code_system

    names = []
    for item in PRELOAD_CODER_MAX:
        if isinstance(item, (tuple, list)):
            names.append(str(item[0]))
        else:
            names.append(str(item))
    for need in (
        "pstack-architect",
        "pstack-tdd",
        "pstack-principles",
        "pstack-clean-code",
        "sandbox-github",
    ):
        assert need in names

    blob = with_skills("BASE", PRELOAD_CODER_MAX, chat_max=True, max_chars=48_000)
    assert "pstack-architect" in blob
    assert "sandbox-github" in blob
    assert "generate_image_qwen" in _ROLE_SYSTEM["code"]
    assert "NEVER" in _ROLE_SYSTEM["code"] or "never" in _ROLE_SYSTEM["code"].lower()
    assert "gh pr create" in _ROLE_SYSTEM["code"]
    assert "format-patch" in _ROLE_SYSTEM["code"]

    sys_max = _build_code_system(chat_max=True)
    assert "pstack-architect" in sys_max
    assert "sandbox-github" in sys_max
