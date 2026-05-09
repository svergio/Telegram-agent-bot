import json
import tempfile
from pathlib import Path

import pytest

from infrastructure import reminder_repo


@pytest.fixture
def tmp_dir():
    with tempfile.TemporaryDirectory() as d:
        yield Path(d)


def test_save_and_load_reminder(tmp_dir):
    reminder = {"trigger_at": "2026-03-01T20:00:00", "message": "test"}
    prompt_info = {"type": "text", "text": "remind me"}
    rid = reminder_repo.save_reminder(tmp_dir, reminder, prompt_info)
    assert rid is not None
    loaded = reminder_repo.load_reminder(tmp_dir, rid)
    assert loaded is not None
    assert loaded["trigger_at"] == "2026-03-01T20:00:00"
    assert loaded["message"] == "test"
    assert (tmp_dir / rid / "reminder.json").is_file()
    prompt_data = json.loads((tmp_dir / rid / "prompt.json").read_text(encoding="utf-8"))
    assert prompt_data["type"] == "text"
    assert prompt_data["text"] == "remind me"


def test_list_reminders_empty(tmp_dir):
    assert reminder_repo.list_reminders(tmp_dir) == []


def test_list_reminders_returns_only_folders_with_reminder_json(tmp_dir):
    reminder_repo.save_reminder(tmp_dir, {"trigger_at": "2026-03-01T20:00:00", "message": "a"}, {"type": "text", "text": "a"})
    (tmp_dir / "no_json").mkdir()
    (tmp_dir / "no_json" / "other.txt").write_text("x")
    reminders = reminder_repo.list_reminders(tmp_dir)
    assert len(reminders) == 1
    assert reminders[0].get("message") == "a"
    assert reminders[0].get("id") is not None


def test_update_reminder(tmp_dir):
    reminder = {"trigger_at": "2026-03-01T20:00:00", "message": "orig"}
    prompt_info = {"type": "text", "text": "x"}
    rid = reminder_repo.save_reminder(tmp_dir, reminder, prompt_info)
    reminder_repo.update_reminder(tmp_dir, rid, {"message": "updated", "sent_stages": ["at_time"]})
    loaded = reminder_repo.load_reminder(tmp_dir, rid)
    assert loaded["message"] == "updated"
    assert loaded["sent_stages"] == ["at_time"]


def test_delete_reminder(tmp_dir):
    reminder = {"trigger_at": "2026-03-01T20:00:00", "message": "del"}
    rid = reminder_repo.save_reminder(tmp_dir, reminder, {"type": "text", "text": "x"})
    assert (tmp_dir / rid).is_dir()
    reminder_repo.delete_reminder(tmp_dir, rid)
    assert not (tmp_dir / rid).exists()
    assert reminder_repo.load_reminder(tmp_dir, rid) is None


def test_save_reminder_voice(tmp_dir):
    rid = "test-reminder-id"
    (tmp_dir / rid).mkdir(parents=True)
    (tmp_dir / rid / "reminder.json").write_text("{}", encoding="utf-8")
    voice_bytes = b"\x00\x01\x02"
    reminder_repo.save_reminder_voice(tmp_dir, rid, voice_bytes)
    path = tmp_dir / rid / "voice.ogg"
    assert path.is_file()
    assert path.read_bytes() == voice_bytes
