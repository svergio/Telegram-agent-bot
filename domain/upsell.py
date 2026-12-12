from __future__ import annotations

import os
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

if os.getenv("BOT_EDITION", "").strip().lower() == "personal" and os.getenv(
    "ALLOW_PAYWALL_IMPORT_IN_PERSONAL", ""
).strip() not in {"1", "true", "yes", "on"}:
    raise RuntimeError("Paywall module imported in personal edition")

from config import (
    paywall_enabled,
    upsell_cooldown_minutes,
    upsell_session_idle_hours,
    upsell_snooze_hours,
    upsell_timer_hours,
)
from domain import user_profile as up

_MSK = ZoneInfo("Europe/Moscow")


def _now() -> datetime:
    return datetime.now(_MSK)


def _parse(raw: Any) -> datetime | None:
    if not raw:
        return None
    text = str(raw).strip()
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=_MSK)
        return dt.astimezone(_MSK)
    except ValueError:
        return None


def _upsell_state(profile: dict[str, Any]) -> dict[str, Any]:
    qs = profile.setdefault("quota_state", {})
    state = qs.setdefault("upsell_state", {})
    if not isinstance(state, dict):
        state = {}
        qs["upsell_state"] = state
    return state


def snooze(user_id: int) -> None:
    if not paywall_enabled():
        return
    prof = up.get_or_create_profile(int(user_id))
    state = _upsell_state(prof)
    state["snooze_until"] = (_now() + timedelta(hours=upsell_snooze_hours())).isoformat()
    up.get_profile_store().put(prof)


def _soft_allowed(profile: dict[str, Any]) -> bool:
    if not paywall_enabled():
        return False
    state = _upsell_state(profile)
    snooze_until = _parse(state.get("snooze_until"))
    if snooze_until and snooze_until > _now():
        return False
    last = _parse(state.get("last_upsell_at"))
    if last and (_now() - last) < timedelta(minutes=upsell_cooldown_minutes()):
        return False
    return True


def _mark_shown(profile: dict[str, Any], *, key: str | None = None) -> None:
    state = _upsell_state(profile)
    state["last_upsell_at"] = _now().isoformat()
    if key:
        flags = state.setdefault("daily_flags", {})
        if not isinstance(flags, dict):
            flags = {}
            state["daily_flags"] = flags
        today = _now().date().isoformat()
        if str(flags.get("date") or "") != today:
            flags.clear()
            flags["date"] = today
        flags[key] = True
    up.get_profile_store().put(profile)


def _daily_flag(profile: dict[str, Any], key: str) -> bool:
    state = _upsell_state(profile)
    flags = state.get("daily_flags") if isinstance(state.get("daily_flags"), dict) else {}
    today = _now().date().isoformat()
    if str(flags.get("date") or "") != today:
        return False
    return bool(flags.get(key))


def exhausted_payload(user_id: int, kind: str, err: str) -> dict[str, Any]:
    prof = up.get_or_create_profile(int(user_id))
    rem = up.layered_remaining(prof, kind)
    layer = "day"
    if "5 ч" in (err or "") or "5ч" in (err or "").lower() or "часов" in (err or "").lower():
        layer = "window_5h"
    elif "Месячный" in (err or "") or "месяч" in (err or "").lower():
        layer = "month"
    free_reset = up.free_5h_reset_available(prof) if layer == "window_5h" else False
    return {
        "type": "exhausted",
        "kind": kind,
        "layer": layer,
        "text": err,
        "free_reset": free_reset,
        "remaining": rem,
    }


def low_quota_nudge(user_id: int, kind: str) -> dict[str, Any] | None:
    if not paywall_enabled():
        return None
    prof = up.get_or_create_profile(int(user_id))
    if not _soft_allowed(prof):
        return None
    rem = up.layered_remaining(prof, kind)
    day = rem["day"]
    win = rem["window_5h"]
    mon = rem["month"]
    trigger = None
    if win["limit"] is not None and int(win["left"] or 0) <= 1:
        trigger = "window_5h"
    elif day["limit"] is not None and int(day["left"] or 0) <= max(1, int((day["limit"] or 1) * 0.2)):
        trigger = "day"
    elif mon["limit"] is not None and int(mon["left"] or 0) <= max(2, int((mon["limit"] or 1) * 0.1)):
        trigger = "month"
    if not trigger:
        return None
    flag = f"low:{kind}:{trigger}"
    if _daily_flag(prof, flag):
        return None
    left = rem[trigger]["left"]
    text = (
        f"Кстати, лимит почти на исходе (осталось {left}). "
        "Докупить токены или включить VIP ×5 / MAX ×20?"
    )
    _mark_shown(prof, key=flag)
    return {"type": "low", "kind": kind, "layer": trigger, "text": text}


def after_turn_nudge(user_id: int, *, idle_hours: float | None = None) -> dict[str, Any] | None:
    if not paywall_enabled():
        return None
    from config import paywall_max_mult

    prof = up.get_or_create_profile(int(user_id))
    if up.subscription_mult(prof) >= paywall_max_mult():
        return None
    if not _soft_allowed(prof):
        return None
    state = _upsell_state(prof)
    idle = upsell_session_idle_hours() if idle_hours is None else idle_hours
    last_turn = _parse(state.get("last_turn_at"))
    session_sent = bool(state.get("session_upsell_sent"))
    now = _now()
    first_after_idle = last_turn is None or (now - last_turn) >= timedelta(hours=idle)
    state["last_turn_at"] = now.isoformat()
    up.get_profile_store().put(prof)

    if first_after_idle and not session_sent:
        state["session_upsell_sent"] = True
        _mark_shown(prof)
        return {
            "type": "session",
            "text": (
                "Добро пожаловать обратно. На Free лимиты скромные — "
                "VIP ×5 или MAX ×20 дают запас на день и месяц. Открыть магазин?"
            ),
        }

    last_upsell = _parse(state.get("last_upsell_at"))
    if last_upsell is None or (now - last_upsell) >= timedelta(hours=upsell_timer_hours()):
        _mark_shown(prof)
        return {
            "type": "timer",
            "text": (
                "Напоминание: можно докупить токены поштучно или оформить VIP ×5 / MAX ×20. "
                "Баланс пополняется в Профиле (демо)."
            ),
        }
    # reset session flag after idle window consumed
    if last_turn and (now - last_turn) < timedelta(hours=idle):
        pass
    else:
        state["session_upsell_sent"] = False
        up.get_profile_store().put(prof)
    return None


def note_turn(user_id: int) -> None:
    if not paywall_enabled():
        return
    prof = up.get_or_create_profile(int(user_id))
    state = _upsell_state(prof)
    prev = _parse(state.get("last_turn_at"))
    now = _now()
    if prev is None or (now - prev) >= timedelta(hours=upsell_session_idle_hours()):
        state["session_upsell_sent"] = False
    state["last_turn_at"] = now.isoformat()
    up.get_profile_store().put(prof)
