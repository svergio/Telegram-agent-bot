import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from application import auth_use_case, reminder_use_case
from domain import auth
from infrastructure import reminder_repo, user_rag
from infrastructure.tools_internal import InternalToolsContext, build_internal_tools


@pytest.fixture(autouse=True)
def mock_user_rag_embed(monkeypatch):
    monkeypatch.setenv("USER_RAG_EMBED_BACKEND", "mock")


@pytest.fixture
def tmp_auth_file(monkeypatch, tmp_path):
    path = tmp_path / "authorized_users.json"
    path.write_text('{"user_ids":[]}\n', encoding="utf-8")
    monkeypatch.setattr(auth, "AUTHORIZED_USERS_FILE", path)
    store = auth.AuthorizedUsersStore(redis_url=None, backend="file")
    auth.reset_authorized_store(store)
    yield path
    auth.reset_authorized_store(None)


@pytest.fixture
def tmp_rag_db(monkeypatch, tmp_path):
    db = tmp_path / "user_memory_rag.db"
    monkeypatch.setattr(user_rag, "DEFAULT_DB", db)
    monkeypatch.setenv("USER_MEMORY_RAG_DB", str(db))
    return db


@pytest.fixture
def tmp_reminders(tmp_path):
    d = tmp_path / "reminders"
    d.mkdir()
    return d


def test_public_modes_no_auth_required():
    assert auth.can_access_ui_mode(1, 1) is True
    assert auth.can_access_ui_mode(99, 4) is True


def test_protected_modes_require_registration(tmp_auth_file, monkeypatch):
    monkeypatch.setenv("REGISTRATION_CODE", "test-code-123")
    monkeypatch.setenv("ALLOW_PLAIN_INVITE", "1")
    monkeypatch.delenv("REGISTRATION_CODE_HASH", raising=False)
    assert auth.can_access_ui_mode(42, 2) is False
    ok, msg = auth.try_register_with_code(42, "wrong")
    assert ok is False
    ok, msg = auth.try_register_with_code(42, "test-code-123")
    assert ok is True
    assert auth.can_access_ui_mode(42, 3) is True
    data = json.loads(tmp_auth_file.read_text(encoding="utf-8"))
    assert 42 in data["user_ids"]


def test_auth_use_case_protected_entry(tmp_auth_file, monkeypatch):
    monkeypatch.setenv("REGISTRATION_CODE", "sekret")
    monkeypatch.setenv("ALLOW_PLAIN_INVITE", "1")
    monkeypatch.delenv("REGISTRATION_CODE_HASH", raising=False)
    allowed, prompt = auth_use_case.handle_protected_mode_entry(7, 2)
    assert allowed is False
    assert prompt
    ok, _ = auth_use_case.handle_registration_message(7, "sekret")
    assert ok is True
    allowed, prompt = auth_use_case.handle_protected_mode_entry(7, 3)
    assert allowed is True
    assert prompt is None


def test_user_rag_index_and_search(tmp_rag_db):
    user_rag.upsert_document(10, "chat:1", "Buy milk tomorrow morning", kind="chat")
    user_rag.upsert_document(10, "reminder:r1", "reminder r1: call dentist", kind="reminder")
    user_rag.upsert_document(11, "chat:1", "Other user secret note", kind="chat")
    hits = user_rag.search(10, "milk", k=5)
    assert hits
    assert all(h["user_id"] == "10" for h in hits)
    assert any("milk" in h["snippet"].lower() for h in hits)
    other = user_rag.search(10, "secret note", k=5)
    assert not other


def test_sentence_transformers_import_no_nn_nameerror():
    """Regression: transformers 5.x + torch 2.5.1 raised NameError: name 'nn' is not defined."""
    import transformers

    assert transformers.__version__.split(".", 1)[0] == "4"
    from sentence_transformers import SentenceTransformer

    assert SentenceTransformer is not None


def test_bot_restart_script_env_resolves(monkeypatch):
    from web import api as web_api
    from web import config as web_config

    monkeypatch.setattr(web_config, "BOT_RESTART_SCRIPT", "scripts/restart_bot.sh")
    monkeypatch.setattr(web_api, "BOT_RESTART_SCRIPT", "scripts/restart_bot.sh")
    script = web_api.resolve_bot_restart_script("scripts/restart_bot.sh")
    assert script is not None
    assert script.is_file()
    assert script.name == "restart_bot.sh"
    assert os.access(script, os.X_OK)


def test_reminder_timer_kind_and_stages():
    now = datetime(2026, 3, 1, 12, 0, 0)
    timer = reminder_use_case.create_timer(90, "tea is ready", user_id=1, now=now)
    assert timer["kind"] == "timer"
    assert timer["timer_seconds"] == 90
    assert reminder_use_case.timer_stage(timer["trigger_at"], now) is None
    fire_at = datetime.fromisoformat(timer["trigger_at"])
    assert reminder_use_case.timer_stage(timer["trigger_at"], fire_at) == "at_time"
    assert reminder_use_case.max_notification_stages("timer") == 1
    assert reminder_use_case.notifications_complete({"kind": "timer", "sent_stages": ["at_time"]})


def test_due_stage_routes_by_kind():
    now = datetime(2026, 3, 1, 19, 0, 0)
    sched = {"kind": "reminder", "trigger_at": "2026-03-01T19:03:00"}
    assert reminder_use_case.due_stage(sched, now) == "5min_before"
    timer = {"kind": "timer", "trigger_at": "2026-03-01T18:59:00"}
    assert reminder_use_case.due_stage(timer, now) == "at_time"


