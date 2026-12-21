from __future__ import annotations

import json
import math
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from config import (
    obsidian_admin_code,
    paywall_unlimited_code,
    paywall_vip_code,
    paywall_enabled,
    paywall_free_5h_resets_per_day,
    paywall_limit_images,
    paywall_limit_max,
    paywall_limit_reminders,
    paywall_limit_smart,
    paywall_limit_videos,
    paywall_max_mult,
    paywall_month_day_factor,
    paywall_ref_bonus_images,
    paywall_ref_bonus_max,
    paywall_ref_bonus_smart,
    paywall_vip_mult,
    paywall_window_hours,
    product_short_name,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
USER_PROFILES_FILE = PROJECT_ROOT / "data" / "user_profiles.json"
REDIS_PROFILES_KEY = "bot:user_profiles"

_QUOTA_KINDS = frozenset({"smart_chat", "max_chat", "images", "videos", "reminders"})
_MSK = ZoneInfo("Europe/Moscow")
_LEDGER_MAX = 40
_ACCRUAL_MAX = 50
_PAYOUT_MAX = 30
_GIFT_MAX = 30
_USER_LOCKS: dict[int, threading.RLock] = {}
_USER_LOCKS_GUARD = threading.Lock()


def user_lock(user_id: int) -> threading.RLock:
    uid = int(user_id)
    with _USER_LOCKS_GUARD:
        lock = _USER_LOCKS.get(uid)
        if lock is None:
            lock = threading.RLock()
            _USER_LOCKS[uid] = lock
        return lock


def _max_active(profile: dict[str, Any]) -> bool:
    until = _parse_iso(profile.get("max_until"))
    return until is not None and until > _now_msk()


def _today_msk() -> str:
    return datetime.now(_MSK).date().isoformat()


def _month_msk() -> str:
    return datetime.now(_MSK).strftime("%Y-%m")


def _now_msk() -> datetime:
    return datetime.now(_MSK)


def _parse_iso(raw: Any) -> datetime | None:
    if raw is None or raw == "":
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=_MSK)
        return dt.astimezone(_MSK)
    except ValueError:
        return None


def _empty_kind_counts() -> dict[str, int]:
    return {"smart_chat": 0, "max_chat": 0, "images": 0, "reminders": 0}


def _empty_daily_usage() -> dict[str, Any]:
    return {"date": _today_msk(), **_empty_kind_counts()}


def _empty_monthly_usage() -> dict[str, Any]:
    return {"month": _month_msk(), **_empty_kind_counts()}


def _empty_window_5h() -> dict[str, Any]:
    return {"started_at": _now_msk().isoformat(), **_empty_kind_counts()}


def _empty_quota_state() -> dict[str, Any]:
    return {
        "monthly_usage": _empty_monthly_usage(),
        "window_5h": _empty_window_5h(),
        "purchased_packs": _empty_kind_counts(),
        "bonus_pool": _empty_kind_counts(),
        "free_5h_reset_date": "",
        "upsell_state": {},
        "unlimited_access": False,
    }


def _empty_partner_state() -> dict[str, Any]:
    return {
        "balance_rub": 0.0,
        "one_time_boost_awarded_for": [],
        "trial_users": [],
        "paid_users": [],
        "payout_method": "",
        "payout_details": "",
        "accruals": [],
        "payouts": [],
        "shop_ledger": [],
        "gift_codes": [],
        "pending_topup": None,
    }


def _default_profile(user_id: int, username: str = "") -> dict[str, Any]:
    now = _now_msk().isoformat()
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
        "balance_rub": 0,
        "vip_until": None,
        "max_until": None,
        "quota_state": _empty_quota_state(),
        "partner_state": _empty_partner_state(),
    }


def _as_int_map(raw: Any, *, keys: tuple[str, ...] | None = None) -> dict[str, int]:
    base = _empty_kind_counts()
    if not isinstance(raw, dict):
        return base
    for key in keys or tuple(base.keys()):
        try:
            base[key] = max(0, int(raw.get(key) or 0))
        except (TypeError, ValueError):
            base[key] = 0
    return base


