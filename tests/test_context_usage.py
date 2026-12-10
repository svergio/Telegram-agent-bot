from __future__ import annotations

from infrastructure.context_usage import (
    estimate_context_breakdown,
    estimate_tokens,
    format_context_usage_detail,
    format_context_usage_report,
)
from infrastructure.session_repo import CONTEXT_MODE_4, append_session_turn


def test_estimate_tokens_nonzero():
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello world") > 0


def test_format_context_usage_detail_labels():
    breakdown = {
        "used_tokens": 29000,
        "limit_tokens": 131072,
        "pct": 11,
        "segments": [
            {"id": "system", "label": "Системный промпт", "tokens": 532},
            {"id": "tools", "label": "Инструменты", "tokens": 3900},
            {"id": "skills", "label": "Skills", "tokens": 4200},
            {"id": "summary", "label": "Сводка диалога", "tokens": 1400},
            {"id": "dialog", "label": "Диалог", "tokens": 6300},
        ],
    }
    session = {
        "empty": False,
        "turns": 12,
        "chars": 44000,
        "budget_chars": 80000,
        "pct": 55,
        "compress_count": 1,
        "messages": 20,
    }
    text = format_context_usage_detail(breakdown, session)
    assert "Окно модели:" in text
    assert "Системный промпт" in text
    assert "Инструменты" in text
    assert "Skills" in text
    assert "Сводка диалога" in text
    assert "Диалог" in text
    assert "Память сессии:" in text
    assert "Оптимизаций памяти: 1" in text


def test_estimate_splits_summary_and_dialog(tmp_path):
    uid = 4242
    append_session_turn(
        uid,
        CONTEXT_MODE_4,
        [
            {
                "role": "user",
                "content": "[Сводка предыдущего диалога — внутренний контекст агента]\nбыло про котов",
            },
            {"role": "assistant", "content": "ок"},
            {"role": "user", "content": "а теперь про собак"},
            {"role": "assistant", "content": "понял"},
        ],
        data_dir=tmp_path,
        meta={},
    )
    br = estimate_context_breakdown(uid, 4, chat_max=False, data_dir=tmp_path)
    by_id = {s["id"]: s["tokens"] for s in br["segments"]}
    assert by_id["summary"] > 0
    assert by_id["dialog"] > 0
    assert by_id["system"] > 0
    assert br["used_tokens"] == sum(by_id.values())
    assert 0 <= br["pct"] <= 100

    report = format_context_usage_report(uid, 4, chat_max=False, data_dir=tmp_path)
    assert "Окно модели:" in report
    assert "Память сессии:" in report


def test_empty_session_report(tmp_path):
    report = format_context_usage_report(999001, 4, chat_max=False, data_dir=tmp_path)
    assert "Окно модели:" in report
    assert "Память сессии:" in report
