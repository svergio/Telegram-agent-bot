"""Local GigaAM-v4 STT with HTTP /v1/audio/transcriptions fallback and voice_prompt support."""

from __future__ import annotations

import os
import re
import ssl
import tempfile
import time
import urllib.request
from pathlib import Path

from config import (
    PROMPT_MAX_CHARS,
    audio_api_base,
    audio_api_key,
    audio_backend,
    omlx_request_headers,
    stt_language,
    stt_model,
    stt_prompt_default,
)


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        ca = certifi.where()
        os.environ.setdefault("SSL_CERT_FILE", ca)
        os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)
        return ssl.create_default_context(cafile=ca)
    except Exception:
        return ssl.create_default_context()

RU_ASR_PROMPT = (
    "Распознай речь. Выведи ТОЛЬКО дословный текст говорящего на русском языке. "
    "Запрещено: перевод, английский, пояснения, кавычки."
)
_GIGAAM_MODEL = None
_GIGAAM_NAME: str | None = None
_GIGAAM_IDS = {
    "rnnt",
    "ctc",
    "ssl",
    "emo",
    "v1_rnnt",
    "v1_ctc",
    "v1_ssl",
    "v2_rnnt",
    "v2_ctc",
    "v2_ssl",
    "v3_rnnt",
    "v3_ctc",
    "v3_e2e_rnnt",
    "v3_e2e_ctc",
    "v4_rnnt",
    "v4_ctc",
    "multilingual_v2_rnnt",
    "multilingual_ctc",
    "multilingual_large_ctc",
    "gigaam",
    "gigaam-v4",
    "gigaam-v3",
}
# Current pip gigaam only ships these; map newer aliases down.
_GIGAAM_AVAILABLE = {
    "ctc",
    "rnnt",
    "ssl",
    "emo",
    "v1_ctc",
    "v1_rnnt",
    "v1_ssl",
    "v2_ctc",
    "v2_rnnt",
    "v2_ssl",
}


def _looks_like_gigaam(model: str) -> bool:
    mid = (model or "").strip().lower()
    if not mid:
        return False
    if mid in _GIGAAM_IDS or mid.startswith("gigaam"):
        return True
    return mid.startswith(("v4_", "v3_", "multilingual"))


def _resolve_backend(model: str) -> str:
    backend = audio_backend()
    if backend != "auto":
        return backend
    if _looks_like_gigaam(model):
        try:
            import gigaam  # noqa: F401

            return "gigaam"
        except Exception:
            return "openai"
    return "openai"


def _gigaam_model_id(model: str) -> str:
    mid = (model or "").strip()
    aliases = {
        "gigaam": "v2_rnnt",
        "gigaam-v4": "v2_rnnt",
        "gigaam-v3": "v2_rnnt",
        "whisper-1": "v2_rnnt",
        "v4_rnnt": "v2_rnnt",
        "v4_ctc": "v2_ctc",
        "v3_rnnt": "v2_rnnt",
        "v3_ctc": "v2_ctc",
        "v3_e2e_rnnt": "v2_rnnt",
        "v3_e2e_ctc": "v2_ctc",
    }
    resolved = aliases.get(mid.lower(), mid or "v2_rnnt")
    if resolved not in _GIGAAM_AVAILABLE:
        # Prefer RNNT family for speech, else first available.
        if "ctc" in resolved:
            return "v2_ctc" if "v2_ctc" in _GIGAAM_AVAILABLE else "ctc"
        return "v2_rnnt" if "v2_rnnt" in _GIGAAM_AVAILABLE else "rnnt"
    return resolved


def _extract_gigaam_text(result: object) -> str:
    if result is None:
        return ""
    if isinstance(result, str):
        return result.strip()
    if isinstance(result, dict):
        for key in ("e2e", "raw", "text"):
            val = result.get(key)
            if val is None:
                continue
            if isinstance(val, str) and val.strip():
                return val.strip()
            text = getattr(val, "text", None)
            if isinstance(text, str) and text.strip():
                return text.strip()
        return ""
    text = getattr(result, "text", None)
    if isinstance(text, str):
        return text.strip()
    return str(result).strip()


