from __future__ import annotations

import os

import pytest

pytest.importorskip("psycopg")

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql://adamat_app:adamat@127.0.0.1:5433/adamat_bot",
)
os.environ.setdefault(
    "DATABASE_ADMIN_URL",
    "postgresql://adamat:adamat@127.0.0.1:5433/adamat_bot",
)
os.environ["USER_RAG_EMBED_BACKEND"] = "mock"


def _pg_ready() -> bool:
    try:
        from infrastructure.postgres_db import health, postgres_enabled

        if not postgres_enabled():
            return False
        return health().get("status") == "ok"
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _pg_ready(), reason="bot-postgres not available")


@pytest.fixture()
def clean_db():
    from infrastructure.postgres_db import close_pool, ensure_schema, truncate_all_tables

    close_pool()
    ensure_schema()
    truncate_all_tables()
    yield
    truncate_all_tables()
    close_pool()


def test_rls_isolation_sessions_media_reminders_rag(clean_db):
    from infrastructure.postgres_db import db_cursor, load_media_blob, save_media_blob
    from infrastructure.session_repo import (
        CONTEXT_MODE_1,
        append_session_turn,
        load_session_messages,
        session_stats,
    )
    from infrastructure.reminder_repo import PostgresReminderBackend, list_reminders, save_reminder
    from infrastructure import user_rag
    from langchain_core.messages import HumanMessage

    append_session_turn(101, CONTEXT_MODE_1, [HumanMessage(content="hello from 101")])
    uri = save_media_blob(
        user_id=101,
        data=b"\x89PNG\r\n\x1a\n" + b"x" * 200,
        kind="generated_image",
        filename="t.png",
        mime_type="image/png",
    )
    assert uri.startswith("pg://media/")
    backend = PostgresReminderBackend()
    save_reminder(
        backend,
        {
            "id": "r101",
            "user_id": 101,
            "chat_id": 101,
            "kind": "reminder",
            "trigger_at": "2099-01-01T00:00:00",
            "message": "ping",
            "stopped": False,
        },
        {"text": "ping"},
    )
    indexed = user_rag.upsert_document(101, "chat:t1", "secret memory of user 101 about cats")
    assert indexed["status"] in {"indexed", "skipped", "empty"}

    stats_101 = session_stats(101, CONTEXT_MODE_1)
    assert stats_101["turns"] >= 1
    assert load_session_messages(101, CONTEXT_MODE_1)

    with db_cursor(user_id=202) as cur:
        cur.execute("SELECT COUNT(*) FROM session_turns")
        assert int(cur.fetchone()[0]) == 0
        cur.execute("SELECT COUNT(*) FROM media_blobs")
        assert int(cur.fetchone()[0]) == 0
        cur.execute("SELECT COUNT(*) FROM reminders")
        assert int(cur.fetchone()[0]) == 0
        cur.execute("SELECT COUNT(*) FROM user_chunks")
        assert int(cur.fetchone()[0]) == 0

    assert load_media_blob(uri, user_id=202) is None
    blob = load_media_blob(uri, user_id=101)
    assert blob is not None
    assert blob["data"][:4] == b"\x89PNG"

    with db_cursor(is_admin=True) as cur:
        cur.execute("SELECT COUNT(*) FROM session_turns")
        assert int(cur.fetchone()[0]) >= 1
        cur.execute("SELECT COUNT(*) FROM media_blobs")
        assert int(cur.fetchone()[0]) >= 1
        cur.execute("SELECT COUNT(*) FROM reminders")
        assert int(cur.fetchone()[0]) >= 1

    rem_admin = list_reminders(backend)
    assert any(r.get("id") == "r101" for r in rem_admin)

    hits = user_rag.search(101, "cats")
    assert isinstance(hits, list)


def test_pg_media_describe_path(clean_db):
    from infrastructure.postgres_db import save_media_blob
    from infrastructure.tools_image import _describe_saved_image

    uri = save_media_blob(
        user_id=55,
        data=b"\x89PNG\r\n\x1a\n" + b"y" * 200,
        kind="jupyter_plot",
        filename="plot.png",
    )
    # Without a live VLM this returns error, but path resolution must not be "file not found".
    out = _describe_saved_image(uri, chat_max=False, question="what?")
    assert out.get("error", "").find("file not found") < 0
    assert "pg media" in (out.get("error") or "").lower() or out.get("ok") is True or "error" in out


def test_admin_overview_and_sessions_summary(clean_db):
    from infrastructure.admin_inspector import build_users_overview
    from infrastructure.session_repo import CONTEXT_MODE_1, append_session_turn, list_session_summaries
    from domain.user_profile import get_profile_store
    from langchain_core.messages import HumanMessage

    store = get_profile_store()
    store.put({"user_id": 777, "username": "tester"})
    append_session_turn(777, CONTEXT_MODE_1, [HumanMessage(content="admin overview")])
    users = build_users_overview()
    assert any(int(u.get("user_id") or 0) == 777 for u in users)
    summary = list_session_summaries(limit=50)
    assert summary["count"] >= 1
    assert any(str(i.get("user_id")) == "777" for i in summary["items"])
