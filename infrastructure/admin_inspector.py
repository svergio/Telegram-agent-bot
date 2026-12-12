from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from infrastructure.session_repo import (
    CONTEXT_MODE_1,
    CONTEXT_MODE_4,
    CONTEXT_MODE_4_MAX,
    CONTEXT_MODE_OBSIDIAN,
    VALID_CONTEXT_IDS,
    session_path,
    session_stats,
    sessions_root,
)
from infrastructure.usage_tracker import (
    read_live,
    read_queue,
    read_recent,
    read_users_state,
    redact_activity_line,
)

CONTEXT_ORDER = (
    CONTEXT_MODE_1,
    CONTEXT_MODE_OBSIDIAN,
    CONTEXT_MODE_4,
    CONTEXT_MODE_4_MAX,
)

_LOG_USER_RE = re.compile(
    r"user_id=(?P<uid>\d+).*?(?:username=(?P<uname>[^\s]*))?.*?chat_id=(?P<cid>-?\d+)",
    re.IGNORECASE,
)

_FORBIDDEN_IN_OUTPUT = frozenset(
    {
        "text",
        "task",
        "answer",
        "message",
        "content",
        "args",
        "thinking",
        "detail",
        "prompt",
        "result",
        "trace",
        "reasoning",
    }
)


def _project_data_dir(data_dir: Path | None = None) -> Path:
    if data_dir is not None:
        return Path(data_dir)
    return Path(__file__).resolve().parent.parent / "data"


def _utc_from_mtime(path: Path) -> str | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except OSError:
        return None


def inspect_session_file(path: Path) -> dict[str, Any]:
    """Metadata-only parse of a session jsonl. Never returns message content/args."""
    tool_counts: Counter[str] = Counter()
    role_counts: Counter[str] = Counter()
    compressed_count = 0
    last_model = ""
    last_ts = None
    turns = 0
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict):
            continue
        msgs = row.get("messages") or []
        if msgs:
            turns += 1
        meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
        if meta.get("compressed"):
            compressed_count += 1
        model = str(meta.get("model") or "").strip()
        if model:
            last_model = model[:120]
        ts = row.get("ts")
        if ts:
            last_ts = str(ts)[:40]
        for m in msgs:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip() or "unknown"
            role_counts[role] += 1
            for call in m.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                # OpenAI style: function.name or name
                name = ""
                fn = call.get("function")
                if isinstance(fn, dict):
                    name = str(fn.get("name") or "")
                if not name:
                    name = str(call.get("name") or "")
                name = name.strip()[:80]
                if name:
                    tool_counts[name] += 1
    tools = [{"name": n, "count": c} for n, c in tool_counts.most_common(24)]
    out = {
        "turns_file": turns,
        "compressed_count": compressed_count,
        "last_model": last_model,
        "last_ts": last_ts,
        "role_counts": dict(role_counts),
        "tools": tools,
        "tool_names": [t["name"] for t in tools],
    }
    for bad in _FORBIDDEN_IN_OUTPUT:
        out.pop(bad, None)
    return out


def _inspect_context_pg(user_id: str | int, context_id: str, stats: dict[str, Any]) -> dict[str, Any]:
    from infrastructure.postgres_db import db_cursor

    uid = int(user_id)
    tool_counts: Counter[str] = Counter()
    role_counts: Counter[str] = Counter()
    compressed_count = 0
    last_model = ""
    last_ts = None
    turns = 0
    chars_sum = 0
    with db_cursor(is_admin=True) as cur:
        cur.execute(
            """
            SELECT ts, messages, meta, chars
            FROM session_turns
            WHERE user_id = %s AND context_id = %s
            ORDER BY id
            """,
            (uid, context_id),
        )
        rows = cur.fetchall()
    for row in rows:
        ts, messages, meta, chars = row
        msgs = messages if isinstance(messages, list) else []
        if msgs:
            turns += 1
        chars_sum += int(chars or 0)
        meta = meta if isinstance(meta, dict) else {}
        if meta.get("compressed"):
            compressed_count += 1
        model = str(meta.get("model") or "").strip()
        if model:
            last_model = model[:120]
        if ts:
            last_ts = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)[:40]
        for m in msgs:
            if not isinstance(m, dict):
                continue
            role = str(m.get("role") or "").strip() or "unknown"
            role_counts[role] += 1
            for call in m.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                name = ""
                fn = call.get("function")
                if isinstance(fn, dict):
                    name = str(fn.get("name") or "")
                if not name:
                    name = str(call.get("name") or "")
                name = name.strip()[:80]
                if name:
                    tool_counts[name] += 1
    tools = [{"name": n, "count": c} for n, c in tool_counts.most_common(24)]
    return {
        "context_id": context_id,
        "exists": turns > 0,
        "bytes": chars_sum,
        "updated_at": last_ts,
        "turns": int(stats.get("turns") or turns),
        "messages": int(stats.get("messages") or 0),
        "chars": int(stats.get("chars") or 0),
        "budget_chars": int(stats.get("budget_chars") or 0),
        "pct": int(stats.get("pct") or 0),
        "empty": bool(stats.get("empty")),
        "compressed_count": compressed_count,
        "last_model": last_model,
        "last_ts": last_ts,
        "role_counts": dict(role_counts),
        "tools": tools,
    }


