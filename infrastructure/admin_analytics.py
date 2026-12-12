from __future__ import annotations

import os
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from infrastructure.admin_inspector import build_users_overview
from infrastructure.usage_tracker import read_recent


def _host_resources(*, data_dir: Path | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"cpu_percent": None, "ram": None, "disk": None}
    try:
        import psutil  # type: ignore

        out["cpu_percent"] = float(psutil.cpu_percent(interval=0.05))
        mem = psutil.virtual_memory()
        out["ram"] = {
            "used_bytes": int(mem.used),
            "total_bytes": int(mem.total),
            "percent": float(mem.percent),
        }
    except Exception:
        try:
            load1, _, _ = os.getloadavg()
            out["cpu_percent"] = round(float(load1) * 10.0, 1)
            out["cpu_note"] = "loadavg*10 (psutil unavailable)"
        except Exception:
            pass
        try:
            page = os.sysconf("SC_PAGE_SIZE")
            phys = os.sysconf("SC_PHYS_PAGES")
            avail = os.sysconf("SC_AVPHYS_PAGES")
            total = int(page) * int(phys)
            free = int(page) * int(avail)
            used = max(0, total - free)
            out["ram"] = {
                "used_bytes": used,
                "total_bytes": total,
                "percent": round(100.0 * used / total, 1) if total else 0.0,
            }
        except Exception:
            pass

    root = Path(data_dir) if data_dir is not None else None
    if root is None:
        try:
            from config import data_dir as cfg_data_dir

            root = Path(cfg_data_dir())
        except Exception:
            root = Path(__file__).resolve().parent.parent / "data"
    try:
        usage = shutil.disk_usage(str(root if root.exists() else root.parent))
        out["disk"] = {
            "path": str(root),
            "used_bytes": int(usage.used),
            "total_bytes": int(usage.total),
            "percent": round(100.0 * usage.used / usage.total, 1) if usage.total else 0.0,
        }
    except OSError:
        out["disk"] = {"path": str(root), "used_bytes": 0, "total_bytes": 0, "percent": 0.0}
    return out


def _tool_freqs(events: list[dict[str, Any]], *, top: int = 20) -> list[dict[str, Any]]:
    counts: Counter[str] = Counter()
    turns_with_tool: Counter[str] = Counter()
    for ev in events:
        tools = ev.get("tools") or []
        names: set[str] = set()
        if isinstance(tools, list):
            for t in tools:
                if isinstance(t, str):
                    counts[t] += 1
                    names.add(t)
                elif isinstance(t, dict) and t.get("name"):
                    name = str(t.get("name"))
                    n = int(t.get("count") or 1)
                    counts[name] += max(1, n)
                    names.add(name)
        for name in names:
            turns_with_tool[name] += 1
    ranked = counts.most_common(max(1, min(int(top), 100)))
    highlight = ("generate_image_qwen", "generate_image_anime", "load_skill", "write_skill")
    return [
        {
            "name": name,
            "calls": int(n),
            "turns": int(turns_with_tool.get(name, 0)),
            "highlight": name in highlight or name.startswith("generate_image_"),
        }
        for name, n in ranked
    ]


def _skills_from_turns(events: list[dict[str, Any]]) -> dict[str, int]:
    loads: Counter[str] = Counter()
    for ev in events:
        tools = ev.get("tools") or []
        if not isinstance(tools, list):
            continue
        hit = False
        for t in tools:
            if t == "load_skill" or (isinstance(t, dict) and t.get("name") == "load_skill"):
                hit = True
                break
        if hit:
            loads["load_skill"] += 1
    return dict(loads)


