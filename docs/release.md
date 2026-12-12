# Releases & GHCR packages

## Branches

| Branch | Role |
|---|---|
| `test` | Integration / staging |
| `main` | Release source for tags `v*` |

Editions are **not** separate git branches. One tree, two artifacts via `BOT_EDITION` / Docker `EDITION`. Policy details: [editions.md](./editions.md).

## Editions

| `BOT_EDITION` / image tag | Defaults |
|---|---|
| `paywall` → `paywall-<ver>`, `paywall-latest` | QuotaPolicy: quotas, referrals, shop/partners, ToS gate |
| `personal` → `personal-<ver>`, `personal-latest` | UnlimitedPolicy: `PAYWALL_ENABLED=0`, no Partners admin, paywall modules not imported at runtime |

## Images

```
ghcr.io/svergio/telegram-agent-bot/bot:<edition>-<version>
ghcr.io/svergio/telegram-agent-bot/web:<edition>-<version>
```

Example: `ghcr.io/svergio/telegram-agent-bot/bot:paywall-0.1.0`

## Publish

1. Land changes on `test` → `main` (CI green for both editions).
2. Tag from `main`:

```bash
git checkout main
git pull
git tag -a v0.1.0 -m "Adamat v0.1.0"
git push origin v0.1.0
```

3. Workflow [`.github/workflows/release.yml`](../.github/workflows/release.yml) builds all 4 images from `main` and opens/updates the GitHub Release.

Manual re-run: Actions → Release → Run workflow → version `0.1.0`.

## Local build

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml build
EDITION=personal docker compose -f docker/docker-compose.yml build
```