def inspect_context(
    user_id: str | int,
    context_id: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    stats = session_stats(user_id, context_id, data_dir=data_dir)
    if data_dir is None:
        try:
            from infrastructure.postgres_db import postgres_enabled

            if postgres_enabled():
                return _inspect_context_pg(user_id, context_id, stats)
        except Exception:
            pass
    path = session_path(user_id, context_id, data_dir=data_dir)
    file_meta = inspect_session_file(path) if path.is_file() else {
        "turns_file": 0,
        "compressed_count": 0,
        "last_model": "",
        "last_ts": None,
        "role_counts": {},
        "tools": [],
        "tool_names": [],
    }
    try:
        size = path.stat().st_size if path.is_file() else 0
    except OSError:
        size = 0
    return {
        "context_id": context_id,
        "exists": path.is_file(),
        "bytes": size,
        "updated_at": _utc_from_mtime(path) if path.is_file() else None,
        "turns": int(stats.get("turns") or 0),
        "messages": int(stats.get("messages") or 0),
        "chars": int(stats.get("chars") or 0),
        "budget_chars": int(stats.get("budget_chars") or 0),
        "pct": int(stats.get("pct") or 0),
        "empty": bool(stats.get("empty")),
        "compressed_count": int(file_meta.get("compressed_count") or 0),
        "last_model": file_meta.get("last_model") or "",
        "last_ts": file_meta.get("last_ts"),
        "role_counts": file_meta.get("role_counts") or {},
        "tools": file_meta.get("tools") or [],
    }


def _discover_user_ids(*, data_dir: Path | None = None) -> set[str]:
    root = _project_data_dir(data_dir)
    ids: set[str] = set()
    if data_dir is None:
        try:
            from infrastructure.postgres_db import db_cursor, postgres_enabled

            if postgres_enabled():
                with db_cursor(is_admin=True) as cur:
                    for table in (
                        "user_profiles",
                        "authorized_users",
                        "session_turns",
                        "users_state",
                        "reminders",
                        "note_drafts",
                    ):
                        cur.execute(f"SELECT DISTINCT user_id FROM {table}")
                        for row in cur.fetchall():
                            if row[0] is not None:
                                ids.add(str(int(row[0])))
        except Exception:
            pass
    sess = sessions_root(data_dir)
    if sess.is_dir():
        for p in sess.iterdir():
            if p.is_dir() and p.name.isdigit():
                ids.add(p.name)
    for uid in read_users_state(data_dir=data_dir):
        ids.add(str(uid))
    for ev in read_recent(limit=200, data_dir=data_dir):
        if ev.get("user_id") is not None:
            ids.add(str(ev["user_id"]))
    auth_file = root / "authorized_users.json"
    if auth_file.is_file():
        try:
            raw = json.loads(auth_file.read_text(encoding="utf-8"))
            for x in (raw.get("user_ids") if isinstance(raw, dict) else raw) or []:
                ids.add(str(int(x)))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            pass
    for uid in _profiles_by_user(data_dir):
        if str(uid).isdigit():
            ids.add(str(uid))
    return ids


def _authorized_ids() -> set[int]:
    try:
        from domain import auth

        return {int(x) for x in auth.get_authorized_store().authorized_user_ids()}
    except Exception:
        return set()


def _rag_counts_by_user() -> dict[str, dict[str, int]]:
    try:
        from infrastructure import user_rag

        return user_rag.counts_by_user()
    except Exception:
        return {}


def _reminder_counts_by_user(backend) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "active": 0})
    try:
        from infrastructure import reminder_repo

        for rem in reminder_repo.list_reminders(backend):
            uid = rem.get("user_id")
            if uid is None:
                continue
            key = str(uid)
            out[key]["total"] += 1
            if not rem.get("stopped"):
                out[key]["active"] += 1
            uname = rem.get("user_name") or rem.get("username")
            if uname:
                out[key]["username"] = str(uname)[:64]
    except Exception:
        pass
    return out


