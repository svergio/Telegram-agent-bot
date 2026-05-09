from datetime import datetime

import pytest

from application import reminder_use_case


def test_reminder_stage_5min_before():
    now = datetime(2026, 3, 1, 19, 0, 0)
    trigger_at = "2026-03-01T19:03:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) == "5min_before"


def test_reminder_stage_at_time():
    now = datetime(2026, 3, 1, 19, 0, 0)
    trigger_at = "2026-03-01T19:00:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) == "at_time"


def test_reminder_stage_5min_after():
    now = datetime(2026, 3, 1, 19, 10, 0)
    trigger_at = "2026-03-01T19:03:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) == "5min_after"


def test_reminder_stage_10min_after():
    now = datetime(2026, 3, 1, 19, 20, 0)
    trigger_at = "2026-03-01T19:05:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) == "10min_after"


def test_reminder_stage_none_future_beyond_5min():
    now = datetime(2026, 3, 1, 19, 0, 0)
    trigger_at = "2026-03-01T19:30:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) is None


def test_reminder_stage_10min_after_when_more_than_10min_past():
    now = datetime(2026, 3, 1, 20, 0, 0)
    trigger_at = "2026-03-01T19:00:00"
    assert reminder_use_case.reminder_stage(trigger_at, now) == "10min_after"


def test_reminder_stage_invalid_trigger_returns_none():
    now = datetime(2026, 3, 1, 19, 0, 0)
    assert reminder_use_case.reminder_stage("not-a-date", now) is None
    assert reminder_use_case.reminder_stage("", now) is None