def _normalize_quota_state(raw: Any) -> dict[str, Any]:
    base = _empty_quota_state()
    src = raw if isinstance(raw, dict) else {}
    monthly = src.get("monthly_usage") if isinstance(src.get("monthly_usage"), dict) else {}
    window = src.get("window_5h") if isinstance(src.get("window_5h"), dict) else {}
    base["monthly_usage"] = {
        "month": str(monthly.get("month") or _month_msk()),
        **_as_int_map(monthly),
    }
    started = str(window.get("started_at") or "").strip() or _now_msk().isoformat()
    base["window_5h"] = {"started_at": started, **_as_int_map(window)}
    base["purchased_packs"] = _as_int_map(src.get("purchased_packs"))
    base["bonus_pool"] = _as_int_map(src.get("bonus_pool"))
    base["free_5h_reset_date"] = str(src.get("free_5h_reset_date") or "").strip()
    upsell = src.get("upsell_state")
    base["upsell_state"] = dict(upsell) if isinstance(upsell, dict) else {}
    base["unlimited_access"] = bool(src.get("unlimited_access"))
    return base


def profile_has_unlimited(profile: dict[str, Any]) -> bool:
    qs = profile.get("quota_state") if isinstance(profile.get("quota_state"), dict) else {}
    return bool(qs.get("unlimited_access"))


def grant_unlimited_access(profile: dict[str, Any]) -> None:
    qs = profile.setdefault("quota_state", _empty_quota_state())
    qs["unlimited_access"] = True


def _normalize_partner_state(raw: Any) -> dict[str, Any]:
    base = _empty_partner_state()
    src = raw if isinstance(raw, dict) else {}
    try:
        base["balance_rub"] = float(src.get("balance_rub") or 0)
    except (TypeError, ValueError):
        base["balance_rub"] = 0.0
    for key in ("one_time_boost_awarded_for", "trial_users", "paid_users"):
        vals = src.get(key)
        out: list[int] = []
        if isinstance(vals, list):
            for x in vals:
                try:
                    out.append(int(x))
                except (TypeError, ValueError):
                    continue
        base[key] = out
    base["payout_method"] = str(src.get("payout_method") or "").strip()
    base["payout_details"] = str(src.get("payout_details") or "").strip()
    for key in ("accruals", "payouts", "shop_ledger", "gift_codes"):
        vals = src.get(key)
        base[key] = list(vals) if isinstance(vals, list) else []
    pending = src.get("pending_topup")
    base["pending_topup"] = dict(pending) if isinstance(pending, dict) else None
    return base


def _normalize_profile(raw: dict[str, Any], user_id: int) -> dict[str, Any]:
    base = _default_profile(user_id)
    known = set(base.keys()) | {"daily_usage", "quota_state", "partner_state"}
    merged = {**base, **{k: v for k, v in raw.items() if k in known}}
    merged["user_id"] = int(user_id)
    usage = raw.get("daily_usage") if isinstance(raw.get("daily_usage"), dict) else {}
    du = _empty_daily_usage()
    for key in ("date", *_QUOTA_KINDS):
        if key in usage:
            du[key] = usage[key]
    try:
        for k in _QUOTA_KINDS:
            du[k] = int(du.get(k) or 0)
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
    merged["tos_accepted_at"] = None if tos_at in (None, "") else str(tos_at)
    merged["tos_version"] = str(raw.get("tos_version") or "").strip()
    try:
        merged["balance_rub"] = max(0, int(raw.get("balance_rub") or 0))
    except (TypeError, ValueError):
        merged["balance_rub"] = 0
    vip_until = raw.get("vip_until")
    merged["vip_until"] = None if vip_until in (None, "") else str(vip_until)
    max_until = raw.get("max_until")
    merged["max_until"] = None if max_until in (None, "") else str(max_until)
    qs = raw.get("quota_state")
    if not isinstance(qs, dict):
        qs = {}
        if isinstance(raw.get("monthly_usage"), dict):
            qs["monthly_usage"] = raw["monthly_usage"]
        if isinstance(raw.get("window_5h"), dict):
            qs["window_5h"] = raw["window_5h"]
        if isinstance(raw.get("purchased_bonus"), dict):
            qs["purchased_packs"] = raw["purchased_bonus"]
        if isinstance(raw.get("bonus_pool"), dict):
            qs["bonus_pool"] = raw["bonus_pool"]
    merged["quota_state"] = _normalize_quota_state(qs)
    merged["partner_state"] = _normalize_partner_state(raw.get("partner_state"))
    _sync_vip_flag(merged)
    return merged


