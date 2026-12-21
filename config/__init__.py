from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_env_path = PROJECT_ROOT / ".env"
load_dotenv(_env_path)


def _configure_ssl_certs() -> None:
    try:
        import certifi

        ca = certifi.where()
    except Exception:
        return
    os.environ.setdefault("SSL_CERT_FILE", ca)
    os.environ.setdefault("REQUESTS_CA_BUNDLE", ca)

    def _default_https_context() -> ssl.SSLContext:
        return ssl.create_default_context(cafile=ca)

    ssl._create_default_https_context = _default_https_context  # type: ignore[assignment]


_configure_ssl_certs()

BOT_TOKEN = os.getenv("BOT_TOKEN")
PASSWORD = os.getenv("PASSWORD") or os.getenv("REGISTRATION_CODE")
GROQ_API_KEY = (os.getenv("GROQ_API_KEY") or "").strip() or None
LOG_FILE = PROJECT_ROOT / ".log"
VOICE_PROMPT_FILE = PROJECT_ROOT / "voice_prompt.json"
REMINDERS_DIR = PROJECT_ROOT / "reminders"
REDIS_URL = (os.getenv("REDIS_URL") or "").strip() or None
# Unset → local default. Explicit empty string disables Postgres (CI / file backends).
_DATABASE_URL_ENV = os.getenv("DATABASE_URL")
DATABASE_URL = (
    "postgresql://adamat_app:adamat@127.0.0.1:5433/adamat_bot"
    if _DATABASE_URL_ENV is None
    else _DATABASE_URL_ENV.strip()
)
PROMPT_MAX_CHARS = int(os.getenv("PROMPT_MAX_CHARS", "800") or 800)

DEFAULT_DECISION_MODEL = "qwen4-35b-iq2"
DEFAULT_CHAT_MODEL_MAX = "qwen4-35b-uncensored"
DEFAULT_CODER_MODEL_MAX = "qwen4-coder"
DEFAULT_IMAGE_QWEN = "comfy-qwen-image"
DEFAULT_IMAGE_ANIME = "comfy-sdxl-anime"
DEFAULT_VISION_MODEL = "qwen25-vl-7b"
DEFAULT_STT_MODEL = "whisper-1"
VLM_MAX_EDGE = int(os.getenv("VLM_MAX_EDGE", "1280") or 1280)
VLM_JPEG_QUALITY = int(os.getenv("VLM_JPEG_QUALITY", "70") or 70)
VIDEO_NOTE_MAX_FRAMES = int(os.getenv("VIDEO_NOTE_MAX_FRAMES", "8") or 8)

_API_CACHE: dict[str, object] = {"base": "", "source": "", "ts": 0.0}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def env_first(*names: str, default: str = "") -> str:
    for name in names:
        if not name:
            continue
        val = env(name)
        if val:
            return val
    return default


def require_runtime_secrets() -> None:
    """Fail fast when starting the bot; imports/tests may load config without secrets."""
    if not BOT_TOKEN or not (
        PASSWORD or env("REGISTRATION_CODE") or env("REGISTRATION_CODE_HASH")
    ):
        raise SystemExit(
            "Set BOT_TOKEN and REGISTRATION_CODE / REGISTRATION_CODE_HASH "
            "(or legacy PASSWORD) in .env"
        )


_PATHS_CACHE: dict[str, str] | None = None


def _is_tools_nest() -> bool:
    """True when repo lives at local-llm-agent/tools/Telegram-agent-bot."""
    return PROJECT_ROOT.name == "Telegram-agent-bot" and PROJECT_ROOT.parent.name == "tools"


def _load_paths_file() -> dict[str, str]:
    global _PATHS_CACHE
    if _PATHS_CACHE is not None:
        return _PATHS_CACHE
    candidates = [
        PROJECT_ROOT / "config" / "paths.json",
        PROJECT_ROOT / "config" / "config.json",
        PROJECT_ROOT / "config.json",
    ]
    data: dict[str, str] = {}
    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(raw, dict):
            data = {str(k): str(v).strip() for k, v in raw.items() if v is not None}
            break
    _PATHS_CACHE = data
    return data


