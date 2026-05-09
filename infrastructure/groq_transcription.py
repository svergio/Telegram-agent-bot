import io
import os
import tempfile
from pathlib import Path


def transcribe(client, audio_bytes: bytes, prompt: str = "", model: str = "whisper-large-v3", language: str = "ru") -> str:
    if len(audio_bytes) < 1000:
        return ""
    with tempfile.NamedTemporaryFile(suffix=".ogg", delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp.flush()
    try:
        with open(tmp.name, "rb") as f:
            kwargs = {"file": f, "model": model, "language": language}
            if prompt:
                kwargs["prompt"] = (prompt or "")[:896]
            r = client.audio.transcriptions.create(**kwargs)
            return (r.text or "").strip()
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
