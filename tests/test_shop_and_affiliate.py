from __future__ import annotations

import pytest

from domain import auth, shop, upsell, user_profile
from domain.shop_catalog import get_sku, price_for


@pytest.fixture
def paywall_env(monkeypatch, enable_paywall_edition):
    monkeypatch.setenv("PAYWALL_LIMIT_SMART", "5")
    monkeypatch.setenv("PAYWALL_LIMIT_MAX", "3")
    monkeypatch.setenv("PAYWALL_LIMIT_IMAGES", "5")
    monkeypatch.setenv("PAYWALL_LIMIT_REMINDERS", "10")
    monkeypatch.setenv("PAYWALL_REF_BONUS_SMART", "2")
    monkeypatch.setenv("PAYWALL_REF_BONUS_MAX", "1")
    monkeypatch.setenv("PAYWALL_REF_BONUS_IMAGES", "2")
    monkeypatch.setenv("PAYWALL_VIP_MULT", "5")
    monkeypatch.setenv("PAYWALL_MAX_MULT", "20")
    monkeypatch.setenv("PAYWALL_WINDOW_HOURS", "5")
    monkeypatch.setenv("PAYWALL_MONTH_DAY_FACTOR", "15")
    monkeypatch.setenv("PAYWALL_FREE_5H_RESETS_PER_DAY", "1")
    monkeypatch.setenv("PARTNER_RATE_PERCENT", "50")
    monkeypatch.setenv("PARTNER_WITHDRAW_MIN_RUB", "2000")
    monkeypatch.setenv("PAYWALL_ADMIN_CODE", "VIP_TEST_KEY")
    monkeypatch.setenv("OBSIDIAN_ADMIN_CODE", "OBS_TEST_KEY")
    monkeypatch.setenv("UPSELL_COOLDOWN_MINUTES", "0")
    monkeypatch.setenv("UPSELL_TIMER_HOURS", "0")
    monkeypatch.setenv("UPSELL_SESSION_IDLE_HOURS", "0")
    monkeypatch.setenv("DEMO_TOPUP_ENABLED", "1")