def path_from_config(key: str, *, env_names: tuple[str, ...] = (), default: str = "") -> str:
    """Resolve a host path: env > config/paths.json > default."""
    for name in env_names:
        val = env(name)
        if val:
            return val
    file_val = (_load_paths_file().get(key) or "").strip()
    if file_val:
        return file_val
    return default


def data_dir() -> Path:
    raw = path_from_config("data_dir", env_names=("TELEGRAM_BOT_DATA_DIR",))
    if raw:
        return Path(raw).expanduser().resolve()
    return (PROJECT_ROOT / "data").resolve()


def media_dir() -> Path:
    raw = path_from_config("media_dir", env_names=("TELEGRAM_BOT_MEDIA_DIR",))
    if raw:
        return Path(raw).expanduser().resolve()
    return (data_dir() / "tmp" / "media").resolve()


def workspace_dir() -> Path:
    raw = path_from_config("workspace_dir", env_names=("TELEGRAM_BOT_WORKSPACE_DIR",))
    if raw:
        return Path(raw).expanduser().resolve()
    return (data_dir() / "tmp" / "workspace").resolve()


def skills_root_path() -> Path:
    raw = path_from_config("skills_root", env_names=("TELEGRAM_BOT_SKILLS_ROOT",))
    if raw:
        return Path(raw).expanduser().resolve()
    # Vendored packs ship in-repo for VPS / standalone (preferred).
    in_repo = (PROJECT_ROOT / ".agents" / "skills").resolve()
    candidates: list[Path] = [in_repo]
    if _is_tools_nest():
        # nest: <workspace>/local-llm-agent/tools/Telegram-agent-bot
        candidates.append((PROJECT_ROOT.parent.parent.parent / ".agents" / "skills").resolve())
        candidates.append((PROJECT_ROOT.parent.parent / ".agents" / "skills").resolve())
    candidates.append((PROJECT_ROOT.parent / ".agents" / "skills").resolve())
    for path in candidates:
        if path.is_dir():
            return path
    return in_repo


def openosint_root_path() -> Path:
    raw = path_from_config("openosint_root", env_names=("OPENOSINT_REPO",))
    if raw:
        return Path(raw).expanduser().resolve()
    if _is_tools_nest():
        return (PROJECT_ROOT.parent / "OpenOSINT").resolve()
    return (PROJECT_ROOT / "tools" / "OpenOSINT").resolve()


def scrapling_bin_path() -> Path:
    raw = path_from_config("scrapling_bin", env_names=("SCRAPLING_CLI",))
    if raw:
        return Path(raw).expanduser()
    candidates: list[Path] = [
        Path(".venv-scrapling/bin/scrapling"),
        Path("/usr/local/bin/scrapling"),
    ]
    if _is_tools_nest():
        candidates.insert(
            0,
            (PROJECT_ROOT.parent.parent / ".venv-scrapling" / "bin" / "scrapling").resolve(),
        )
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def second_brain_vault_path() -> Path | None:
    raw = path_from_config(
        "second_brain_vault",
        env_names=("SECOND_BRAIN_VAULT", "OBSIDIAN_VAULT_PATH"),
    )
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def vault_rag_db_path_cfg() -> Path | None:
    raw = path_from_config("vault_rag_db", env_names=("VAULT_RAG_DB",))
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def normalize_api_base(raw: str) -> str:
    base = raw.strip().rstrip("/")
    if not base:
        return ""
    if not base.endswith("/v1"):
        base = f"{base}/v1"
    return base


def api_base_primary() -> str:
    return normalize_api_base(
        env_first(
            "OMLX_BASE_URL",
            "LLM_BASE_URL",
            default="http://127.0.0.1:9292/v1",
        )
    )


def api_base_fallback() -> str:
    return normalize_api_base(
        env_first(
            "OMLX_BASE_URL_FALLBACK",
            "LLM_BASE_URL_FALLBACK",
            default="",
        )
    )


def api_base_probe_ttl_sec() -> int:
    raw = env_first("OMLX_API_PROBE_TTL_SEC", "LLM_API_PROBE_TTL_SEC", default="300")
    try:
        return max(0, int(raw))
    except ValueError:
        return 300


def invalidate_api_base_cache() -> None:
    _API_CACHE["ts"] = 0.0