def _draft_counts_by_user(data_dir: Path | None = None) -> dict[str, int]:
    if data_dir is None:
        try:
            from infrastructure.postgres_db import db_cursor, postgres_enabled

            if postgres_enabled():
                with db_cursor(is_admin=True) as cur:
                    cur.execute(
                        """
                        SELECT user_id, COUNT(*) FROM note_drafts
                        WHERE status = 'pending'
                        GROUP BY user_id
                        """
                    )
                    return {str(row[0]): int(row[1]) for row in cur.fetchall()}
        except Exception:
            pass
    root = _project_data_dir(data_dir) / "note_drafts"
    out: Counter[str] = Counter()
    if not root.is_dir():
        return {}
    for path in root.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if str(data.get("status") or "") != "pending":
            continue
        try:
            out[str(int(data.get("user_id")))] += 1
        except (TypeError, ValueError):
            continue
    return dict(out)


def _profiles_by_user(data_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """Load paywall profiles (tariff / referrals). Prefer in-memory store; fall back to file."""
    out: dict[str, dict[str, Any]] = {}
    try:
        from domain import user_profile

        for key, prof in user_profile.get_profile_store().all_profiles().items():
            if isinstance(prof, dict):
                out[str(key)] = prof
    except Exception:
        pass
    if out:
        return out
    root = _project_data_dir(data_dir)
    path = root / "user_profiles.json"
    if not path.is_file():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    profiles = raw.get("profiles") if isinstance(raw, dict) and "profiles" in raw else raw
    if not isinstance(profiles, dict):
        return out
    for key, val in profiles.items():
        if isinstance(val, dict):
            out[str(key)] = val
    return out


def _usernames_from_activity_log(log_path: Path | None) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not log_path or not log_path.is_file():
        return out
    try:
        lines = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-2000:]
    except OSError:
        return out
    for line in lines:
        redacted = redact_activity_line(line)
        meta = redacted.split(" | ", 1)[0]
        m = _LOG_USER_RE.search(meta)
        if not m:
            continue
        uid = m.group("uid")
        entry = out.setdefault(uid, {})
        uname = (m.group("uname") or "").strip()
        if uname:
            entry["username"] = uname[:64]
        try:
            entry["chat_id"] = int(m.group("cid"))
        except (TypeError, ValueError):
            pass
    return out


