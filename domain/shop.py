from __future__ import annotations

import os
import secrets
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

if os.getenv("BOT_EDITION", "").strip().lower() == "personal" and os.getenv(
    "ALLOW_PAYWALL_IMPORT_IN_PERSONAL", ""
).strip() not in {"1", "true", "yes", "on"}:
    raise RuntimeError("Paywall module imported in personal edition")

from config import partner_rate_percent, partner_withdraw_min_rub
from domain import user_profile as up
from domain.shop_catalog import get_sku

_MSK = ZoneInfo("Europe/Moscow")
_GIFT_STORE_KEY = "issued"  # gifts live on issuer partner_state.gift_codes


def _now() -> str:
    return datetime.now(_MSK).isoformat()


def demo_topup(user_id: int, amount: int) -> tuple[bool, str]:
    from config import demo_topup_enabled, demo_topup_max_amount

    if not demo_topup_enabled():
        return False, "Демо-пополнение отключено."
    amt = max(0, int(amount))
    if amt <= 0:
        return False, "Сумма пополнения должна быть больше 0."
    cap = demo_topup_max_amount()
    if cap > 0 and amt > cap:
        return False, f"Максимум демо-пополнения: {cap} ₽."
    with up.user_lock(int(user_id)):
        prof = up.get_or_create_profile(int(user_id))
        prof["balance_rub"] = int(prof.get("balance_rub") or 0) + amt
        up.append_shop_ledger(prof, sku=f"topup_{amt}", amount=amt, note="demo topup")
        up.get_profile_store().put(prof)
    # Demo credits never create affiliate payouts.
    return True, f"Баланс пополнен на {amt} ₽ (демо). Сейчас {prof['balance_rub']} ₽."


def _credit_referrer_on_topup(payer_id: int, amount: int) -> None:
    payer = up.get_or_create_profile(int(payer_id))
    ref = payer.get("referred_by")
    if ref is None:
        return
    try:
        rid = int(ref)
    except (TypeError, ValueError):
        return
    rate = partner_rate_percent() / 100.0
    bonus = round(float(amount) * rate, 2)
    if bonus <= 0:
        return
    referrer = up.get_or_create_profile(rid)
    ps = referrer.setdefault("partner_state", {})
    try:
        ps["balance_rub"] = float(ps.get("balance_rub") or 0) + bonus
    except (TypeError, ValueError):
        ps["balance_rub"] = bonus
    accruals = list(ps.get("accruals") or [])
    accruals.insert(
        0,
        {
            "ts": _now(),
            "from_user": int(payer_id),
            "payment": int(amount),
            "bonus": bonus,
            "rate": partner_rate_percent(),
        },
    )
    ps["accruals"] = accruals[:50]
    up.get_profile_store().put(referrer)


def purchase(user_id: int, sku_id: str) -> tuple[bool, str]:
    sku = get_sku(sku_id)
    if not sku:
        return False, "Неизвестный товар."
    if sku.kind == "topup":
        credit = int(sku.effect.get("credit") or 0)
        return demo_topup(int(user_id), credit)
    if sku.kind == "reset":
        return up.reset_window_5h(int(user_id), paid=True)
    if sku.kind == "gift":
        return issue_gift(int(user_id), sku_id)

    with up.user_lock(int(user_id)):
        prof = up.get_or_create_profile(int(user_id))
        bal = int(prof.get("balance_rub") or 0)
        if bal < sku.price:
            return False, f"Недостаточно средств: нужно {sku.price} ₽, на балансе {bal} ₽."

        prof["balance_rub"] = bal - sku.price
        if sku.kind == "sub_vip":
            up.extend_subscription(prof, which="vip", days=int(sku.effect.get("days") or 30))
        elif sku.kind == "sub_max":
            up.extend_subscription(prof, which="max", days=int(sku.effect.get("days") or 30))
        elif sku.kind == "pack":
            deltas = {k: int(v) for k, v in sku.effect.items() if isinstance(v, (int, float))}
            up.add_purchased_packs(prof, deltas)
        elif sku.kind == "one":
            deltas = {k: int(v) for k, v in sku.effect.items() if isinstance(v, (int, float))}
            up.add_bonus_pool(prof, deltas)
        else:
            return False, "Этот товар пока недоступен."

        up.append_shop_ledger(prof, sku=sku.id, amount=-sku.price, note=sku.title)
        up.get_profile_store().put(prof)
        balance_after = int(prof["balance_rub"])
    if sku.kind in {"sub_vip", "sub_max", "pack", "one"}:
        up.mark_referral_paid(int(user_id))
    return True, f"Куплено: {sku.title}. Баланс: {balance_after} ₽."


def _gift_code() -> str:
    return f"GIFT-{secrets.token_hex(2).upper()}-{secrets.token_hex(2).upper()}"