def _strip_stt_meta(text: str) -> str:
    text = (text or "").strip()
    if not text:
        return ""
    qs = re.findall(r"[«\"']([^»\"']{4,})[»\"']", text)
    if qs:

        def score(s: str) -> tuple[int, int]:
            cyr = sum(1 for ch in s if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
            return (cyr, len(s))

        best = max(qs, key=score)
        if score(best)[0] >= 3:
            return best.strip()
    m = re.search(
        r"(?is)(?:transcribed as|translates to|following words|says|saying)\s*[:：]?\s*[«\"']?(.*)",
        text,
    )
    if m:
        return m.group(1).strip(" «»\"'")
    return text


def _cyr_ratio(text: str) -> float:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return 0.0
    cyr = sum(1 for ch in letters if "а" <= ch.lower() <= "я" or ch.lower() == "ё")
    return cyr / len(letters)


def clip_voice_prompt(prompt: str, max_chars: int = PROMPT_MAX_CHARS) -> str:
    p = (prompt or "").strip()
    if len(p) > max_chars:
        return p[-max_chars:]
    return p


def build_multipart_stt_body(
    audio_bytes: bytes,
    filename: str,
    *,
    model: str,
    language: str = "",
    prompt: str = "",
) -> tuple[bytes, str]:
    boundary = f"----stt{int(time.time() * 1000)}"
    fields: list[tuple[str, str]] = [("model", model), ("temperature", "0")]
    if language and language.lower() not in {"", "auto"}:
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", clip_voice_prompt(prompt, max_chars=896)))
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode()
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        + audio_bytes
        + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), boundary


def _stt_http_once(
    path: Path,
    *,
    model: str,
    language: str,
    prompt: str,
) -> str:
    import json

    body, boundary = build_multipart_stt_body(
        path.read_bytes(),
        path.name,
        model=model,
        language=language,
        prompt=prompt,
    )
    base = audio_api_base().rstrip("/")
    headers = {
        "Authorization": f"Bearer {audio_api_key()}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
    }
    headers.update(omlx_request_headers(base))
    req = urllib.request.Request(
        base + "/audio/transcriptions",
        data=body,
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=300, context=_ssl_context()) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    if isinstance(data, dict) and data.get("text") is not None:
        return _strip_stt_meta(str(data.get("text") or ""))
    raise RuntimeError(f"stt empty: {data!r}"[:500])


def _pyannote_available() -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec("pyannote.audio") is not None
    except ModuleNotFoundError:
        return False


def _stt_gigaam_file(path: Path, *, model: str) -> str:
    global _GIGAAM_MODEL, _GIGAAM_NAME
    # Ensure certifi is active before gigaam's internal urllib download.
    _ssl_context()
    import gigaam

    mid = _gigaam_model_id(model)
    if _GIGAAM_MODEL is None or _GIGAAM_NAME != mid:
        _GIGAAM_MODEL = gigaam.load_model(mid)
        _GIGAAM_NAME = mid
    result = _GIGAAM_MODEL.transcribe(str(path))
    text = _extract_gigaam_text(result)
    if (
        not text
        and hasattr(_GIGAAM_MODEL, "transcribe_longform")
        and _pyannote_available()
    ):
        try:
            long_res = _GIGAAM_MODEL.transcribe_longform(str(path))
        except ImportError:
            return _strip_stt_meta(text)
        if isinstance(long_res, dict):
            segs: list[str] = []
            for head in ("e2e", "raw"):
                block = long_res.get(head)
                segments = getattr(block, "segments", None) if block is not None else None
                if segments:
                    segs = [getattr(s, "text", "") for s in segments]
                    break
            text = " ".join(s for s in segs if s).strip()
        else:
            text = _extract_gigaam_text(long_res)
    return _strip_stt_meta(text)


def transcribe_file(
    path: Path,
    *,
    model: str | None = None,
    prompt: str = "",
    language: str | None = None,
) -> str:
    mid = (model or stt_model()).strip()
    lang = (language if language is not None else stt_language()).strip()
    backend = _resolve_backend(mid)
    if backend == "gigaam":
        text = _stt_gigaam_file(path, model=mid)
        if not text.strip():
            raise RuntimeError(f"gigaam stt empty model={_gigaam_model_id(mid)}")
        return text
    asr_prompt = (prompt or stt_prompt_default() or "").strip()
    if not asr_prompt and not _looks_like_gigaam(mid):
        asr_prompt = RU_ASR_PROMPT
    text = _stt_http_once(path, model=mid, language=lang, prompt=asr_prompt)
    if _cyr_ratio(text) < 0.35 and lang.lower() in {"ru", "russian", "рус"}:
        if not _looks_like_gigaam(mid):
            retry_prompt = (
                "Это русская речь. Напиши дословно по-русски то, что сказано. "
                "Только кириллица и пунктуация. Никакого English."
            )
            text2 = _stt_http_once(path, model=mid, language="ru", prompt=retry_prompt)
            if _cyr_ratio(text2) >= _cyr_ratio(text):
                text = text2
    return text


def transcribe(
    audio_bytes: bytes,
    *,
    suffix: str = ".ogg",
    prompt: str = "",
    model: str | None = None,
    language: str | None = None,
) -> str:
    if len(audio_bytes) < 1000:
        return ""
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(audio_bytes)
        tmp_path = Path(tmp.name)
    try:
        return transcribe_file(
            tmp_path,
            model=model,
            prompt=prompt,
            language=language,
        )
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass