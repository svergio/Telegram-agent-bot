from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage

from infrastructure.agent_harness import (
    COT_CONTINUE_FALLBACK_RU,
    COT_MONOLOGUE_FALLBACK_RU,
    OPENCODE_PLAN_INCOMPLETE_HEADER,
    _XML_RECOVER_PAST_BUDGET,
    _drop_trailing_monologue_ai,
    _open_plan_step_titles,
    _safe_user_answer,
    looks_like_tool_intention_monologue,
    opencode_plan_incomplete_message,
)
from infrastructure.tools_clarify import (
    CLARIFY_TOOL_NAME,
    extract_clarify_from_trace,
    normalize_clarify_payload,
    parse_clarify_tool_result,
)
from interfaces.keyboards import (
    CB_CLARIFY_CUSTOM,
    CB_CLARIFY_GO,
    CB_CLARIFY_OPT,
    CB_CLARIFY_SKIP,
    CB_COT_ABORT,
    CB_COT_CONTINUE,
    clarify_active_question,
    clarify_questions_keyboard,
    cot_continue_keyboard,
)
from interfaces.telegram_handlers import (
    _clarify_all_answered,
    _format_clarify_message,
    _merge_clarify_into_task,
)


def test_normalize_clarify_payload():
    payload = normalize_clarify_payload(
        "Нужен стиль",
        [
            {"id": "q1", "text": "Аудитория?", "options": ["B2B", "B2C"]},
            {"id": "bad", "text": "", "options": ["x"]},
        ],
    )
    assert payload["paused"] == "clarify"
    assert len(payload["questions"]) == 1
    assert payload["questions"][0]["options"][:2] == ["B2B", "B2C"]


def test_parse_and_extract_clarify_trace():
    raw = normalize_clarify_payload(
        "x",
        [{"id": "q1", "text": "Формат?", "options": ["Картинка", "Текст", "Оба"]}],
    )
    import json

    s = json.dumps(raw, ensure_ascii=False)
    assert parse_clarify_tool_result(s)
    trace = [{"tool": CLARIFY_TOOL_NAME, "result": s}]
    got = extract_clarify_from_trace(trace)
    assert got and got["questions"][0]["id"] == "q1"


def test_clarify_keyboard_callbacks():
    kb = clarify_questions_keyboard(
        [{"id": "q1", "text": "A?", "options": ["One", "Two"]}]
    )
    datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert any(d.startswith(f"{CB_CLARIFY_OPT}q1:") for d in datas)
    assert f"{CB_CLARIFY_CUSTOM}q1" in datas
    assert CB_CLARIFY_GO in datas
    assert CB_CLARIFY_SKIP in datas


def test_clarify_keyboard_one_question_at_a_time():
    qs = [
        {"id": "q1", "text": "Аудитория?", "options": ["B2B", "B2C"]},
        {"id": "q2", "text": "Формат?", "options": ["Пост", "Баннер"]},
        {"id": "q3", "text": "Тон?", "options": ["Строгий", "Лёгкий"]},
    ]
    kb0 = clarify_questions_keyboard(qs)
    datas0 = [btn.callback_data for row in kb0.inline_keyboard for btn in row]
    assert any(d.startswith(f"{CB_CLARIFY_OPT}q1:") for d in datas0)
    assert not any(d.startswith(f"{CB_CLARIFY_OPT}q2:") for d in datas0)
    assert not any(d.startswith(f"{CB_CLARIFY_OPT}q3:") for d in datas0)

    kb1 = clarify_questions_keyboard(qs, answers={"q1": "B2C"})
    datas1 = [btn.callback_data for row in kb1.inline_keyboard for btn in row]
    assert any(d.startswith(f"{CB_CLARIFY_OPT}q2:") for d in datas1)
    assert not any(d.startswith(f"{CB_CLARIFY_OPT}q1:") for d in datas1)

    assert clarify_active_question(qs, {"q1": "B2C", "q2": "Пост"})["id"] == "q3"
    assert clarify_active_question(qs, {"q1": "a", "q2": "b", "q3": "c"}) is None
    assert _clarify_all_answered(
        {"questions": qs, "answers": {"q1": "a", "q2": "b", "q3": "c"}}
    )