def omlx_request_headers(base: str, *, api_key_override: str = "") -> dict[str, str]:
    headers = {"Accept": "application/json"}
    key = (api_key_override or api_key() or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if "ngrok" in base.lower():
        headers["ngrok-skip-browser-warning"] = "true"
    return headers


def _body_looks_like_ngrok_offline(body: bytes | str) -> bool:
    text = body.decode("utf-8", errors="ignore") if isinstance(body, (bytes, bytearray)) else str(body or "")
    low = text.lower()
    return "err_ngrok_3200" in low or ("ngrok" in low and "offline" in low) or "ngrok-error-code" in low


def probe_api_base(base: str, timeout: float | None = None) -> bool:
    norm = normalize_api_base(base)
    if not norm:
        return False
    to = float(
        timeout
        if timeout is not None
        else env_first("OMLX_API_PROBE_TIMEOUT_SEC", default="8") or 8
    )
    url = f"{norm.rstrip('/')}/models"
    req = urllib.request.Request(url, headers=omlx_request_headers(norm), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=to) as resp:
            raw = resp.read(4096)
            if _body_looks_like_ngrok_offline(raw):
                return False
            return 200 <= int(getattr(resp, "status", resp.getcode())) < 500
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(4096)
        except Exception:
            raw = b""
        if _body_looks_like_ngrok_offline(raw):
            return False
        return exc.code in (401, 403) or (200 <= exc.code < 500 and exc.code != 404)
    except Exception:
        return False


def _resolve_api_base_unlocked() -> tuple[str, str]:
    force = env_first("OMLX_API_BASE_FORCE", "LLM_API_BASE_FORCE", default="").lower()
    primary = api_base_primary()
    fallback = api_base_fallback()
    if force in ("primary", "fallback"):
        chosen = fallback if force == "fallback" and fallback else primary
        return chosen, f"forced-{force or 'primary'}"
    if probe_api_base(primary):
        return primary, "primary"
    if fallback and probe_api_base(fallback):
        return fallback, "fallback"
    return primary, "primary-unreachable"


def api_base_meta() -> dict[str, str]:
    ttl = api_base_probe_ttl_sec()
    now = time.monotonic()
    cached_ts = float(_API_CACHE.get("ts") or 0.0)
    if ttl > 0 and cached_ts and (now - cached_ts) < ttl:
        base = str(_API_CACHE.get("base") or "")
        source = str(_API_CACHE.get("source") or "cached")
        if base:
            return {
                "active": base,
                "source": source,
                "primary": api_base_primary(),
                "fallback": api_base_fallback(),
            }
    base, source = _resolve_api_base_unlocked()
    _API_CACHE["base"] = base
    _API_CACHE["source"] = source
    _API_CACHE["ts"] = now
    return {
        "active": base,
        "source": source,
        "primary": api_base_primary(),
        "fallback": api_base_fallback(),
    }


def failover_api_base(failed_base: str = "") -> str:
    """Drop the cached base after a transport failure and pin the other reachable one."""
    failed = normalize_api_base(failed_base) if failed_base else str(_API_CACHE.get("base") or "")
    invalidate_api_base_cache()
    force = env_first("OMLX_API_BASE_FORCE", "LLM_API_BASE_FORCE", default="").lower()
    if force in ("primary", "fallback"):
        return api_base()
    candidates = [b for b in (api_base_primary(), api_base_fallback()) if b and b != failed]
    for base in candidates:
        if probe_api_base(base):
            _API_CACHE["base"] = base
            _API_CACHE["source"] = "failover"
            _API_CACHE["ts"] = time.monotonic()
            return base
    return failed or api_base_primary()


def api_base() -> str:
    return api_base_meta()["active"]


def api_key() -> str:
    return env_first("OMLX_API_KEY", "LLM_API_KEY", default="")


def provider_timeout_sec() -> int:
    raw = env("OMLX_TIMEOUT_SEC", env("LLM_TIMEOUT_SEC", "300"))
    try:
        return max(30, int(raw))
    except ValueError:
        return 300


def swap_manage_vram() -> bool:
    raw = env("BOT_SWAP_MANAGE_VRAM", env("SECOND_BRAIN_SWAP_MANAGE_VRAM", "1"))
    return raw.lower() in {"1", "true", "yes", "on"}


def prompt_cache_enabled() -> bool:
    """OpenAI-compatible prefix cache + local llama.cpp cache_prompt (default on)."""
    raw = env("PROMPT_CACHE_ENABLED", "1")
    return raw.lower() in {"1", "true", "yes", "on"}


def prompt_cache_key_prefix() -> str:
    return env("PROMPT_CACHE_KEY_PREFIX", "adamat") or "adamat"


def decision_model() -> str:
    return env_first("LOCAL_DECISION_MODEL", default=DEFAULT_DECISION_MODEL)


def agent_model() -> str:
    return env_first("LOCAL_AGENT_MODEL", "LOCAL_TOOLS_MODEL", default=decision_model())


def chat_model(*, chat_max: bool = False) -> str:
    if chat_max:
        return env_first(
            "BOT_CHAT_MODEL_MAX",
            "LOCAL_CHAT_MODEL_MAX",
            default=DEFAULT_CHAT_MODEL_MAX,
        )
    return env_first(
        "BOT_CHAT_MODEL",
        "LOCAL_AGENT_MODEL",
        "LOCAL_DECISION_MODEL",
        default=DEFAULT_DECISION_MODEL,
    )


def image_model_qwen() -> str:
    return env_first("BOT_IMAGE_QWEN", default=DEFAULT_IMAGE_QWEN)


def image_model_anime() -> str:
    return env_first("BOT_IMAGE_ANIME", default=DEFAULT_IMAGE_ANIME)


def image_timeout_sec() -> int:
    raw = env("BOT_IMAGE_TIMEOUT_SEC", "240")
    try:
        return max(60, int(raw))
    except ValueError:
        return 240


def vision_model() -> str:
    return env_first(
        "LOCAL_VLM_MODEL",
        "OMLX_VISION_MODEL",
        "MLX_VISION_MODEL",
        default=DEFAULT_VISION_MODEL,
    )


def video_note_max_frames() -> int:
    return max(1, min(VIDEO_NOTE_MAX_FRAMES, 12))


def stt_model() -> str:
    return env_first("LOCAL_STT_MODEL", default=DEFAULT_STT_MODEL)


def audio_backend() -> str:
    raw = env("LOCAL_AUDIO_BACKEND", "openai").strip().lower()
    if raw in {"openai", "http", "api"}:
        return "openai"
    if raw in {"gigaam", "local", "native"}:
        return "gigaam"
    if raw in {"auto", ""}:
        return "openai"
    return "openai"


def stt_language() -> str:
    return env_first("LOCAL_STT_LANG", default="ru")


def stt_prompt_default() -> str:
    return env("LOCAL_STT_PROMPT", "")


def audio_api_base() -> str:
    raw = (
        env("LOCAL_AUDIO_BASE_URL")
        or env("LOCAL_VLM_BASE_URL")
        or api_base()
        or "http://127.0.0.1:8000/v1"
    )
    return normalize_api_base(raw) or "http://127.0.0.1:8000/v1"


def audio_api_key() -> str:
    return env_first("LOCAL_AUDIO_API_KEY", "LOCAL_VLM_API_KEY", default=api_key() or "")


def vision_api_base() -> str:
    raw = env_first("LOCAL_VLM_BASE_URL", "OMLX_VISION_BASE_URL", default=api_base())
    return normalize_api_base(raw)


def vision_api_key() -> str:
    return env_first("LOCAL_VLM_API_KEY", "OMLX_VISION_API_KEY", default=api_key() or "")


def searxng_images_url() -> str:
    return (
        env("SEARXNG_IMAGES_URL", "http://127.0.0.1:4002") or "http://127.0.0.1:4002"
    ).rstrip("/")


def research_scout_model(*, chat_max: bool = False) -> str:
    if chat_max:
        return env_first(
            "BOT_RESEARCH_SCOUT_MODEL_MAX",
            "LOCAL_CHAT_MODEL_MAX_SCOUT",
            default="inkling-uncensored",
        )
    return env_first(
        "BOT_RESEARCH_SCOUT_MODEL",
        "LOCAL_TOOLS_MODEL",
        "LOCAL_AGENT_MODEL",
        default="inkling-2-mini",
    )


def subagent_max_parallel() -> int:
    """MAX mode parallel cap (env). Normal chat is always 1 — see effective_subagent_parallel."""
    raw = env("BOT_SUBAGENT_MAX_PARALLEL", "2")
    try:
        return max(1, min(8, int(raw)))
    except ValueError:
        return 2


def effective_subagent_parallel(*, chat_max: bool = False) -> int:
    if not chat_max:
        return 1
    return subagent_max_parallel()


def subagent_max_steps() -> int:
    raw = env("BOT_SUBAGENT_MAX_STEPS", "10")
    try:
        return max(4, min(20, int(raw)))
    except ValueError:
        return 10


def subagent_model(*, chat_max: bool = False) -> str:
    """Child loop model. Empty BOT_SUBAGENT_MODEL → same as chat. Never Inkling."""
    explicit = (env("BOT_SUBAGENT_MODEL", "") or "").strip()
    lead = chat_model(chat_max=bool(chat_max))
    if not explicit:
        return lead
    if "inkling" in explicit.casefold():
        return lead
    return explicit


def coder_model(*, chat_max: bool = False) -> str:
    """MAX-only heavy coding model (qwen4-coder). Outside MAX falls back to subagent_model."""
    if not chat_max:
        return subagent_model(chat_max=False)
    return env_first(
        "BOT_CODER_MODEL_MAX",
        "LOCAL_CODER_MODEL_MAX",
        default=DEFAULT_CODER_MODEL_MAX,
    )


def coder_context_limit() -> int:
    raw = env("BOT_CODER_CONTEXT_LIMIT", "64000")
    try:
        return max(16_384, min(512_000, int(raw)))
    except ValueError:
        return 64_000


def coder_subagent_max_steps(*, chat_max: bool = False) -> int:
    raw = env("BOT_CODER_SUBAGENT_MAX_STEPS", "")
    if raw:
        try:
            return max(4, min(40, int(raw)))
        except ValueError:
            pass
    if chat_max:
        return 20
    return subagent_max_steps()


def jev_enabled() -> bool:
    raw = env("JEV_ENABLED", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def jev_model() -> str:
    return env_first(
        "JEV_MODEL",
        "LOCAL_JEV_MODEL",
        "LOCAL_OPENJEV_MODEL",
        default="nemotron-decision",
    )


def jev_max_tokens() -> int:
    raw = env("JEV_MAX_TOKENS", "4")
    try:
        return max(1, min(16, int(raw)))
    except ValueError:
        return 4


def database_url() -> str:
    if "DATABASE_URL" in os.environ:
        return os.environ.get("DATABASE_URL", "").strip()
    return (DATABASE_URL or "").strip()


def get_reminder_backend():
    if database_url():
        from infrastructure.reminder_repo import PostgresReminderBackend

        return PostgresReminderBackend()
    if REDIS_URL:
        from infrastructure.reminder_repo import RedisReminderBackend

        return RedisReminderBackend(REDIS_URL)
    return REMINDERS_DIR


def _env_bool(name: str, default: str = "1") -> bool:
    raw = env(name, default).lower()
    return raw not in {"0", "false", "no", "off"}


def bot_edition() -> str:
    raw = (env("BOT_EDITION", "") or "").strip().lower()
    if raw in {"personal", "paywall"}:
        return raw
    pay = (env("PAYWALL_ENABLED", "") or "").strip().lower()
    if pay in {"0", "false", "no", "off"}:
        return "personal"
    return "paywall"


def paywall_enabled() -> bool:
    if bot_edition() == "personal":
        return False
    return _env_bool("PAYWALL_ENABLED", "1")


def demo_topup_enabled() -> bool:
    return _env_bool("DEMO_TOPUP_ENABLED", "0")


def demo_topup_max_amount() -> int:
    return max(0, _paywall_int("DEMO_TOPUP_MAX_AMOUNT", 100000))


def topup_max_amount() -> int:
    return max(0, _paywall_int("TOPUP_MAX_AMOUNT", 100000))


def tos_required() -> bool:
    raw = env("TOS_REQUIRED", "").strip().lower()
    if raw:
        return raw not in {"0", "false", "no", "off"}
    return paywall_enabled()


def tos_version() -> str:
    return env("TOS_VERSION", "2026-12").strip() or "2026-12"


def legal_contact() -> str:
    return env("LEGAL_CONTACT", "").strip()


def terms_url() -> str:
    return env("TERMS_URL", "").strip()


def privacy_url() -> str:
    return env("PRIVACY_URL", "").strip()


def paywall_vip_code() -> str:
    explicit = env("PAYWALL_VIP_CODE")
    if explicit:
        return explicit
    return paywall_admin_code()


def paywall_admin_code() -> str:
    """Legacy VIP promo (kept for VDS). Prefer paywall_vip_code()."""
    explicit = env("PAYWALL_ADMIN_CODE")
    if explicit:
        return explicit
    if PASSWORD:
        return f"{PASSWORD}_vip"
    return "VIP_UNLIMITED"


def paywall_unlimited_code() -> str:
    return env("PAYWALL_UNLIMITED_CODE", "").strip()


def obsidian_admin_code() -> str:
    return env_first("OBSIDIAN_ADMIN_CODE", "REGISTRATION_CODE", "PASSWORD")


def _paywall_int(name: str, default: int) -> int:
    raw = env(name, str(default))
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def paywall_limit_smart() -> int:
    return _paywall_int("PAYWALL_LIMIT_SMART", 10)


def paywall_limit_max() -> int:
    return _paywall_int("PAYWALL_LIMIT_MAX", 5)


def paywall_limit_images() -> int:
    return _paywall_int("PAYWALL_LIMIT_IMAGES", 8)


def paywall_limit_videos() -> int:
    return _paywall_int("PAYWALL_LIMIT_VIDEOS", 2)


def paywall_limit_reminders() -> int:
    return _paywall_int("PAYWALL_LIMIT_REMINDERS", 20)


def paywall_ref_bonus_smart() -> int:
    return _paywall_int("PAYWALL_REF_BONUS_SMART", 2)


def paywall_ref_bonus_max() -> int:
    return _paywall_int("PAYWALL_REF_BONUS_MAX", 1)


def paywall_ref_bonus_images() -> int:
    return _paywall_int("PAYWALL_REF_BONUS_IMAGES", 2)


def product_name() -> str:
    return env("PRODUCT_NAME", "Adamat Agent").strip() or "Adamat Agent"


def product_short_name() -> str:
    explicit = env("PRODUCT_SHORT_NAME", "").strip()
    if explicit:
        return explicit
    full = product_name()
    return full.split()[0] if full.split() else full


def payment_url() -> str:
    return env("PAYMENT_URL", "").strip()


def profile_banner_path() -> str:
    return env("PROFILE_BANNER_PATH", "").strip()


def paywall_window_hours() -> int:
    return max(1, _paywall_int("PAYWALL_WINDOW_HOURS", 5))


def paywall_month_day_factor() -> int:
    return max(1, _paywall_int("PAYWALL_MONTH_DAY_FACTOR", 15))


def paywall_free_5h_resets_per_day() -> int:
    return max(0, _paywall_int("PAYWALL_FREE_5H_RESETS_PER_DAY", 1))


def paywall_vip_mult() -> int:
    return max(1, _paywall_int("PAYWALL_VIP_MULT", 5))


def paywall_max_mult() -> int:
    return max(1, _paywall_int("PAYWALL_MAX_MULT", 20))


def partner_rate_percent() -> int:
    return max(0, min(100, _paywall_int("PARTNER_RATE_PERCENT", 50)))


def partner_withdraw_min_rub() -> int:
    return max(0, _paywall_int("PARTNER_WITHDRAW_MIN_RUB", 2000))


def shop_price(sku: str, default: int) -> int:
    key = f"SHOP_PRICE_{sku.upper()}"
    return max(0, _paywall_int(key, default))


def upsell_session_idle_hours() -> float:
    raw = env("UPSELL_SESSION_IDLE_HOURS", "6")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 6.0


def upsell_timer_hours() -> float:
    raw = env("UPSELL_TIMER_HOURS", "12")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 12.0


def upsell_cooldown_minutes() -> int:
    return max(0, _paywall_int("UPSELL_COOLDOWN_MINUTES", 180))


def upsell_snooze_hours() -> float:
    raw = env("UPSELL_SNOOZE_HOURS", "6")
    try:
        return max(0.0, float(raw))
    except ValueError:
        return 6.0