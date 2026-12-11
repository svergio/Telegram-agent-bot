import json
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

REDIS_IDS_KEY = "reminder_ids"
_SAFE_REMINDER_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _safe_reminder_id(reminder_id: str) -> str:
    rid = (reminder_id or "").strip()
    if not _SAFE_REMINDER_ID.fullmatch(rid):
        raise ValueError("invalid reminder_id")
    return rid


class PostgresReminderBackend:
    def load(self, reminder_id: str) -> dict | None:
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute(
                """
                SELECT id, user_id, chat_id, kind, trigger_at, stopped, data, prompt_info, created_at
                FROM reminders WHERE id = %s
                """,
                (reminder_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        data = dict(row[6] or {})
        data = _normalize_reminder(data)
        data["id"] = row[0]
        data["user_id"] = row[1]
        data["chat_id"] = row[2]
        data["kind"] = row[3] or data.get("kind") or "reminder"
        data["trigger_at"] = row[4] or data.get("trigger_at")
        data["stopped"] = bool(row[5])
        if row[8] and "created_at" not in data:
            data["created_at"] = row[8].isoformat() if hasattr(row[8], "isoformat") else str(row[8])
        return data

    def list(self, user_id: int | None = None) -> list[dict]:
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            if user_id is not None:
                cur.execute(
                    """
                    SELECT id FROM reminders WHERE user_id = %s ORDER BY created_at DESC
                    """,
                    (int(user_id),),
                )
            else:
                cur.execute("SELECT id FROM reminders ORDER BY created_at DESC")
            ids = [r[0] for r in cur.fetchall()]
        out = []
        for rid in ids:
            data = self.load(rid)
            if data is not None:
                out.append(data)
        return out

    def update(self, reminder_id: str, updates: dict) -> None:
        data = self.load(reminder_id)
        if data is None:
            return
        data.update(updates)
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute(
                """
                UPDATE reminders SET
                  user_id = %s,
                  chat_id = %s,
                  kind = %s,
                  trigger_at = %s,
                  stopped = %s,
                  data = %s::jsonb
                WHERE id = %s
                """,
                (
                    data.get("user_id"),
                    data.get("chat_id"),
                    data.get("kind") or "reminder",
                    data.get("trigger_at"),
                    bool(data.get("stopped")),
                    json.dumps(data, ensure_ascii=False, default=str),
                    reminder_id,
                ),
            )

    def save(self, reminder: dict, prompt_info: dict) -> str:
        reminder = _normalize_reminder(reminder)
        rid = reminder.get("id") or str(uuid.uuid4())
        reminder["id"] = rid
        from infrastructure.postgres_db import db_cursor

        with db_cursor(user_id=int(reminder.get("user_id") or 0) or None, is_admin=True) as cur:
            cur.execute(
                """
                INSERT INTO reminders (id, user_id, chat_id, kind, trigger_at, stopped, data, prompt_info)
                VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
                ON CONFLICT (id) DO UPDATE SET
                  user_id = EXCLUDED.user_id,
                  chat_id = EXCLUDED.chat_id,
                  kind = EXCLUDED.kind,
                  trigger_at = EXCLUDED.trigger_at,
                  stopped = EXCLUDED.stopped,
                  data = EXCLUDED.data,
                  prompt_info = EXCLUDED.prompt_info
                """,
                (
                    rid,
                    reminder.get("user_id"),
                    reminder.get("chat_id"),
                    reminder.get("kind") or "reminder",
                    reminder.get("trigger_at"),
                    bool(reminder.get("stopped")),
                    json.dumps(reminder, ensure_ascii=False, default=str),
                    json.dumps(prompt_info or {}, ensure_ascii=False, default=str),
                ),
            )
        return rid

    def save_voice(self, reminder_id: str, voice_bytes: bytes) -> None:
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute(
                "UPDATE reminders SET voice_bytes = %s WHERE id = %s",
                (voice_bytes, reminder_id),
            )

    def delete(self, reminder_id: str) -> None:
        from infrastructure.postgres_db import db_cursor

        with db_cursor(is_admin=True) as cur:
            cur.execute("DELETE FROM reminders WHERE id = %s", (reminder_id,))


def _normalize_reminder(data: dict) -> dict:
    out = dict(data)
    if "kind" not in out or not out.get("kind"):
        out["kind"] = "reminder"
    return out


def _file_load(reminders_dir: Path, reminder_id: str) -> dict | None:
    rid = _safe_reminder_id(reminder_id)
    path = reminders_dir / rid / "reminder.json"
    if not path.is_file():
        return None
    return _normalize_reminder(json.loads(path.read_text(encoding="utf-8")))


def _file_list(reminders_dir: Path, user_id: int | None = None) -> list[dict]:
    if not reminders_dir.is_dir():
        return []
    out = []
    for folder in reminders_dir.iterdir():
        if not folder.is_dir():
            continue
        path = folder / "reminder.json"
        if not path.is_file():
            continue
        try:
            data = _normalize_reminder(json.loads(path.read_text(encoding="utf-8")))
            data["id"] = folder.name
            if user_id is not None and data.get("user_id") is not None:
                if int(data["user_id"]) != int(user_id):
                    continue
            out.append(data)
        except (json.JSONDecodeError, OSError, ValueError, TypeError):
            continue
    return out


def _file_update(reminders_dir: Path, reminder_id: str, updates: dict) -> None:
    rid = _safe_reminder_id(reminder_id)
    data = _file_load(reminders_dir, rid)
    if data is None:
        return
    data.update(updates)
    path = reminders_dir / rid / "reminder.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _file_save(reminders_dir: Path, reminder: dict, prompt_info: dict) -> str:
    reminders_dir.mkdir(parents=True, exist_ok=True)
    reminder = _normalize_reminder(reminder)
    rid = _safe_reminder_id(reminder.get("id") or str(uuid.uuid4()))
    reminder["id"] = rid
    folder = reminders_dir / rid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "reminder.json").write_text(
        json.dumps(reminder, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (folder / "prompt.json").write_text(
        json.dumps(prompt_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return rid


def _file_save_voice(reminders_dir: Path, reminder_id: str, voice_bytes: bytes) -> None:
    rid = _safe_reminder_id(reminder_id)
    folder = reminders_dir / rid
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "voice.ogg").write_bytes(voice_bytes)


def _file_delete(reminders_dir: Path, reminder_id: str) -> None:
    rid = _safe_reminder_id(reminder_id)
    folder = reminders_dir / rid
    if folder.is_dir():
        shutil.rmtree(folder)


class RedisReminderBackend:
    def __init__(self, redis_url: str):
        import redis

        self._client = redis.from_url(redis_url, decode_responses=False)

    def _key(self, reminder_id: str, suffix: str = "") -> str:
        return f"reminder:{reminder_id}{suffix}"

    def load(self, reminder_id: str) -> dict | None:
        raw = self._client.get(self._key(reminder_id))
        if raw is None:
            return None
        data = _normalize_reminder(json.loads(raw.decode("utf-8")))
        data["id"] = reminder_id
        return data

    def list(self, user_id: int | None = None) -> list[dict]:
        ids = self._client.smembers(REDIS_IDS_KEY)
        out = []
        for bid in ids:
            rid = bid.decode("utf-8")
            data = self.load(rid)
            if data is None:
                continue
            if user_id is not None and data.get("user_id") is not None:
                try:
                    if int(data["user_id"]) != int(user_id):
                        continue
                except (TypeError, ValueError):
                    continue
            out.append(data)
        return out

    def update(self, reminder_id: str, updates: dict) -> None:
        data = self.load(reminder_id)
        if data is None:
            return
        data.update(updates)
        self._client.set(
            self._key(reminder_id),
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
        )

    def save(self, reminder: dict, prompt_info: dict) -> str:
        reminder = _normalize_reminder(reminder)
        rid = reminder.get("id") or str(uuid.uuid4())
        reminder["id"] = rid
        self._client.set(
            self._key(rid),
            json.dumps(reminder, ensure_ascii=False).encode("utf-8"),
        )
        self._client.set(
            self._key(rid, ":prompt"),
            json.dumps(prompt_info, ensure_ascii=False).encode("utf-8"),
        )
        self._client.sadd(REDIS_IDS_KEY, rid)
        return rid

    def save_voice(self, reminder_id: str, voice_bytes: bytes) -> None:
        self._client.set(self._key(reminder_id, ":voice"), voice_bytes)

    def delete(self, reminder_id: str) -> None:
        self._client.delete(
            self._key(reminder_id),
            self._key(reminder_id, ":prompt"),
            self._key(reminder_id, ":voice"),
        )
        self._client.srem(REDIS_IDS_KEY, reminder_id)


def _is_object_backend(backend: Any) -> bool:
    return hasattr(backend, "load") and callable(getattr(backend, "load"))


def load_reminder(backend: Path | RedisReminderBackend | PostgresReminderBackend, reminder_id: str) -> dict | None:
    if _is_object_backend(backend):
        return backend.load(reminder_id)
    return _file_load(backend, reminder_id)


def list_reminders(
    backend: Path | RedisReminderBackend | PostgresReminderBackend, user_id: int | None = None
) -> list[dict]:
    if _is_object_backend(backend):
        return backend.list(user_id=user_id)
    return _file_list(backend, user_id)


def update_reminder(
    backend: Path | RedisReminderBackend | PostgresReminderBackend, reminder_id: str, updates: dict
) -> None:
    if _is_object_backend(backend):
        backend.update(reminder_id, updates)
        return
    _file_update(backend, reminder_id, updates)


def save_reminder(
    backend: Path | RedisReminderBackend | PostgresReminderBackend, reminder: dict, prompt_info: dict
) -> str:
    if _is_object_backend(backend):
        return backend.save(reminder, prompt_info)
    return _file_save(backend, reminder, prompt_info)


def save_reminder_voice(
    backend: Path | RedisReminderBackend | PostgresReminderBackend, reminder_id: str, voice_bytes: bytes
) -> None:
    if _is_object_backend(backend):
        backend.save_voice(reminder_id, voice_bytes)
        return
    _file_save_voice(backend, reminder_id, voice_bytes)


def delete_reminder(backend: Path | RedisReminderBackend | PostgresReminderBackend, reminder_id: str) -> None:
    if _is_object_backend(backend):
        backend.delete(reminder_id)
        return
    _file_delete(backend, reminder_id)