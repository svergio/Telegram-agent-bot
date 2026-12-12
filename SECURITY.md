# Security

## Reporting a vulnerability

Please open a private GitHub Security Advisory on this repository, or contact the maintainer via the GitHub profile. Do not file public issues for leaked secrets, auth bypass, or RCE.

## Secrets

Never commit `.env`, bot tokens, database passwords, or production dumps. Use `.env.example` only.

## Invite / registration codes

**Preferred (production):** set `REGISTRATION_CODE_HASH=sha256:<hex>` (SHA-256 hex of the UTF-8 invite string). The hash path is primary: when a hash is configured, plaintext env codes are ignored for matching.

**Plain invite (dev only):** `REGISTRATION_CODE` / legacy `PASSWORD` are accepted only when:

- `ALLOW_PLAIN_INVITE=1`, or
- `ENV` / `APP_ENV` / `ENVIRONMENT` is one of `dev`, `development`, `local`, `test`

Do not enable plain invites on a public paywall instance. Rotate the invite if it was ever stored in plaintext env on a shared host.

## Deployment notes

- Restrict who can talk to the bot (Telegram allowlists / registration password) in production.
- Treat connected LLM and tool endpoints as data processors: prompts may leave your machine.
- Keep Postgres/Redis and workspace directories off public disk shares.
- Rotate `BOT_TOKEN` and API keys if they appear in logs or chat exports.
- OpenOSINT: when `PAYWALL_ENABLED=1` / `BOT_EDITION=paywall`, daily calls are capped by `OPENOSINT_DAILY_LIMIT` (default 20) per user; calls are audit-logged.
- Personal builds (`BOT_EDITION=personal`) must not import shop/upsell billing modules; see [docs/editions.md](docs/editions.md).
- Admin HTTP API must not echo exception strings to clients; check server logs for details. `/partners` is paywall-only.