def _sku_meta(sku_id: str) -> dict[str, str]:
    try:
        from domain.shop_catalog import get_sku

        sku = get_sku(sku_id)
        if sku:
            return {"title": sku.title, "kind": sku.kind}
    except Exception:
        pass
    sid = str(sku_id or "")
    kind = "other"
    if sid.startswith("topup_") or sid.startswith("topup"):
        kind = "topup"
    elif sid.startswith("sub_"):
        kind = "sub"
    elif sid.startswith("pack_"):
        kind = "pack"
    elif sid.startswith("one_"):
        kind = "one"
    elif sid.startswith("gift_"):
        kind = "gift"
    elif sid.startswith("reset"):
        kind = "reset"
    elif sid.startswith("partner_"):
        kind = "partner"
    return {"title": sid or "—", "kind": kind}


def _mode_bucket(ev: dict[str, Any]) -> str:
    src = str(ev.get("source") or "")
    if src.startswith("deep_research"):
        return "deep_research"
    mode = ev.get("mode")
    try:
        mode_i = int(mode) if mode is not None else None
    except (TypeError, ValueError):
        mode_i = None
    if mode_i == 1:
        return "mode_1"
    if mode_i in (2, 3):
        return "mode_obsidian"
    if mode_i == 4 and bool(ev.get("chat_max")):
        return "mode_4_max"
    if mode_i == 4:
        return "mode_4"
    return "other"


