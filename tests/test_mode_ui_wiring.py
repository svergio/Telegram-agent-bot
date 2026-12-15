from application import reminder_use_case
from application.mode_orchestrator import (
    build_tools_for_mode,
    identity_for_mode,
    system_prompt_for_mode,
    task_needs_plan,
)
from infrastructure import reminder_repo
from infrastructure.session_repo import CONTEXT_MODE_1, load_session_messages, ui_mode_to_context as ctx_map
from interfaces.keyboards import (
    BTN_DIALOG_CLEAR,
    BTN_DIALOG_STOP,
    BTN_REM_LIST,
    CB_REM_LIST_CANCEL,
    CB_REM_LIST_REFRESH,
    is_dialog_clear_button,
    is_dialog_stop_button,
    is_rem_list_button,
    reminders_list_keyboard,
    reminders_reply_keyboard,
)
from interfaces.message_batcher import MessageBatcher
from interfaces.telegram_handlers import _build_reminders_list_payload, _record_ui_reminder_cancel


def test_ui_mode_to_context_mapping():
    assert ctx_map(1) == "mode_1"
    assert ctx_map(2) == "mode_obsidian"
    assert ctx_map(3) == "mode_obsidian"
    assert ctx_map(4) == "mode_4"


def test_dialog_clear_button_matches_badge():
    assert is_dialog_clear_button(BTN_DIALOG_CLEAR)
    assert is_dialog_clear_button("Сбросить · 1т · 23.7k")
    assert is_dialog_clear_button("Сбросить · 5т · 12k")
    assert not is_dialog_clear_button("Меню")
    assert not is_dialog_clear_button("Сбросить контекст")
    assert not is_dialog_clear_button("Сбросить: старый диалог")
    assert is_dialog_stop_button(BTN_DIALOG_STOP)
    assert is_dialog_stop_button("Меню · x")


def test_reminders_reply_and_list_keyboards():
    assert is_rem_list_button(BTN_REM_LIST)
    assert is_rem_list_button(f"{BTN_REM_LIST} · x")
    assert not is_rem_list_button("Меню")
    reply = reminders_reply_keyboard()
    labels = [btn.text for row in reply.keyboard for btn in row]
    assert BTN_REM_LIST in labels
    assert "Меню" in labels
    inline = reminders_list_keyboard(
        [{"id": "abc123", "label": "01.01 12:00 — demo"}]
    )
    datas = [btn.callback_data for row in inline.inline_keyboard for btn in row]
    assert f"{CB_REM_LIST_CANCEL}abc123" in datas
    assert CB_REM_LIST_REFRESH in datas


def test_build_reminders_list_and_ui_cancel_session(tmp_path):
    backend = tmp_path / "reminders"
    backend.mkdir()
    rid = reminder_use_case.save_reminder_to_backend(
        backend,
        {
            "user_id": 7,
            "chat_id": 7,
            "trigger_at": "2099-01-01T12:00:00+03:00",
            "message": "demo list",
            "kind": "reminder",
            "stopped": False,
            "sent_stages": [],
        },
        {"type": "test"},
        index_user_rag=False,
    )
    text, items = _build_reminders_list_payload(backend, 7)
    assert "Активные (1)" in text
    assert items and items[0]["id"] == rid
    rem = reminder_repo.load_reminder(backend, rid)
    assert reminder_use_case.cancel_reminder(backend, rid) is True
    _record_ui_reminder_cancel(7, rem, rid, data_dir=tmp_path)
    loaded = reminder_repo.load_reminder(backend, rid)
    assert loaded["stopped"] is True
    msgs = load_session_messages(7, CONTEXT_MODE_1, data_dir=tmp_path)
    blob = " ".join(str(getattr(m, "content", "") or "") for m in msgs)
    assert "[UI]" in blob and rid in blob and "demo list" in blob


