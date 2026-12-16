from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from interfaces.telegram_handlers import _send_media


def test_gif_disk_path_uses_send_animation(tmp_path):
    gif_file = tmp_path / "test.gif"
    gif_file.write_bytes(b"GIF89a" + b"\x00" * 100)

    bot = MagicMock()
    bot.send_animation = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()

    context = MagicMock()
    context.bot = bot

    with patch("interfaces.telegram_handlers._resolve_media_paths") as mock_resolve:
        mock_resolve.return_value = [gif_file]
        asyncio.run(
            _send_media(
                chat_id=123,
                context=context,
                paths=[str(gif_file)],
                user_id=456,
                ui_mode=0,
            )
        )

    bot.send_animation.assert_called_once()
    bot.send_photo.assert_not_called()


def test_png_disk_path_uses_send_photo(tmp_path):
    png_file = tmp_path / "test.png"
    png_file.write_bytes(b"\x89PNG" + b"\x00" * 100)

    bot = MagicMock()
    bot.send_animation = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()

    context = MagicMock()
    context.bot = bot

    with patch("interfaces.telegram_handlers._resolve_media_paths") as mock_resolve:
        mock_resolve.return_value = [png_file]
        asyncio.run(
            _send_media(
                chat_id=123,
                context=context,
                paths=[str(png_file)],
                user_id=456,
                ui_mode=0,
            )
        )

    bot.send_photo.assert_called_once()
    bot.send_animation.assert_not_called()


def test_gif_pg_path_uses_send_animation():
    bot = MagicMock()
    bot.send_animation = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()

    context = MagicMock()
    context.bot = bot

    pg_items = [
        {
            "data": b"GIF89a" + b"\x00" * 100,
            "filename": "animation.gif",
            "mime_type": "image/gif",
        }
    ]

    with patch("interfaces.telegram_handlers._resolve_media_paths") as mock_resolve:
        mock_resolve.return_value = pg_items
        asyncio.run(
            _send_media(
                chat_id=123,
                context=context,
                paths=["pg://media/test123"],
                user_id=456,
                ui_mode=0,
            )
        )

    bot.send_animation.assert_called_once()
    bot.send_photo.assert_not_called()


def test_png_pg_path_uses_send_photo():
    bot = MagicMock()
    bot.send_animation = AsyncMock()
    bot.send_photo = AsyncMock()
    bot.send_document = AsyncMock()

    context = MagicMock()
    context.bot = bot

    pg_items = [
        {
            "data": b"\x89PNG" + b"\x00" * 100,
            "filename": "image.png",
            "mime_type": "image/png",
        }
    ]

    with patch("interfaces.telegram_handlers._resolve_media_paths") as mock_resolve:
        mock_resolve.return_value = pg_items
        asyncio.run(
            _send_media(
                chat_id=123,
                context=context,
                paths=["pg://media/test456"],
                user_id=456,
                ui_mode=0,
            )
        )

    bot.send_photo.assert_called_once()
    bot.send_animation.assert_not_called()
