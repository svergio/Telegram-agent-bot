import logging
import os
import secrets
import subprocess
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request

log = logging.getLogger(__name__)
_CLIENT_ERR = "internal error — check server logs"
_HEALTH_CACHE: dict[str, object] = {"ts": 0.0, "payload": None}
_HEALTH_CACHE_TTL_SEC = 60.0

from infrastructure import reminder_repo
from infrastructure.admin_inspector import (
    build_users_overview,
    modes_catalog,
    recent_turns_merged,
)
from infrastructure.session_repo import VALID_CONTEXT_IDS, clear_session
from infrastructure.usage_tracker import read_live, read_queue, read_recent, redact_activity_line

from .config import (
    BOT_LOG_FILE,
    BOT_RESTART_SCRIPT,
    BOT_TOKEN,
    get_reminder_backend,
    GROQ_API_KEY,
    LOG_FILE,
    PROJECT_ROOT,
    REDIS_URL,
    REMINDERS_DIR,
    WEB_ADMIN_TOKEN,
)


def _admin_token_ok(provided: str | None) -> bool:
    expected = (WEB_ADMIN_TOKEN or "").strip()
    got = (provided or "").strip()
    if not expected:
        return False
    try:
        return secrets.compare_digest(got.encode("utf-8"), expected.encode("utf-8"))
    except Exception:
        return False


def _extract_admin_token(
    request: Request,
    x_admin_token: str | None = None,
) -> str | None:
    if x_admin_token and str(x_admin_token).strip():
        return str(x_admin_token).strip()
    qp = request.query_params.get("token")
    if qp and str(qp).strip():
        return str(qp).strip()
    cookie = request.cookies.get("admin_token")
    if cookie and str(cookie).strip():
        return str(cookie).strip()
    return None


async def require_admin(
    request: Request,
    x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
):
    if WEB_ADMIN_TOKEN:
        token = _extract_admin_token(request, x_admin_token)
        if not _admin_token_ok(token):
            raise HTTPException(status_code=403, detail="Forbidden")
        return
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(status_code=403, detail="Admin allowed only from localhost")


router = APIRouter(prefix="/api", tags=["api"], dependencies=[Depends(require_admin)])


def _tail_lines(path: Path, n: int) -> list[str]:
    if not path.is_file() or n <= 0:
        return []
    try:
        with path.open("r", encoding="utf-8", errors="ignore") as fh:
            return list(deque(fh, maxlen=n))
    except OSError:
        return []


def _tail_activity_redacted(path: Path, n: int) -> list[str]:
    return [redact_activity_line(line) for line in _tail_lines(path, n)]


@router.get("/logs")
def get_logs(lines: int = 500):
    n = min(max(1, lines), 2000)
    return {
        "bot": {"path": str(BOT_LOG_FILE), "lines": _tail_lines(BOT_LOG_FILE, n)},
        "activity": {
            "path": str(LOG_FILE),
            "redacted": True,
            "lines": _tail_activity_redacted(LOG_FILE, n),
        },
    }


@router.get("/usage")
def get_usage(limit: int = 50):
    cap = min(max(1, limit), 200)
    return {
        "live": read_live(),
        "queue": read_queue(),
        "recent": read_recent(limit=cap),
    }


@router.get("/users")
def get_users():
    live = read_live() or {}
    queue = read_queue()
    users = build_users_overview(
        reminder_backend=get_reminder_backend(),
        activity_log=LOG_FILE,
    )
    return {
        "live": live if live.get("turn_id") else None,
        "queue": queue,
        "users": users,
        "count": len(users),
    }