def test_ad_image_test_prompt_needs_plan_even_if_jev_down():
    task = (
        "Короче надо сделать рекламу и картинку и тест "
        "Ваш персональный мини-агент в Telegram. AdamantAgent"
    )
    flags = task_needs_plan(task, {"disabled": True})
    assert flags["need_plan"] is True
    assert flags["deliverable_hits"] >= 2
    # Pure chitchat stays without plan
    assert task_needs_plan("привет как дела", {"disabled": True})["need_plan"] is False


def test_need_plan_bumps_max_steps(monkeypatch, tmp_path):
    from application import mode_orchestrator as mo

    captured: dict = {}

    def fake_loop(**kwargs):
        captured["max_steps"] = kwargs.get("max_steps")
        return {
            "ok": True,
            "answer": "ok",
            "trace": [],
            "media_attachments": [],
        }

    monkeypatch.setattr(mo, "run_bot_agent_loop", fake_loop)
    monkeypatch.setattr(
        mo,
        "build_tools_for_mode",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "infrastructure.jev_gates.jev_pre_turn_triage",
        lambda *a, **k: {
            "disabled": False,
            "task_complexity": "multi_step_plan",
            "understanding": "ok",
        },
    )

    task = (
        "Короче надо сделать рекламу и картинку и тест "
        "Ваш персональный мини-агент в Telegram."
    )
    mo.run_agent_turn(
        user_id=1,
        ui_mode=4,
        task=task,
        chat_id=1,
        backend=tmp_path,
        data_dir=tmp_path / "data",
        chat_max=False,
    )
    assert captured["max_steps"] == 24

    mo.run_agent_turn(
        user_id=1,
        ui_mode=4,
        task=task,
        chat_id=1,
        backend=tmp_path,
        data_dir=tmp_path / "data",
        chat_max=True,
    )
    assert captured["max_steps"] == 32


def test_mode_tool_sets():
    tools1 = build_tools_for_mode(1, user_id=1, chat_id=1, backend="/tmp")
    names1 = {t.name for t in tools1}
    assert "create_reminder" in names1
    assert "reschedule_reminder" in names1
    assert "reschedule_reminder" in system_prompt_for_mode(1)

    tools3 = build_tools_for_mode(3, user_id=1, chat_id=1, backend="/tmp")
    names3 = {t.name for t in tools3}
    assert "vault_rag_search" in names3
    assert "prepare_note_draft" in names3
    assert "calendar_now" in names3

    tools4 = build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp")
    names4 = {t.name for t in tools4}
    assert "web_search" in names4
    assert "calendar_now" in names4
    assert "generate_image_qwen" in names4
    assert "generate_image_anime" not in names4
    assert "list_skills" in names4
    assert "write_skill" in names4
    assert "workspace_list" in names4
    assert "workspace_run" in names4
    assert "workspace_send" in names4


def test_message_batcher_queues_while_generating():
    b = MessageBatcher()
    uid = 42
    task, run = b.prepare_incoming(uid, 1, "hello")
    assert run and task == "hello"
    b.begin(uid)
    task2, run2 = b.prepare_incoming(uid, 1, "second")
    assert not run2
    b.end(uid)
    follow = b.drain_followup(uid)
    assert follow == "second"


def test_system_prompts_nonempty():
    for mode in (1, 2, 3, 4):
        assert system_prompt_for_mode(mode).strip()

def test_identity_in_prompts_by_mode(monkeypatch):
    from config import product_name

    monkeypatch.setenv("PRODUCT_NAME", "TestBot Agent")
    brand = product_name()
    assert brand == "TestBot Agent"
    assert brand in identity_for_mode(1)
    assert brand in identity_for_mode(2)
    assert brand in identity_for_mode(4, chat_max=False)
    mx_id = identity_for_mode(4, chat_max=True)
    assert brand in mx_id
    assert "цензур" in mx_id.lower() or "MAX" in mx_id
    p4 = system_prompt_for_mode(4, chat_max=False)
    pmax = system_prompt_for_mode(4, chat_max=True)
    assert brand in p4[:240]
    assert brand in pmax
    assert "круж" in p4.lower()
    assert "что умеешь" in p4.lower()