def _sync_vip_flag(profile: dict[str, Any]) -> None:
    until = _parse_iso(profile.get("vip_until"))
    active = until is not None and until > _now_msk()
    if active:
        profile["is_vip"] = True
    elif profile.get("vip_until"):
        profile["is_vip"] = False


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
    balance = 0
    vip_until = None
    max_until = None
    quota_state: Any = {}
    partner_state: Any = {}
    if len(row) > 12:
        balance = row[12]
        vip_until = row[13] if len(row) > 13 else None
        max_until = row[14] if len(row) > 14 else None
        quota_state = row[15] if len(row) > 15 else {}
        partner_state = row[16] if len(row) > 16 else {}
    if hasattr(vip_until, "isoformat"):
        vip_until = vip_until.isoformat()
    if hasattr(max_until, "isoformat"):
        max_until = max_until.isoformat()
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
        "balance_rub": balance,
        "vip_until": vip_until,
        "max_until": max_until,
        "quota_state": quota_state if isinstance(quota_state, dict) else {},
        "partner_state": partner_state if isinstance(partner_state, dict) else {},
    }
    return _normalize_profile(raw, uid)


_PROFILE_SELECT = """
    SELECT user_id, username, is_vip, obsidian_unlocked, debug_tools_enabled,
           ref_link_created, referred_by, referrals, daily_usage,
           tos_accepted_at, tos_version, created_at,
           balance_rub, vip_until, max_until, quota_state, partner_state
    FROM user_profiles
"""