@router.get("/overview")
def get_overview(limit: int = 50):
    cap = min(max(1, limit), 200)
    mainw = _mainw_health()
    ready_ids = list(mainw.get("ready_ids") or [])
    users = build_users_overview(
        reminder_backend=get_reminder_backend(),
        activity_log=LOG_FILE,
    )
    live = read_live() or {}
    queue = read_queue()
    modes = modes_catalog(ready_ids=ready_ids)
    # annotate how many users currently sit in each mode
    for m in modes:
        if m.get("key") == "aux_models":
            continue
        count = 0
        for u in users:
            if u.get("current_mode") != m.get("mode"):
                continue
            if bool(u.get("chat_max")) != bool(m.get("chat_max")):
                continue
            count += 1
        m["active_users"] = count
    live_out = live if (live.get("turn_id") or live.get("active_turns")) else None
    if live_out and not live_out.get("turn_id") and live_out.get("active_turns"):
        primary = live_out["active_turns"][0]
        live_out = {**live_out, **{k: primary.get(k) for k in ("turn_id", "user_id", "username", "mode", "chat_max", "model", "phase", "current_tool", "step", "max_steps", "elapsed_ms", "tools", "source")}}
    analytics_mini = None
    try:
        from infrastructure.admin_analytics import build_analytics

        full = build_analytics(
            reminder_backend=get_reminder_backend(),
            activity_log=LOG_FILE,
            mainw=mainw,
            recent_limit=min(cap, 80),
        )
        analytics_mini = {
            "shop_totals": (full.get("shop") or {}).get("totals") or {},
            "quotas": {
                "vip": (full.get("quotas") or {}).get("vip"),
                "max": (full.get("quotas") or {}).get("max"),
                "free": (full.get("quotas") or {}).get("free"),
            },
            "tools_top": ((full.get("tools") or {}).get("top") or [])[:5],
            "agents": full.get("agents") or [],
        }
    except Exception:
        log.exception("overview analytics mini failed")
    return {
        "live": live_out,
        "queue": queue,
        "users": users,
        "modes": modes,
        "mainw": mainw,
        "recent_turns": recent_turns_merged(limit=cap),
        "health": get_health(),
        "analytics_mini": analytics_mini,
    }


@router.get("/analytics")
def get_analytics(limit: int = 200):
    cap = min(max(1, limit), 200)
    mainw = _mainw_health()
    from infrastructure.admin_analytics import build_analytics

    return build_analytics(
        reminder_backend=get_reminder_backend(),
        activity_log=LOG_FILE,
        mainw=mainw,
        recent_limit=cap,
    )


def _sessions_summary(*, limit: int = 200) -> dict:
    from infrastructure.session_repo import list_session_summaries

    return list_session_summaries(limit=limit)


def _mainw_health() -> dict:
    try:
        from config import api_base, api_base_meta, decision_model, vision_model
        from infrastructure.local_llm import fetch_running_models, model_is_ready
    except Exception as exc:
        log.exception("mainw health import/probe failed: %s", exc)
        return {"status": "error", "detail": _CLIENT_ERR}

    meta = api_base_meta()
    base = (meta.get("active") or api_base() or "").strip()
    if not base:
        return {"status": "skipped", "detail": "no OMLX base URL"}
    snap = fetch_running_models(base_url=base)
    decision = decision_model()
    vision = vision_model()
    out: dict = {
        "status": "ok" if snap.get("ok") else "error",
        "api": meta,
        "configured": {"decision": decision, "vision": vision},
        "running_ids": snap.get("ids") or [],
        "ready_ids": snap.get("ready") or [],
    }
    if not snap.get("ok"):
        out["detail"] = str(snap.get("error") or "running probe failed")[:200]
        return out
    out["decision_ready"] = model_is_ready(decision, base_url=base)
    out["vision_ready"] = model_is_ready(vision, base_url=base)
    return out


def _probe_external_health() -> dict:
    result: dict = {}
    if GROQ_API_KEY:
        try:
            from groq import Groq

            client = Groq(api_key=GROQ_API_KEY)
            client.models.list()
            result["groq"] = "ok"
        except Exception:
            log.exception("groq health check failed")
            result["groq"] = "error"
            result["groq_detail"] = _CLIENT_ERR
    else:
        result["groq"] = "skipped"
    if BOT_TOKEN:
        try:
            r = httpx.get(
                f"https://api.telegram.org/bot{BOT_TOKEN}/getMe",
                timeout=10.0,
            )
            result["telegram"] = "ok" if r.status_code == 200 else "error"
            if result["telegram"] == "error":
                result["telegram_detail"] = _CLIENT_ERR
        except Exception:
            log.exception("telegram health check failed")
            result["telegram"] = "error"
            result["telegram_detail"] = _CLIENT_ERR
    else:
        result["telegram"] = "skipped"
    return result