def build_users_overview(
    *,
    data_dir: Path | None = None,
    reminder_backend=None,
    activity_log: Path | None = None,
) -> list[dict[str, Any]]:
    live = read_live(data_dir=data_dir) or {}
    queue = read_queue(data_dir=data_dir)
    queued_by_user = {str(q.get("user_id")): i + 1 for i, q in enumerate(queue) if q.get("user_id") is not None}
    queued_by_chat = {str(q.get("chat_id")): i + 1 for i, q in enumerate(queue) if q.get("chat_id") is not None}
    states = read_users_state(data_dir=data_dir)
    auth_ids = _authorized_ids()
    rag = _rag_counts_by_user()
    rem = _reminder_counts_by_user(reminder_backend) if reminder_backend is not None else {}
    drafts = _draft_counts_by_user(data_dir)
    profiles = _profiles_by_user(data_dir)
    from_log = _usernames_from_activity_log(activity_log)

    users: list[dict[str, Any]] = []
    for uid in sorted(_discover_user_ids(data_dir=data_dir), key=lambda x: int(x) if x.isdigit() else x):
        st = states.get(uid) or {}
        log_meta = from_log.get(uid) or {}
        rem_meta = rem.get(uid) or {}
        prof = profiles.get(uid) or {}
        username = (
            st.get("username")
            or rem_meta.get("username")
            or log_meta.get("username")
            or (prof.get("username") or "")
            or ""
        )
        chat_id = st.get("chat_id") or log_meta.get("chat_id")
        ui_mode = st.get("ui_mode")
        if ui_mode is not None:
            try:
                ui_mode = int(ui_mode)
                if ui_mode == 3:
                    ui_mode = 2
            except (TypeError, ValueError):
                pass
        chat_max = bool(st.get("chat_max"))
        deep_research = bool(st.get("deep_research"))
        is_vip = bool(prof.get("is_vip"))
        refs = prof.get("referrals") if isinstance(prof.get("referrals"), list) else []
        referral_count = len(refs)
        referred_by = prof.get("referred_by")
        try:
            referred_by = int(referred_by) if referred_by is not None else None
        except (TypeError, ValueError):
            referred_by = None
        daily_usage = prof.get("daily_usage") if isinstance(prof.get("daily_usage"), dict) else {}
        obs_unlocked = bool(prof.get("obsidian_unlocked"))
        tariff = "Free"
        balance_rub = 0
        partner_balance_rub = 0.0
        vip_until = None
        max_until = None
        quota_windows: dict[str, Any] = {}
        shop_summary: dict[str, Any] = {
            "spent_rub": 0,
            "topup_rub": 0,
            "purchases_count": 0,
            "last_sku": "",
            "last_purchase_at": "",
        }
        if prof:
            try:
                from domain import user_profile as up_mod
                from config import paywall_max_mult, paywall_vip_mult

                mult = up_mod.subscription_mult(prof)
                if mult >= paywall_max_mult():
                    tariff = "MAX"
                elif mult >= paywall_vip_mult() or is_vip:
                    tariff = "VIP"
                    is_vip = True
                balance_rub = int(prof.get("balance_rub") or 0)
                vip_until = prof.get("vip_until")
                max_until = prof.get("max_until")
                ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
                try:
                    partner_balance_rub = float(ps.get("balance_rub") or 0)
                except (TypeError, ValueError):
                    partner_balance_rub = 0.0
                qs = prof.get("quota_state") if isinstance(prof.get("quota_state"), dict) else {}
                packs = qs.get("purchased_packs") if isinstance(qs.get("purchased_packs"), dict) else {}
                bonus = qs.get("bonus_pool") if isinstance(qs.get("bonus_pool"), dict) else {}
                kinds = ("smart_chat", "max_chat", "images", "reminders")
                quotas: dict[str, Any] = {}
                for kind in kinds:
                    try:
                        rem = up_mod.layered_remaining(prof, kind)
                    except Exception:
                        rem = {}
                    day = rem.get("day") if isinstance(rem.get("day"), dict) else {}
                    win = rem.get("window_5h") if isinstance(rem.get("window_5h"), dict) else {}
                    mon = rem.get("month") if isinstance(rem.get("month"), dict) else {}
                    quotas[kind] = {
                        "win5h_used": int(win.get("used") or 0),
                        "win5h_limit": win.get("limit"),
                        "day_used": int(day.get("used") or 0),
                        "day_limit": day.get("limit"),
                        "month_used": int(mon.get("used") or 0),
                        "month_limit": mon.get("limit"),
                        "pack_bonus": int(packs.get(kind) or 0),
                        "one_bonus": int(bonus.get(kind) or rem.get("bonus_pool") or 0),
                    }
                quota_windows = {
                    "kinds": quotas,
                    "purchased_packs": {k: int(packs.get(k) or 0) for k in kinds},
                    "bonus_pool": {k: int(bonus.get(k) or 0) for k in kinds},
                }
                ledger = list(ps.get("shop_ledger") or [])
                spent = 0
                topup = 0
                purchases = 0
                last_sku = ""
                last_at = ""
                for row in ledger:
                    if not isinstance(row, dict):
                        continue
                    try:
                        amt = float(row.get("amount") or 0)
                    except (TypeError, ValueError):
                        amt = 0.0
                    sku = str(row.get("sku") or "")
                    if amt < 0:
                        spent += int(abs(amt))
                        purchases += 1
                        if not last_at:
                            last_sku = sku
                            last_at = str(row.get("ts") or "")
                    elif amt > 0 and (sku.startswith("topup_") or "topup" in str(row.get("note") or "").lower()):
                        topup += int(amt)
                shop_summary = {
                    "spent_rub": spent,
                    "topup_rub": topup,
                    "purchases_count": purchases,
                    "last_sku": last_sku,
                    "last_purchase_at": last_at,
                }
            except Exception:
                if is_vip:
                    tariff = "VIP"
        contexts = {
            ctx: inspect_context(uid, ctx, data_dir=data_dir) for ctx in CONTEXT_ORDER
        }
        status = "idle"
        queue_pos = None
        active_turns = live.get("active_turns") if isinstance(live.get("active_turns"), list) else []
        if any(str(t.get("user_id")) == uid for t in active_turns if isinstance(t, dict)):
            status = "running"
        elif live.get("turn_id") and str(live.get("user_id")) == uid:
            status = "running"
        elif uid in queued_by_user:
            status = "queued"
            queue_pos = queued_by_user[uid]
        elif chat_id is not None and str(chat_id) in queued_by_chat:
            status = "queued"
            queue_pos = queued_by_chat[str(chat_id)]

        last_seen = st.get("last_seen_at")
        if not last_seen:
            times = [c.get("updated_at") for c in contexts.values() if c.get("updated_at")]
            last_seen = max(times) if times else None

        users.append(
            {
                "user_id": int(uid) if uid.isdigit() else uid,
                "username": username,
                "chat_id": chat_id,
                "obsidian_authorized": (
                    (int(uid) in auth_ids if uid.isdigit() else False) or obs_unlocked
                ),
                "tariff": tariff,
                "is_vip": is_vip or tariff == "VIP",
                "vip_until": vip_until,
                "max_until": max_until,
                "balance_rub": balance_rub,
                "partner_balance_rub": round(partner_balance_rub, 2),
                "referral_count": referral_count,
                "referred_by": referred_by,
                "referrals": [int(x) for x in refs if str(x).lstrip("-").isdigit()],
                "daily_usage": {
                    "date": str(daily_usage.get("date") or ""),
                    "smart_chat": int(daily_usage.get("smart_chat") or 0),
                    "max_chat": int(daily_usage.get("max_chat") or 0),
                    "images": int(daily_usage.get("images") or 0),
                    "reminders": int(daily_usage.get("reminders") or 0),
                },
                "quota_windows": quota_windows,
                "shop_summary": shop_summary,
                "deep_research": deep_research,
                "current_mode": ui_mode,
                "chat_max": chat_max,
                "active_context_id": st.get("active_context_id"),
                "last_action": st.get("last_action"),
                "last_seen_at": last_seen,
                "status": status,
                "queue_pos": queue_pos,
                "rag_docs": int((rag.get(uid) or {}).get("docs") or 0),
                "rag_chunks": int((rag.get(uid) or {}).get("chunks") or 0),
                "reminders_active": int(rem_meta.get("active") or 0),
                "reminders_total": int(rem_meta.get("total") or 0),
                "drafts_pending": int(drafts.get(uid) or 0),
                "contexts": contexts,
            }
        )
    buckets: dict[int, list[dict[str, Any]]] = {0: [], 1: [], 2: []}
    for u in users:
        rank = 0 if u["status"] == "running" else 1 if u["status"] == "queued" else 2
        buckets[rank].append(u)
    ordered: list[dict[str, Any]] = []
    for rank in (0, 1, 2):
        ordered.extend(sorted(buckets[rank], key=lambda x: x.get("last_seen_at") or "", reverse=True))
    return ordered