class UserProfilesStore:
    def __init__(self, redis_url: str | None = None, *, backend: str | None = None):
        self._backend = "postgres" if _use_postgres(backend) else "file"
        if redis_url is None and backend == "file":
            self._redis_url = None
        else:
            self._redis_url = (redis_url if redis_url is not None else os.getenv("REDIS_URL") or "").strip() or None
        self._redis: Any = None
        self._mem: dict[str, dict[str, Any]] = {} if self._backend == "postgres" else _load_file_profiles()

    def _redis_client(self):
        if self._redis is not None:
            return self._redis
        if not self._redis_url:
            return None
        try:
            import redis
        except ImportError:
            return None
        try:
            self._redis = redis.from_url(self._redis_url, decode_responses=True)
        except Exception:
            return None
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
                cur.execute(_PROFILE_SELECT)
                rows = cur.fetchall()
            return {str(int(r[0])): _row_to_profile(r) for r in rows}
        self._hydrate_from_redis_if_empty()
        return dict(self._mem)

    def get(self, user_id: int) -> dict[str, Any] | None:
        uid = int(user_id)
        if self._backend == "postgres":
            from infrastructure.postgres_db import db_cursor

            with db_cursor(user_id=uid) as cur:
                cur.execute(_PROFILE_SELECT + " WHERE user_id = %s", (uid,))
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
                      tos_accepted_at, tos_version, created_at, updated_at,
                      balance_rub, vip_until, max_until, quota_state, partner_state
                    ) VALUES (
                      %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb,
                      %s::timestamptz, %s,
                      COALESCE(%s::timestamptz, NOW()), NOW(),
                      %s, %s::timestamptz, %s::timestamptz, %s::jsonb, %s::jsonb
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
                      balance_rub = EXCLUDED.balance_rub,
                      vip_until = EXCLUDED.vip_until,
                      max_until = EXCLUDED.max_until,
                      quota_state = EXCLUDED.quota_state,
                      partner_state = EXCLUDED.partner_state,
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
                        int(normalized.get("balance_rub") or 0),
                        normalized.get("vip_until") or None,
                        normalized.get("max_until") or None,
                        json.dumps(normalized.get("quota_state") or {}, ensure_ascii=False),
                        json.dumps(normalized.get("partner_state") or {}, ensure_ascii=False),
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


def _roll_quota_windows(profile: dict[str, Any]) -> None:
    qs = profile.setdefault("quota_state", _empty_quota_state())
    if not isinstance(qs, dict):
        profile["quota_state"] = _empty_quota_state()
        qs = profile["quota_state"]
    monthly = qs.setdefault("monthly_usage", _empty_monthly_usage())
    if not isinstance(monthly, dict) or str(monthly.get("month") or "") != _month_msk():
        qs["monthly_usage"] = _empty_monthly_usage()
    window = qs.setdefault("window_5h", _empty_window_5h())
    if not isinstance(window, dict):
        qs["window_5h"] = _empty_window_5h()
        return
    started = _parse_iso(window.get("started_at"))
    hours = paywall_window_hours()
    if started is None or (_now_msk() - started) >= timedelta(hours=hours):
        qs["window_5h"] = _empty_window_5h()


def get_or_create_profile(user_id: int, username: str = "") -> dict[str, Any]:
    uid = int(user_id)
    store = get_profile_store()
    existing = store.get(uid)
    if existing is not None:
        if username and not (existing.get("username") or "").strip():
            existing["username"] = username.strip()
        _roll_daily_usage(existing)
        _roll_quota_windows(existing)
        _sync_vip_flag(existing)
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
    now = _now_msk().isoformat()
    prof["tos_accepted_at"] = now
    prof["tos_version"] = ver
    return store.put(prof)


def _base_limits() -> dict[str, int]:
    return {
        "smart_chat": paywall_limit_smart(),
        "max_chat": paywall_limit_max(),
        "images": paywall_limit_images(),
        "videos": paywall_limit_videos(),
        "reminders": paywall_limit_reminders(),
    }


def subscription_mult(profile: dict[str, Any]) -> int:
    if not paywall_enabled():
        return 0
    if profile_has_unlimited(profile):
        return 0
    now = _now_msk()
    max_until = _parse_iso(profile.get("max_until"))
    vip_until = _parse_iso(profile.get("vip_until"))
    if max_until and max_until > now:
        return paywall_max_mult()
    if (vip_until and vip_until > now) or bool(profile.get("is_vip")):
        return paywall_vip_mult()
    return 1


def _purchased_packs(profile: dict[str, Any]) -> dict[str, int]:
    qs = profile.get("quota_state") if isinstance(profile.get("quota_state"), dict) else {}
    return _as_int_map(qs.get("purchased_packs"))


def _bonus_pool(profile: dict[str, Any]) -> dict[str, int]:
    qs = profile.get("quota_state") if isinstance(profile.get("quota_state"), dict) else {}
    return _as_int_map(qs.get("bonus_pool"))


def day_limits(profile: dict[str, Any]) -> dict[str, int | None]:
    if not paywall_enabled():
        return {k: None for k in _base_limits()}
    if profile_has_unlimited(profile):
        return {k: None for k in _base_limits()}
    mult = subscription_mult(profile)
    if mult <= 0:
        return {k: None for k in _base_limits()}
    packs = _purchased_packs(profile)
    base = _base_limits()
    return {k: int(base[k]) * int(mult) + int(packs.get(k) or 0) for k in base}


def window_5h_limits(profile: dict[str, Any]) -> dict[str, int | None]:
    day = day_limits(profile)
    out: dict[str, int | None] = {}
    for kind, lim in day.items():
        if lim is None:
            out[kind] = None
        else:
            out[kind] = max(1, int(math.ceil(int(lim) / float(paywall_window_hours()))))
    return out


def month_limits(profile: dict[str, Any]) -> dict[str, int | None]:
    day = day_limits(profile)
    factor = paywall_month_day_factor()
    out: dict[str, int | None] = {}
    for kind, lim in day.items():
        out[kind] = None if lim is None else int(lim) * int(factor)
    return out


def effective_limits(profile: dict[str, Any]) -> dict[str, int | None]:
    return day_limits(profile)


def _usage_value(bucket: dict[str, Any] | None, kind: str) -> int:
    if not isinstance(bucket, dict):
        return 0
    try:
        return int(bucket.get(kind) or 0)
    except (TypeError, ValueError):
        return 0


def layered_remaining(profile: dict[str, Any], kind: str) -> dict[str, Any]:
    _roll_daily_usage(profile)
    _roll_quota_windows(profile)
    day_lim = day_limits(profile).get(kind)
    win_lim = window_5h_limits(profile).get(kind)
    mon_lim = month_limits(profile).get(kind)
    qs = profile.get("quota_state") if isinstance(profile.get("quota_state"), dict) else {}
    day_used = _usage_value(profile.get("daily_usage"), kind)
    win_used = _usage_value(qs.get("window_5h") if isinstance(qs.get("window_5h"), dict) else {}, kind)
    mon_used = _usage_value(qs.get("monthly_usage") if isinstance(qs.get("monthly_usage"), dict) else {}, kind)
    bonus = int(_bonus_pool(profile).get(kind) or 0)

    def _left(limit: int | None, used: int) -> int | None:
        if limit is None:
            return None
        return max(0, int(limit) - int(used))

    return {
        "day": {"used": day_used, "limit": day_lim, "left": _left(day_lim, day_used)},
        "window_5h": {"used": win_used, "limit": win_lim, "left": _left(win_lim, win_used)},
        "month": {"used": mon_used, "limit": mon_lim, "left": _left(mon_lim, mon_used)},
        "bonus_pool": bonus,
    }


def check_quota(user_id: int, kind: str) -> tuple[bool, str | None]:
    if kind not in _QUOTA_KINDS:
        return False, f"unknown quota kind: {kind}"
    with user_lock(int(user_id)):
        prof = get_or_create_profile(int(user_id))
        if not paywall_enabled():
            return True, None
        if profile_has_unlimited(prof):
            return True, None
        rem = layered_remaining(prof, kind)
        labels = {
            "smart_chat": "Умный чат",
            "max_chat": "MAX-чат",
            "images": "Генерация картинок",
            "videos": "Генерация видео",
            "reminders": "Напоминания и таймеры",
        }
        label = labels.get(kind, kind)
        win = rem["window_5h"]
        day = rem["day"]
        mon = rem["month"]
        bonus = int(rem.get("bonus_pool") or 0)

        day_ok = day["limit"] is None or int(day["left"] or 0) > 0
        mon_ok = mon["limit"] is None or int(mon["left"] or 0) > 0
        win_ok = win["limit"] is None or int(win["left"] or 0) > 0
        if day_ok and mon_ok and win_ok:
            return True, None
        if bonus > 0:
            # One-off / referral bonus tokens are spendable even when window_5h is full.
            return True, None
        if not win_ok:
            return False, (
                f"Лимит «{label}» на {paywall_window_hours()} ч исчерпан "
                f"({win['used']}/{win['limit']}). "
                "Сбросьте окно 5ч или подождите. Профиль → Сбросить лимит 5ч / Магазин."
            )
        if not day_ok:
            return False, (
                f"Дневной лимит «{label}» исчерпан ({day['used']}/{day['limit']}). "
                "Профиль → Магазин / Баланс."
            )
        return False, (
            f"Месячный лимит «{label}» исчерпан ({mon['used']}/{mon['limit']}). "
            "Профиль → Магазин / подписка VIP×5 или MAX×20."
        )


def consume_quota(user_id: int, kind: str, amount: int = 1) -> None:
    if kind not in _QUOTA_KINDS:
        return
    amt = max(0, int(amount))
    if amt == 0:
        return
    with user_lock(int(user_id)):
        prof = get_or_create_profile(int(user_id))
        if not paywall_enabled() or profile_has_unlimited(prof):
            return
        rem = layered_remaining(prof, kind)
        qs = prof.setdefault("quota_state", _empty_quota_state())
        day = rem["day"]
        mon = rem["month"]
        win = rem["window_5h"]
        use_bonus = False
        if day["limit"] is not None and int(day["left"] or 0) <= 0:
            use_bonus = True
        if mon["limit"] is not None and int(mon["left"] or 0) <= 0:
            use_bonus = True
        if win["limit"] is not None and int(win["left"] or 0) <= 0:
            use_bonus = True
        if use_bonus:
            pool = qs.setdefault("bonus_pool", _empty_kind_counts())
            left = int(pool.get(kind) or 0)
            if left < amt:
                return
            pool[kind] = left - amt
            # Bonus tokens do not consume the 5h burst window.
        else:
            usage = prof.setdefault("daily_usage", _empty_daily_usage())
            usage[kind] = int(usage.get(kind) or 0) + amt
            monthly = qs.setdefault("monthly_usage", _empty_monthly_usage())
            monthly[kind] = int(monthly.get(kind) or 0) + amt
            window = qs.setdefault("window_5h", _empty_window_5h())
            window[kind] = int(window.get(kind) or 0) + amt
        get_profile_store().put(prof)


def free_5h_reset_available(profile: dict[str, Any]) -> bool:
    if paywall_free_5h_resets_per_day() <= 0:
        return False
    qs = profile.get("quota_state") if isinstance(profile.get("quota_state"), dict) else {}
    return str(qs.get("free_5h_reset_date") or "") != _today_msk()


def reset_window_5h(user_id: int, *, paid: bool = False) -> tuple[bool, str]:
    prof = get_or_create_profile(int(user_id))
    qs = prof.setdefault("quota_state", _empty_quota_state())
    if paid:
        from domain.shop_catalog import price_for

        cost = price_for("reset_5h")
        bal = int(prof.get("balance_rub") or 0)
        if bal < cost:
            return False, f"Недостаточно баланса ({bal} ₽). Нужно {cost} ₽. Пополните баланс."
        # require some day/month leftover on any chat kind
        has_budget = False
        for kind in ("smart_chat", "max_chat", "images"):
            rem = layered_remaining(prof, kind)
            day_left = rem["day"]["left"]
            mon_left = rem["month"]["left"]
            bonus = int(rem.get("bonus_pool") or 0)
            if (day_left is None or day_left > 0 or bonus > 0) and (
                mon_left is None or mon_left > 0 or bonus > 0
            ):
                has_budget = True
                break
        if not has_budget:
            return False, "Дневной/месячный запас уже исчерпан — сброс 5ч бесполезен. Откройте Магазин."
        prof["balance_rub"] = bal - cost
        append_shop_ledger(prof, sku="reset_5h", amount=-cost, note="paid reset 5h")
    else:
        if not free_5h_reset_available(prof):
            return False, "Бесплатный сброс 5ч уже использован сегодня. Платный сброс — в Магазине."
        qs["free_5h_reset_date"] = _today_msk()
    qs["window_5h"] = _empty_window_5h()
    get_profile_store().put(prof)
    mode = "платный" if paid else "бесплатный"
    return True, f"Окно {paywall_window_hours()}ч сброшено ({mode})."


def extend_subscription(profile: dict[str, Any], *, which: str, days: int = 30) -> None:
    now = _now_msk()
    key = "vip_until" if which == "vip" else "max_until"
    current = _parse_iso(profile.get(key))
    base = current if current and current > now else now
    profile[key] = (base + timedelta(days=max(1, int(days)))).isoformat()
    if which == "vip":
        profile["is_vip"] = True


def add_bonus_pool(profile: dict[str, Any], deltas: dict[str, int]) -> None:
    qs = profile.setdefault("quota_state", _empty_quota_state())
    pool = qs.setdefault("bonus_pool", _empty_kind_counts())
    for kind, val in deltas.items():
        if kind not in _QUOTA_KINDS:
            continue
        try:
            pool[kind] = max(0, int(pool.get(kind) or 0) + int(val))
        except (TypeError, ValueError):
            continue


def add_purchased_packs(profile: dict[str, Any], deltas: dict[str, int]) -> None:
    qs = profile.setdefault("quota_state", _empty_quota_state())
    packs = qs.setdefault("purchased_packs", _empty_kind_counts())
    for kind, val in deltas.items():
        if kind not in _QUOTA_KINDS:
            continue
        try:
            packs[kind] = max(0, int(packs.get(kind) or 0) + int(val))
        except (TypeError, ValueError):
            continue


def append_shop_ledger(
    profile: dict[str, Any],
    *,
    sku: str,
    amount: int | float,
    note: str = "",
) -> None:
    ps = profile.setdefault("partner_state", _empty_partner_state())
    ledger = list(ps.get("shop_ledger") or [])
    ledger.insert(
        0,
        {
            "ts": _now_msk().isoformat(),
            "sku": sku,
            "amount": amount,
            "note": note,
            "balance_after": int(profile.get("balance_rub") or 0),
        },
    )
    ps["shop_ledger"] = ledger[:_LEDGER_MAX]


def redeem_code(user_id: int, code: str) -> tuple[bool, str]:
    uid = int(user_id)
    attempt = (code or "").strip()
    if not attempt:
        return False, "Пришлите промокод или лицензию одним сообщением."
    prof = get_or_create_profile(uid)

    from domain import shop as shop_mod

    gift_ok, gift_msg = shop_mod.redeem_gift_code(uid, attempt)
    if gift_ok:
        return True, gift_msg

    vip_code = paywall_vip_code()
    unlimited_code = paywall_unlimited_code()
    obs_code = obsidian_admin_code()
    messages: list[str] = []
    changed = False
    if unlimited_code and attempt == unlimited_code:
        if not profile_has_unlimited(prof):
            grant_unlimited_access(prof)
            changed = True
            messages.append(
                f"{product_short_name()} ADMIN: безлимитный доступ активирован (квоты ∞)."
            )
        else:
            messages.append("Безлимитный доступ уже активен.")
    elif vip_code and attempt == vip_code:
        extend_subscription(prof, which="vip", days=30)
        changed = True
        messages.append(f"{product_short_name()} VIP активирован: ×5 лимитов на 30 дней.")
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
    with user_lock(int(user_id)):
        prof = get_or_create_profile(int(user_id))
        _sync_vip_flag(prof)
        if not (
            prof.get("obsidian_unlocked")
            or prof.get("is_vip")
            or _max_active(prof)
            or profile_has_unlimited(prof)
        ):
            current = bool(prof.get("debug_tools_enabled"))
            return False, current
        prof["debug_tools_enabled"] = not bool(prof.get("debug_tools_enabled"))
        get_profile_store().put(prof)
        return True, bool(prof["debug_tools_enabled"])


def tariff_label(profile: dict[str, Any], *, short: bool = False) -> str:
    brand = product_short_name()
    if not paywall_enabled():
        return "OPEN" if short else f"{brand} Open"
    if profile_has_unlimited(profile):
        return "ADMIN" if short else f"{brand} Admin ∞"
    mult = subscription_mult(profile)
    if mult >= paywall_max_mult():
        return "MAX" if short else f"{brand} MAX ×{paywall_max_mult()}"
    if mult >= paywall_vip_mult() or profile.get("is_vip"):
        return "VIP" if short else f"{brand} VIP ×{paywall_vip_mult()}"
    return "FREE" if short else f"{brand} Free ×1"


def remaining_quotas(profile: dict[str, Any]) -> dict[str, dict[str, int | None]]:
    _roll_daily_usage(profile)
    _roll_quota_windows(profile)
    out: dict[str, dict[str, int | None]] = {}
    for kind in ("smart_chat", "max_chat", "images", "videos", "reminders"):
        rem = layered_remaining(profile, kind)
        day = rem["day"]
        out[kind] = {
            "used": day["used"],
            "limit": day["limit"],
            "left": day["left"],
            "window_5h_left": rem["window_5h"]["left"],
            "window_5h_limit": rem["window_5h"]["limit"],
            "month_left": rem["month"]["left"],
            "month_limit": rem["month"]["limit"],
            "bonus_pool": rem["bonus_pool"],
        }
    return out


def format_quota_badge(profile: dict[str, Any], kind: str) -> str:
    q = remaining_quotas(profile).get(kind) or {}
    limit = q.get("limit")
    left = q.get("left")
    if limit is None:
        return "∞"
    return f"{left}/{limit}"


def format_quota_layers_line(profile: dict[str, Any], kind: str) -> str:
    rem = layered_remaining(profile, kind)
    day = rem["day"]
    win = rem["window_5h"]
    mon = rem["month"]
    bonus = int(rem.get("bonus_pool") or 0)
    if day["limit"] is None:
        return "∞"
    extra = f" (+бонус {bonus})" if bonus else ""
    return (
        f"5ч {win['left']}/{win['limit']} · "
        f"День {day['left']}/{day['limit']} · "
        f"Мес {mon['left']}/{mon['limit']}{extra}"
    )


def format_quota_layers_compact(profile: dict[str, Any], kind: str) -> str:
    rem = layered_remaining(profile, kind)
    day = rem["day"]
    win = rem["window_5h"]
    mon = rem["month"]
    if day["limit"] is None:
        return "∞"
    return f"5ч{win['left']}/{win['limit']}·д{day['left']}/{day['limit']}·м{mon['left']}/{mon['limit']}"


def format_limits_compact(profile: dict[str, Any]) -> str:
    if not paywall_enabled():
        return "∞"
    if profile_has_unlimited(profile) or subscription_mult(profile) <= 0:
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
        "videos": "Генерация видео",
        "reminders": "Напоминания",
    }
    label = labels.get(kind, kind)
    return (
        f"Лимит «{label}» исчерпан.\n"
        "Сбросьте окно 5ч, докупите токены в Магазине или оформите VIP ×5 / MAX ×20."
    )


