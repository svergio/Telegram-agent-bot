# Privacy Policy / Политика обработки персональных данных

**Product UI name:** Adamat Agent  
**Software:** Telegram Agent Bot ([svergio/Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot))  
**Last updated:** 2026-12-11  
**ToS / оферта:** [TERMS.md](TERMS.md) (paywall edition)

This repository is **self-hosted software**. It is not a hosted SaaS operated by the copyright holder by default.

## Who is the data controller / Оператор

- If **you run your own instance** (your bot token, your servers, your LLM endpoint), **you** are the controller/operator for that instance and must provide users with your own contact and retention rules (`LEGAL_CONTACT`, `PRIVACY_URL`).
- The GitHub project author publishes the code under the MIT License and does **not** automatically process end-user Telegram data for forks or private deployments.
- Для коммерческой (paywall) редакции экземпляр Оператора запрашивает **явное согласие** на обработку ПДн и условия оферты (`tos_accepted_at` / `tos_version` в профиле) до доступа к основным функциям.

If you use a bot instance that someone else hosts, ask **that host** for their privacy notice.

## Consent / Согласие (paywall)

Нажимая «Принимаю условия оферты и политики ПДн», Пользователь даёт Оператору согласие на обработку:

- идентификаторов Telegram (`user_id`, `chat_id`, username);
- содержимого сообщений, голосовых расшифровок, медиа и вложений, отправленных боту;
- истории сессий / RAG-памяти, напоминаний, файлов workspace;
- метрик квот, реферальных кодов, флагов тарифа VIP;
- операционных логов инструментов (могут содержать фрагменты промптов).

Цели: предоставление сервиса, учёт квот/подписки, безопасность, улучшение стабильности. Правовые основания — согласие субъекта и исполнение договора (оферты), в объёме, применимом к Оператору (в т.ч. ориентир на 152-ФЗ для РФ-операторов).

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

## Where data may go / Куда могут уходить данные

1. **Telegram** — transport of updates and replies (see [Telegram Privacy Policy](https://telegram.org/privacy)).
2. **Your database / Redis / disk** — profiles (incl. ToS acceptance), sessions, reminders, usage (e.g. Postgres, Redis, local `data/`).
3. **LLM / tool providers you configure** — prompts, tool payloads, and sometimes images are sent to the OpenAI-compatible URL, image backends, search, Obsidian REST, sandboxes, etc. configured in `.env`. Это может означать **трансграничную передачу**, если endpoint Оператора находится вне страны Пользователя.
4. **No sale of personal data** is built into this software. Third parties only receive data if **you** wire them in.

## Retention

Defaults are deployment-specific. Operators should set retention for sessions, logs, workspaces, and backups, and document deletion (e.g. in-bot «Сбросить» / clear context, and server-side wipe).

In-bot **«Сбросить»** clears model session history, chat RAG memory, agent plans, the user’s **workspace files** (host + sandbox mirror, including `scripts/state.json` / drafts / downloads), and related `media_blobs`. Telegram chat messages in the client UI are **not** deleted.

## Rights of end users / Права субъекта

Contact the **instance operator** (`LEGAL_CONTACT`). Typical requests: access, deletion of chat memory/reminders/profile metering, withdrawal of consent (may terminate service access), export where feasible. In-bot «Сбросить» clears dialog memory and workspace files for that user (see Retention); profile metering / Postgres account rows and Telegram UI history may still need an operator-side wipe. The open-source project cannot delete data on instances it does not operate.

## Children

Do not use the software to knowingly collect personal data from children where prohibited by local law. Operators must apply their own age restrictions.

## Security

See [SECURITY.md](SECURITY.md). Never commit `.env`, tokens, or production databases to git.

## Changes

Operators should update their public privacy text when they change processing. This file describes the **software’s typical behavior** for forks that open the repository.

## Contact (project)

For the **codebase** (not a third-party hosted bot): open a GitHub issue or Security Advisory on [svergio/Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot).
