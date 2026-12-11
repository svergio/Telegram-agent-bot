from __future__ import annotations

import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
AUTHORIZED_USERS_FILE = PROJECT_ROOT / "data" / "authorized_users.json"
REDIS_AUTH_KEY = "bot:authorized_user_ids"
REDIS_AUTH_SET = "authorized_users"

logging_enabled = False
waiting_for_password: set[int] = set()
skip_next_log_user_id: int | None = None
waiting_for_registration: set[int] = set()

PUBLIC_UI_MODES = frozenset({1, 4})
PROTECTED_UI_MODES = frozenset({2, 3})


def registration_code() -> str:
    raw = (os.getenv("REGISTRATION_CODE") or os.getenv("PASSWORD") or "").strip()
    return raw


def registration_code_hash() -> str:
    return (os.getenv("REGISTRATION_CODE_HASH") or "").strip().lower()


def allow_plain_invite() -> bool:
    raw = (os.getenv("ALLOW_PLAIN_INVITE") or "").strip().lower()
    if raw in {"1", "true", "yes", "on"}:
        return True
    for key in ("ENV", "APP_ENV", "ENVIRONMENT"):
        val = (os.getenv(key) or "").strip().lower()
        if val in {"dev", "development", "local", "test"}:
            return True
    return False


def _normalize_code_hash(raw: str) -> str:
    value = (raw or "").strip().lower()
    if value.startswith("sha256:"):
        value = value.split(":", 1)[1].strip()
    return value


def code_matches(attempt: str, *, expected_plain: str = "", expected_hash: str = "") -> bool:
    attempt = (attempt or "").strip()
    if not attempt:
        return False
    digest = hashlib.sha256(attempt.encode("utf-8")).hexdigest()
    hashed = _normalize_code_hash(expected_hash)
    # Hash-primary: when REGISTRATION_CODE_HASH is set, ignore plaintext env.
    if hashed:
        return hmac.compare_digest(digest, hashed)
    plain = (expected_plain or "").strip()
    if not plain:
        return False
    if not allow_plain_invite():
        return False
    # hmac.compare_digest(str, str) rejects non-ASCII (menu buttons / Russian chat).
    return hmac.compare_digest(attempt.encode("utf-8"), plain.encode("utf-8"))


