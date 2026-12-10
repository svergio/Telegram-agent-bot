# Privacy Policy

**Product UI name:** Adamat Agent  
**Software:** Telegram Agent Bot ([svergio/Telegram-reminders-bot](https://github.com/svergio/Telegram-reminders-bot))  
**Last updated:** 2026-12-10

This repository is **self-hosted software**. It is not a hosted SaaS operated by the copyright holder by default.

## Who is the data controller

- If **you run your own instance** (your bot token, your servers, your LLM endpoint), **you** are the controller/operator for that instance and must provide users with your own contact and retention rules.
- The GitHub project author publishes the code under the MIT License and does **not** automatically process end-user Telegram data for forks or private deployments.

If you use a bot instance that someone else hosts, ask **that host** for their privacy notice.

## What a typical deployment may process

Depending on configuration, an instance may process:

| Category | Examples |
|---|---|
| Telegram identifiers | `user_id`, `chat_id`, username (if available) |
| Messages & media | Text, voice/transcriptions, photos, documents, video notes you send to the bot |
| Session / memory | Dialog history, compressed summaries, RAG indexes for chat memory |
| Reminders | Reminder text, schedule times |
| Workspace files | Scripts and downloads created for a user under the bot workspace |
| Product metering | Daily quotas, referral codes, tariff / VIP flags |
| Operational logs | Tool traces, error logs (may include snippets of prompts) |

## Where data may go

1. **Telegram** — transport of updates and replies (see [Telegram Privacy Policy](https://telegram.org/privacy)).
2. **Your database / Redis / disk** — profiles, sessions, reminders, usage (e.g. Postgres, Redis, local `data/`).
3. **LLM / tool providers you configure** — prompts, tool payloads, and sometimes images are sent to the OpenAI-compatible URL, image backends, search, Obsidian REST, sandboxes, etc. configured in `.env`.
4. **No sale of personal data** is built into this software. Third parties only receive data if **you** wire them in.

## Retention

Defaults are deployment-specific. Operators should set retention for sessions, logs, workspaces, and backups, and document deletion (e.g. in-bot «Сбросить» / clear context, and server-side wipe).

## Rights of end users

Contact the **instance operator**. Typical requests: access, deletion of chat memory/reminders, export where feasible. The open-source project cannot delete data on instances it does not operate.

## Children

Do not use the software to knowingly collect personal data from children where prohibited by local law. Operators must apply their own age restrictions.

## Security

See [SECURITY.md](SECURITY.md). Never commit `.env`, tokens, or production databases to git.

## Changes

Operators should update their public privacy text when they change processing. This file describes the **software’s typical behavior** for forks that open the repository.

## Contact (project)

For the **codebase** (not a third-party hosted bot): open a GitHub issue or Security Advisory on [svergio/Telegram-reminders-bot](https://github.com/svergio/Telegram-reminders-bot).
