from __future__ import annotations

import os
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import HTMLResponse

from domain.access import Edition, GateResult

if os.getenv("BOT_EDITION", "").strip().lower() == "personal" and os.getenv(
    "ALLOW_PAYWALL_IMPORT_IN_PERSONAL", ""
).strip() not in {"1", "true", "yes", "on"}:
    raise RuntimeError("Paywall module imported in personal edition")


class QuotaPolicy:
    edition: Edition = "paywall"

    def paywall_active(self) -> bool:
        from config import paywall_enabled

        return bool(paywall_enabled())

    def tos_required(self) -> bool:
        from config import tos_required as _tos_required

        return bool(_tos_required())

    def can_run(self, user_id: int | None, kind: str) -> GateResult:
        if user_id is None or not kind:
            return GateResult(ok=True)
        from domain.user_profile import check_quota

        ok, err = check_quota(int(user_id), kind)
        return GateResult(ok=ok, message=err, show_upsell=not ok)

    def consume(self, user_id: int | None, kind: str, amount: int = 1) -> None:
        if user_id is None or not kind:
            return
        from domain.user_profile import consume_quota

        consume_quota(int(user_id), kind, amount=amount)

    def quota_snapshot(self, user_id: int) -> dict[str, Any] | None:
        from domain.user_profile import get_or_create_profile, remaining_quotas

        prof = get_or_create_profile(int(user_id))
        return remaining_quotas(prof)

    def exhausted_payload(
        self, user_id: int, kind: str, err: str
    ) -> dict[str, Any]:
        from domain import upsell as upsell_mod

        return upsell_mod.exhausted_payload(int(user_id), kind, err or "")

    def low_quota_nudge(
        self, user_id: int, kind: str
    ) -> dict[str, Any] | None:
        from domain import upsell as upsell_mod

        return upsell_mod.low_quota_nudge(int(user_id), kind)

    def after_turn_nudge(self, user_id: int) -> dict[str, Any] | None:
        from domain import upsell as upsell_mod

        return upsell_mod.after_turn_nudge(int(user_id))

    def note_turn(self, user_id: int) -> None:
        from domain import upsell as upsell_mod

        upsell_mod.note_turn(int(user_id))

    def snooze_upsell(self, user_id: int) -> None:
        from domain import upsell as upsell_mod

        upsell_mod.snooze(int(user_id))

    def purchase(self, user_id: int, sku: str) -> tuple[bool, str]:
        from domain import shop as shop_mod

        return shop_mod.purchase(int(user_id), sku)

    def demo_topup(self, user_id: int, amount: int) -> tuple[bool, str]:
        from domain import shop as shop_mod

        return shop_mod.demo_topup(int(user_id), amount)

    def request_withdraw(
        self, user_id: int, *, to_bot_balance: bool
    ) -> tuple[bool, str]:
        from domain import shop as shop_mod

        return shop_mod.request_withdraw(
            int(user_id), to_bot_balance=to_bot_balance
        )

    def set_payout_requisites(
        self, user_id: int, method: str, details: str
    ) -> tuple[bool, str]:
        from domain import shop as shop_mod

        return shop_mod.set_payout_requisites(int(user_id), method, details)

    def build_referral_qr_png(self, link: str) -> bytes | None:
        from domain import shop as shop_mod

        return shop_mod.build_referral_qr_png(link)

    def register_admin_routes(self, app: Any, templates: Any) -> None:
        from web.api import _admin_token_ok, _extract_admin_token, require_admin
        from web.config import WEB_ADMIN_TOKEN

        @app.get(
            "/partners",
            response_class=HTMLResponse,
            dependencies=[Depends(require_admin)],
        )
        async def page_partners(request: Request):
            resp = templates.TemplateResponse(request, "partners.html")
            if WEB_ADMIN_TOKEN:
                token = _extract_admin_token(request)
                if token and _admin_token_ok(token):
                    resp.set_cookie(
                        key="admin_token",
                        value=token,
                        httponly=True,
                        samesite="strict",
                        max_age=60 * 60 * 12,
                        path="/",
                    )
            return resp

    def template_globals(self) -> dict[str, Any]:
        from config import product_name, product_short_name

        return {
            "show_partners_nav": True,
            "paywall_enabled": self.paywall_active(),
            "bot_edition": self.edition,
            "product_name": product_name(),
            "product_short_name": product_short_name(),
        }
