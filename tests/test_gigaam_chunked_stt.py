from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from infrastructure import gigaam_transcription as gt


def test_gigaam_chunked_pydub_windows(monkeypatch, tmp_path):
    pytest.importorskip("pydub")
    from pydub import AudioSegment
    from pydub.generators import Sine

    # ~45s mono 16k so chunking must run (>20s window).
    audio = Sine(440).to_audio_segment(duration=45_000).set_frame_rate(16000).set_channels(1)
    wav = tmp_path / "long.wav"
    audio.export(wav, format="wav")

    calls: list[str] = []

    class FakeModel:
        def transcribe(self, path: str):
            calls.append(path)
            return f"chunk-{len(calls)}"

    out = gt._gigaam_chunked_transcribe_pydub(wav, FakeModel())
    assert out == "chunk-1 chunk-2 chunk-3"
    assert len(calls) == 3


def test_gigaam_chunked_falls_back_to_ffmpeg(monkeypatch, tmp_path):
    wav = tmp_path / "bad.wav"
    wav.write_bytes(b"not-a-real-wav")

    def boom(_path, _model):
        raise RuntimeError("pydub explode")

    monkeypatch.setattr(gt, "_gigaam_chunked_transcribe_pydub", boom)

    calls: list[str] = []

    class FakeModel:
        def transcribe(self, path: str):
            calls.append(path)
            return "ok"

    seg_dir = tmp_path / "seg"
    seg_dir.mkdir()
    (seg_dir / "chunk_000.wav").write_bytes(b"x" * 100)
    (seg_dir / "chunk_001.wav").write_bytes(b"y" * 100)

    class FakeTmp:
        def __init__(self, *a, **k):
            self.name = str(seg_dir)

        def __enter__(self):
            return self.name

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(gt.tempfile, "TemporaryDirectory", FakeTmp)

    class FakeProc:
        returncode = 0
        stderr = b""

    monkeypatch.setattr(gt.subprocess, "run", MagicMock(return_value=FakeProc()))

    out = gt._gigaam_chunked_transcribe(wav, FakeModel())
    assert out == "ok ok"
    assert len(calls) == 2


def test_stt_gigaam_valueerror_too_long_uses_chunked(monkeypatch, tmp_path):
    wav = tmp_path / "x.wav"
    wav.write_bytes(b"x" * 2000)

    class FakeModel:
        def transcribe(self, path: str):
            raise ValueError("Too long wav file, use 'longform' methods")

    monkeypatch.setattr(gt, "_GIGAAM_MODEL", FakeModel())
    monkeypatch.setattr(gt, "_GIGAAM_NAME", "v2_rnnt")
    monkeypatch.setattr(gt, "_gigaam_model_id", lambda m: "v2_rnnt")
    monkeypatch.setattr(gt, "_ssl_context", lambda: None)
    monkeypatch.setattr(gt, "_pyannote_available", lambda: False)

    class FakeGigaam:
        @staticmethod
        def load_model(_mid):
            return FakeModel()

    monkeypatch.setitem(__import__("sys").modules, "gigaam", FakeGigaam)

    monkeypatch.setattr(
        gt,
        "_gigaam_chunked_transcribe",
        lambda path, model: "chunked-ok",
    )

    out = gt._stt_gigaam_file(wav, model="v2_rnnt")
    assert out == "chunked-ok"


def test_friendly_media_error_maps_too_long():
    from interfaces.telegram_handlers import _friendly_media_error

    msg = _friendly_media_error(RuntimeError("Too long wav file, use longform"))
    assert "Too long" not in msg
    assert "длинн" in msg.lower() or "аудио" in msg.lower()
