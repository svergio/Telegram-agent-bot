# Editions: paywall vs personal

One git tree (`main` / `test`). Two runtime artifacts via `BOT_EDITION` (Docker build-arg `EDITION`).

There are **no** `paywall-*` / `personal-*` branches. Editions share handlers, harness, and tools; billing UI and quotas are behind an access policy.

## Switch

| Env | Effect |
|---|---|
| `BOT_EDITION=paywall` | Default commercial build: quotas, ToS, shop/partners admin |
| `BOT_EDITION=personal` | Unlimited access; Partners tab off; paywall modules must not import |
| `PAYWALL_ENABLED=0` | Compat: treated like personal when `BOT_EDITION` unset |

Docker / compose:

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml up -d --build
EDITION=personal docker compose -f docker/docker-compose.yml up -d --build
```

Images: see [release.md](./release.md).

## AccessPolicy

```text
handlers / tools / web
        │
        ▼
 domain/access.py  →  get_access_policy()
        │
   ┌────┴────┐
   ▼         ▼
UnlimitedPolicy   QuotaPolicy
(personal)        (paywall)
```

| | `UnlimitedPolicy` | `QuotaPolicy` |
|---|---|---|
| Module | [`infrastructure/policy_personal.py`](../infrastructure/policy_personal.py) | [`infrastructure/policy_paywall.py`](../infrastructure/policy_paywall.py) |
| Quotas | always allow | `check_quota` / `consume_quota` |
| Shop / upsell / referrals | stubs / disabled | `domain.shop`, `domain.upsell` |
| Admin `/partners` | not registered (404) | registered |
| Nav | `show_partners_nav=false` | `show_partners_nav=true` |

Factory: [`domain/access.py`](../domain/access.py) — personal loads only `UnlimitedPolicy`; paywall **lazily** imports `QuotaPolicy` (and thus shop/upsell).

`usage_tracker` stays in core for both editions (neutral metering). The harness does not know about billing.

## Import guard (personal)

These modules raise if imported while `BOT_EDITION=personal` (unless `ALLOW_PAYWALL_IMPORT_IN_PERSONAL=1` for unit tests):

- `domain.shop`
- `domain.shop_catalog`
- `domain.upsell`
- `infrastructure.policy_paywall`

CI runs a matrix (`paywall` \| `personal`). Isolation is asserted by [`tests/test_edition_isolation.py`](../tests/test_edition_isolation.py) in a clean subprocess (no `ALLOW_*`).

## Dialog «Сбросить»

Clears for the active mode:

1. Session history (file / Redis / `session_turns`)
2. Chat RAG memory + agent plans
3. **Full user workspace** on host + best-effort sandbox mirror (`scripts/`, `downloads/`, `state.json`, …)
4. All `media_blobs` for that user

Telegram message history is **not** deleted (chat feed). See also [PRIVACY.md](../PRIVACY.md).

## Operator checklist

| Goal | Set |
|---|---|
| Commercial bot | `BOT_EDITION=paywall`, `PAYWALL_ENABLED=1`, ToS URLs / `LEGAL_CONTACT` |
| Personal / family | `BOT_EDITION=personal` (paywall stays off) |
| Local pytest both editions | `BOT_EDITION=paywall` or `personal` as in CI matrix |
