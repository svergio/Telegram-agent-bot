from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

Edition = Literal["paywall", "personal"]

_POLICY: AccessPolicy | None = None


@dataclass(frozen=True)
class GateResult:
    ok: bool
    message: str | None = None
    show_upsell: bool = False


@runtime_checkable
class AccessPolicy(Protocol):
    edition: Edition

    def paywall_active(self) -> bool: ...

    def tos_required(self) -> bool: ...

    def can_run(self, user_id: int | None, kind: str) -> GateResult: ...

    def consume(self, user_id: int | None, kind: str, amount: int = 1) -> None: ...

    def quota_snapshot(self, user_id: int) -> dict[str, Any] | None: ...

    def exhausted_payload(
        self, user_id: int, kind: str, err: str
    ) -> dict[str, Any]: ...

    def low_quota_nudge(
        self, user_id: int, kind: str
    ) -> dict[str, Any] | None: ...

    def after_turn_nudge(self, user_id: int) -> dict[str, Any] | None: ...

    def note_turn(self, user_id: int) -> None: ...

    def snooze_upsell(self, user_id: int) -> None: ...

    def purchase(self, user_id: int, sku: str) -> tuple[bool, str]: ...

    def demo_topup(self, user_id: int, amount: int) -> tuple[bool, str]: ...

    def request_withdraw(
        self, user_id: int, *, to_bot_balance: bool
    ) -> tuple[bool, str]: ...

    def set_payout_requisites(
        self, user_id: int, method: str, details: str
    ) -> tuple[bool, str]: ...

    def build_referral_qr_png(self, link: str) -> bytes | None: ...

    def register_admin_routes(self, app: Any, templates: Any) -> None: ...

    def template_globals(self) -> dict[str, Any]: ...


def bot_edition() -> Edition:
    from config import bot_edition as _cfg_edition

    ed = _cfg_edition()
    return "personal" if ed == "personal" else "paywall"


def reset_access_policy() -> None:
    global _POLICY
    _POLICY = None


def get_access_policy() -> AccessPolicy:
    global _POLICY
    if _POLICY is not None:
        return _POLICY
    edition = bot_edition()
    if edition == "personal":
        from infrastructure.policy_personal import UnlimitedPolicy

        _POLICY = UnlimitedPolicy()
    else:
        from infrastructure.policy_paywall import QuotaPolicy

        _POLICY = QuotaPolicy()
    return _POLICY
