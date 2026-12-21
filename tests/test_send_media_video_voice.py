from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from interfaces.telegram_handlers import _send_media

_METHODS = ("send_video", "send_voice", "send_audio", "send_document", "send_photo", "send_animation")


def _bot() -> MagicMock:
    bot = MagicMock()
    for name in _METHODS:
        setattr(bot, name, AsyncMock())
    return bot


def _run(bot: MagicMock, resolved: list) -> int:
    context = MagicMock()
    context.bot = bot
    with patch("interfaces.telegram_handlers._resolve_media_paths", return_value=resolved):
        return asyncio.run(
            _send_media(chat_id=1, context=context, paths=["x"], user_id=2, ui_mode=0)
        )


def _only(bot: MagicMock, method: str) -> None:
    getattr(bot, method).assert_called_once()
    for other in _METHODS:
        if other != method:
            getattr(bot, other).assert_not_called()


@pytest.mark.parametrize(
    ("name", "method"),
    [
        ("clip.mp4", "send_video"),
        ("clip.webm", "send_video"),
        ("voice.ogg", "send_voice"),
        ("voice.opus", "send_voice"),
        ("song.mp3", "send_audio"),
        ("song.wav", "send_audio"),
    ],
)
def test_disk_media_routes_by_suffix(tmp_path, name, method):
    path = tmp_path / name
    path.write_bytes(b"\x00" * 256)
    bot = _bot()
    assert _run(bot, [path]) == 1
    _only(bot, method)


def test_disk_video_supports_streaming(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00" * 256)
    bot = _bot()
    _run(bot, [path])
    assert bot.send_video.call_args.kwargs["supports_streaming"] is True


@pytest.mark.parametrize(
    ("filename", "mime", "method"),
    [
        ("video.mp4", "video/mp4", "send_video"),
        ("media.bin", "video/mp4", "send_video"),
        ("voice.ogg", "audio/ogg", "send_voice"),
        ("speech.mp3", "audio/mpeg", "send_audio"),
        ("media.bin", "audio/wav", "send_audio"),
    ],
)
def test_pg_media_routes_by_mime(filename, mime, method):
    bot = _bot()
    item = {"data": b"\x00" * 256, "filename": filename, "mime_type": mime}
    assert _run(bot, [item]) == 1
    _only(bot, method)
    sent = getattr(bot, method).call_args.kwargs
    field = method.removeprefix("send_")
    assert sent[field].name == filename


def test_video_failure_falls_back_to_document(tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00" * 256)
    bot = _bot()
    bot.send_video = AsyncMock(side_effect=RuntimeError("bad video"))
    assert _run(bot, [path]) == 1
    bot.send_document.assert_called_once()
    assert bot.send_document.call_args.kwargs["filename"] == "clip.mp4"


def test_pg_voice_failure_falls_back_to_document():
    bot = _bot()
    bot.send_voice = AsyncMock(side_effect=RuntimeError("voice forbidden"))
    item = {"data": b"OggS" + b"\x00" * 200, "filename": "voice.ogg", "mime_type": "audio/ogg"}
    assert _run(bot, [item]) == 1
    bot.send_document.assert_called_once()
