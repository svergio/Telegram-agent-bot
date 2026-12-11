from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("bot.tg_rate")

# Status/thinking edits are best-effort — skip rather than wait out a long flood.
_STATUS_MAX_WAIT_S = 2.5
# Final user-facing sends may wait through Telegram RetryAfter (flood windows).
_DELIVER_MAX_WAIT_S = 600.0

CoroFactory = Callable[[], Awaitable[Any]]


class RateLimitSkip(Exception):
    """Non-critical Telegram write skipped due to cooldown / spacing."""


class TelegramWriteGate:
    """
    Process-wide Telegram write control:

    - Global spacing between API writes (all chats share one pipe).
    - RetryAfter cooldown (flood).
    - Per-chat coalesce for status edits: spam collapses to the *latest* body.
    - Fair RR across chats so one noisy user does not starve others.
    """

    def __init__(
        self,
        *,
        min_interval_s: float = 1.1,
        per_chat_status_interval_s: float = 2.8,
    ) -> None:
        self._lock = asyncio.Lock()
        self._min_interval_s = float(min_interval_s)
        self._per_chat_status_interval_s = float(per_chat_status_interval_s)
        self._last_write_at = 0.0
        self._cooldown_until = 0.0
        self._chat_last_status_at: dict[int, float] = {}
        # chat_id -> latest pending status job (last wins)
        self._pending_status: dict[int, dict[str, Any]] = {}
        self._status_order: list[int] = []
        self._wake = asyncio.Event()
        self._worker: asyncio.Task | None = None
        self._closed = False

    def remaining_cooldown(self) -> float:
        return max(0.0, self._cooldown_until - time.monotonic())

    def in_cooldown(self) -> bool:
        return self.remaining_cooldown() > 0.0

    def note_retry_after(self, seconds: float) -> None:
        delay = max(0.0, float(seconds or 0.0))
        if delay <= 0:
            return
        until = time.monotonic() + delay
        if until > self._cooldown_until:
            self._cooldown_until = until
            logger.warning("telegram flood cooldown %.0fs", delay)

    def note_retry_after_exc(self, exc: BaseException) -> None:
        delay = float(getattr(exc, "retry_after", 0) or 0)
        if hasattr(delay, "total_seconds"):
            delay = float(delay.total_seconds())
        self.note_retry_after(delay)

    def _ensure_worker(self) -> None:
        if self._worker is not None and not self._worker.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._worker = loop.create_task(self._status_worker(), name="tg-status-coalesce")

    async def acquire(self, *, kind: str = "deliver", chat_id: int | None = None) -> None:
        """
        kind:
          - status: thinking/plan edits — skip if wait would exceed short budget
          - action: chat_action — skip if any cooldown
          - deliver: answers / critical sends — wait through flood (capped)
        """
        max_wait = {
            "status": _STATUS_MAX_WAIT_S,
            "action": 0.05,
            "deliver": _DELIVER_MAX_WAIT_S,
        }.get(kind, _DELIVER_MAX_WAIT_S)

        async with self._lock:
            while True:
                now = time.monotonic()
                wait_cd = max(0.0, self._cooldown_until - now)
                wait_gap = max(0.0, self._min_interval_s - (now - self._last_write_at))
                wait_chat = 0.0
                if kind == "status" and chat_id is not None:
                    last_c = self._chat_last_status_at.get(int(chat_id), 0.0)
                    wait_chat = max(0.0, self._per_chat_status_interval_s - (now - last_c))
                wait = max(wait_cd, wait_gap, wait_chat)
                if wait <= 0:
                    self._last_write_at = time.monotonic()
                    if kind == "status" and chat_id is not None:
                        self._chat_last_status_at[int(chat_id)] = self._last_write_at
                    return
                if wait > max_wait:
                    if kind == "deliver":
                        await asyncio.sleep(max_wait)
                        self._last_write_at = time.monotonic()
                        return
                    raise RateLimitSkip(f"skip {kind}: need {wait:.1f}s > {max_wait:.1f}s")
                await asyncio.sleep(wait)

    async def call(
        self,
        coro_factory: CoroFactory,
        *,
        kind: str = "deliver",
        chat_id: int | None = None,
    ) -> Any:
        from telegram.error import RetryAfter

        await self.acquire(kind=kind, chat_id=chat_id)
        try:
            return await coro_factory()
        except RetryAfter as exc:
            self.note_retry_after_exc(exc)
            raise

    async def submit_status(
        self,
        chat_id: int,
        coro_factory: CoroFactory,
    ) -> Any:
        """
        Coalesce status writes per chat: rapid spam keeps only the latest job.
        Fair RR across chats shares the global write pipe.
        Returns Telegram API result, or None if this job was superseded.
        """
        cid = int(chat_id)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        async with self._lock:
            prev = self._pending_status.get(cid)
            if prev is not None:
                old_fut = prev.get("fut")
                if isinstance(old_fut, asyncio.Future) and not old_fut.done():
                    old_fut.set_result(None)
            self._pending_status[cid] = {"factory": coro_factory, "fut": fut}
            if cid not in self._status_order:
                self._status_order.append(cid)
            self._ensure_worker()
            self._wake.set()
        return await fut

    async def _status_worker(self) -> None:
        from telegram.error import RetryAfter

        while not self._closed:
            await self._wake.wait()
            self._wake.clear()
            while True:
                release_wait: float | None = None
                job: dict[str, Any] | None = None
                async with self._lock:
                    if not self._status_order:
                        break
                    if self.in_cooldown():
                        rem = self.remaining_cooldown()
                        # Don't spin status during flood — drop pending.
                        if rem > 5.0:
                            dropped = list(self._status_order)
                            self._status_order.clear()
                            pending = self._pending_status
                            self._pending_status = {}
                            for drop_cid in dropped:
                                drop_job = pending.get(drop_cid)
                                if drop_job and not drop_job["fut"].done():
                                    drop_job["fut"].set_result(None)
                            break
                    cid = self._status_order.pop(0)
                    job = self._pending_status.pop(cid, None)
                    if job is None:
                        continue
                    now = time.monotonic()
                    wait_cd = max(0.0, self._cooldown_until - now)
                    wait_gap = max(0.0, self._min_interval_s - (now - self._last_write_at))
                    last_c = self._chat_last_status_at.get(cid, 0.0)
                    wait_chat = max(0.0, self._per_chat_status_interval_s - (now - last_c))
                    wait = max(wait_cd, wait_gap, wait_chat)
                    if wait > 0.01:
                        # Re-queue: if this chat is hot, try another chat first.
                        self._pending_status[cid] = job
                        if wait_chat > wait_gap and wait_chat > wait_cd and self._status_order:
                            self._status_order.append(cid)
                            job = None
                            continue
                        self._status_order.insert(0, cid)
                        release_wait = wait
                        job = None
                    else:
                        release_wait = 0.0
                        self._last_write_at = now
                        self._chat_last_status_at[cid] = now

                if release_wait is not None and release_wait > 0.01:
                    await asyncio.sleep(min(release_wait, 2.0))
                    async with self._lock:
                        self._wake.set()
                    continue
                if job is None:
                    continue

                factory: CoroFactory = job["factory"]
                fut: asyncio.Future = job["fut"]
                try:
                    result = await factory()
                    if not fut.done():
                        fut.set_result(result)
                except RateLimitSkip:
                    if not fut.done():
                        fut.set_result(None)
                except RetryAfter as exc:
                    self.note_retry_after_exc(exc)
                    if not fut.done():
                        fut.set_result(None)
                except Exception as exc:
                    if not fut.done():
                        fut.set_exception(exc)

    def pending_status_chats(self) -> list[int]:
        return list(self._status_order)


_GATE: TelegramWriteGate | None = None


def get_tg_write_gate() -> TelegramWriteGate:
    global _GATE
    if _GATE is None:
        _GATE = TelegramWriteGate()
    return _GATE


def reset_tg_write_gate_for_tests() -> None:
    global _GATE
    old = _GATE
    if old is not None:
        old._closed = True
        old._wake.set()
    _GATE = TelegramWriteGate(min_interval_s=0.05, per_chat_status_interval_s=0.12)
