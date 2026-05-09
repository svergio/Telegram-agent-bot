from datetime import datetime
from unittest.mock import MagicMock

import pytest

from infrastructure import groq_llm


def test_reminder_chat_returns_reply_and_reminder_and_reasoning():
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(
        choices=[
            MagicMock(
                message=MagicMock(
                    content='{"reminder": {"trigger_at": "2026-03-01T20:00:00", "message": "call"}, "reply": "OK"}',
                    reasoning="User asked to be reminded.",
                )
            )
        ]
    )
    now = datetime(2026, 3, 1, 19, 0, 0)
    out = groq_llm.reminder_chat(client, "напомни в 20:00 позвонить", now)
    assert out.get("reply") == "OK"
    assert out.get("reminder") == {"trigger_at": "2026-03-01T20:00:00", "message": "call"}
    assert out.get("reasoning") == "User asked to be reminded."


def test_reminder_chat_without_reasoning():
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(
        choices=[MagicMock(message=MagicMock(content='{"reminder": null, "reply": "No reminder."}', reasoning=None))]
    )
    now = datetime(2026, 3, 1, 19, 0, 0)
    out = groq_llm.reminder_chat(client, "привет", now)
    assert out.get("reply") == "No reminder."
    assert out.get("reminder") is None
    assert "reasoning" not in out or out.get("reasoning") == ""


def test_reminder_notification_message_returns_text_and_reasoning():
    client = MagicMock()
    client.chat.completions.create.return_value = MagicMock(
        choices=[
            MagicMock(
                message=MagicMock(
                    content="Svergio, время пришло. Проверь логи бота.",
                    reasoning="Stage at_time, user_name Svergio.",
                )
            )
        ]
    )
    now = datetime(2026, 3, 1, 19, 16, 0)
    text, reasoning = groq_llm.reminder_notification_message(
        client, "Проверить логи", "2026-03-01T19:16:00", "at_time", now, "Svergio"
    )
    assert "логи" in text or "Svergio" in text
    assert reasoning == "Stage at_time, user_name Svergio."