def test_save_reminder_persists_kind(tmp_reminders, tmp_rag_db):
    rec = reminder_use_case.create_timer(60, "ping", user_id=5, chat_id=100)
    rid = reminder_use_case.save_reminder_to_backend(
        tmp_reminders, rec, {"type": "test"}, index_user_rag=True
    )
    loaded = reminder_repo.load_reminder(tmp_reminders, rid)
    assert loaded["kind"] == "timer"
    hits = user_rag.search(5, "ping", k=3)
    assert hits


def test_internal_tools_create_and_list(tmp_reminders, tmp_rag_db):
    ctx = InternalToolsContext(user_id=3, chat_id=300, backend=tmp_reminders)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    out = tools["create_timer"].invoke({"seconds": 30, "message": "stretch"})
    data = json.loads(out)
    assert data["kind"] == "timer"
    listed = json.loads(tools["list_reminders"].invoke({"active_only": True}))
    assert len(listed) == 1
    assert listed[0]["message"] == "stretch"
    cal = json.loads(tools["calendar_now"].invoke({}))
    assert cal["timezone"] == "Europe/Moscow"
    assert "iso_week" in cal


def test_cancel_reminder_tool(tmp_reminders, tmp_rag_db):
    ctx = InternalToolsContext(user_id=3, chat_id=300, backend=tmp_reminders)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    created = json.loads(tools["create_reminder"].invoke({"trigger_at": "2026-12-31T23:00:00", "message": "NY"}))
    rid = created["id"]
    cancelled = json.loads(tools["cancel_reminder"].invoke({"reminder_id": rid}))
    assert cancelled["cancelled"] is True
    loaded = reminder_repo.load_reminder(tmp_reminders, rid)
    assert loaded["stopped"] is True


def test_fallback_notification_without_llm():
    rem = {"kind": "timer", "message": "oven", "trigger_at": "2026-03-01T12:00:00"}
    text = reminder_use_case.generate_notification_message(
        rem, "at_time", datetime(2026, 3, 1, 12, 0, 0), llm_client=None, groq_client=None
    )[0]
    assert "Таймер" in text or "Timer" in text
    assert "oven" in text


def test_fallback_scolds_on_late_stages():
    rem = {
        "kind": "reminder",
        "message": "демка",
        "trigger_at": "2026-03-01T12:00:00+03:00",
    }
    late = reminder_use_case.format_fallback_notification(
        rem, "5min_after", datetime(2026, 3, 1, 12, 6, 0)
    )
    later = reminder_use_case.format_fallback_notification(
        rem, "10min_after", datetime(2026, 3, 1, 12, 12, 0)
    )
    assert "проебал" in late.lower() or "опозд" in late.lower()
    assert "демка" in late
    assert "10" in later or "игнор" in later.lower() or "тянуть" in later.lower()


def test_create_reminder_rejects_past(tmp_reminders, tmp_rag_db, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    ctx = InternalToolsContext(user_id=3, chat_id=300, backend=tmp_reminders)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    out = json.loads(
        tools["create_reminder"].invoke(
            {"trigger_at": "2020-01-01T10:00:00+03:00", "message": "old"}
        )
    )
    assert out.get("ok") is False
    assert "future" in (out.get("error") or "").lower() or "прошл" in (out.get("error") or "").lower()


def test_reschedule_reminder_clears_stages(tmp_reminders, tmp_rag_db, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    ctx = InternalToolsContext(user_id=3, chat_id=300, backend=tmp_reminders)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    created = json.loads(
        tools["create_reminder"].invoke(
            {"trigger_at": "2099-06-01T12:00:00+03:00", "message": "later"}
        )
    )
    rid = created["id"]
    reminder_repo.update_reminder(tmp_reminders, rid, {"sent_stages": ["at_time", "5min_after"]})
    moved = json.loads(
        tools["reschedule_reminder"].invoke(
            {"reminder_id": rid, "trigger_at": "2099-06-01T13:00:00+03:00"}
        )
    )
    assert moved.get("ok") is True
    assert moved.get("rescheduled") is True
    loaded = reminder_repo.load_reminder(tmp_reminders, rid)
    assert loaded["sent_stages"] == []
    assert loaded["stopped"] is False
    assert "13:00" in loaded["trigger_at"]


def test_reschedule_rejects_past(tmp_reminders, tmp_rag_db, monkeypatch):
    monkeypatch.setenv("PAYWALL_ENABLED", "0")
    ctx = InternalToolsContext(user_id=3, chat_id=300, backend=tmp_reminders)
    tools = {t.name: t for t in build_internal_tools(ctx)}
    created = json.loads(
        tools["create_reminder"].invoke(
            {"trigger_at": "2099-06-01T12:00:00+03:00", "message": "x"}
        )
    )
    bad = json.loads(
        tools["reschedule_reminder"].invoke(
            {"reminder_id": created["id"], "trigger_at": "2020-01-01T10:00:00+03:00"}
        )
    )
    assert bad.get("ok") is False


def test_list_reminders_filters_user_id(tmp_reminders):
    reminder_repo.save_reminder(
        tmp_reminders,
        {"user_id": 1, "trigger_at": "2026-01-01T10:00:00", "message": "a"},
        {"type": "t"},
    )
    reminder_repo.save_reminder(
        tmp_reminders,
        {"user_id": 2, "trigger_at": "2026-01-01T11:00:00", "message": "b"},
        {"type": "t"},
    )
    assert len(reminder_repo.list_reminders(tmp_reminders, user_id=1)) == 1
    assert len(reminder_repo.list_reminders(tmp_reminders)) == 2