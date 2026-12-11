from __future__ import annotations

from infrastructure import turn_recovery as tr


def test_upsert_list_clear_pending(tmp_path):
    tr.upsert_pending(
        chat_id=10,
        user_id=20,
        task="сделай отчёт",
        source="voice",
        ui_mode=4,
        chat_max=True,
        username="alice",
        status="running",
        data_dir=tmp_path,
    )
    items = tr.list_pending(data_dir=tmp_path)
    assert len(items) == 1
    assert items[0]["task"] == "сделай отчёт"
    assert items[0]["chat_id"] == 10

    tr.upsert_pending(
        chat_id=10,
        user_id=20,
        task="сделай отчёт",
        pending_answer="готово текст",
        status="deliver_failed",
        data_dir=tmp_path,
    )
    items = tr.list_pending(data_dir=tmp_path)
    assert items[0]["pending_answer"] == "готово текст"
    assert items[0]["status"] == "deliver_failed"

    tr.clear_pending(chat_id=10, user_id=20, data_dir=tmp_path)
    assert tr.list_pending(data_dir=tmp_path) == []


def test_take_all_drains_store(tmp_path):
    tr.upsert_pending(
        chat_id=1,
        user_id=2,
        task="a",
        data_dir=tmp_path,
    )
    tr.upsert_pending(
        chat_id=3,
        user_id=4,
        task="b",
        data_dir=tmp_path,
    )
    drained = tr.take_all_for_recovery(data_dir=tmp_path)
    assert len(drained) == 2
    assert tr.list_pending(data_dir=tmp_path) == []
    assert {x["task"] for x in drained} == {"a", "b"}