@router.get("/health")
def get_health():
    now = time.monotonic()
    cached_ts = float(_HEALTH_CACHE.get("ts") or 0.0)
    cached_payload = _HEALTH_CACHE.get("payload")
    if (
        isinstance(cached_payload, dict)
        and cached_ts
        and (now - cached_ts) < _HEALTH_CACHE_TTL_SEC
    ):
        return dict(cached_payload)

    result = _probe_external_health()

    mainw = _mainw_health()
    result["mainw"] = mainw.get("status", "error")
    if mainw.get("decision_ready") is not None:
        result["mainw_decision_ready"] = bool(mainw.get("decision_ready"))
    if mainw.get("vision_ready") is not None:
        result["mainw_vision_ready"] = bool(mainw.get("vision_ready"))
    if mainw.get("detail"):
        result["mainw_detail"] = mainw["detail"]
    elif mainw.get("ready_ids") is not None:
        result["mainw_ready"] = mainw.get("ready_ids") or []

    try:
        from infrastructure import user_rag

        rag = user_rag.status()
        result["user_memory_rag"] = "ok" if rag.get("exists") else "empty"
        result["user_memory_rag_docs"] = rag.get("documents", 0)
        result["user_memory_rag_backend"] = rag.get("backend") or "sqlite"
    except Exception as exc:
        log.exception("user_memory_rag health failed: %s", exc)
        result["user_memory_rag"] = "error"
        result["user_memory_rag_detail"] = _CLIENT_ERR

    try:
        from infrastructure.postgres_db import health as pg_health

        pg = pg_health()
        result["postgres"] = pg.get("status", "error")
        if pg.get("status") == "ok":
            result["postgres_profiles"] = pg.get("profiles", 0)
            result["postgres_session_turns"] = pg.get("session_turns", 0)
            result["postgres_media_blobs"] = pg.get("media_blobs", 0)
            result["postgres_reminders"] = pg.get("reminders", 0)
        elif pg.get("detail"):
            log.warning("postgres health detail: %s", pg.get("detail"))
            result["postgres_detail"] = _CLIENT_ERR
    except Exception as exc:
        log.exception("postgres health failed: %s", exc)
        result["postgres"] = "error"
        result["postgres_detail"] = _CLIENT_ERR

    if REDIS_URL:
        try:
            import redis

            client = redis.from_url(REDIS_URL, decode_responses=True)
            try:
                client.ping()
                result["redis"] = "ok"
            finally:
                try:
                    client.close()
                except Exception:
                    pass
        except Exception as exc:
            log.exception("redis health failed: %s", exc)
            result["redis"] = "error"
            result["redis_detail"] = _CLIENT_ERR
    else:
        result["redis"] = "skipped"

    sess = _sessions_summary(limit=50)
    result["active_sessions"] = sess.get("count", 0)
    try:
        from config import jev_enabled, jev_model
        from infrastructure.jev_client import jev_can_run_without_thrash
        from infrastructure.local_llm import fetch_running_models, model_id_matches

        mid = jev_model()
        result["jev_enabled"] = bool(jev_enabled())
        result["jev_model"] = mid
        if not result["jev_enabled"]:
            result["jev"] = "disabled"
        else:
            snap = fetch_running_models()
            ready = [str(x) for x in (snap.get("ready") or [])]
            hot = any(model_id_matches(r, mid) for r in ready)
            result["jev"] = "ready" if hot else "idle"
            result["jev_can_run_without_thrash"] = jev_can_run_without_thrash(allow_if_unloaded=True)
    except Exception as exc:
        log.exception("jev health failed: %s", exc)
        result["jev"] = "error"
        result["jev_detail"] = _CLIENT_ERR

    _HEALTH_CACHE["ts"] = now
    _HEALTH_CACHE["payload"] = dict(result)
    return result


@router.get("/stack")
def get_stack():
    try:
        from config import audio_backend, decision_model, jev_enabled, jev_model, stt_model, vision_model
        from infrastructure.context_compress import headroom_enabled
        from infrastructure import user_rag
    except Exception as exc:
        log.exception("stack endpoint failed: %s", exc)
        raise HTTPException(status_code=500, detail=_CLIENT_ERR) from exc

    return {
        "mainw": _mainw_health(),
        "user_memory_rag": user_rag.status(),
        "sessions": _sessions_summary(),
        "headroom_enabled": headroom_enabled(),
        "redis_configured": bool(REDIS_URL),
        "jev": {
            "enabled": bool(jev_enabled()),
            "model": jev_model(),
        },
    }


@router.get("/sessions")
def get_sessions(limit: int = 200):
    cap = min(max(1, limit), 500)
    return _sessions_summary(limit=cap)


def _parse_trigger(trigger_at: str) -> datetime | None:
    try:
        s = trigger_at.replace("Z", "").strip()
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=None) if dt.tzinfo else dt
    except (ValueError, TypeError):
        return None


