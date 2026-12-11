from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import (
    paywall_admin_code,
    paywall_enabled,
    paywall_limit_images,
    paywall_limit_max,
    paywall_limit_reminders,
    paywall_limit_smart,
    paywall_ref_bonus_images,
    paywall_ref_bonus_max,
    paywall_ref_bonus_smart,
    obsidian_admin_code,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
USER_PROFILES_FILE = PROJECT_ROOT / "data" / "user_profiles.json"
REDIS_PROFILES_KEY = "bot:user_profiles"

_QUOTA_KINDS = frozenset({"smart_chat", "max_chat", "images", "reminders"})
_MSK = ZoneInfo("Europe/Moscow")


def _today_msk() -> str:
    return datetime.now(_MSK).date().isoformat()


def _empty_daily_usage() -> dict[str, Any]:
    return {
        "date": _today_msk(),
        "smart_chat": 0,
        "max_chat": 0,
        "images": 0,
        "reminders": 0,
    }


def _default_profile(user_id: int, username: str = "") -> dict[str, Any]:
    now = datetime.now(_MSK).isoformat()
    return {
        "user_id": int(user_id),
        "username": (username or "").strip(),
        "created_at": now,
        "is_vip": False,
        "obsidian_unlocked": False,
        "debug_tools_enabled": False,
        "ref_link_created": False,
        "referred_by": None,
        "referrals": [],
        "daily_usage": _empty_daily_usage(),
        "tos_accepted_at": None,
        "tos_version": "",
    }


def _normalize_profile(raw: dict[str, Any], user_id: int) -> dict[str, Any]:
    base = _default_profile(user_id)
    merged = {**base, **{k: v for k, v in raw.items() if k in base or k == "daily_usage"}}
    merged["user_id"] = int(user_id)
    usage = raw.get("daily_usage") if isinstance(raw.get("daily_usage"), dict) else {}
    du = _empty_daily_usage()
    for key in ("date", "smart_chat", "max_chat", "images", "reminders"):
        if key in usage:
            du[key] = usage[key]
    try:
        du["smart_chat"] = int(du.get("smart_chat") or 0)
        du["max_chat"] = int(du.get("max_chat") or 0)
        du["images"] = int(du.get("images") or 0)
        du["reminders"] = int(du.get("reminders") or 0)
    except (TypeError, ValueError):
        du = _empty_daily_usage()
    merged["daily_usage"] = du
    refs = raw.get("referrals")
    if isinstance(refs, list):
        out_refs: list[int] = []
        for x in refs:
            try:
                out_refs.append(int(x))
            except (TypeError, ValueError):
                continue
        merged["referrals"] = out_refs
    rb = raw.get("referred_by")
    if rb is not None:
        try:
            merged["referred_by"] = int(rb)
        except (TypeError, ValueError):
            merged["referred_by"] = None
    merged["is_vip"] = bool(raw.get("is_vip"))
    merged["obsidian_unlocked"] = bool(raw.get("obsidian_unlocked"))
    merged["debug_tools_enabled"] = bool(raw.get("debug_tools_enabled"))
    merged["ref_link_created"] = bool(raw.get("ref_link_created"))
    tos_at = raw.get("tos_accepted_at")
    if tos_at is None or tos_at == "":
        merged["tos_accepted_at"] = None
    else:
        merged["tos_accepted_at"] = str(tos_at)
    merged["tos_version"] = str(raw.get("tos_version") or "").strip()
    return merged


def _load_file_profiles() -> dict[str, dict[str, Any]]:
    if not USER_PROFILES_FILE.is_file():
        return {}
    try:
        data = json.loads(USER_PROFILES_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    profiles = data.get("profiles") if "profiles" in data else data
    if not isinstance(profiles, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in profiles.items():
        if not isinstance(val, dict):
            continue
        try:
            uid = int(key)
        except (TypeError, ValueError):
            uid = int(val.get("user_id") or 0)
        if uid <= 0:
            continue
        out[str(uid)] = _normalize_profile(val, uid)
    return out


def _save_file_profiles(profiles: dict[str, dict[str, Any]]) -> None:
    USER_PROFILES_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {"profiles": {k: profiles[k] for k in sorted(profiles, key=int)}}
    USER_PROFILES_FILE.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _use_postgres(backend: str | None) -> bool:
    if backend == "file":
        return False
    if backend == "postgres":
        return True
    try:
        from infrastructure.postgres_db import postgres_enabled

        return postgres_enabled()
    except Exception:
        return False


def _row_to_profile(row: Any) -> dict[str, Any]:
    uid = int(row[0])
    tos_at = row[9] if len(row) > 11 else None
    tos_ver = row[10] if len(row) > 11 else ""
    created = row[11] if len(row) > 11 else row[9]
    if hasattr(tos_at, "isoformat"):
        tos_at = tos_at.isoformat()
    raw = {
        "user_id": uid,
        "username": row[1] or "",
        "is_vip": bool(row[2]),
        "obsidian_unlocked": bool(row[3]),
        "debug_tools_enabled": bool(row[4]),
        "ref_link_created": bool(row[5]),
        "referred_by": row[6],
        "referrals": row[7] if isinstance(row[7], list) else [],
        "daily_usage": row[8] if isinstance(row[8], dict) else {},
        "tos_accepted_at": tos_at,
        "tos_version": tos_ver or "",
        "created_at": str(created or ""),
    }
    return _normalize_profile(raw, uid)


class UserProfilesStore:
    def __init__(self, redis_url: str | None = None, *, backend: str | None = None):
        self._backend = "postgres" if _use_postgres(backend) else "file"
        self._redis_url = (redis_url or os.getenv("REDIS_URL") or "").strip() or None
        self._redis: Any = None
        self._mem: dict[str, dict[str, Any]] = {} if self._backend == "postgres" else _load_file_profiles()

    def _redis_client(self):
        if self._redis is not None:
            return self._redis
        if not self._redis_url:
            return None
        import redis

        self._redis = redis.from_url(self._redis_url, decode_responses=True)
        return self._redis

    def _sync_redis(self) -> None:
        if self._backend == "postgres":
            return
        client = self._redis_client()
        if client is None:
            return
        try:
            client.set(
                REDIS_PROFILES_KEY,
                json.dumps({"profiles": self._mem}, ensure_ascii=False),
            )
        except Exception:
            pass

    def _hydrate_from_redis_if_empty(self) -> None:
        if self._backend == "postgres" or self._mem:
            return
        client = self._redis_client()
        if client is None:
            return
        try:
            raw = client.get(REDIS_PROFILES_KEY)
            if not raw:
                return
            data = json.loads(raw)
            profiles = data.get("profiles") if isinstance(data, dict) else None
            if not isinstance(profiles, dict):
                return
            for key, val in profiles.items():
                if isinstance(val, dict):
                    try:
                        uid = int(key)
                    except (TypeError, ValueError):
                        continue
                    self._mem[str(uid)] = _normalize_profile(val, uid)
        except Exception:
            pass

    def all_profiles(self) -> dict[str, dict[str, Any]]:
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(is_admin=True) as cur:
                cur.execute(
                    """
                    SELECT user_id, username, is_vip, obsidian_unlocked, debug_tools_enabled,
                           ref_link_created, referred_by, referrals, daily_usage,
                           tos_accepted_at, tos_version, created_at
                    FROM user_profiles
                    """
                )
                rows = cur.fetchall()
            return {str(int(r[0])): _row_to_profile(r) for r in rows}
        self._hydrate_from_redis_if_empty()
        return dict(self._mem)

    def get(self, user_id: int) -> dict[str, Any] | None:
        uid = int(user_id)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    SELECT user_id, username, is_vip, obsidian_unlocked, debug_tools_enabled,
                           ref_link_created, referred_by, referrals, daily_usage,
                           tos_accepted_at, tos_version, created_at
                    FROM user_profiles WHERE user_id = %s
                    """,
                    (uid,),
                )
                row = cur.fetchone()
            return _row_to_profile(row) if row else None
        self._hydrate_from_redis_if_empty()
        return self._mem.get(str(uid))

    def put(self, profile: dict[str, Any]) -> dict[str, Any]:
        uid = int(profile["user_id"])
        normalized = _normalize_profile(profile, uid)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(
                    """
                    INSERT INTO user_profiles (
                      user_id, username, is_vip, obsidian_unlocked, debug_tools_enabled,
                      ref_link_created, referred_by, referrals, daily_usage,
                      tos_accepted_at, tos_version, created_at, updated_at
                    ) VALUES (
                      %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                      %s::timestamptz, %s,
                      COALESCE(%s::timestamptz, NOW()), NOW()
                    )
                    ON CONFLICT (user_id) DO UPDATE SET
                      username = EXCLUDED.username,
                      is_vip = EXCLUDED.is_vip,
                      obsidian_unlocked = EXCLUDED.obsidian_unlocked,
                      debug_tools_enabled = EXCLUDED.debug_tools_enabled,
                      ref_link_created = EXCLUDED.ref_link_created,
                      referred_by = EXCLUDED.referred_by,
                      referrals = EXCLUDED.referrals,
                      daily_usage = EXCLUDED.daily_usage,
                      tos_accepted_at = EXCLUDED.tos_accepted_at,
                      tos_version = EXCLUDED.tos_version,
                      updated_at = NOW()
                    """,
                    (
                        uid,
                        normalized.get("username") or "",
                        bool(normalized.get("is_vip")),
                        bool(normalized.get("obsidian_unlocked")),
                        bool(normalized.get("debug_tools_enabled")),
                        bool(normalized.get("ref_link_created")),
                        normalized.get("referred_by"),
                        json.dumps(list(normalized.get("referrals") or []), ensure_ascii=False),
                        json.dumps(normalized.get("daily_usage") or {}, ensure_ascii=False),
                        normalized.get("tos_accepted_at") or None,
                        normalized.get("tos_version") or "",
                        normalized.get("created_at") or None,
                    ),
                )
            return normalized
        self._hydrate_from_redis_if_empty()
        self._mem[str(uid)] = normalized
        _save_file_profiles(self._mem)
        self._sync_redis()
        return normalized


_default_store: UserProfilesStore | None = None


def get_profile_store() -> UserProfilesStore:
    global _default_store
    if _default_store is None:
        _default_store = UserProfilesStore()
    return _default_store


def reset_profile_store(store: UserProfilesStore | None = None) -> None:
    global _default_store
    _default_store = store


def _roll_daily_usage(profile: dict[str, Any]) -> None:
    usage = profile.setdefault("daily_usage", _empty_daily_usage())
    if not isinstance(usage, dict):
        profile["daily_usage"] = _empty_daily_usage()
        return
    today = _today_msk()
    if str(usage.get("date") or "") != today:
        profile["daily_usage"] = _empty_daily_usage()


def get_or_create_profile(user_id: int, username: str = "") -> dict[str, Any]:
    uid = int(user_id)
    store = get_profile_store()
    existing = store.get(uid)
    if existing is not None:
        if username and not (existing.get("username") or "").strip():
            existing["username"] = username.strip()
        _roll_daily_usage(existing)
        return store.put(existing)
    profile = _default_profile(uid, username)
    return store.put(profile)


def _referral_would_cycle(new_user_id: int, referrer_id: int) -> bool:
    store = get_profile_store()
    seen: set[int] = set()
    cursor: int | None = int(referrer_id)
    while cursor is not None and cursor not in seen:
        if cursor == int(new_user_id):
            return True
        seen.add(cursor)
        prof = store.get(cursor)
        if not prof:
            break
        rb = prof.get("referred_by")
        if rb is None:
            break
        try:
            cursor = int(rb)
        except (TypeError, ValueError):
            break
    return False


def apply_referral(new_user_id: int, referrer_id: int) -> bool:
    new_uid = int(new_user_id)
    ref_uid = int(referrer_id)
    if new_uid <= 0 or ref_uid <= 0 or new_uid == ref_uid:
        return False
    if _referral_would_cycle(new_uid, ref_uid):
        return False
    store = get_profile_store()
    new_prof = get_or_create_profile(new_uid)
    if new_prof.get("referred_by") is not None:
        return False
    ref_prof = get_or_create_profile(ref_uid)
    referrals = list(ref_prof.get("referrals") or [])
    if new_uid in referrals:
        new_prof["referred_by"] = ref_uid
        store.put(new_prof)
        return True
    referrals.append(new_uid)
    ref_prof["referrals"] = referrals
    new_prof["referred_by"] = ref_uid
    store.put(ref_prof)
    store.put(new_prof)
    return True


def has_accepted_tos(user_id: int, *, version: str | None = None) -> bool:
    from config import tos_required, tos_version

    if not tos_required():
        return True
    need = (version if version is not None else tos_version()).strip()
    prof = get_or_create_profile(int(user_id))
    accepted_at = prof.get("tos_accepted_at")
    if not accepted_at:
        return False
    return str(prof.get("tos_version") or "").strip() == need


def accept_tos(user_id: int, version: str | None = None) -> dict[str, Any]:
    from config import tos_version

    ver = (version if version is not None else tos_version()).strip() or tos_version()
    store = get_profile_store()
    prof = get_or_create_profile(int(user_id))
    now = datetime.now(_MSK).isoformat()
    prof["tos_accepted_at"] = now
    prof["tos_version"] = ver
    return store.put(prof)


def _base_limits() -> dict[str, int]:
    return {
        "smart_chat": paywall_limit_smart(),
        "max_chat": paywall_limit_max(),
        "images": paywall_limit_images(),
        "reminders": paywall_limit_reminders(),
    }


def _referral_bonus() -> dict[str, int]:
    return {
        "smart_chat": paywall_ref_bonus_smart(),
        "max_chat": paywall_ref_bonus_max(),
        "images": paywall_ref_bonus_images(),
        "reminders": 0,
    }


def effective_limits(profile: dict[str, Any]) -> dict[str, int | None]:
    if not paywall_enabled() or profile.get("is_vip"):
        return {k: None for k in _base_limits()}
    bonus_count = len(profile.get("referrals") or [])
    bonus = _referral_bonus()
    base = _base_limits()
    out: dict[str, int | None] = {}
    for kind, b in base.items():
        extra = bonus.get(kind, 0) * bonus_count
        out[kind] = int(b) + int(extra)
    return out


def _usage_value(profile: dict[str, Any], kind: str) -> int:
    usage = profile.get("daily_usage") or {}
    try:
        return int(usage.get(kind) or 0)
    except (TypeError, ValueError):
        return 0


def check_quota(user_id: int, kind: str) -> tuple[bool, str | None]:
    if kind not in _QUOTA_KINDS:
        return False, f"unknown quota kind: {kind}"
    prof = get_or_create_profile(int(user_id))
    limits = effective_limits(prof)
    limit = limits.get(kind)
    if limit is None:
        return True, None
    used = _usage_value(prof, kind)
    if used + 1 <= int(limit):
        return True, None
    labels = {
        "smart_chat": "Умный чат",
        "max_chat": "MAX-чат",
        "images": "Генерация картинок",
        "reminders": "Напоминания и таймеры",
    }
    label = labels.get(kind, kind)
    return False, (
        f"Дневной лимит «{label}» исчерпан ({used}/{limit}). "
        "Откройте Профиль → Оплатить подписку или пригласите друзей в партнёрке."
    )


def consume_quota(user_id: int, kind: str, amount: int = 1) -> None:
    if kind not in _QUOTA_KINDS:
        return
    amt = max(0, int(amount))
    if amt == 0:
        return
    prof = get_or_create_profile(int(user_id))
    limits = effective_limits(prof)
    if limits.get(kind) is None:
        return
    usage = prof.setdefault("daily_usage", _empty_daily_usage())
    _roll_daily_usage(prof)
    usage = prof["daily_usage"]
    try:
        usage[kind] = int(usage.get(kind) or 0) + amt
    except (TypeError, ValueError):
        usage[kind] = amt
    get_profile_store().put(prof)


def redeem_code(user_id: int, code: str) -> tuple[bool, str]:
    uid = int(user_id)
    attempt = (code or "").strip()
    if not attempt:
        return False, "Пришлите промокод или лицензию одним сообщением."
    prof = get_or_create_profile(uid)
    vip_code = paywall_admin_code()
    obs_code = obsidian_admin_code()
    messages: list[str] = []
    changed = False
    if vip_code and attempt == vip_code:
        if not prof.get("is_vip"):
            prof["is_vip"] = True
            changed = True
        messages.append("Adamat VIP активирован: безлимитный доступ ко всем режимам.")
    elif obs_code and attempt == obs_code:
        if not prof.get("obsidian_unlocked"):
            prof["obsidian_unlocked"] = True
            changed = True
        from domain.auth import get_authorized_store

        get_authorized_store().authorize(uid)
        messages.append("Режим заметок открыт. В личном кабинете доступен подробный статус работы.")
    else:
        return False, "Промокод не распознан. Проверьте код или оформите подписку в Профиле."
    if changed or messages:
        get_profile_store().put(prof)
    return True, " ".join(messages) if messages else "Эта лицензия уже была активирована ранее."


def toggle_debug_tools(user_id: int) -> tuple[bool, bool]:
    prof = get_or_create_profile(int(user_id))
    if not (prof.get("obsidian_unlocked") or prof.get("is_vip")):
        current = bool(prof.get("debug_tools_enabled"))
        return False, current
    prof["debug_tools_enabled"] = not bool(prof.get("debug_tools_enabled"))
    get_profile_store().put(prof)
    return True, bool(prof["debug_tools_enabled"])


def tariff_label(profile: dict[str, Any], *, short: bool = False) -> str:
    if not paywall_enabled():
        return "OPEN" if short else "Adamat Open"
    if profile.get("is_vip"):
        return "VIP" if short else "Adamat VIP Безлимит"
    return "FREE" if short else "Adamat Free"


def remaining_quotas(profile: dict[str, Any]) -> dict[str, dict[str, int | None]]:
    """Return {kind: {used, limit, left}} where limit/left are None for unlimited."""
    _roll_daily_usage(profile)
    limits = effective_limits(profile)
    usage = profile.get("daily_usage") or {}
    out: dict[str, dict[str, int | None]] = {}
    for kind in ("smart_chat", "max_chat", "images", "reminders"):
        used = _usage_value(profile, kind)
        limit = limits.get(kind)
        if limit is None:
            out[kind] = {"used": used, "limit": None, "left": None}
        else:
            lim = int(limit)
            out[kind] = {"used": used, "limit": lim, "left": max(0, lim - used)}
    return out


def format_quota_badge(profile: dict[str, Any], kind: str) -> str:
    q = remaining_quotas(profile).get(kind) or {}
    limit = q.get("limit")
    left = q.get("left")
    if limit is None:
        return "∞"
    return f"{left}/{limit}"


def format_limits_compact(profile: dict[str, Any]) -> str:
    if not paywall_enabled() or profile.get("is_vip"):
        return "∞"
    s = format_quota_badge(profile, "smart_chat")
    m = format_quota_badge(profile, "max_chat")
    i = format_quota_badge(profile, "images")
    return f"{s}·{m}·{i}"


def ensure_ref_link_created(user_id: int) -> dict[str, Any]:
    prof = get_or_create_profile(int(user_id))
    if not prof.get("ref_link_created"):
        prof["ref_link_created"] = True
        get_profile_store().put(prof)
    return prof


def referral_link(user_id: int, bot_username: str) -> str:
    uname = (bot_username or "BOT").lstrip("@").strip() or "BOT"
    return f"https://t.me/{uname}?start=ref_{int(user_id)}"


def quota_exhausted_message(kind: str) -> str:
    labels = {
        "smart_chat": "Умный чат",
        "max_chat": "Режим MAX",
        "images": "Генерация арта",
        "reminders": "Напоминания",
    }
    label = labels.get(kind, kind)
    return (
        f"Дневной лимит «{label}» на тарифе Free исчерпан.\n"
        "Оформите Adamat PRO / VIP — или пригласите друзей через партнёрскую программу."
    )