@pytest.fixture
def tmp_profiles(monkeypatch, tmp_path, paywall_env):
    path = tmp_path / "user_profiles.json"
    monkeypatch.setattr(user_profile, "USER_PROFILES_FILE", path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(
        "infrastructure.postgres_db.postgres_enabled",
        lambda: False,
        raising=False,
    )
    store = user_profile.UserProfilesStore(redis_url=None, backend="file")
    user_profile.reset_profile_store(store)
    yield path
    user_profile.reset_profile_store(None)


@pytest.fixture
def tmp_auth_file(monkeypatch, tmp_path):
    path = tmp_path / "authorized_users.json"
    monkeypatch.setattr(auth, "AUTHORIZED_USERS_FILE", path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    store = auth.AuthorizedUsersStore(redis_url=None, backend="file")
    auth.reset_authorized_store(store)
    yield path
    auth.reset_authorized_store(None)


def test_free_vip_max_multipliers(tmp_profiles):
    free = user_profile.get_or_create_profile(1)
    assert user_profile.day_limits(free)["smart_chat"] == 5
    user_profile.extend_subscription(free, which="vip", days=30)
    user_profile.get_profile_store().put(free)
    free = user_profile.get_or_create_profile(1)
    assert user_profile.subscription_mult(free) == 5
    assert user_profile.day_limits(free)["smart_chat"] == 25
    user_profile.extend_subscription(free, which="max", days=30)
    user_profile.get_profile_store().put(free)
    free = user_profile.get_or_create_profile(1)
    assert user_profile.subscription_mult(free) == 20
    assert user_profile.day_limits(free)["smart_chat"] == 100


def test_triple_caps_and_5h_reset(tmp_profiles):
    prof = user_profile.get_or_create_profile(10)
    # Free: day smart=5 → 5h limit = ceil(5/5)=1
    assert user_profile.window_5h_limits(prof)["smart_chat"] == 1
    assert user_profile.month_limits(prof)["smart_chat"] == 75
    ok, _ = user_profile.check_quota(10, "smart_chat")
    assert ok
    user_profile.consume_quota(10, "smart_chat")
    ok, err = user_profile.check_quota(10, "smart_chat")
    assert ok is False
    assert "5" in (err or "")
    # day still has budget
    rem = user_profile.layered_remaining(user_profile.get_or_create_profile(10), "smart_chat")
    assert rem["day"]["left"] == 4
    ok, msg = user_profile.reset_window_5h(10, paid=False)
    assert ok is True
    ok, _ = user_profile.check_quota(10, "smart_chat")
    assert ok is True
    # free reset once per day
    user_profile.consume_quota(10, "smart_chat")
    ok, msg = user_profile.reset_window_5h(10, paid=False)
    assert ok is False
    # paid reset needs balance
    ok, msg = user_profile.reset_window_5h(10, paid=True)
    assert ok is False
    shop.demo_topup(10, price_for("reset_5h"))
    ok, msg = user_profile.reset_window_5h(10, paid=True)
    assert ok is True


def test_shop_purchase_and_topup_affiliate(tmp_profiles):
    user_profile.apply_referral(2, 1)
    vip_price = price_for("sub_vip_30")
    ok, _ = shop.demo_topup(2, vip_price)
    assert ok
    payer = user_profile.get_or_create_profile(2)
    assert payer["balance_rub"] == vip_price
    # Demo top-ups must never create affiliate payouts.
    ref = user_profile.get_or_create_profile(1)
    ps = ref["partner_state"]
    assert float(ps.get("balance_rub") or 0) == 0.0
    ok, msg = shop.purchase(2, "sub_vip_30")
    assert ok
    payer = user_profile.get_or_create_profile(2)
    assert payer["balance_rub"] == 0
    assert user_profile.subscription_mult(payer) == 5


def test_demo_topup_disabled_by_default(tmp_profiles, monkeypatch):
    monkeypatch.setenv("DEMO_TOPUP_ENABLED", "0")
    ok, msg = shop.demo_topup(99, 100)
    assert ok is False
    assert "отключ" in msg.lower()


def test_one_shot_and_packs(tmp_profiles):
    shop.demo_topup(3, 5000)
    ok, _ = shop.purchase(3, "one_smart")
    assert ok
    prof = user_profile.get_or_create_profile(3)
    assert int(prof["quota_state"]["bonus_pool"]["smart_chat"]) == 1
    ok, _ = shop.purchase(3, "pack_smart_20")
    assert ok
    prof = user_profile.get_or_create_profile(3)
    assert int(prof["quota_state"]["purchased_packs"]["smart_chat"]) == 20
    assert user_profile.day_limits(prof)["smart_chat"] == 25


def test_gift_issue_and_redeem(tmp_profiles, tmp_auth_file):
    shop.demo_topup(4, price_for("gift_vip_30"))
    ok, msg = shop.issue_gift(4, "gift_vip_30")
    assert ok
    assert "GIFT-" in msg
    code = msg.split(":", 1)[1].strip().splitlines()[0].strip()
    ok, msg = shop.redeem_gift_code(5, code)
    assert ok
    recv = user_profile.get_or_create_profile(5)
    assert user_profile.subscription_mult(recv) == 5


def test_withdraw_min_and_to_balance(tmp_profiles):
    ref = user_profile.get_or_create_profile(20)
    ps = ref.setdefault("partner_state", {})
    ps["balance_rub"] = 1500
    user_profile.get_profile_store().put(ref)
    ok, msg = shop.request_withdraw(20)
    assert ok is False
    ps["balance_rub"] = 2500
    ps["payout_method"] = "СБП"
    ps["payout_details"] = "+7900"
    user_profile.get_profile_store().put(ref)
    ok, msg = shop.request_withdraw(20, to_bot_balance=True)
    assert ok is True
    ref = user_profile.get_or_create_profile(20)
    assert int(ref["balance_rub"]) == 2500
    assert float(ref["partner_state"]["balance_rub"]) == 0.0


def test_referral_one_time_boost(tmp_profiles):
    user_profile.apply_referral(31, 30)
    user_profile.mark_referral_trial(31)
    ref = user_profile.get_or_create_profile(30)
    pool = ref["quota_state"]["bonus_pool"]
    assert pool["smart_chat"] == 2
    assert pool["max_chat"] == 1
    assert pool["images"] == 2
    # second trial does not double
    user_profile.mark_referral_trial(31)
    ref = user_profile.get_or_create_profile(30)
    assert ref["quota_state"]["bonus_pool"]["smart_chat"] == 2


def test_vip_promo_not_unlimited(tmp_profiles, tmp_auth_file):
    ok, msg = user_profile.redeem_code(40, "VIP_TEST_KEY")
    assert ok
    prof = user_profile.get_or_create_profile(40)
    assert user_profile.subscription_mult(prof) == 5
    limits = user_profile.day_limits(prof)
    assert limits["smart_chat"] == 25
    assert limits["smart_chat"] is not None
    assert user_profile.profile_has_unlimited(prof) is False


def test_unlimited_promo(tmp_profiles, tmp_auth_file, monkeypatch):
    monkeypatch.setenv("PAYWALL_UNLIMITED_CODE", "ADMIN_UNLIM")
    ok, msg = user_profile.redeem_code(41, "ADMIN_UNLIM")
    assert ok
    assert "безлимит" in msg.lower() or "∞" in msg
    prof = user_profile.get_or_create_profile(41)
    assert user_profile.profile_has_unlimited(prof) is True
    assert user_profile.day_limits(prof)["smart_chat"] is None
    assert user_profile.tariff_label(prof, short=True) == "ADMIN"
    ok, err = user_profile.check_quota(41, "smart_chat")
    assert ok and err is None


def test_stub_topup_flow_credits_and_affiliate(tmp_profiles, monkeypatch):
    monkeypatch.setenv("PAYWALL_UNLIMITED_CODE", "ADMIN_PAY")
    user_profile.apply_referral(62, 61)
    ok, instructions, pending = shop.start_topup(62, 3000, "sbp")
    assert ok
    assert pending is not None
    code = str(pending["confirm_code"])
    assert code in instructions
    ok, msg = shop.confirm_topup(62, code)
    assert ok
    payer = user_profile.get_or_create_profile(62)
    assert payer["balance_rub"] == 3000
    ref = user_profile.get_or_create_profile(61)
    assert float(ref["partner_state"].get("balance_rub") or 0) == 1500.0
    # Admin code also confirms a second pending topup
    ok, _, pending2 = shop.start_topup(62, 500, "card")
    assert ok
    ok, msg = shop.confirm_topup(62, "ADMIN_PAY")
    assert ok
    payer = user_profile.get_or_create_profile(62)
    assert payer["balance_rub"] == 3500


def test_upsell_exhausted_and_snooze(tmp_profiles):
    payload = upsell.exhausted_payload(50, "smart_chat", "Лимит на 5 ч исчерпан")
    assert payload["layer"] == "window_5h"
    upsell.snooze(50)
    prof = user_profile.get_or_create_profile(50)
    assert prof["quota_state"]["upsell_state"].get("snooze_until")


def test_catalog_prices():
    assert get_sku("sub_vip_30") is not None
    assert price_for("sub_vip_30") == 2990
    assert price_for("sub_max_30") == 14990
    assert price_for("reset_5h") == 149
    assert price_for("one_img_anime") == 190
