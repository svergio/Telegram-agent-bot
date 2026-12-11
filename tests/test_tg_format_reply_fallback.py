from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

from telegram.error import BadRequest

from interfaces.tg_format import is_reply_not_found, send_formatted_chunks


def test_is_reply_not_found_detects_message():
    assert is_reply_not_found(BadRequest("Message to be replied not found"))
    assert is_reply_not_found(BadRequest("message to reply to not found"))
    assert not is_reply_not_found(BadRequest("Can't parse entities"))


def test_send_formatted_chunks_retries_html_without_reply_on_missing_target():
    async def _run():
        bot = MagicMock()
        ok = MagicMock(message_id=42)
        bot.send_message = AsyncMock(
            side_effect=[
                BadRequest("Message to be replied not found"),
                ok,
            ]
        )
        sent = await send_formatted_chunks(
            bot,
            chat_id=1,
            text="**привет**",
            reply_to_message_id=99,
        )
        assert sent == [ok]
        assert bot.send_message.await_count == 2
        first = bot.send_message.await_args_list[0].kwargs
        second = bot.send_message.await_args_list[1].kwargs
        assert first["reply_to_message_id"] == 99
        assert first["parse_mode"] == "HTML"
        assert second["reply_to_message_id"] is None
        assert second["parse_mode"] == "HTML"

    asyncio.run(_run())


def test_send_formatted_chunks_html_fail_then_plain_keeps_reply():
    async def _run():
        bot = MagicMock()
        ok = MagicMock(message_id=7)
        bot.send_message = AsyncMock(
            side_effect=[
                BadRequest("Can't parse entities: unsupported start tag"),
                ok,
            ]
        )
        sent = await send_formatted_chunks(
            bot,
            chat_id=1,
            text="<raw>",
            reply_to_message_id=55,
        )
        assert sent == [ok]
        second = bot.send_message.await_args_list[1].kwargs
        assert second.get("parse_mode") is None
        assert second["reply_to_message_id"] == 55
        assert second["text"] == "<raw>"

    asyncio.run(_run())


def test_send_formatted_chunks_plain_also_drops_missing_reply():
    async def _run():
        bot = MagicMock()
        ok = MagicMock(message_id=3)
        bot.send_message = AsyncMock(
            side_effect=[
                BadRequest("Can't parse entities"),
                BadRequest("Message to be replied not found"),
                ok,
            ]
        )
        sent = await send_formatted_chunks(
            bot,
            chat_id=1,
            text="plain",
            reply_to_message_id=11,
        )
        assert sent == [ok]
        third = bot.send_message.await_args_list[2].kwargs
        assert third["reply_to_message_id"] is None
        assert third["text"] == "plain"

    asyncio.run(_run())


def test_safe_send_message_drops_missing_reply():
    from interfaces.telegram_handlers import _safe_send_message

    async def _run():
        bot = MagicMock()
        ok = MagicMock(message_id=9)
        bot.send_message = AsyncMock(
            side_effect=[
                BadRequest("Message to be replied not found"),
                ok,
            ]
        )
        out = await _safe_send_message(
            bot,
            1,
            "queued",
            reply_to_message_id=77,
        )
        assert out is ok
        assert bot.send_message.await_args_list[1].kwargs["reply_to_message_id"] is None

    asyncio.run(_run())