def _build_shop_analytics(users: list[dict[str, Any]]) -> dict[str, Any]:
    empty = {
        "totals": {
            "spent_rub": 0,
            "topup_rub": 0,
            "purchases_count": 0,
            "buyers_count": 0,
            "active_vip": 0,
            "active_max": 0,
            "gifts_issued": 0,
            "gifts_redeemed": 0,
            "pending_payouts_rub": 0.0,
            "paid_out_rub": 0.0,
        },
        "by_sku": [],
        "recent_ledger": [],
        "user_purchases": [],
        "gifts": [],
        "payouts": [],
        "accruals": [],
    }
    try:
        from domain import user_profile as up_mod
    except Exception:
        return empty

    sku_stats: dict[str, dict[str, Any]] = {}
    ledger_rows: list[dict[str, Any]] = []
    user_purchases: list[dict[str, Any]] = []
    gifts: list[dict[str, Any]] = []
    payouts: list[dict[str, Any]] = []
    accruals: list[dict[str, Any]] = []
    buyers: set[str] = set()
    spent_total = 0
    topup_total = 0
    purchases_count = 0
    active_vip = 0
    active_max = 0
    pending_payouts = 0.0
    paid_out = 0.0
    gifts_issued = 0
    gifts_redeemed = 0

    for u in users:
        uid = u.get("user_id")
        try:
            uid_i = int(uid)
        except (TypeError, ValueError):
            continue
        try:
            prof = up_mod.get_profile_store().get(uid_i) or {}
        except Exception:
            continue
        if not prof:
            continue
        username = str(u.get("username") or prof.get("username") or "")
        tariff = str(u.get("tariff") or "Free")
        if tariff == "MAX":
            active_max += 1
        elif tariff == "VIP":
            active_vip += 1
        ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
        qs = prof.get("quota_state") if isinstance(prof.get("quota_state"), dict) else {}
        packs = qs.get("purchased_packs") if isinstance(qs.get("purchased_packs"), dict) else {}
        bonus = qs.get("bonus_pool") if isinstance(qs.get("bonus_pool"), dict) else {}
        ledger = list(ps.get("shop_ledger") or [])
        spent = 0
        topup = 0
        buys = 0
        skus_bought: Counter[str] = Counter()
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
            meta = _sku_meta(sku)
            note = str(row.get("note") or "")[:120]
            ts = str(row.get("ts") or "")
            entry = {
                "ts": ts,
                "user_id": uid_i,
                "username": username,
                "sku": sku,
                "title": meta["title"],
                "kind": meta["kind"],
                "amount": amt,
                "balance_after": int(row.get("balance_after") or 0),
                "note": note,
            }
            ledger_rows.append(entry)
            if amt < 0:
                spent += int(abs(amt))
                buys += 1
                purchases_count += 1
                buyers.add(str(uid_i))
                skus_bought[sku] += 1
                if not last_at:
                    last_sku = sku
                    last_at = ts
                st = sku_stats.setdefault(
                    sku,
                    {
                        "sku": sku,
                        "title": meta["title"],
                        "kind": meta["kind"],
                        "count": 0,
                        "revenue_rub": 0,
                        "buyers": set(),
                    },
                )
                st["count"] += 1
                st["revenue_rub"] += int(abs(amt))
                st["buyers"].add(str(uid_i))
            elif amt > 0 and (sku.startswith("topup_") or "topup" in note.lower()):
                topup += int(amt)
                topup_total += int(amt)
                st = sku_stats.setdefault(
                    sku,
                    {
                        "sku": sku,
                        "title": meta["title"],
                        "kind": "topup",
                        "count": 0,
                        "revenue_rub": 0,
                        "buyers": set(),
                    },
                )
                st["count"] += 1
                st["buyers"].add(str(uid_i))
        spent_total += spent
        if buys or topup or packs or bonus:
            user_purchases.append(
                {
                    "user_id": uid_i,
                    "username": username,
                    "tariff": tariff,
                    "vip_until": prof.get("vip_until"),
                    "max_until": prof.get("max_until"),
                    "balance_rub": int(prof.get("balance_rub") or 0),
                    "spent_rub": spent,
                    "topup_rub": topup,
                    "purchases_count": buys,
                    "last_purchase_at": last_at,
                    "last_sku": last_sku,
                    "purchased_packs": {
                        k: int(packs.get(k) or 0)
                        for k in ("smart_chat", "max_chat", "images", "reminders")
                    },
                    "bonus_pool": {
                        k: int(bonus.get(k) or 0)
                        for k in ("smart_chat", "max_chat", "images", "reminders")
                    },
                    "skus_bought": [
                        {"sku": s, "count": c, "title": _sku_meta(s)["title"]}
                        for s, c in skus_bought.most_common(12)
                    ],
                }
            )
        for gift in list(ps.get("gift_codes") or []):
            if not isinstance(gift, dict):
                continue
            gifts_issued += 1
            redeemed = gift.get("redeemed_by") is not None
            if redeemed:
                gifts_redeemed += 1
            gifts.append(
                {
                    "code": str(gift.get("code") or ""),
                    "sku": str(gift.get("sku") or ""),
                    "issuer": int(gift.get("issuer") or uid_i),
                    "created_at": str(gift.get("created_at") or ""),
                    "redeemed_by": gift.get("redeemed_by"),
                    "redeemed_at": gift.get("redeemed_at"),
                }
            )
        for row in list(ps.get("payouts") or []):
            if not isinstance(row, dict):
                continue
            try:
                amount = float(row.get("amount") or 0)
            except (TypeError, ValueError):
                amount = 0.0
            status = str(row.get("status") or "")
            if status == "pending":
                pending_payouts += amount
            else:
                paid_out += amount
            payouts.append(
                {
                    "ts": str(row.get("ts") or ""),
                    "user_id": uid_i,
                    "username": username,
                    "amount": amount,
                    "method": str(row.get("method") or "")[:80],
                    "status": status[:40],
                    "details": str(row.get("details") or "")[:120],
                }
            )
        for row in list(ps.get("accruals") or []):
            if not isinstance(row, dict):
                continue
            try:
                bonus_amt = float(row.get("bonus") or 0)
                payment = float(row.get("payment") or 0)
            except (TypeError, ValueError):
                bonus_amt = 0.0
                payment = 0.0
            accruals.append(
                {
                    "ts": str(row.get("ts") or ""),
                    "referrer_id": uid_i,
                    "username": username,
                    "from_user": row.get("from_user"),
                    "payment": payment,
                    "bonus": bonus_amt,
                    "rate": row.get("rate"),
                }
            )

    by_sku = []
    for st in sku_stats.values():
        by_sku.append(
            {
                "sku": st["sku"],
                "title": st["title"],
                "kind": st["kind"],
                "count": int(st["count"]),
                "revenue_rub": int(st["revenue_rub"]),
                "buyers": len(st["buyers"]),
            }
        )
    by_sku.sort(key=lambda x: (-int(x["revenue_rub"]), -int(x["count"]), str(x["sku"])))
    ledger_rows.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
    user_purchases.sort(key=lambda x: (-int(x["spent_rub"]), -int(x["purchases_count"])))
    gifts.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    payouts.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
    accruals.sort(key=lambda x: str(x.get("ts") or ""), reverse=True)
    return {
        "totals": {
            "spent_rub": spent_total,
            "topup_rub": topup_total,
            "purchases_count": purchases_count,
            "buyers_count": len(buyers),
            "active_vip": active_vip,
            "active_max": active_max,
            "gifts_issued": gifts_issued,
            "gifts_redeemed": gifts_redeemed,
            "pending_payouts_rub": round(pending_payouts, 2),
            "paid_out_rub": round(paid_out, 2),
        },
        "by_sku": by_sku[:40],
        "recent_ledger": ledger_rows[:100],
        "user_purchases": user_purchases[:100],
        "gifts": gifts[:80],
        "payouts": payouts[:80],
        "accruals": accruals[:80],
    }


