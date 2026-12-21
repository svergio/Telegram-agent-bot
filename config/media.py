from __future__ import annotations

from config import api_key, audio_api_base, env, env_first, normalize_api_base


def _env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(env(name, str(default)))))
    except ValueError:
        return default


def media_jobs_enabled() -> bool:
    return env("MEDIA_JOBS_ENABLED", "1").lower() not in {"0", "false", "no", "off"}


def media_jobs_url() -> str:
    return (env("MEDIA_JOBS_URL") or "https://mainwl.tail709056.ts.net/v1/jobs").rstrip("/")


def media_jobs_url_fallback() -> str:
    return (env("MEDIA_JOBS_URL_FALLBACK") or "http://100.116.255.18:8790/v1/jobs").rstrip("/")


def media_jobs_key() -> str:
    return env("MEDIA_JOBS_KEY") or api_key()


def media_job_timeout_sec() -> int:
    return _env_int("MEDIA_JOB_TIMEOUT_SEC", 420, lo=60, hi=3600)


def media_job_poll_sec() -> int:
    return _env_int("MEDIA_JOB_POLL_SEC", 4, lo=1, hi=30)


def tts_base_url() -> str:
    return normalize_api_base(env("BOT_TTS_BASE_URL")) or audio_api_base()


def tts_key() -> str:
    return env_first("BOT_TTS_API_KEY", default=api_key())


def tts_model() -> str:
    return env("BOT_TTS_MODEL") or "qwen3-tts"


def tts_voice() -> str:
    return env("BOT_TTS_VOICE") or "Serena"


def tts_timeout_sec() -> int:
    return _env_int("BOT_TTS_TIMEOUT_SEC", 120, lo=10, hi=600)