def _stages_bounds(trigger_at: str):
    t = _parse_trigger(trigger_at)
    if not t:
        return None
    return {
        "5min_before": {"start": (t - timedelta(minutes=5)).isoformat(), "end": t.isoformat()},
        "at_time": {"start": t.isoformat(), "end": (t + timedelta(seconds=60)).isoformat()},
        "5min_after": {"start": t.isoformat(), "end": (t + timedelta(minutes=5)).isoformat()},
        "10min_after": {"start": (t + timedelta(minutes=5)).isoformat(), "end": (t + timedelta(minutes=10)).isoformat()},
    }


@router.get("/reminders")
def get_reminders(month: str | None = None):
    reminders = reminder_repo.list_reminders(get_reminder_backend())
    if month:
        out = []
        for r in reminders:
            t = _parse_trigger(r.get("trigger_at") or "")
            if t and t.strftime("%Y-%m") == month:
                out.append(r)
        reminders = out
    return reminders


def _reminder_jobs() -> list[dict]:
    reminders = reminder_repo.list_reminders(get_reminder_backend())
    jobs = []
    for r in reminders:
        trigger_at = r.get("trigger_at")
        if not trigger_at:
            continue
        bounds = _stages_bounds(trigger_at)
        if not bounds:
            continue
        jobs.append({
            "id": r.get("id"),
            "message": r.get("message"),
            "user_name": r.get("user_name"),
            "user_id": r.get("user_id"),
            "created_at": r.get("created_at"),
            "trigger_at": trigger_at,
            "sent_stages": r.get("sent_stages") or [],
            "stopped": r.get("stopped", False),
            "stages": bounds,
            "kind": "reminder",
        })
    return jobs


def _jobs_summary(recent: list[dict], live_turns: list[dict], queue: list[dict], reminders: list[dict]) -> dict:
    now = datetime.utcnow()
    windows = {
        "1h": now - timedelta(hours=1),
        "6h": now - timedelta(hours=6),
        "24h": now - timedelta(hours=24),
        "7d": now - timedelta(days=7),
    }

    def _parse_end(ev: dict) -> datetime | None:
        raw = ev.get("ended_at") or ev.get("ts")
        if not raw:
            return None
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "").strip())
        except (TypeError, ValueError):
            return None

    counts = {k: 0 for k in windows}
    errors = {k: 0 for k in windows}
    dur_sum = {k: 0 for k in windows}
    dur_n = {k: 0 for k in windows}
    for ev in recent:
        ended = _parse_end(ev)
        if ended is None:
            continue
        for key, start in windows.items():
            if ended >= start:
                counts[key] += 1
                if not ev.get("ok"):
                    errors[key] += 1
                try:
                    dur = int(ev.get("duration_ms") or 0)
                except (TypeError, ValueError):
                    dur = 0
                if dur > 0:
                    dur_sum[key] += dur
                    dur_n[key] += 1
    avg = {
        k: (int(dur_sum[k] / dur_n[k]) if dur_n[k] else 0)
        for k in windows
    }
    active_reminders = sum(1 for r in reminders if not r.get("stopped"))
    return {
        "running": len(live_turns),
        "queued": len(queue),
        "turns": counts,
        "errors": errors,
        "avg_ms": avg,
        "reminders_active": active_reminders,
        "reminders_total": len(reminders),
    }


@router.get("/jobs")
def get_jobs(legacy: int = 0, limit: int = 100):
    reminders = _reminder_jobs()
    if legacy:
        return reminders
    cap = min(max(1, limit), 200)
    live = read_live() or {}
    live_turns = live.get("active_turns") if isinstance(live.get("active_turns"), list) else []
    if not live_turns and live.get("turn_id"):
        live_turns = [live]
    queue = read_queue()
    recent = recent_turns_merged(limit=cap)
    summary = _jobs_summary(recent, live_turns, queue, reminders)
    return {
        "live_turns": live_turns,
        "queue": queue,
        "recent_turns": recent,
        "reminders": reminders,
        "summary": summary,
    }


@router.get("/jobs/overview")
def get_jobs_overview(limit: int = 100):
    return get_jobs(legacy=0, limit=limit)


