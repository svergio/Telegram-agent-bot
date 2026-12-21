from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from config.media import tts_base_url, tts_key, tts_model, tts_timeout_sec, tts_voice
from infrastructure.tools_external import _save_media_bytes

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(func):  # type: ignore[misc]
        func.name = func.__name__
        func.description = (func.__doc__ or "").strip()

        def invoke(args: dict | None = None, config=None):
            args = args or {}
            return func(**args)

        func.invoke = invoke
        return func

log = logging.getLogger(__name__)

TTS_VOICES = (
    "Vivian",
    "Serena",
    "Ryan",
    "Aiden",
    "Dylan",
    "Eric",
    "Ono_Anna",
    "Sohee",
    "Uncle_Fu",
    "alloy",
    "nova",
    "echo",
    "onyx",
)
_MAX_CHARS = 1500


def _is_ogg(data: bytes) -> bool:
    return data[:4] == b"OggS"


def to_ogg_opus(data: bytes) -> bytes:
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found in PATH")
    with tempfile.TemporaryDirectory(prefix="tts-") as td:
        src = Path(td) / "in.bin"
        dst = Path(td) / "out.ogg"
        src.write_bytes(data)
        cmd = [ff, "-y", "-i", str(src), "-vn", "-ac", "1", "-c:a", "libopus", "-b:a", "48k", str(dst)]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        if proc.returncode != 0 or not dst.exists():
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[-300:]
            raise RuntimeError(f"ffmpeg opus convert failed: {err}")
        return dst.read_bytes()


def synthesize_speech(text: str, voice: str = "") -> bytes:
    body = {
        "model": tts_model(),
        "input": text,
        "voice": voice or tts_voice(),
        "response_format": "opus",
    }
    headers = {"Content-Type": "application/json", "Accept": "*/*"}
    key = tts_key()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        f"{tts_base_url().rstrip('/')}/audio/speech",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=float(tts_timeout_sec())) as resp:
        data = resp.read()
    return data if _is_ogg(data) else to_ogg_opus(data)


def _resolve_voice(voice: str) -> str:
    want = (voice or "").strip().lower()
    for name in TTS_VOICES:
        if name.lower() == want:
            return name
    return tts_voice()


def build_tts_tools(*, chat_max: bool = False, user_id: int = 0) -> list:
    uid = int(user_id or 0)

    @tool
    def speak_text(text: str, voice: str = "") -> str:
        """Send a voice message: synthesize text to speech (qwen3-tts) and attach it as Telegram voice.
        Use only when the user asks to say / voice / read aloud something.
        voice: Serena (default), Vivian, Ryan, Aiden, Dylan, Eric, Ono_Anna, Sohee, Uncle_Fu.
        Keep text short (<=1500 chars); after success reply with one short line, no transcript dump."""
        clean = (text or "").strip()
        if not clean:
            return json.dumps({"ok": False, "error": "text required"}, ensure_ascii=False)
        name = _resolve_voice(voice)
        t0 = time.monotonic()
        try:
            data = synthesize_speech(clean[:_MAX_CHARS], name)
        except urllib.error.HTTPError as exc:
            return json.dumps({"ok": False, "error": f"TTS HTTP {exc.code}"}, ensure_ascii=False)
        except Exception as exc:  # noqa: BLE001
            log.warning("speak_text failed: %s", exc)
            return json.dumps(
                {"ok": False, "error": f"TTS failed: {type(exc).__name__}"}, ensure_ascii=False
            )
        path = _save_media_bytes(data, ".ogg", prefix="voice", user_id=uid or None)
        return json.dumps(
            {
                "ok": True,
                "voice": name,
                "chars": min(len(clean), _MAX_CHARS),
                "media_attachments": [path],
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
            },
            ensure_ascii=False,
        )

    return [speak_text]