def issue_gift(user_id: int, sku_id: str) -> tuple[bool, str]:
    sku = get_sku(sku_id)
    if not sku or sku.kind != "gift":
        return False, "Неизвестный подарок."
    prof = up.get_or_create_profile(int(user_id))
    bal = int(prof.get("balance_rub") or 0)
    if bal < sku.price:
        return False, f"Недостаточно средств для подарка: нужно {sku.price} ₽."
    code = _gift_code()
    prof["balance_rub"] = bal - sku.price
    ps = prof.setdefault("partner_state", {})
    gifts = list(ps.get("gift_codes") or [])
    gifts.insert(
        0,
        {
            "code": code,
            "sku": sku_id,
            "gift": sku.effect.get("gift"),
            "created_at": _now(),
            "redeemed_by": None,
            "redeemed_at": None,
            "issuer": int(user_id),
        },
    )
    ps["gift_codes"] = gifts[:30]
    up.append_shop_ledger(prof, sku=sku_id, amount=-sku.price, note=f"gift {code}")
    up.get_profile_store().put(prof)
    return True, f"Подарочный код создан: {code}\n{sku.title}"


def _find_gift(code: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    needle = (code or "").strip().upper()
    if not needle:
        return None
    store = up.get_profile_store()
    for prof in store.all_profiles().values():
        ps = prof.get("partner_state") if isinstance(prof.get("partner_state"), dict) else {}
        for gift in list(ps.get("gift_codes") or []):
            if not isinstance(gift, dict):
                continue
            if str(gift.get("code") or "").upper() == needle:
                return prof, gift
    return None


def redeem_gift_code(user_id: int, code: str) -> tuple[bool, str]:
    found = _find_gift(code)
    if not found:
        return False, ""
    issuer, gift = found
    if gift.get("redeemed_by") is not None:
        return False, "Этот подарочный код уже использован."
    uid = int(user_id)
    if int(gift.get("issuer") or 0) == uid:
        return False, "Нельзя активировать собственный подарок."
    receiver = up.get_or_create_profile(uid)
    kind = str(gift.get("gift") or "")
    if kind == "vip_30":
        up.extend_subscription(receiver, which="vip", days=30)
        msg = "Подарок активирован: VIP ×5 на 30 дней."
    elif kind == "max_30":
        up.extend_subscription(receiver, which="max", days=30)
        msg = "Подарок активирован: MAX ×20 на 30 дней."
    elif kind == "balance_500":
        receiver["balance_rub"] = int(receiver.get("balance_rub") or 0) + 500
        up.append_shop_ledger(receiver, sku="gift_balance_500", amount=500, note="gift redeem")
        msg = "Подарок активирован: +500 ₽ на баланс."
    else:
        return False, "Неизвестный тип подарка."
    gift["redeemed_by"] = uid
    gift["redeemed_at"] = _now()
    up.get_profile_store().put(issuer)
    up.get_profile_store().put(receiver)
    return True, msg


def set_payout_requisites(user_id: int, method: str, details: str) -> tuple[bool, str]:
    method_n = (method or "").strip()
    details_n = (details or "").strip()
    if not method_n:
        return False, "Укажите способ вывода."
    prof = up.get_or_create_profile(int(user_id))
    ps = prof.setdefault("partner_state", {})
    ps["payout_method"] = method_n
    ps["payout_details"] = details_n
    up.get_profile_store().put(prof)
    return True, f"Реквизиты сохранены: {method_n}."


def request_withdraw(user_id: int, *, to_bot_balance: bool = False) -> tuple[bool, str]:
    prof = up.get_or_create_profile(int(user_id))
    ps = prof.setdefault("partner_state", {})
    try:
        bal = float(ps.get("balance_rub") or 0)
    except (TypeError, ValueError):
        bal = 0.0
    minimum = partner_withdraw_min_rub()
    if bal < minimum:
        return False, f"Вывод доступен от {minimum} ₽. Сейчас {bal:.2f} ₽."
    method = str(ps.get("payout_method") or "").strip()
    details = str(ps.get("payout_details") or "").strip()
    if to_bot_balance or method.lower() in {"balance", "баланс бота", "бот"}:
        credit = int(bal)
        prof["balance_rub"] = int(prof.get("balance_rub") or 0) + credit
        ps["balance_rub"] = 0.0
        payouts = list(ps.get("payouts") or [])
        payouts.insert(
            0,
            {
                "ts": _now(),
                "amount": credit,
                "method": "balance",
                "details": "to bot balance",
                "status": "done",
            },
        )
        ps["payouts"] = payouts[:30]
        up.append_shop_ledger(prof, sku="partner_withdraw", amount=credit, note="from partner")
        up.get_profile_store().put(prof)
        return True, f"Переведено {credit} ₽ с партнёрского баланса на баланс бота."
    if not method or not details:
        return False, "Сначала укажите способ и реквизиты вывода."
    amount = round(bal, 2)
    ps["balance_rub"] = 0.0
    payouts = list(ps.get("payouts") or [])
    payouts.insert(
        0,
        {
            "ts": _now(),
            "amount": amount,
            "method": method,
            "details": details,
            "status": "pending",
        },
    )
    ps["payouts"] = payouts[:30]
    up.get_profile_store().put(prof)
    return True, f"Заявка на вывод {amount:.2f} ₽ создана ({method}). Статус: pending."


def build_referral_qr_png(link: str) -> bytes | None:
    try:
        import io

        import qrcode

        img = qrcode.make(link)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        try:
            # minimal fallback without qrcode: 1x1 png placeholder is useless; skip
            return None
        except Exception:
            return None
