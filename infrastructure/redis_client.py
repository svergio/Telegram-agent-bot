from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

_CLIENT: Any | None = None
_FAILED = False


def redis_url() -> str | None:
    try:
        from config import REDIS_URL

        return (REDIS_URL or "").strip() or None
    except Exception:
        pass
    try:
        import os

        return (os.getenv("REDIS_URL") or "").strip() or None
    except Exception:
        return None


def get_redis(*, force: bool = False) -> Any | None:
    global _CLIENT, _FAILED
    if _CLIENT is not None and not force:
        return _CLIENT
    url = redis_url()
    if not url:
        return None
    try:
        import redis

        client = redis.from_url(url, decode_responses=True, socket_connect_timeout=0.8)
        client.ping()
        _CLIENT = client
        _FAILED = False
        return _CLIENT
    except Exception as exc:  # noqa: BLE001
        log.debug("redis unavailable: %s", exc)
        _CLIENT = None
        _FAILED = True
        return None


def redis_reset() -> None:
    global _CLIENT, _FAILED
    _CLIENT = None
    _FAILED = False
