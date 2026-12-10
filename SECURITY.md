# Security

## Reporting a vulnerability

Please open a private GitHub Security Advisory on this repository, or contact the maintainer via the GitHub profile. Do not file public issues for leaked secrets, auth bypass, or RCE.

## Secrets

Never commit `.env`, bot tokens, database passwords, or production dumps. Use `.env.example` only.

For protected modes prefer `REGISTRATION_CODE_HASH=sha256:<hex>` over a plaintext invite in env. Legacy `PASSWORD` / `REGISTRATION_CODE` still work for local development.

## Deployment notes

- Restrict who can talk to the bot (Telegram allowlists / registration password) in production.
- Treat connected LLM and tool endpoints as data processors: prompts may leave your machine.
- Keep Postgres/Redis and workspace directories off public disk shares.
- Rotate `BOT_TOKEN` and API keys if they appear in logs or chat exports.