def mark_referral_trial(user_id: int) -> None:
    prof = get_or_create_profile(int(user_id))
    ref_id = prof.get("referred_by")
    if ref_id is None:
        return
    try:
        rid = int(ref_id)
    except (TypeError, ValueError):
        return
    referrer = get_or_create_profile(rid)
    ps = referrer.setdefault("partner_state", _empty_partner_state())
    trials = list(ps.get("trial_users") or [])
    awarded = list(ps.get("one_time_boost_awarded_for") or [])
    uid = int(user_id)
    if uid not in trials:
        trials.append(uid)
        ps["trial_users"] = trials
    if uid not in awarded:
        add_bonus_pool(
            referrer,
            {
                "smart_chat": paywall_ref_bonus_smart(),
                "max_chat": paywall_ref_bonus_max(),
                "images": paywall_ref_bonus_images(),
            },
        )
        awarded.append(uid)
        ps["one_time_boost_awarded_for"] = awarded
    get_profile_store().put(referrer)


def mark_referral_paid(user_id: int) -> None:
    prof = get_or_create_profile(int(user_id))
    ref_id = prof.get("referred_by")
    if ref_id is None:
        return
    try:
        rid = int(ref_id)
    except (TypeError, ValueError):
        return
    referrer = get_or_create_profile(rid)
    ps = referrer.setdefault("partner_state", _empty_partner_state())
    paid = list(ps.get("paid_users") or [])
    uid = int(user_id)
    if uid not in paid:
        paid.append(uid)
        ps["paid_users"] = paid
        get_profile_store().put(referrer)


def partner_funnel_stats(profile: dict[str, Any]) -> dict[str, Any]:
    refs = list(profile.get("referrals") or [])
    invited = len(refs)
    ps = profile.get("partner_state") if isinstance(profile.get("partner_state"), dict) else {}
    trials = list(ps.get("trial_users") or [])
    paid = list(ps.get("paid_users") or [])
    awarded = list(ps.get("one_time_boost_awarded_for") or [])
    trial_n = len(trials)
    paid_n = len(paid)
    boost_n = len(awarded)
    return {
        "invited": invited,
        "trial": trial_n,
        "trial_pct": int(round(100.0 * trial_n / invited)) if invited else 0,
        "paid": paid_n,
        "paid_pct": int(round(100.0 * paid_n / invited)) if invited else 0,
        "token_boost": {
            "smart": boost_n * paywall_ref_bonus_smart(),
            "max": boost_n * paywall_ref_bonus_max(),
            "images": boost_n * paywall_ref_bonus_images(),
        },
        "partner_balance": float(ps.get("balance_rub") or 0),
        "payout_method": str(ps.get("payout_method") or ""),
        "payout_details": str(ps.get("payout_details") or ""),
    }
