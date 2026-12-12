from __future__ import annotations

from typing import Any

from domain.access import Edition, GateResult


class UnlimitedPolicy:
    edition: Edition = "personal"

    def paywall_active(self) -> bool:
        return False

    def tos_required(self) -> bool:
        return False

    def can_run(self, user_id: int | None, kind: str) -> GateResult:
        return GateResult(ok=True)

    def consume(self, user_id: int | None, kind: str, amount: int = 1) -> None:
        return None

    def quota_snapshot(self, user_id: int) -> dict[str, Any] | None:
        return None

    def exhausted_payload(
        self, user_id: int, kind: str, err: str
    ) -> dict[str, Any]:
        return {"free_reset": False, "layer": "day", "text": err or ""}

    def low_quota_nudge(
        self, user_id: int, kind: str
    ) -> dict[str, Any] | None:
        return None

    def after_turn_nudge(self, user_id: int) -> dict[str, Any] | None:
        return None

    def note_turn(self, user_id: int) -> None:
        return None

    def snooze_upsell(self, user_id: int) -> None:
        return None

    def purchase(self, user_id: int, sku: str) -> tuple[bool, str]:
        return False, "Магазин недоступен в personal-редакции."

    def demo_topup(self, user_id: int, amount: int) -> tuple[bool, str]:
        return False, "Магазин недоступен в personal-редакции."

    def request_withdraw(
        self, user_id: int, *, to_bot_balance: bool
    ) -> tuple[bool, str]:
        return False, "Партнёрская программа недоступна в personal-редакции."

    def set_payout_requisites(
        self, user_id: int, method: str, details: str
    ) -> tuple[bool, str]:
        return False, "Партнёрская программа недоступна в personal-редакции."

    def build_referral_qr_png(self, link: str) -> bytes | None:
        return None

    def register_admin_routes(self, app: Any, templates: Any) -> None:
        return None

    def template_globals(self) -> dict[str, Any]:
        from config import product_name, product_short_name

        return {
            "show_partners_nav": False,
            "paywall_enabled": False,
            "bot_edition": self.edition,
            "product_name": product_name(),
            "product_short_name": product_short_name(),
        }