def modes_catalog(*, ready_ids: list[str] | None = None) -> list[dict[str, Any]]:
    from config import chat_model, image_model_anime, image_model_qwen, jev_enabled, jev_model, stt_model, vision_model

    ready = set(ready_ids or [])
    normal = chat_model(chat_max=False)
    mx = chat_model(chat_max=True)
    qwen_img = image_model_qwen()
    anime_img = image_model_anime()
    vlm = vision_model()
    stt = stt_model()
    jev = jev_model()
    jev_on = jev_enabled()

    def row(
        *,
        key: str,
        label: str,
        mode: int,
        context_id: str,
        access: str,
        model: str,
        tools: list[str],
        chat_max: bool = False,
    ) -> dict[str, Any]:
        return {
            "key": key,
            "label": label,
            "mode": mode,
            "chat_max": chat_max,
            "context_id": context_id,
            "access": access,
            "model": model,
            "model_ready": model in ready,
            "tools": tools,
        }

    return [
        row(
            key="mode_1",
            label="Mode 1 — Reminders",
            mode=1,
            context_id=CONTEXT_MODE_1,
            access="public",
            model=normal,
            tools=["create_reminder", "list_reminders", "cancel_reminder", "calendar_now", "user_memory_search"],
        ),
        row(
            key="mode_2",
            label="Mode 2 — Unified Obsidian",
            mode=2,
            context_id=CONTEXT_MODE_OBSIDIAN,
            access="registration",
            model=normal,
            tools=[
                "vault_rag_search",
                "vault_grep",
                "obsidian_*",
                "prepare_note_draft",
                "calendar_now",
                "voice_notes_buffer",
            ],
        ),
        row(
            key="mode_4",
            label="Mode 4 — Smart chat + Deep Research",
            mode=4,
            context_id=CONTEXT_MODE_4,
            access="public",
            model=normal,
            tools=[
                "web/scrapling/playwright",
                "jupyter_exec",
                "duckdb_query",
                "workspace_*",
                "deep_research",
                "image_search",
                "generate_image_qwen",
                "list_skills",
                "load_skill",
                "write_skill",
            ],
        ),
        row(
            key="mode_4_max",
            label="Mode 4 MAX — Uncensored + Anime + OpenOSINT",
            mode=4,
            chat_max=True,
            context_id=CONTEXT_MODE_4_MAX,
            access="public_toggle",
            model=mx,
            tools=[
                "web/scrapling/playwright",
                "jupyter_exec",
                "workspace_*",
                "deep_research",
                "image_search",
                "openosint_list_tools",
                "openosint_run",
                "generate_image_qwen",
                "generate_image_anime",
                "list_skills",
                "load_skill",
                "write_skill",
                "sdcpp-anime-wai",
            ],
        ),
        {
            "key": "aux_models",
            "label": "Aux models",
            "image_qwen": qwen_img,
            "image_qwen_ready": qwen_img in ready,
            "image_anime": anime_img,
            "image_anime_ready": anime_img in ready,
            "vision": vlm,
            "vision_ready": vlm in ready,
            "stt": stt,
            "jev": jev,
            "jev_enabled": jev_on,
            "jev_ready": jev_on and (jev in ready or any(jev in r or r in jev for r in ready)),
        },
    ]