def test_format_clarify_message_shows_current_only():
    payload = {
        "summary": "Нужен стиль",
        "questions": [
            {"id": "q1", "text": "Аудитория?", "options": ["B2B", "B2C"]},
            {"id": "q2", "text": "Формат?", "options": ["Пост", "Баннер"]},
        ],
        "answers": {"q1": "B2C"},
    }
    text = _format_clarify_message(payload)
    assert "Вопрос 2/2" in text
    assert "Формат?" in text
    assert "B2C" in text


def test_merge_clarify_into_task():
    merged = _merge_clarify_into_task("Сделай рекламу", {"q1": "B2C"})
    assert "Сделай рекламу" in merged
    assert "B2C" in merged
    assert "Запрещено снова вызывать clarify_ask_" in merged
    skipped = _merge_clarify_into_task("Сделай рекламу", {}, skipped=True)
    assert "пропустил" in skipped.lower()


def test_cot_monologue_detected_and_filtered():
    sample = (
        "I'll continue by making the tool calls. Let me write the plan and generate "
        "the image in parallel.\n\n"
        "Actually, I need to be careful — I don't know the exact parameter names. "
        "Let me call plan_write_ and generate_image_qwen now.\n\n"
        "Wait — Actually, I want to reconsider the image concept for AdamantAgent."
    )
    assert looks_like_tool_intention_monologue(sample)
    out = _safe_user_answer(sample, [AIMessage(content=sample)])
    assert out == COT_MONOLOGUE_FALLBACK_RU
    assert "Let me call" not in out


def test_normal_russian_answer_not_cot():
    text = "Готово: рекламный текст и баннер сохранены в downloads/ad.md"
    assert not looks_like_tool_intention_monologue(text)
    assert _safe_user_answer(text, [AIMessage(content=text)]) == text


def test_drop_trailing_monologue_ai():
    mono = (
        "I'll continue by making the tool calls. Let me write the plan and generate "
        "the image in parallel. Actually wait — let me call generate_image_qwen now."
    )
    msgs = [
        HumanMessage(content="task"),
        AIMessage(content="ok step"),
        AIMessage(content=mono),
    ]
    cleaned = _drop_trailing_monologue_ai(msgs)
    assert len(cleaned) == 2
    assert extract_content(cleaned[-1]) == "ok step"


def extract_content(msg) -> str:
    return str(getattr(msg, "content", "") or "")


def test_open_plan_step_titles():
    plan = {
        "steps": [
            {"title": "Копирайт", "status": "done"},
            {"title": "Креатив", "status": "pending"},
            {"title": "Лого", "status": "in_progress"},
        ]
    }
    assert _open_plan_step_titles(plan) == ["Креатив", "Лого"]
    assert _open_plan_step_titles(None) == []


def test_opencode_plan_incomplete_message_lists_open_steps():
    plan = {
        "steps": [
            {"title": "Собрать данные", "status": "done"},
            {"title": "Построить отчёт", "status": "pending"},
            {"title": "Отправить файл", "status": "in_progress"},
        ]
    }
    open_titles = _open_plan_step_titles(plan)
    msg = opencode_plan_incomplete_message(
        plan,
        open_titles,
        workspace_summary="downloads/x.csv\t12B",
    )
    assert msg.startswith(OPENCODE_PLAN_INCOMPLETE_HEADER)
    assert "Собрать данные" in msg
    assert "Построить отчёт" in msg
    assert "Отправить файл" in msg
    assert "OpenCode Loop" in msg
    assert "pending" in msg.lower() or "Next pending" in msg or "Построить" in msg
    assert "serena_repl" in msg or "workspace_write" in msg or "workspace_run" in msg
    assert "plan_update_" in msg
    assert "downloads/x.csv" in msg
    assert "Do NOT" in msg


def test_xml_recover_past_budget_includes_opencode_tools():
    for name in (
        "serena_repl",
        "delegate_subagent",
        "workspace_send",
        "jupyter_exec",
        "duckdb_query",
    ):
        assert name in _XML_RECOVER_PAST_BUDGET


def test_cot_continue_keyboard():
    kb = cot_continue_keyboard()
    datas = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert CB_COT_CONTINUE in datas
    assert CB_COT_ABORT in datas
    assert "Продолжить" in COT_CONTINUE_FALLBACK_RU
