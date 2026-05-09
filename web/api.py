import os
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request

from infrastructure import reminder_repo

from .config import (
    BOT_LOG_FILE,
    BOT_RESTART_SCRIPT,
    BOT_TOKEN,
    get_reminder_backend,
    GROQ_API_KEY,
    LOG_FILE,
    REMINDERS_DIR,
    WEB_ADMIN_TOKEN,
)

router = APIRouter(prefix="/api", tags=["api"])


def _tail_lines(path: Path, n: int) -> list[str]:
    if not path.is_file() or n <= 0:
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        return lines[-n:] if len(lines) > n else lines
    except OSError:
        return []


@router.get("/logs")
def get_logs(lines: int = 500):
    n = min(max(1, lines), 2000)
    return {
        "bot": {"path": str(BOT_LOG_FILE), "lines": _tail_lines(BOT_LOG_FILE, n)},
        "activity": {"path": str(LOG_FILE), "lines": _tail_lines(LOG_FILE, n)},
    }


@router.get("/health")
def get_health():
    result = {}
    if GROQ_API_KEY:
        try:
            from groq import Groq
            client = Groq(api_key=GROQ_API_KEY)
            client.models.list()
            result["groq"] = "ok"
        except Exception as e:
            result["groq"] = "error"
            result["groq_detail"] = str(e)[:200]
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
                result["telegram_detail"] = r.text[:200] if r.text else str(r.status_code)
        except Exception as e:
            result["telegram"] = "error"
            result["telegram_detail"] = str(e)[:200]
    else:
        result["telegram"] = "skipped"
    return result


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


@router.get("/jobs")
def get_jobs():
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
            "created_at": r.get("created_at"),
            "trigger_at": trigger_at,
            "sent_stages": r.get("sent_stages") or [],
            "stopped": r.get("stopped", False),
            "stages": bounds,
        })
    return jobs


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


async def require_admin(request: Request, x_admin_token: str | None = Header(None, alias="X-Admin-Token")):
    if WEB_ADMIN_TOKEN:
        token = x_admin_token or request.query_params.get("token")
        if token != WEB_ADMIN_TOKEN:
            raise HTTPException(status_code=403, detail="Forbidden")
    else:
        host = request.client.host if request.client else ""
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(status_code=403, detail="Restart allowed only from localhost")


@router.post("/bot/restart", dependencies=[Depends(require_admin)])
def bot_restart(request: Request):
    if not BOT_RESTART_SCRIPT:
        raise HTTPException(status_code=501, detail="Set BOT_RESTART_SCRIPT in .env")
    script = Path(BOT_RESTART_SCRIPT).expanduser()
    if not script.is_absolute():
        script = REMINDERS_DIR.parent / script
    if not script.is_file():
        raise HTTPException(status_code=500, detail="Restart script not found")
    try:
        subprocess.Popen(
            [os.environ.get("SHELL", "bash"), str(script)],
            cwd=str(REMINDERS_DIR.parent),
            start_new_session=True,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e)[:200])
    return {"status": "ok", "message": "Restart command sent"}
