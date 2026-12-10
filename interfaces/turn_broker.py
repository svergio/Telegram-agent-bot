from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any, TypeVar

T = TypeVar("T")

_QUEUE_KEY = "bot:turn:queue"
_ACTIVE_KEY = "bot:turn:active"
_ACTIVE_TTL_SEC = 45 * 60


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TurnBroker:
    """Global FIFO gate so MainW serves one chat turn at a time."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._waiting = 0
        self._active_chat_id: int | None = None
        self._active_user_id: int | None = None
        self._queue: list[dict[str, Any]] = []

    def _redis(self):
        try:
            from infrastructure.redis_client import get_redis

            return get_redis()
        except Exception:
            return None

    @property
    def waiting(self) -> int:
        return self._waiting

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    @property
    def active_chat_id(self) -> int | None:
        return self._active_chat_id

    @property
    def active_user_id(self) -> int | None:
        return self._active_user_id

    def snapshot_queue(self) -> list[dict[str, Any]]:
        return [dict(x) for x in self._queue]

    def _publish_queue(self) -> None:
        self._sync_redis_queue()
        try:
            from infrastructure.usage_tracker import update_queue

            update_queue(self.snapshot_queue())
        except Exception:
            pass

    def _sync_redis_queue(self) -> None:
        r = self._redis()
        if r is None:
            return
        try:
            pipe = r.pipeline()
            pipe.delete(_QUEUE_KEY)
            for item in self._queue:
                pipe.rpush(_QUEUE_KEY, json.dumps(item, ensure_ascii=False))
            if self._active_chat_id is not None:
                active = {
                    "chat_id": self._active_chat_id,
                    "user_id": self._active_user_id,
                    "updated_at": _utc_now(),
                }
                pipe.set(_ACTIVE_KEY, json.dumps(active, ensure_ascii=False), ex=_ACTIVE_TTL_SEC)
            else:
                pipe.delete(_ACTIVE_KEY)
            pipe.execute()
        except Exception:
            pass

    def _refresh_active_ttl(self) -> None:
        r = self._redis()
        if r is None or self._active_chat_id is None:
            return
        try:
            active = {
                "chat_id": self._active_chat_id,
                "user_id": self._active_user_id,
                "updated_at": _utc_now(),
            }
            r.set(_ACTIVE_KEY, json.dumps(active, ensure_ascii=False), ex=_ACTIVE_TTL_SEC)
        except Exception:
            pass

    async def run(
        self,
        chat_id: int,
        coro_factory: Callable[[], Awaitable[T]],
        *,
        on_queued: Callable[[int], Awaitable[Any]] | None = None,
        user_id: int | None = None,
        username: str = "",
    ) -> T:
        ahead = self._waiting + (1 if self.busy else 0)
        if ahead > 0 and on_queued is not None:
            await on_queued(ahead)

        entry = {
            "chat_id": int(chat_id),
            "user_id": int(user_id) if user_id is not None else None,
            "username": str(username or "")[:64],
            "enqueued_at": _utc_now(),
        }
        self._waiting += 1
        self._queue.append(entry)
        self._publish_queue()
        acquired = False
        try:
            await self._lock.acquire()
            acquired = True
            self._waiting -= 1
            if self._queue and self._queue[0].get("chat_id") == int(chat_id):
                self._queue.pop(0)
            else:
                for i, item in enumerate(self._queue):
                    if item.get("chat_id") == int(chat_id) and (
                        user_id is None or item.get("user_id") == int(user_id)
                    ):
                        self._queue.pop(i)
                        break
            self._active_chat_id = int(chat_id)
            self._active_user_id = int(user_id) if user_id is not None else None
            self._publish_queue()
            return await coro_factory()
        finally:
            if not acquired:
                self._waiting = max(0, self._waiting - 1)
                for i, item in enumerate(list(self._queue)):
                    if item.get("chat_id") == int(chat_id) and (
                        user_id is None or item.get("user_id") == int(user_id)
                    ):
                        self._queue.pop(i)
                        break
                self._publish_queue()
            else:
                self._active_chat_id = None
                self._active_user_id = None
                self._lock.release()
                self._publish_queue()
