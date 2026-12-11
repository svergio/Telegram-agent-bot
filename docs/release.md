# Releases & GHCR packages

## Editions

| Branch pair | Package tags | Defaults |
|---|---|---|
| `paywall-main` / `paywall-test` | `paywall-<ver>`, `paywall-latest` | quotas, referrals, ToS gate |
| `personal-main` / `personal-test` | `personal-<ver>`, `personal-latest` | `PAYWALL_ENABLED=0`, no Partners admin |

## Images

```
ghcr.io/svergio/telegram-agent-bot/bot:<edition>-<version>
ghcr.io/svergio/telegram-agent-bot/web:<edition>-<version>
```

Example: `ghcr.io/svergio/telegram-agent-bot/bot:paywall-0.1.0`

## Publish

1. Land changes on `paywall-test` → `paywall-main` and `personal-test` → `personal-main` (CI green).
2. Tag from `paywall-main`:

```bash
git checkout paywall-main
git pull
git tag -a v0.1.0 -m "Adamat v0.1.0"
git push origin v0.1.0
```

3. Workflow [`.github/workflows/release.yml`](../.github/workflows/release.yml) builds all 4 images and opens/updates the GitHub Release.

Manual re-run: Actions → Release → Run workflow → version `0.1.0`.

## Local build

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml build
EDITION=personal docker compose -f docker/docker-compose.yml build
```
