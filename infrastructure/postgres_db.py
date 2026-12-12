from __future__ import annotations

import json
import logging
import os
import sys
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

log = logging.getLogger(__name__)

_POOL = None
_SCHEMA_READY = False

_RLS_TABLES = (
    "user_profiles",
    "authorized_users",
    "session_turns",
    "reminders",
    "note_drafts",
    "media_blobs",
    "user_docs",
    "user_chunks",
    "user_vec",
    "users_state",
    "turn_events",
    "user_skills",
    "user_skill_events",
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_profiles (
  user_id BIGINT PRIMARY KEY,
  username TEXT NOT NULL DEFAULT '',
  is_vip BOOLEAN NOT NULL DEFAULT FALSE,
  obsidian_unlocked BOOLEAN NOT NULL DEFAULT FALSE,
  debug_tools_enabled BOOLEAN NOT NULL DEFAULT FALSE,
  ref_link_created BOOLEAN NOT NULL DEFAULT FALSE,
  referred_by BIGINT,
  referrals JSONB NOT NULL DEFAULT '[]'::jsonb,
  daily_usage JSONB NOT NULL DEFAULT '{}'::jsonb,
  tos_accepted_at TIMESTAMPTZ,
  tos_version TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS authorized_users (
  user_id BIGINT PRIMARY KEY,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS session_turns (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  context_id TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  messages JSONB NOT NULL DEFAULT '[]'::jsonb,
  meta JSONB NOT NULL DEFAULT '{}'::jsonb,
  chars INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS session_turns_user_ctx_id_idx
  ON session_turns (user_id, context_id, id);

CREATE TABLE IF NOT EXISTS media_blobs (
  media_id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'generated_image',
  filename TEXT NOT NULL DEFAULT '',
  mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
  data BYTEA NOT NULL,
  meta JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS media_blobs_user_idx ON media_blobs (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS reminders (
  id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  chat_id BIGINT,
  kind TEXT NOT NULL DEFAULT 'reminder',
  trigger_at TEXT,
  stopped BOOLEAN NOT NULL DEFAULT FALSE,
  data JSONB NOT NULL DEFAULT '{}'::jsonb,
  prompt_info JSONB NOT NULL DEFAULT '{}'::jsonb,
  voice_bytes BYTEA,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS reminders_user_idx ON reminders (user_id, stopped);

CREATE TABLE IF NOT EXISTS note_drafts (
  draft_id TEXT PRIMARY KEY,
  user_id BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',
  updated_at DOUBLE PRECISION NOT NULL DEFAULT 0,
  data JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS note_drafts_user_status_idx ON note_drafts (user_id, status);

CREATE TABLE IF NOT EXISTS voice_prompts (
  id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  data JSONB NOT NULL DEFAULT '{"verified":[],"corrections":[]}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_docs (
  user_id BIGINT NOT NULL,
  doc_key TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'chat',
  sha1 TEXT NOT NULL,
  updated_at DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (user_id, doc_key)
);

CREATE TABLE IF NOT EXISTS user_chunks (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  doc_key TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'chat',
  chunk_index INT NOT NULL,
  text TEXT NOT NULL,
  sha1 TEXT NOT NULL,
  UNIQUE (user_id, doc_key, chunk_index)
);
CREATE INDEX IF NOT EXISTS user_chunks_fts_idx
  ON user_chunks USING GIN (to_tsvector('simple', text));

CREATE TABLE IF NOT EXISTS user_vec (
  chunk_id BIGINT PRIMARY KEY REFERENCES user_chunks(id) ON DELETE CASCADE,
  user_id BIGINT NOT NULL,
  dim INT NOT NULL,
  vector BYTEA NOT NULL,
  model TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS user_vec_user_idx ON user_vec (user_id);

CREATE TABLE IF NOT EXISTS users_state (
  user_id BIGINT PRIMARY KEY,
  state JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS turn_events (
  id BIGSERIAL PRIMARY KEY,
  turn_id TEXT,
  user_id BIGINT,
  ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  event JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS turn_events_user_ts_idx ON turn_events (user_id, ts DESC);
CREATE INDEX IF NOT EXISTS turn_events_ts_idx ON turn_events (ts DESC);

CREATE TABLE IF NOT EXISTS runtime_state (
  key TEXT PRIMARY KEY,
  value JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_skills (
  user_id BIGINT NOT NULL,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (user_id, name)
);
CREATE INDEX IF NOT EXISTS user_skills_user_idx ON user_skills (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS user_skill_events (
  id BIGSERIAL PRIMARY KEY,
  user_id BIGINT NOT NULL,
  skill_name TEXT NOT NULL,
  action TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS user_skill_events_user_ts_idx
  ON user_skill_events (user_id, ts DESC);
CREATE INDEX IF NOT EXISTS user_skill_events_skill_ts_idx
  ON user_skill_events (skill_name, ts DESC);
"""


def database_url() -> str:
    try:
        from config import database_url as cfg_url

        return (cfg_url() or "").strip()
    except Exception:
        return (
            os.getenv("DATABASE_URL")
            or "postgresql://adamat_app:adamat@127.0.0.1:5433/adamat_bot"
        ).strip()


def admin_database_url() -> str:
    """Owner/superuser URL for DDL + grants. App pool uses non-superuser for RLS."""
    raw = (os.getenv("DATABASE_ADMIN_URL") or "").strip()
    if raw:
        return raw
    url = database_url()
    # Compose stack uses POSTGRES_USER=postgres; legacy local stack used role "adamat".
    if "adamat_app" in url:
        admin_user = (os.getenv("POSTGRES_USER") or "postgres").strip() or "postgres"
        admin_pass = (os.getenv("POSTGRES_PASSWORD") or "postgres").strip() or "postgres"
        return url.replace("adamat_app:adamat", f"{admin_user}:{admin_pass}").replace(
            "adamat_app", admin_user
        )
    return url


def postgres_enabled() -> bool:
    return bool(database_url())


def _get_pool():
    global _POOL
    if _POOL is not None:
        return _POOL
    url = database_url()
    if not url:
        raise RuntimeError("DATABASE_URL is empty")
    from psycopg_pool import ConnectionPool

    _POOL = ConnectionPool(
        conninfo=url,
        min_size=1,
        max_size=8,
        kwargs={"autocommit": False},
        open=True,
    )
    return _POOL


def close_pool() -> None:
    global _POOL, _SCHEMA_READY
    if _POOL is not None:
        try:
            _POOL.close()
        except Exception:
            pass
    _POOL = None
    _SCHEMA_READY = False


def _admin_connect():
    import psycopg

    return psycopg.connect(admin_database_url(), autocommit=False)


def _apply_rls_policies(conn) -> None:
    with conn.cursor() as cur:
        for table in _RLS_TABLES:
            cur.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
            cur.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
            cur.execute(f"DROP POLICY IF EXISTS tenant_isolation_policy ON {table}")
            # user_vec joins via chunk; still has user_id for RLS
            cur.execute(
                f"""
                CREATE POLICY tenant_isolation_policy ON {table}
                USING (
                    current_setting('app.is_admin', true) = 'true'
                    OR user_id::text = current_setting('app.current_user_id', true)
                )
                WITH CHECK (
                    current_setting('app.is_admin', true) = 'true'
                    OR user_id::text = current_setting('app.current_user_id', true)
                )
                """
            )
        cur.execute(
            """
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO adamat_app;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO adamat_app;
            """
        )


def init_schema() -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _admin_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(SCHEMA_SQL)
            cur.execute(
                """
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS tos_accepted_at TIMESTAMPTZ;
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS tos_version TEXT NOT NULL DEFAULT '';
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS balance_rub INT NOT NULL DEFAULT 0;
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS vip_until TIMESTAMPTZ;
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS max_until TIMESTAMPTZ;
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS quota_state JSONB NOT NULL DEFAULT '{}'::jsonb;
                ALTER TABLE user_profiles
                  ADD COLUMN IF NOT EXISTS partner_state JSONB NOT NULL DEFAULT '{}'::jsonb;
                """
            )
            # voice_prompts has no user_id — allow app role full access without RLS
            cur.execute(
                """
                DO $$
                BEGIN
                  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'adamat_app') THEN
                    CREATE ROLE adamat_app LOGIN PASSWORD 'adamat' NOSUPERUSER NOCREATEDB NOCREATEROLE;
                  END IF;
                END $$;
                GRANT USAGE ON SCHEMA public TO adamat_app;
                """
            )
        _apply_rls_policies(conn)
        conn.commit()
    _SCHEMA_READY = True
    log.info("postgres schema ready")


def ensure_schema() -> None:
    if not postgres_enabled():
        return
    init_schema()


@contextmanager
def db_conn(*, user_id: int | None = None, is_admin: bool = False) -> Iterator[Any]:
    ensure_schema()
    pool = _get_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT set_config('app.current_user_id', %s, true), set_config('app.is_admin', %s, true)",
                (
                    str(int(user_id)) if user_id is not None else "",
                    "true" if is_admin else "false",
                ),
            )
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


@contextmanager
def db_cursor(*, user_id: int | None = None, is_admin: bool = False) -> Iterator[Any]:
    with db_conn(user_id=user_id, is_admin=is_admin) as conn:
        with conn.cursor() as cur:
            yield cur


def health() -> dict[str, Any]:
    if not postgres_enabled():
        return {"status": "skipped", "detail": "DATABASE_URL empty"}
    try:
        ensure_schema()
        with db_cursor(is_admin=True) as cur:
            cur.execute("SELECT 1")
            cur.execute(
                """
                SELECT
                  (SELECT COUNT(*) FROM user_profiles) AS profiles,
                  (SELECT COUNT(*) FROM session_turns) AS session_turns,
                  (SELECT COUNT(*) FROM media_blobs) AS media_blobs,
                  (SELECT COUNT(*) FROM reminders) AS reminders
                """
            )
            row = cur.fetchone()
        return {
            "status": "ok",
            "profiles": int(row[0] or 0),
            "session_turns": int(row[1] or 0),
            "media_blobs": int(row[2] or 0),
            "reminders": int(row[3] or 0),
        }
    except Exception as exc:
        return {"status": "error", "detail": str(exc)[:200]}


def truncate_all_tables() -> None:
    ensure_schema()
    tables = [
        "user_vec",
        "user_chunks",
        "user_docs",
        "media_blobs",
        "session_turns",
        "reminders",
        "note_drafts",
        "turn_events",
        "users_state",
        "runtime_state",
        "voice_prompts",
        "user_profiles",
        "authorized_users",
    ]
    with _admin_connect() as conn:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE TABLE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
        conn.commit()


def save_media_blob(
    *,
    user_id: int,
    data: bytes,
    kind: str = "generated_image",
    filename: str = "",
    mime_type: str = "image/png",
    meta: dict[str, Any] | None = None,
    media_id: str | None = None,
) -> str:
    mid = (media_id or uuid.uuid4().hex[:16]).strip()
    name = filename or f"{kind}_{mid}.bin"
    with db_cursor(user_id=int(user_id), is_admin=False) as cur:
        cur.execute(
            """
            INSERT INTO media_blobs (media_id, user_id, kind, filename, mime_type, data, meta)
            VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb)
            ON CONFLICT (media_id) DO UPDATE SET
              data = EXCLUDED.data,
              mime_type = EXCLUDED.mime_type,
              filename = EXCLUDED.filename,
              meta = EXCLUDED.meta
            """,
            (
                mid,
                int(user_id),
                kind,
                name,
                mime_type,
                data,
                json.dumps(meta or {}, ensure_ascii=False),
            ),
        )
    return f"pg://media/{mid}"


def load_media_blob(
    media_id_or_uri: str,
    *,
    user_id: int | None = None,
    is_admin: bool = False,
) -> dict[str, Any] | None:
    raw = (media_id_or_uri or "").strip()
    if raw.startswith("pg://media/"):
        mid = raw[len("pg://media/") :]
    else:
        mid = raw
    if not mid:
        return None
    admin = bool(is_admin)
    with db_cursor(user_id=user_id, is_admin=admin) as cur:
        cur.execute(
            """
            SELECT media_id, user_id, kind, filename, mime_type, data, meta, created_at
            FROM media_blobs WHERE media_id = %s
            """,
            (mid,),
        )
        row = cur.fetchone()
    if not row:
        return None
    owner = int(row[1])
    if not admin and user_id is not None and owner != int(user_id):
        return None
    return {
        "media_id": row[0],
        "user_id": owner,
        "kind": row[2],
        "filename": row[3],
        "mime_type": row[4],
        "data": bytes(row[5]),
        "meta": row[6] if isinstance(row[6], dict) else {},
        "created_at": row[7],
        "uri": f"pg://media/{row[0]}",
    }


def is_pg_media_uri(path: str) -> bool:
    return (path or "").strip().startswith("pg://media/")


def materialize_media_to_temp(path_or_uri: str, *, user_id: int | None = None) -> str | None:
    """Return a local temp path for tools that need a real file; keep pg:// for Telegram send."""
    if not is_pg_media_uri(path_or_uri):
        return path_or_uri if path_or_uri else None
    blob = load_media_blob(path_or_uri, user_id=user_id, is_admin=user_id is None)
    if not blob:
        return None
    import tempfile
    from pathlib import Path

    suffix = Path(blob.get("filename") or "bin").suffix or ".bin"
    fd, name = tempfile.mkstemp(suffix=suffix, prefix="pgmedia_")
    os.close(fd)
    Path(name).write_bytes(blob["data"])
    return name


def main(argv: list[str] | None = None) -> int:
    args = list(argv or sys.argv[1:])
    if "--reset" in args:
        truncate_all_tables()
        print("postgres truncated")
        return 0
    if "--health" in args:
        print(json.dumps(health(), ensure_ascii=False, indent=2, default=str))
        return 0
    init_schema()
    print(json.dumps(health(), ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
