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
        self._tasks: set[tuple[int | None, int, asyncio.Task[Any]]] = set()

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

    def cancel_for_user(
        self,
        user_id: int,
        *,
        chat_id: int | None = None,
    ) -> dict[str, int]:
        uid = int(user_id)
        cid = int(chat_id) if chat_id is not None else None
        current = asyncio.current_task()
        was_active = int(
            self._active_user_id == uid
            or (cid is not None and self._active_chat_id == cid and self._active_user_id in (None, uid))
        )
        cancelled = 0
        for t_uid, t_cid, task in list(self._tasks):
            match_user = t_uid == uid
            match_chat = cid is not None and t_cid == cid and t_uid in (None, uid)
            if not (match_user or match_chat):
                continue
            if task is current or task.done():
                continue
            if task.cancel():
                cancelled += 1
        removed_queued = 0
        kept: list[dict[str, Any]] = []
        for item in self._queue:
            i_uid = item.get("user_id")
            i_cid = item.get("chat_id")
            if i_uid == uid or (cid is not None and i_cid == cid and i_uid in (None, uid)):
                removed_queued += 1
            else:
                kept.append(item)
        if removed_queued:
            self._queue = kept
            self._publish_queue()
        return {
            "cancelled_tasks": cancelled,
            "removed_queued": removed_queued,
            "was_active": was_active,
        }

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

        uid = int(user_id) if user_id is not None else None
        cid = int(chat_id)
        entry = {
            "chat_id": cid,
            "user_id": uid,
            "username": str(username or "")[:64],
            "enqueued_at": _utc_now(),
        }
        task = asyncio.current_task()
        task_ref = (uid, cid, task) if task is not None else None
        if task_ref is not None:
            self._tasks.add(task_ref)
        self._waiting += 1
        self._queue.append(entry)
        self._publish_queue()
        acquired = False
        try:
            await self._lock.acquire()
            acquired = True
            self._waiting = max(0, self._waiting - 1)
            if self._queue and self._queue[0].get("chat_id") == cid:
                self._queue.pop(0)
            else:
                for i, item in enumerate(self._queue):
                    if item.get("chat_id") == cid and (
                        uid is None or item.get("user_id") == uid
                    ):
                        self._queue.pop(i)
                        break
            self._active_chat_id = cid
            self._active_user_id = uid
            self._publish_queue()
            return await coro_factory()
        finally:
            if task_ref is not None:
                self._tasks.discard(task_ref)
            if not acquired:
                self._waiting = max(0, self._waiting - 1)
                for i, item in enumerate(list(self._queue)):
                    if item.get("chat_id") == cid and (
                        uid is None or item.get("user_id") == uid
                    ):
                        self._queue.pop(i)
                        break
                self._publish_queue()
            else:
                self._active_chat_id = None
                self._active_user_id = None
                self._lock.release()
                self._publish_queue()
