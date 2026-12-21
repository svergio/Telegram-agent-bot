from __future__ import annotations

from pathlib import Path

from config import data_dir, env, env_first


def _float(raw: str, default: float, *, lo: float, hi: float) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, val))


def _bool(raw: str, default: bool) -> bool:
    if not raw:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def adaptive_timeouts_enabled() -> bool:
    return _bool(env("LLM_ADAPTIVE_TIMEOUTS"), True)


def retry_max() -> int:
    return int(_float(env("LLM_RETRY_MAX", "2"), 2, lo=0, hi=5))


def retry_backoff_base_sec() -> float:
    return _float(env("LLM_RETRY_BACKOFF_SEC", "1.0"), 1.0, lo=0.0, hi=30.0)


def retry_backoff_max_sec() -> float:
    return _float(env("LLM_RETRY_BACKOFF_MAX_SEC", "15"), 15.0, lo=0.0, hi=120.0)


def timeout_floor_sec() -> float:
    return _float(env("LLM_TIMEOUT_FLOOR_SEC", "60"), 60.0, lo=5.0, hi=3600.0)


def timeout_cap_sec() -> float:
    return _float(env("LLM_TIMEOUT_CAP_SEC", "600"), 600.0, lo=10.0, hi=7200.0)


def timeout_safety_factor() -> float:
    return _float(env("LLM_TIMEOUT_SAFETY", "3.0"), 3.0, lo=1.0, hi=20.0)


def connect_timeout_sec() -> float:
    return _float(env("LLM_CONNECT_TIMEOUT_SEC", "10"), 10.0, lo=1.0, hi=120.0)


def swap_wait_floor_sec() -> float:
    return _float(env("LLM_SWAP_WAIT_FLOOR_SEC", "30"), 30.0, lo=1.0, hi=3600.0)


def failover_enabled() -> bool:
    return _bool(env_first("LLM_FAILOVER", default=""), True)


def ewma_alpha() -> float:
    return _float(env("LLM_EWMA_ALPHA", "0.3"), 0.3, lo=0.01, hi=1.0)


def resilience_state_path() -> Path | None:
    raw = env("LLM_RESILIENCE_STATE")
    if raw.lower() in {"0", "off", "false", "none"}:
        return None
    if raw:
        return Path(raw).expanduser()
    return data_dir() / "llm_resilience.json"