@router.get("/stats")
def get_stats():
    reminders = reminder_repo.list_reminders(get_reminder_backend())
    total = len(reminders)
    stopped = sum(1 for r in reminders if r.get("stopped"))
    sent_all = sum(1 for r in reminders if len(r.get("sent_stages") or []) >= 4)
    active = total - stopped
    by_day = defaultdict(int)
    for r in reminders:
        created = r.get("created_at")
        if created:
            try:
                s = created.replace("Z", "").strip()
                dt = datetime.fromisoformat(s)
                by_day[dt.strftime("%Y-%m-%d")] += 1
            except (ValueError, TypeError):
                pass
    bot_activity = None
    if LOG_FILE.is_file():
        try:
            text = LOG_FILE.read_text(encoding="utf-8", errors="ignore")
            lines = [l for l in text.splitlines() if "update message" in l or "reminder" in l.lower()]
            bot_activity = len(lines)
        except OSError:
            pass
    return {
        "reminders_total": total,
        "reminders_active": active,
        "reminders_stopped": stopped,
        "reminders_completed": sent_all,
        "reminders_by_day": dict(by_day),
        "bot_activity_lines": bot_activity,
    }


def _trigger_date_str(trigger_at: str) -> str | None:
    t = _parse_trigger(trigger_at or "")
    return t.strftime("%Y-%m-%d") if t else None


@router.get("/calendar")
def get_calendar(
    month: str | None = None,
    week: str | None = None,
    day: str | None = None,
    start: str | None = None,
    end: str | None = None,
):
    reminders = reminder_repo.list_reminders(get_reminder_backend())
    if month:
        out = []
        for r in reminders:
            dt = _trigger_date_str(r.get("trigger_at") or "")
            if dt and dt.startswith(month + "-"):
                out.append(r)
        return out
    if day:
        out = []
        for r in reminders:
            if _trigger_date_str(r.get("trigger_at") or "") == day:
                out.append(r)
        return out
    if week:
        try:
            y, w = week.split("-")
            y, w = int(y), int(w.lstrip("Ww"))
            from datetime import date
            start_d = date.fromisocalendar(y, w, 1)
            end_d = date.fromisocalendar(y, w, 7)
            start_s = start_d.isoformat()
            end_s = end_d.isoformat()
        except (ValueError, TypeError):
            start_s = end_s = None
        if start_s and end_s:
            out = []
            for r in reminders:
                dt_str = _trigger_date_str(r.get("trigger_at") or "")
                if dt_str and start_s <= dt_str <= end_s:
                    out.append(r)
            return out
    if start and end:
        out = []
        for r in reminders:
            dt_str = _trigger_date_str(r.get("trigger_at") or "")
            if dt_str and start <= dt_str <= end:
                out.append(r)
        return out
    return reminders


@router.post("/sessions/{user_id}/{context_id}/clear")
def clear_user_session(user_id: int, context_id: str, request: Request):
    ctx = str(context_id or "").strip()
    if ctx not in VALID_CONTEXT_IDS:
        raise HTTPException(status_code=400, detail=f"unsupported context_id: {ctx}")
    clear_session(user_id, ctx)
    return {"status": "ok", "user_id": int(user_id), "context_id": ctx}


@router.post("/db/reset")
def db_reset():
    try:
        from infrastructure.postgres_db import health, postgres_enabled, truncate_all_tables

        if not postgres_enabled():
            raise HTTPException(status_code=501, detail="DATABASE_URL not configured")
        truncate_all_tables()
        return {"status": "ok", "health": health()}
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("db reset failed: %s", exc)
        raise HTTPException(status_code=500, detail=_CLIENT_ERR) from exc


def resolve_bot_restart_script(raw: str | None = None) -> Path | None:
    value = (raw if raw is not None else BOT_RESTART_SCRIPT) or ""
    value = str(value).strip()
    if not value:
        return None
    script = Path(value).expanduser()
    if not script.is_absolute():
        script = PROJECT_ROOT / script
    return script.resolve()


@router.post("/bot/restart")
def bot_restart(request: Request):
    script = resolve_bot_restart_script()
    if script is None:
        raise HTTPException(status_code=501, detail="Set BOT_RESTART_SCRIPT in .env")
    if not script.is_file():
        raise HTTPException(status_code=500, detail="Restart script not found")
    if not os.access(script, os.X_OK):
        raise HTTPException(status_code=500, detail="Restart script is not executable")
    try:
        subprocess.Popen(
            [os.environ.get("SHELL", "bash"), str(script)],
            cwd=str(PROJECT_ROOT),
            start_new_session=True,
        )
    except Exception as e:
        log.exception("bot restart failed: %s", e)
        raise HTTPException(status_code=500, detail=_CLIENT_ERR) from e
    return {"status": "ok", "message": "Restart command sent"}