def _build_user_usage(
    users: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_user: dict[str, dict[str, Any]] = {}
    for u in users:
        uid = str(u.get("user_id"))
        qw = u.get("quota_windows") if isinstance(u.get("quota_windows"), dict) else {}
        kinds = qw.get("kinds") if isinstance(qw.get("kinds"), dict) else {}
        by_user[uid] = {
            "user_id": u.get("user_id"),
            "username": u.get("username") or "",
            "tariff": u.get("tariff") or "Free",
            "current_mode": u.get("current_mode"),
            "chat_max": bool(u.get("chat_max")),
            "last_seen_at": u.get("last_seen_at"),
            "status": u.get("status") or "idle",
            "turns_total": 0,
            "turns_ok": 0,
            "turns_err": 0,
            "avg_duration_ms": 0,
            "total_duration_ms": 0,
            "modes_used": Counter(),
            "models_used": Counter(),
            "tools_used": Counter(),
            "quotas": kinds,
        }
    for ev in events:
        uid = str(ev.get("user_id"))
        if uid not in by_user:
            by_user[uid] = {
                "user_id": ev.get("user_id"),
                "username": ev.get("username") or "",
                "tariff": "Free",
                "current_mode": ev.get("mode"),
                "chat_max": bool(ev.get("chat_max")),
                "last_seen_at": ev.get("ended_at") or ev.get("ts"),
                "status": "idle",
                "turns_total": 0,
                "turns_ok": 0,
                "turns_err": 0,
                "avg_duration_ms": 0,
                "total_duration_ms": 0,
                "modes_used": Counter(),
                "models_used": Counter(),
                "tools_used": Counter(),
                "quotas": {},
            }
        row = by_user[uid]
        if ev.get("username") and not row.get("username"):
            row["username"] = ev.get("username")
        row["turns_total"] += 1
        if ev.get("ok"):
            row["turns_ok"] += 1
        else:
            row["turns_err"] += 1
        try:
            dur = int(ev.get("duration_ms") or 0)
        except (TypeError, ValueError):
            dur = 0
        row["total_duration_ms"] += max(0, dur)
        row["modes_used"][_mode_bucket(ev)] += 1
        model = str(ev.get("model") or "").strip()
        if model:
            row["models_used"][model] += 1
        tools = ev.get("tools") or []
        counts = ev.get("tool_counts") if isinstance(ev.get("tool_counts"), dict) else {}
        if counts:
            for name, n in counts.items():
                row["tools_used"][str(name)] += max(1, int(n or 1))
        elif isinstance(tools, list):
            for t in tools:
                if isinstance(t, str) and t:
                    row["tools_used"][t] += 1
                elif isinstance(t, dict) and t.get("name"):
                    row["tools_used"][str(t["name"])] += int(t.get("count") or 1)

    out: list[dict[str, Any]] = []
    for row in by_user.values():
        total = int(row["turns_total"] or 0)
        avg = int(row["total_duration_ms"] / total) if total else 0
        modes = dict(row["modes_used"].most_common())
        models = dict(row["models_used"].most_common(8))
        tools = [
            {"name": n, "count": c}
            for n, c in row["tools_used"].most_common(12)
        ]
        out.append(
            {
                "user_id": row["user_id"],
                "username": row["username"],
                "tariff": row["tariff"],
                "current_mode": row["current_mode"],
                "chat_max": row["chat_max"],
                "last_seen_at": row["last_seen_at"],
                "status": row["status"],
                "turns_total": total,
                "turns_ok": int(row["turns_ok"]),
                "turns_err": int(row["turns_err"]),
                "avg_duration_ms": avg,
                "total_duration_ms": int(row["total_duration_ms"]),
                "modes_used": modes,
                "models_used": models,
                "tools_used": tools,
                "quotas": row.get("quotas") or {},
            }
        )
    out.sort(key=lambda x: (-int(x["turns_total"]), -int(x["total_duration_ms"])))
    return out


def _build_agents_board(
    *,
    users: list[dict[str, Any]],
    events: list[dict[str, Any]],
    mainw: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    from infrastructure.admin_inspector import modes_catalog
    from infrastructure.usage_tracker import read_live, read_queue

    ready_ids = list((mainw or {}).get("ready_ids") or [])
    modes = modes_catalog(ready_ids=ready_ids)
    live = read_live() or {}
    active = live.get("active_turns") if isinstance(live.get("active_turns"), list) else []
    if not active and live.get("turn_id"):
        active = [live]
    queue = read_queue()

    def agent_key_from_turn(t: dict[str, Any]) -> str:
        key = _mode_bucket(t)
        if key == "mode_obsidian":
            return "mode_2"
        return key

    board: dict[str, dict[str, Any]] = {}
    for m in modes:
        key = m.get("key")
        if key == "aux_models":
            continue
        board[str(key)] = {
            "key": key,
            "label": m.get("label"),
            "mode": m.get("mode"),
            "chat_max": bool(m.get("chat_max")),
            "model": m.get("model"),
            "model_ready": bool(m.get("model_ready")),
            "busy_count": 0,
            "queued_count": 0,
            "active_turns": [],
            "turns_24h": 0,
            "errors_24h": 0,
            "avg_ms": 0,
            "_dur_sum": 0,
        }
    board["deep_research"] = {
        "key": "deep_research",
        "label": "Deep Research",
        "mode": 4,
        "chat_max": False,
        "model": board.get("mode_4", {}).get("model") or "",
        "model_ready": board.get("mode_4", {}).get("model_ready") or False,
        "busy_count": 0,
        "queued_count": 0,
        "active_turns": [],
        "turns_24h": 0,
        "errors_24h": 0,
        "avg_ms": 0,
        "_dur_sum": 0,
    }
    aux = next((m for m in modes if m.get("key") == "aux_models"), {}) or {}
    for key, label, model, ready in (
        ("image_qwen", "Image Qwen", aux.get("image_qwen"), aux.get("image_qwen_ready")),
        ("image_anime", "Image Anime", aux.get("image_anime"), aux.get("image_anime_ready")),
        ("vision", "Vision", aux.get("vision"), aux.get("vision_ready")),
        ("stt", "STT", aux.get("stt"), None),
        ("jev", "JEV", aux.get("jev"), aux.get("jev_ready")),
    ):
        board[key] = {
            "key": key,
            "label": label,
            "mode": None,
            "chat_max": False,
            "model": model or "",
            "model_ready": bool(ready) if ready is not None else False,
            "busy_count": 0,
            "queued_count": 0,
            "active_turns": [],
            "turns_24h": 0,
            "errors_24h": 0,
            "avg_ms": 0,
            "_dur_sum": 0,
        }

    for t in active:
        if not isinstance(t, dict):
            continue
        key = agent_key_from_turn(t)
        slot = board.get(key) or board.get("mode_4")
        if not slot:
            continue
        slot["busy_count"] += 1
        slot["active_turns"].append(
            {
                "turn_id": t.get("turn_id"),
                "user_id": t.get("user_id"),
                "username": t.get("username") or "",
                "phase": t.get("phase"),
                "current_tool": t.get("current_tool"),
                "step": t.get("step"),
                "max_steps": t.get("max_steps"),
                "elapsed_ms": t.get("elapsed_ms"),
                "model": t.get("model"),
            }
        )
        tools = t.get("tools") or []
        for name in tools:
            tool = name if isinstance(name, str) else (name.get("name") if isinstance(name, dict) else "")
            if tool in ("generate_image_qwen",) and "image_qwen" in board:
                board["image_qwen"]["busy_count"] = max(board["image_qwen"]["busy_count"], 1)
            if tool in ("generate_image_anime",) and "image_anime" in board:
                board["image_anime"]["busy_count"] = max(board["image_anime"]["busy_count"], 1)

    for q in queue:
        if not isinstance(q, dict):
            continue
        uid = str(q.get("user_id") or "")
        u = next((x for x in users if str(x.get("user_id")) == uid), None)
        if not u:
            continue
        fake = {"mode": u.get("current_mode"), "chat_max": u.get("chat_max"), "source": ""}
        key = agent_key_from_turn(fake)
        if key in board:
            board[key]["queued_count"] += 1

    for ev in events:
        key = agent_key_from_turn(ev)
        slot = board.get(key)
        if not slot:
            continue
        slot["turns_24h"] += 1
        if not ev.get("ok"):
            slot["errors_24h"] += 1
        try:
            slot["_dur_sum"] += int(ev.get("duration_ms") or 0)
        except (TypeError, ValueError):
            pass

    out = []
    order = [
        "mode_1",
        "mode_2",
        "mode_4",
        "mode_4_max",
        "deep_research",
        "image_qwen",
        "image_anime",
        "vision",
        "stt",
        "jev",
    ]
    for key in order:
        slot = board.get(key)
        if not slot:
            continue
        turns = int(slot["turns_24h"] or 0)
        avg = int(slot["_dur_sum"] / turns) if turns else 0
        row = {k: v for k, v in slot.items() if k != "_dur_sum"}
        row["avg_ms"] = avg
        out.append(row)
    return out


def build_analytics(
    *,
    data_dir: Path | None = None,
    reminder_backend=None,
    activity_log: Path | None = None,
    mainw: dict[str, Any] | None = None,
    recent_limit: int = 200,
) -> dict[str, Any]:
    users = build_users_overview(
        data_dir=data_dir,
        reminder_backend=reminder_backend,
        activity_log=activity_log,
    )
    nodes = []
    edges = []
    top_referrers = []
    vip = 0
    free = 0
    max_tier = 0
    sums = {"images": 0, "smart_chat": 0, "max_chat": 0, "reminders": 0}
    balance_sum = 0
    partner_balance_sum = 0.0
    funnel = {"invited": 0, "trial": 0, "paid": 0}
    per_user_images = []
    try:
        from domain import user_profile as up_mod
    except Exception:
        up_mod = None
    for u in users:
        uid = u.get("user_id")
        refs = u.get("referrals") if isinstance(u.get("referrals"), list) else []
        ref_count = int(u.get("referral_count") or len(refs) or 0)
        referred_by = u.get("referred_by")
        is_vip = bool(u.get("is_vip"))
        tariff = "Free"
        partner_bal = 0.0
        balance_rub = int(u.get("balance_rub") or 0) if isinstance(u.get("balance_rub"), (int, float)) else 0
        if up_mod is not None:
            try:
                prof = up_mod.get_profile_store().get(int(uid)) or {}
                if not prof:
                    raise KeyError("no profile")
                mult = up_mod.subscription_mult(prof)
                from config import paywall_max_mult, paywall_vip_mult

                if mult >= paywall_max_mult():
                    tariff = "MAX"
                    max_tier += 1
                elif mult >= paywall_vip_mult() or is_vip:
                    tariff = "VIP"
                    vip += 1
                else:
                    free += 1
                balance_rub = int(prof.get("balance_rub") or 0)
                stats = up_mod.partner_funnel_stats(prof)
                partner_bal = float(stats.get("partner_balance") or 0)
                funnel["invited"] += int(stats.get("invited") or 0)
                funnel["trial"] += int(stats.get("trial") or 0)
                funnel["paid"] += int(stats.get("paid") or 0)
            except Exception:
                free += 1 if not is_vip else 0
                if is_vip:
                    vip += 1
                    tariff = "VIP"
        else:
            if is_vip:
                vip += 1
                tariff = "VIP"
            else:
                free += 1
        balance_sum += balance_rub
        partner_balance_sum += partner_bal
        usage = u.get("daily_usage") if isinstance(u.get("daily_usage"), dict) else {}
        images = int(usage.get("images") or 0)
        smart = int(usage.get("smart_chat") or 0)
        max_chat = int(usage.get("max_chat") or 0)
        reminders = int(usage.get("reminders") or 0)
        sums["images"] += images
        sums["smart_chat"] += smart
        sums["max_chat"] += max_chat
        sums["reminders"] += reminders
        nodes.append(
            {
                "user_id": uid,
                "username": u.get("username") or "",
                "is_vip": is_vip or tariff == "VIP",
                "tariff": tariff,
                "balance_rub": balance_rub,
                "partner_balance_rub": partner_bal,
                "referral_count": ref_count,
                "referred_by": referred_by,
            }
        )
        if referred_by is not None:
            edges.append({"from": referred_by, "to": uid})
        if ref_count > 0:
            top_referrers.append(
                {
                    "user_id": uid,
                    "username": u.get("username") or "",
                    "referral_count": ref_count,
                    "partner_balance_rub": partner_bal,
                }
            )
        per_user_images.append(
            {
                "user_id": uid,
                "username": u.get("username") or "",
                "images": images,
                "is_vip": is_vip,
                "tariff": tariff,
            }
        )

    top_referrers.sort(key=lambda x: (-int(x["referral_count"]), str(x["user_id"])))
    per_user_images.sort(key=lambda x: (-int(x["images"]), str(x["user_id"])))
    n_users = max(1, len(users))
    averages = {k: round(v / n_users, 2) for k, v in sums.items()}

    events = read_recent(limit=max(1, min(int(recent_limit), 200)), data_dir=data_dir)
    tool_freq = _tool_freqs(events)
    turn_skill_loads = _skills_from_turns(events)

    try:
        from infrastructure.user_skills_store import count_user_skills, skill_event_counts

        authored = count_user_skills(data_dir=data_dir)
        skill_loads = skill_event_counts(limit=20, data_dir=data_dir)
    except Exception:
        authored = {"total": 0, "authors": 0, "source": "none"}
        skill_loads = []

    resources = _host_resources(data_dir=data_dir)
    shop = _build_shop_analytics(users)
    user_usage = _build_user_usage(users, events)
    agents = _build_agents_board(users=users, events=events, mainw=mainw)
    return {
        "partners": {
            "nodes": nodes,
            "edges": edges,
            "top_referrers": top_referrers[:15],
            "edge_count": len(edges),
            "funnel": funnel,
            "balance_sum_rub": balance_sum,
            "partner_balance_sum_rub": round(partner_balance_sum, 2),
        },
        "quotas": {
            "vip": vip,
            "max": max_tier,
            "free": free,
            "sums": sums,
            "averages": averages,
            "per_user_images": per_user_images[:30],
        },
        "shop": shop,
        "user_usage": user_usage,
        "agents": agents,
        "tools": {
            "top": tool_freq,
            "turns_scanned": len(events),
        },
        "skills": {
            "load_skill_turns": int(turn_skill_loads.get("load_skill") or 0),
            "event_loads": skill_loads,
            "user_authored": authored,
        },
        "resources": {
            **resources,
            "mainw": mainw or {},
        },
    }
