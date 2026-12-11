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