def recent_turns_merged(
    *,
    limit: int = 50,
    data_dir: Path | None = None,
) -> list[dict[str, Any]]:
    cap = max(1, min(int(limit), 200))
    events = read_recent(limit=cap, data_dir=data_dir)
    if len(events) >= cap:
        return events

    # Fallback: synthesize from session files (metadata only).
    synth: list[dict[str, Any]] = []
    root = sessions_root(data_dir)
    if root.is_dir():
        for user_dir in root.iterdir():
            if not user_dir.is_dir():
                continue
            for path in user_dir.glob("*.jsonl"):
                ctx = path.stem
                if ctx not in VALID_CONTEXT_IDS:
                    continue
                meta = inspect_session_file(path)
                if not meta.get("turns_file"):
                    continue
                synth.append(
                    {
                        "ts": meta.get("last_ts") or _utc_from_mtime(path),
                        "ended_at": meta.get("last_ts") or _utc_from_mtime(path),
                        "user_id": int(user_dir.name) if user_dir.name.isdigit() else user_dir.name,
                        "username": "",
                        "chat_id": None,
                        "mode": None,
                        "chat_max": ctx == CONTEXT_MODE_4_MAX,
                        "model": meta.get("last_model") or "",
                        "source": "session",
                        "tools": meta.get("tool_names") or [],
                        "duration_ms": None,
                        "ok": True,
                        "error": None,
                        "context_id": ctx,
                        "messages_count": sum((meta.get("role_counts") or {}).values()),
                        "synthetic": True,
                    }
                )
    synth.sort(key=lambda x: x.get("ended_at") or x.get("ts") or "", reverse=True)
    seen = {(e.get("user_id"), e.get("ended_at"), tuple(e.get("tools") or [])) for e in events}
    for s in synth:
        key = (s.get("user_id"), s.get("ended_at"), tuple(s.get("tools") or []))
        if key in seen:
            continue
        events.append(s)
        if len(events) >= cap:
            break
    return events[:cap]


def assert_no_content_leak(payload: Any) -> None:
    """Raise AssertionError if forbidden content-like keys appear nested."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            if k in _FORBIDDEN_IN_OUTPUT:
                raise AssertionError(f"forbidden key: {k}")
            assert_no_content_leak(v)
    elif isinstance(payload, list):
        for item in payload:
            assert_no_content_leak(item)
