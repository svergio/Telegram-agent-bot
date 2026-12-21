from __future__ import annotations

from config import env

_EFFORTS = frozenset({"off", "none", "minimal", "low", "medium", "high", "xhigh", "max"})


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(env(name, str(default)))))
    except ValueError:
        return default


def _effort_env(name: str, default: str) -> str:
    raw = env(name, default).casefold()
    return raw if raw in _EFFORTS else default


def llm_parallel_slots() -> int:
    return _int_env("LLM_PARALLEL_SLOTS", 3, 1, 16)


def llm_slot_context_limit() -> int:
    # llama-swap runs text models with -c 204800 -np 3 and ik_llama has no --kv-unified,
    # so each request only ever sees its static 1/np share of the KV cache (~68k).
    return _int_env("LLM_SLOT_CONTEXT_LIMIT", 64_000, 8_192, 1_000_000)


def coder_reasoning_effort() -> str:
    return _effort_env("BOT_CODER_REASONING_EFFORT", "off")


def inkling_reasoning_effort() -> str:
    return _effort_env("BOT_INKLING_REASONING_EFFORT", "medium")


def chat_reasoning_effort() -> str:
    return _effort_env("BOT_CHAT_REASONING_EFFORT", "medium")


def chat_thinking_enabled() -> bool:
    return env("BOT_CHAT_THINKING", "1").lower() in {"1", "true", "yes", "on"}


def jev_context_limit() -> int:
    return _int_env("JEV_CONTEXT_LIMIT", 8_192, 1_024, 131_072)


def jev_mode() -> str:
    raw = env("JEV_MODE", "systemone").casefold()
    return "chat" if raw in {"chat", "chat_completions"} else "systemone"
