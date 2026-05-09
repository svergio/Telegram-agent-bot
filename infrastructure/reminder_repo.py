import json
import shutil
import uuid
from pathlib import Path
from typing import Any

REDIS_IDS_KEY = "reminder_ids"


def _file_load(reminders_dir: Path, reminder_id: str) -> dict | None:
    path = reminders_dir / reminder_id / "reminder.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _file_list(reminders_dir: Path) -> list[dict]:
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
            data = json.loads(path.read_text(encoding="utf-8"))
            data["id"] = folder.name
            out.append(data)
        except (json.JSONDecodeError, OSError):
            continue
    return out


def _file_update(reminders_dir: Path, reminder_id: str, updates: dict) -> None:
    data = _file_load(reminders_dir, reminder_id)
    if data is None:
        return
    data.update(updates)
    path = reminders_dir / reminder_id / "reminder.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _file_save(reminders_dir: Path, reminder: dict, prompt_info: dict) -> str:
    reminders_dir.mkdir(parents=True, exist_ok=True)
    rid = reminder.get("id") or str(uuid.uuid4())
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
    folder = reminders_dir / reminder_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "voice.ogg").write_bytes(voice_bytes)


def _file_delete(reminders_dir: Path, reminder_id: str) -> None:
    folder = reminders_dir / reminder_id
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
        data = json.loads(raw.decode("utf-8"))
        data["id"] = reminder_id
        return data

    def list(self) -> list[dict]:
        ids = self._client.smembers(REDIS_IDS_KEY)
        out = []
        for bid in ids:
            rid = bid.decode("utf-8")
            data = self.load(rid)
            if data is not None:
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


def _is_redis_backend(backend: Any) -> bool:
    return hasattr(backend, "load") and callable(getattr(backend, "load"))


def load_reminder(backend: Path | RedisReminderBackend, reminder_id: str) -> dict | None:
    if _is_redis_backend(backend):
        return backend.load(reminder_id)
    return _file_load(backend, reminder_id)


def list_reminders(backend: Path | RedisReminderBackend) -> list[dict]:
    if _is_redis_backend(backend):
        return backend.list()
    return _file_list(backend)


def update_reminder(backend: Path | RedisReminderBackend, reminder_id: str, updates: dict) -> None:
    if _is_redis_backend(backend):
        backend.update(reminder_id, updates)
        return
    _file_update(backend, reminder_id, updates)


def save_reminder(backend: Path | RedisReminderBackend, reminder: dict, prompt_info: dict) -> str:
    if _is_redis_backend(backend):
        return backend.save(reminder, prompt_info)
    return _file_save(backend, reminder, prompt_info)


def save_reminder_voice(backend: Path | RedisReminderBackend, reminder_id: str, voice_bytes: bytes) -> None:
    if _is_redis_backend(backend):
        backend.save_voice(reminder_id, voice_bytes)
        return
    _file_save_voice(backend, reminder_id, voice_bytes)


def delete_reminder(backend: Path | RedisReminderBackend, reminder_id: str) -> None:
    if _is_redis_backend(backend):
        backend.delete(reminder_id)
        return
    _file_delete(backend, reminder_id)
