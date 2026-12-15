from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from typing import Protocol

if os.getenv("BOT_EDITION", "").strip().lower() == "personal" and os.getenv(
    "ALLOW_PAYWALL_IMPORT_IN_PERSONAL", ""
).strip() not in {"1", "true", "yes", "on"}:
    raise RuntimeError("Paywall module imported in personal edition")


@dataclass(frozen=True)
class PaymentInvoice:
    provider_id: str
    amount_rub: int
    confirm_code: str
    instructions: str


class PaymentProvider(Protocol):
    id: str
    title: str

    def create_invoice(self, amount_rub: int) -> PaymentInvoice:
        raise NotImplementedError


def _confirm_code() -> str:
    return f"PAY-{secrets.token_hex(3).upper()}"


@dataclass(frozen=True)
class _StubProvider:
    id: str
    title: str
    blurb: str

    def create_invoice(self, amount_rub: int) -> PaymentInvoice:
        code = _confirm_code()
        amt = max(0, int(amount_rub))
        instructions = (
            f"{self.blurb}\n\n"
            f"Сумма: {amt} ₽\n"
            f"После оплаты пришлите код подтверждения: <code>{code}</code>\n"
            f"(или админский код пополнения — баланс зачислится сразу)."
        )
        return PaymentInvoice(
            provider_id=self.id,
            amount_rub=amt,
            confirm_code=code,
            instructions=instructions,
        )


PROVIDERS: dict[str, _StubProvider] = {
    "sbp": _StubProvider(
        id="sbp",
        title="СБП",
        blurb="СБП: реквизиты появятся после подключения эквайринга. Сейчас демо-подтверждение кодом.",
    ),
    "card": _StubProvider(
        id="card",
        title="Банковская карта",
        blurb="Карта: платёжная форма будет здесь. Сейчас демо-подтверждение кодом.",
    ),
    "crypto": _StubProvider(
        id="crypto",
        title="Crypto",
        blurb="Crypto: адрес кошелька появится после подключения. Сейчас демо-подтверждение кодом.",
    ),
    "stars": _StubProvider(
        id="stars",
        title="Telegram Stars",
        blurb="Telegram Stars: invoice Stars подключится позже. Сейчас демо-подтверждение кодом.",
    ),
}


def list_providers() -> list[_StubProvider]:
    return [PROVIDERS[k] for k in ("sbp", "card", "crypto", "stars") if k in PROVIDERS]


def get_provider(provider_id: str) -> _StubProvider | None:
    return PROVIDERS.get((provider_id or "").strip().lower())
