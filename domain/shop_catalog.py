from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

if os.getenv("BOT_EDITION", "").strip().lower() == "personal" and os.getenv(
    "ALLOW_PAYWALL_IMPORT_IN_PERSONAL", ""
).strip() not in {"1", "true", "yes", "on"}:
    raise RuntimeError("Paywall module imported in personal edition")

from config import product_short_name, shop_price


@dataclass(frozen=True)
class Sku:
    id: str
    title: str
    price: int
    kind: str  # sub_vip | sub_max | pack | one | reset | topup | gift
    effect: dict[str, Any]


_DEFAULTS: dict[str, tuple[str, int, str, dict[str, Any]]] = {
    "sub_vip_30": ("{brand} VIP ×5 · 30 дней", 2990, "sub_vip", {"days": 30}),
    "sub_max_30": ("{brand} MAX ×20 · 30 дней", 14990, "sub_max", {"days": 30}),
    "pack_smart_20": ("Пакет Умный чат +20/день", 690, "pack", {"smart_chat": 20}),
    "pack_max_10": ("Пакет MAX +10/день", 990, "pack", {"max_chat": 10}),
    "pack_img_15": ("Пакет Генерации +15/день", 1190, "pack", {"images": 15}),
    "pack_combo": (
        "Комбо +15 Умный / +10 MAX / +15 Арт",
        1990,
        "pack",
        {"smart_chat": 15, "max_chat": 10, "images": 15},
    ),
    "one_smart": ("+1 Умный чат", 49, "one", {"smart_chat": 1}),
    "one_max": ("+1 Режим MAX", 99, "one", {"max_chat": 1}),
    "one_img_qwen": ("+1 Qwen Image", 120, "one", {"images": 1}),
    "one_img_anime": ("+1 Anime WAI", 190, "one", {"images": 1}),
    "one_deep_research": ("+1 Deep Research", 250, "one", {"smart_chat": 1}),
    "reset_5h": ("Сброс лимита 5ч", 149, "reset", {}),
    "topup_100": ("Пополнить +100 ₽ (демо)", 0, "topup", {"credit": 100}),
    "topup_540": ("Пополнить +540 ₽ (демо)", 0, "topup", {"credit": 540}),
    "topup_2000": ("Пополнить +2000 ₽ (демо)", 0, "topup", {"credit": 2000}),
    "gift_vip_30": ("Подарок VIP ×5 · 30 дней", 2990, "gift", {"gift": "vip_30"}),
    "gift_max_30": ("Подарок MAX ×20 · 30 дней", 14990, "gift", {"gift": "max_30"}),
    "gift_balance_500": ("Подарок сертификат 500 ₽", 500, "gift", {"gift": "balance_500"}),
}


def price_for(sku_id: str) -> int:
    meta = _DEFAULTS.get(sku_id)
    if not meta:
        return 0
    return shop_price(sku_id, meta[1])


def get_sku(sku_id: str) -> Sku | None:
    meta = _DEFAULTS.get(sku_id)
    if not meta:
        return None
    title_tmpl, default_price, kind, effect = meta
    title = title_tmpl.format(brand=product_short_name()) if "{brand}" in title_tmpl else title_tmpl
    return Sku(id=sku_id, title=title, price=shop_price(sku_id, default_price), kind=kind, effect=dict(effect))


def catalog_sections() -> dict[str, list[Sku]]:
    sections = {
        "subs": ["sub_vip_30", "sub_max_30"],
        "packs": ["pack_smart_20", "pack_max_10", "pack_img_15", "pack_combo"],
        "ones": ["one_smart", "one_max", "one_img_qwen", "one_img_anime", "one_deep_research"],
        "service": ["reset_5h"],
        "topup": ["topup_100", "topup_540", "topup_2000"],
        "gifts": ["gift_vip_30", "gift_max_30", "gift_balance_500"],
    }
    out: dict[str, list[Sku]] = {}
    for key, ids in sections.items():
        items: list[Sku] = []
        for sid in ids:
            sku = get_sku(sid)
            if sku:
                items.append(sku)
        out[key] = items
    return out


def all_skus() -> list[Sku]:
    out: list[Sku] = []
    for sid in _DEFAULTS:
        sku = get_sku(sid)
        if sku:
            out.append(sku)
    return out
