# Telegram Agent Bot

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Telegram Bot](https://img.shields.io/badge/Telegram-Bot_API-26A5E4.svg)](https://core.telegram.org/bots/api)

Продуктовое имя в UI: **Adamat Agent**. Репозиторий: [Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot).

Документы для открытия репо: [LICENSE](./LICENSE) (MIT) · [PRIVACY.md](./PRIVACY.md) · [SECURITY.md](./SECURITY.md).

Telegram-бот с агентным harness: режимы (напоминания / Obsidian / умный чат / MAX), многошаговые tool-вызовы, план + clarify, картинки, deep research, sandbox-код, workspace-файлы, paywall/квоты. Работает с любым **OpenAI-совместимым** endpoint (llama-swap / oMLX, Ollama, LM Studio, vLLM, OpenRouter и т.п.).

## Архитектура

```text
Telegram update
  → handlers / thinking UI
  → mode_orchestrator (режим, triage, system prompt, tools)
  → agent_harness (LangGraph agent loop, budget, CoT repair, prompt cache key)
  → OpenAI-compatible /v1/chat/completions (+ Jev gates, optional)
  → tools (search, workspace, images, reminders, Obsidian, …)
```

Управление ходом — **не один completion**, а цикл:

1. **Triage / plan** — сложность задачи, `plan_write_`, при необходимости `clarify_ask_`.
2. **Действия** — native `tool_calls` (поиск, файлы, код, генерация картинок, inspect).
3. **Gates** — sandbox PASS, plan completion, CoT-monologue repair / continue.
4. **Ответ** — текст + media; сессия и бейджи контекста обновляются по концу хода.

### Механизмы harness

| Механизм | Смысл |
|---|---|
| Бюджет шагов / doom-loop | Мягкая остановка при лимите или повторе одинаковых tool+args |
| CoT monologue filter | Англ. «let me call tool…» без native calls → repair / «Продолжить» |
| Prompt / prefix cache | Стабильный `prompt_cache_key` + `cache_prompt` для OpenAI-compatible / llama.cpp |
| Headroom / session compress | Сжатие длинной истории под окно модели |
| Clarify UI | Инлайн-вопросы с вариантами до продолжения задачи |
| MAX lane | Отдельный контекст, расширенные tools (аниме, OSINT, uncensored) |

## Режимы

| Режим | Что умеет |
|---|---|
| 1. Напоминания | Таймеры / напоминания, голос |
| 2. Obsidian | Поиск/черновики заметок (Local REST API) |
| 4. Умный чат | Агент: поиск, код, картинки, deep research, память |
| 4 + MAX | Шире tools и политика; отдельная session-lane |

## Быстрый старт

```bash
git clone git@github.com:svergio/Telegram-agent-bot.git
cd Telegram-agent-bot

python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# BOT_TOKEN, PASSWORD, OMLX_BASE_URL / OMLX_API_KEY, DATABASE_URL, REDIS_URL

# Optional host paths (skills / OpenOSINT / vault / scrapling):
cp config/paths.example.json config/paths.json
# Leave keys empty for auto-detect when nested under local-llm-agent/tools/

# Postgres + sandbox (опционально, см. docker/)
# docker compose -f docker/postgres/docker-compose.yml up -d
# docker compose -f docker/sandbox/docker-compose.yml up -d

python bot.py
# или: bash scripts/restart_bot.sh
```

### Host layout / paths

When this repo sits at `local-llm-agent/tools/Telegram-agent-bot`, empty `config/paths.json` keys resolve relative to that nest (skills → workspace `.agents/skills`, OpenOSINT → `../OpenOSINT`, scrapling → `../../.venv-scrapling/bin/scrapling`). Standalone clones only get in-repo `data/` defaults — set vault / RAG / skills via env or `paths.json`.

Priority: env (`SECOND_BRAIN_VAULT`, `VAULT_RAG_DB`, `TELEGRAM_BOT_SKILLS_ROOT`, …) → `config/paths.json` (or `config/config.json` / root `config.json`) → auto-detect. Local `paths.json` is gitignored.

### Куда что писать

| Файл | Содержимое |
|---|---|
| `.env` | Секреты, URL LLM (`OMLX_BASE_URL`), модели, Postgres/Redis, paywall |
| `.env.example` | Шаблон без секретов |
| `config/paths.example.json` | Шаблон хост-путей (vault, skills, OpenOSINT, …) |
| `config/paths.json` | Локальные пути (не в git) |
| `application/mode_orchestrator.py` | Режимы, system prompts, сборка tools |
| `infrastructure/agent_harness.py` | Agent loop, gates, prompt cache |
| `interfaces/telegram_handlers.py` | Telegram UX, clarify / continue |

### Внешние зависимости

1. **Telegram** — токен BotFather в `.env`.
2. **LLM** — OpenAI-compatible `/v1` (локальный llama-swap / облако).
3. **Postgres** — профили, квоты (`docker/postgres`).
4. **Redis** — очередь/брокер ходов (опционально, но рекомендуется).
5. **Опционально:** Obsidian Local REST API, SearXNG / web tools, image backend, Jev classifier, Docker code sandbox.

## Ветки

| Ветка | Назначение |
|---|---|
| `main` | Стабильная линия |
| `test` | Эксперименты и прогоны перед merge в `main` |

## Тесты

```bash
.venv/bin/python -m pytest tests/ -q --tb=line
```

## Лицензия и приватность

- **License:** [MIT](./LICENSE) — Copyright (c) 2026 svergio  
- **Privacy:** [PRIVACY.md](./PRIVACY.md) — self-hosted: оператор инстанса отвечает за данные пользователей  
- **Security:** [SECURITY.md](./SECURITY.md)
