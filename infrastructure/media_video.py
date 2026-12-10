from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


def _ffmpeg_bin() -> str:
    path = shutil.which("ffmpeg")
    if not path:
        raise RuntimeError("ffmpeg не найден в PATH — нужен для разбора кружков")
    return path


def _ffprobe_bin() -> str | None:
    return shutil.which("ffprobe")


def probe_duration_sec(video_bytes: bytes) -> float:
    if not video_bytes:
        return 0.0
    ffprobe = _ffprobe_bin()
    if not ffprobe:
        return 0.0
    with tempfile.TemporaryDirectory(prefix="vn-probe-") as td:
        src = Path(td) / "in.mp4"
        src.write_bytes(video_bytes)
        cmd = [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(src),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
        raw = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            return 0.0


def extract_audio_ogg(video_bytes: bytes) -> bytes:
    if not video_bytes:
        return b""
    ff = _ffmpeg_bin()
    with tempfile.TemporaryDirectory(prefix="vn-audio-") as td:
        root = Path(td)
        src = root / "in.mp4"
        dst = root / "out.ogg"
        src.write_bytes(video_bytes)
        cmd = [
            ff,
            "-y",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "libopus",
            str(dst),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        if proc.returncode != 0 or not dst.exists():
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"ffmpeg audio extract failed: {err}")
        return dst.read_bytes()


def extract_audio_wav(video_bytes: bytes) -> bytes:
    """16 kHz mono PCM wav — preferred for GigaAM on video notes."""
    if not video_bytes:
        return b""
    ff = _ffmpeg_bin()
    with tempfile.TemporaryDirectory(prefix="vn-wav-") as td:
        root = Path(td)
        src = root / "in.mp4"
        dst = root / "out.wav"
        src.write_bytes(video_bytes)
        cmd = [
            ff,
            "-y",
            "-i",
            str(src),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(dst),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        if proc.returncode != 0 or not dst.exists():
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"ffmpeg wav extract failed: {err}")
        return dst.read_bytes()


def sample_jpeg_frames_timed(
    video_bytes: bytes,
    max_frames: int = 8,
) -> list[tuple[float, bytes]]:
    """One JPEG per second with timestamps (t=0.0, 1.0, ...), capped by max_frames."""
    if not video_bytes:
        return []
    n = max(1, min(int(max_frames or 8), 12))
    duration = probe_duration_sec(video_bytes)
    if duration > 0:
        n = max(1, min(n, int(duration) + 1))
    ff = _ffmpeg_bin()
    with tempfile.TemporaryDirectory(prefix="vn-frames-") as td:
        root = Path(td)
        src = root / "in.mp4"
        src.write_bytes(video_bytes)
        pattern = root / "frame_%03d.jpg"
        cmd = [
            ff,
            "-y",
            "-i",
            str(src),
            "-vf",
            "fps=1",
            "-q:v",
            "3",
            "-frames:v",
            str(n),
            str(pattern),
        ]
        proc = subprocess.run(cmd, capture_output=True, timeout=120)
        frames = sorted(root.glob("frame_*.jpg"))
        if (proc.returncode != 0 or not frames) and duration > 0:
            # Explicit seeks every second
            frames = []
            for i in range(n):
                out = root / f"seek_{i:03d}.jpg"
                t = float(i)
                if duration > 0 and t >= duration:
                    t = max(0.0, duration - 0.05)
                cmd_seek = [
                    ff,
                    "-y",
                    "-ss",
                    f"{t:.2f}",
                    "-i",
                    str(src),
                    "-frames:v",
                    "1",
                    "-q:v",
                    "3",
                    str(out),
                ]
                subprocess.run(cmd_seek, capture_output=True, timeout=60)
                if out.exists() and out.stat().st_size > 0:
                    frames.append(out)
        if not frames:
            one = root / "one.jpg"
            cmd3 = [
                ff,
                "-y",
                "-ss",
                "0.1",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(one),
            ]
            subprocess.run(cmd3, capture_output=True, timeout=60)
            if one.exists() and one.stat().st_size > 0:
                return [(0.0, one.read_bytes())]
            err = (proc.stderr or b"").decode("utf-8", errors="replace")[:300]
            raise RuntimeError(f"ffmpeg frame sample failed: {err}")

        timed: list[tuple[float, bytes]] = []
        for i, path in enumerate(frames[:n]):
            if path.stat().st_size <= 0:
                continue
            timed.append((float(i), path.read_bytes()))
        return timed


def sample_jpeg_frames(video_bytes: bytes, max_frames: int = 8) -> list[bytes]:
    return [frame for _, frame in sample_jpeg_frames_timed(video_bytes, max_frames=max_frames)]
