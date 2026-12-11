from __future__ import annotations

import asyncio
import time

import pytest
from telegram.error import RetryAfter

from interfaces.tg_rate_limit import (
    RateLimitSkip,
    TelegramWriteGate,
    get_tg_write_gate,
    reset_tg_write_gate_for_tests,
)


def test_min_interval_spacing():
    gate = TelegramWriteGate(min_interval_s=0.15)

    async def _run():
        t0 = time.monotonic()
        await gate.acquire(kind="deliver")
        await gate.acquire(kind="deliver")
        return time.monotonic() - t0

    assert asyncio.run(_run()) >= 0.14


def test_status_skips_long_cooldown():
    gate = TelegramWriteGate(min_interval_s=0.01)
    gate.note_retry_after(30)

    async def _run():
        await gate.acquire(kind="status")

    with pytest.raises(RateLimitSkip):
        asyncio.run(_run())


def test_deliver_waits_cooldown():
    gate = TelegramWriteGate(min_interval_s=0.01)
    gate.note_retry_after(0.12)

    async def _run():
        t0 = time.monotonic()
        await gate.acquire(kind="deliver")
        return time.monotonic() - t0

    assert asyncio.run(_run()) >= 0.10


def test_call_records_retry_after():
    reset_tg_write_gate_for_tests()
    gate = get_tg_write_gate()

    async def boom():
        raise RetryAfter(5)

    async def _run():
        await gate.call(boom, kind="deliver")

    with pytest.raises(RetryAfter):
        asyncio.run(_run())
    assert gate.remaining_cooldown() > 3


def test_coalesce_keeps_latest_per_chat():
    gate = TelegramWriteGate(min_interval_s=0.08, per_chat_status_interval_s=0.08)
    sent: list[str] = []

    async def _run():
        async def make(label: str):
            async def _do():
                sent.append(label)
                return label

            return _do

        # Queue three updates as concurrent tasks; superseded ones return None.
        futs = [
            asyncio.create_task(gate.submit_status(1, await make("a"))),
            asyncio.create_task(gate.submit_status(1, await make("b"))),
            asyncio.create_task(gate.submit_status(1, await make("c"))),
        ]
        results = await asyncio.gather(*futs)
        await asyncio.sleep(0.3)
        return results

    results = asyncio.run(_run())
    assert "c" in sent
    assert sent[-1] == "c"
    assert len(sent) <= 2
    assert results.count(None) >= 1
    assert "c" in results


def test_fair_rr_across_chats():
    gate = TelegramWriteGate(min_interval_s=0.05, per_chat_status_interval_s=0.25)
    sent: list[tuple[int, str]] = []

    async def _run():
        async def push(cid: int, label: str):
            async def _do():
                sent.append((cid, label))
                return label

            return await gate.submit_status(cid, _do)

        # Chat 1 spam + chat 2 one update — chat 2 must get a slot, not starved.
        tasks = [
            asyncio.create_task(push(1, "1a")),
            asyncio.create_task(push(1, "1b")),
            asyncio.create_task(push(2, "2a")),
            asyncio.create_task(push(1, "1c")),
        ]
        await asyncio.gather(*tasks)
        await asyncio.sleep(0.5)
        return [c for c, _ in sent]

    chats = asyncio.run(_run())
    assert 2 in chats
    assert chats.count(1) >= 1