def _load_file_ids() -> set[int]:
    if not AUTHORIZED_USERS_FILE.is_file():
        return set()
    try:
        data = json.loads(AUTHORIZED_USERS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return set()
    ids = data.get("user_ids") if isinstance(data, dict) else data
    if not isinstance(ids, list):
        return set()
    out: set[int] = set()
    for x in ids:
        try:
            out.add(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _save_file_ids(ids: set[int]) -> None:
    AUTHORIZED_USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"user_ids": sorted(ids)}
    AUTHORIZED_USERS_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _auth_use_postgres(backend: str | None) -> bool:
    if backend == "file":
        return False
    if backend == "postgres":
        return True
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


class AuthorizedUsersStore:
    def __init__(self, redis_url: str | None = None, *, backend: str | None = None):
        self._backend = "postgres" if _auth_use_postgres(backend) else "file"
        if redis_url is None and backend == "file":
            self._redis_url = None
        else:
            self._redis_url = (redis_url if redis_url is not None else os.getenv("REDIS_URL") or "").strip() or None
        self._redis: Any = None
        self._mem: set[int] = set() if self._backend == "postgres" else _load_file_ids()

    def _redis_client(self):
        if self._redis is not None:
            return self._redis
        if not self._redis_url:
            return None
        try:
            import redis
        except ImportError:
            return None
        try:
            self._redis = redis.from_url(self._redis_url, decode_responses=True)
        except Exception:
            return None
        return self._redis

    def _hydrate_from_redis_if_empty(self) -> None:
        if self._backend == "postgres" or self._mem:
            return
        client = self._redis_client()
        if client is None:
            return
        try:
            members = client.smembers(REDIS_AUTH_SET)
            if members:
                self._mem = {int(x) for x in members}
                return
            raw = client.get(REDIS_AUTH_KEY)
            if raw:
                data = json.loads(raw)
                if isinstance(data, list):
                    self._mem = {int(x) for x in data}
        except Exception:
            pass

    def authorized_user_ids(self) -> set[int]:
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute("SELECT user_id FROM authorized_users")
                return {int(r[0]) for r in cur.fetchall()}
        self._hydrate_from_redis_if_empty()
        return set(self._mem)

    def is_authorized(self, user_id: int) -> bool:
        uid = int(user_id)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute("SELECT 1 FROM authorized_users WHERE user_id = %s", (uid,))
                return cur.fetchone() is not None
        return uid in self.authorized_user_ids()

    def authorize(self, user_id: int) -> None:
        uid = int(user_id)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    INSERT INTO authorized_users (user_id) VALUES (%s)
                    ON CONFLICT (user_id) DO NOTHING
                    """,
                    (uid,),
                )
            return
        self._hydrate_from_redis_if_empty()
        if uid in self._mem:
            return
        self._mem.add(uid)
        _save_file_ids(self._mem)
        client = self._redis_client()
        if client is not None:
            try:
                client.sadd(REDIS_AUTH_SET, str(uid))
                client.set(REDIS_AUTH_KEY, json.dumps(sorted(self._mem)))
            except Exception:
                pass

    def revoke(self, user_id: int) -> None:
        uid = int(user_id)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute("DELETE FROM authorized_users WHERE user_id = %s", (uid,))
            return
        self._mem.discard(uid)
        _save_file_ids(self._mem)
        client = self._redis_client()
        if client is not None:
            try:
                client.srem(REDIS_AUTH_SET, str(uid))
                client.set(REDIS_AUTH_KEY, json.dumps(sorted(self._mem)))
            except Exception:
                pass


_default_store: AuthorizedUsersStore | None = None


def get_authorized_store() -> AuthorizedUsersStore:
    global _default_store
    if _default_store is None:
        _default_store = AuthorizedUsersStore()
    return _default_store


def reset_authorized_store(store: AuthorizedUsersStore | None = None) -> None:
    global _default_store
    _default_store = store


def ui_mode_requires_auth(ui_mode: int) -> bool:
    return int(ui_mode) in PROTECTED_UI_MODES


def can_access_ui_mode(user_id: int, ui_mode: int) -> bool:
    mode = int(ui_mode)
    if mode in PUBLIC_UI_MODES:
        return True
    if mode in PROTECTED_UI_MODES:
        return get_authorized_store().is_authorized(user_id)
    return False


def request_registration(user_id: int) -> None:
    waiting_for_registration.add(int(user_id))


def cancel_registration_wait(user_id: int) -> None:
    waiting_for_registration.discard(int(user_id))


def is_waiting_registration(user_id: int) -> bool:
    return int(user_id) in waiting_for_registration


def _invite_configured() -> bool:
    if registration_code_hash():
        return True
    return bool(registration_code()) and allow_plain_invite()


def check_registration_code(user_id: int, code_attempt: str) -> tuple[bool, str]:
    uid = int(user_id)
    if uid not in waiting_for_registration:
        return False, ""
    waiting_for_registration.discard(uid)
    if not _invite_configured():
        return False, "Регистрация временно недоступна. Напишите в поддержку."
    if code_matches(
        code_attempt,
        expected_plain=registration_code(),
        expected_hash=registration_code_hash(),
    ):
        get_authorized_store().authorize(uid)
        return True, "Готово. Режим заметок открыт для вашего аккаунта."
    return False, "Неверный код. Проверьте и попробуйте ещё раз."


def try_register_with_code(user_id: int, code_attempt: str) -> tuple[bool, str]:
    if not _invite_configured():
        return False, "Регистрация временно недоступна. Напишите в поддержку."
    if not code_matches(
        code_attempt,
        expected_plain=registration_code(),
        expected_hash=registration_code_hash(),
    ):
        return False, "Неверный код. Проверьте и попробуйте ещё раз."
    get_authorized_store().authorize(int(user_id))
    waiting_for_registration.discard(int(user_id))
    return True, "Готово. Режим заметок открыт для вашего аккаунта."


def check_password(user_id: int, password_attempt: str, expected_password: str) -> tuple[bool, str]:
    if user_id not in waiting_for_password:
        return False, ""
    waiting_for_password.discard(user_id)
    if code_matches(
        password_attempt,
        expected_plain=expected_password or registration_code(),
        expected_hash=registration_code_hash(),
    ):
        enable_logging(user_id)
        get_authorized_store().authorize(user_id)
        return True, "Готово. Доступ подтверждён."
    return False, "Неверный код доступа."


def enable_logging(skip_next_log_user_id_: int):
    global logging_enabled, skip_next_log_user_id
    logging_enabled = True
    skip_next_log_user_id = skip_next_log_user_id_


def consume_skip_next_log(user_id: int) -> bool:
    global skip_next_log_user_id
    if skip_next_log_user_id == user_id:
        skip_next_log_user_id = None
        return True
    return False


def request_password(user_id: int):
    waiting_for_password.add(user_id)