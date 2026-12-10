from __future__ import annotations

from application.mode_orchestrator import (
    build_tools_for_mode,
    get_ui_mode,
    normalize_ui_mode,
    set_ui_mode,
    system_prompt_for_mode,
)
from infrastructure.session_repo import (
    format_stats_detail,
    format_voice_buffer_block,
    inject_voice_buffer_if_needed,
    push_voice_note,
    wants_voice_buffer_merge,
)
from interfaces.keyboards import (
    BTN_MODE_2,
    BTN_OBS_LOCKED,
    BTN_PROFILE,
    is_deep_research_button,
    is_profile_button,
    mode_menu_keyboard,
    parse_mode_button,
)


def test_normalize_ui_mode_aliases_3_to_2() -> None:
    assert normalize_ui_mode(3) == 2
    assert normalize_ui_mode(2) == 2
    ud: dict = {}
    set_ui_mode(ud, 3)
    assert ud["ui_mode"] == 2
    assert get_ui_mode(ud) == 2


def test_unified_obsidian_tools_and_prompt() -> None:
    tools2 = build_tools_for_mode(2, user_id=1, chat_id=1, backend="/tmp")
    names2 = {t.name for t in tools2}
    assert "vault_rag_search" in names2
    assert "prepare_note_draft" in names2
    assert "calendar_now" in names2

    tools3 = build_tools_for_mode(3, user_id=1, chat_id=1, backend="/tmp")
    names3 = {t.name for t in tools3}
    assert names3 == names2

    prompt = system_prompt_for_mode(2)
    assert "prepare_note_draft" in prompt
    assert "vault_rag_search" in prompt
    assert system_prompt_for_mode(3) == prompt


def test_mode_menu_locked_and_profile() -> None:
    locked = mode_menu_keyboard(obsidian_unlocked=False, tariff_short="FREE")
    labels = [btn.text for row in locked.keyboard for btn in row]
    assert BTN_OBS_LOCKED in labels
    assert any(is_profile_button(x) for x in labels)
    assert any(x.startswith("4. Умный чат") for x in labels)
    assert parse_mode_button(BTN_OBS_LOCKED) == 2
    assert parse_mode_button(BTN_MODE_2) == 2
    assert parse_mode_button("3. Obsidian") == 2
    assert is_profile_button(BTN_PROFILE)
    assert is_profile_button("Профиль · FREE")
    assert is_deep_research_button("🔬 Deep Research")
    assert is_deep_research_button("🔬 Deep Research · ON")
    assert is_deep_research_button("Deep Research · ON")

    unlocked = mode_menu_keyboard(obsidian_unlocked=True, badges={2: "1т"})
    labels_u = [btn.text for row in unlocked.keyboard for btn in row]
    assert any(x.startswith("2. Obsidian") for x in labels_u)
    assert BTN_OBS_LOCKED not in labels_u


def test_voice_buffer_push_and_merge_inject() -> None:
    ud: dict = {}
    assert push_voice_note(ud, "первая мысль") == 1
    assert push_voice_note(ud, "вторая мысль") == 2
    assert push_voice_note(ud, "третья мысль") == 3
    assert len(ud["voice_notes_buffer"]) == 3
    block = format_voice_buffer_block(ud)
    assert block is not None
    assert "3 шт." in block
    assert "первая мысль" in block
    assert wants_voice_buffer_merge("объедини всё это в заметку")
    assert wants_voice_buffer_merge("собери это в одну заметку пожалуйста")
    assert not wants_voice_buffer_merge("просто вопрос без заметки")
    task = inject_voice_buffer_if_needed(ud, "объедини всё это в заметку")
    assert "[Буфер последних голосовых сообщений пользователя (3 шт.)]" in task
    assert "вторая мысль" in task
    same = inject_voice_buffer_if_needed(ud, task)
    assert same == task


def test_voice_buffer_max_ten() -> None:
    ud: dict = {}
    for i in range(12):
        push_voice_note(ud, f"voice-{i}")
    assert len(ud["voice_notes_buffer"]) == 10
    assert ud["voice_notes_buffer"][0]["text"] == "voice-2"
    assert ud["voice_notes_buffer"][-1]["text"] == "voice-11"


def test_format_stats_detail_includes_compress() -> None:
    detail = format_stats_detail(
        {
            "context_id": "mode_obsidian",
            "turns": 2,
            "messages": 5,
            "chars": 100,
            "budget_chars": 1000,
            "pct": 10,
            "tokens_approx": 33,
            "compress_count": 2,
            "empty": False,
        }
    )
    assert "Оптимизаций памяти: 2" in detail
    assert "100 / 1000" in detail
    assert "mode_obsidian" not in detail
    assert "токен" not in detail.lower()
