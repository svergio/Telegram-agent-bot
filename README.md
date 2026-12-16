# Telegram Agent Bot

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/svergio/Telegram-agent-bot/actions/workflows/ci.yml/badge.svg)](https://github.com/svergio/Telegram-agent-bot/actions/workflows/ci.yml)
[![Telegram Bot](https://img.shields.io/badge/Telegram-Bot_API-26A5E4.svg)](https://core.telegram.org/bots/api)
[![pytest](https://img.shields.io/badge/pytest-181_CI_passed-0A7EA4.svg)](./tests)

Продуктовое имя в UI: **Adamat Agent**. Репозиторий: [Telegram-agent-bot](https://github.com/svergio/Telegram-agent-bot).

Документы для открытия репо: [LICENSE](./LICENSE) (MIT) · [PRIVACY.md](./PRIVACY.md) · [SECURITY.md](./SECURITY.md).

Telegram-бот с агентным harness: режимы (напоминания / Obsidian / умный чат / MAX), многошаговые tool-вызовы, план + clarify, картинки, deep research, sandbox-код, workspace-файлы. Две редакции одного дерева — **paywall** (квоты/магазин) и **personal** (безлимит) — через `BOT_EDITION` и [`AccessPolicy`](./docs/editions.md). Работает с любым **OpenAI-совместимым** endpoint (llama-swap / oMLX, Ollama, LM Studio, vLLM, OpenRouter и т.п.).

## Скриншоты

| План с чекбоксами | Ответ + session menu |
|---|---|
| ![Plan checkboxes](./docs/images/plan-checkboxes.png) | ![Deliverables and menu](./docs/images/deliverables-and-menu.png) |

Reply-клавиатура режимов / памяти / deep research: ![Session menu](./docs/images/session-menu.png)

## Архитектура

```text
Telegram update
  → handlers / thinking UI
  → AccessPolicy.can_run / consume   (paywall quotas or personal unlimited)
  → mode_orchestrator (режим, triage, system prompt, tools)
  → agent_harness (LangGraph agent loop, budget, CoT repair, prompt cache key)
  → OpenAI-compatible /v1/chat/completions (+ Jev gates, optional)
  → tools (search, workspace, images, reminders, Obsidian, …)
  → usage_tracker (neutral; both editions)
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
| MAX lane | Расширенные инструменты и отдельная политика контента; отдельный session-контекст |

## Режимы

| Режим | Что умеет |
|---|---|
| 1. Напоминания | Таймеры / напоминания, голос |
| 2. Obsidian | Поиск/черновики заметок (Local REST API) |
| 3. Умный чат | Агент: поиск, код, картинки, deep research, память |
| 4. MAX | Расширенный tool-набор и отдельная политика контента (session-lane) |

> В коде умный чат исторически имеет `mode=4`, а MAX — флаг lane поверх него; в UI/доках режимы нумеруются 1–4 как продуктовые слоты.

## Быстрый старт

```bash
git clone https://github.com/svergio/Telegram-agent-bot.git
cd Telegram-agent-bot

python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env
# BOT_TOKEN, REGISTRATION_CODE_HASH (или REGISTRATION_CODE), OMLX_BASE_URL / OMLX_API_KEY,
# DATABASE_URL, REDIS_URL, BOT_EDITION=paywall|personal

# Optional host paths (skills / OpenOSINT / vault / scrapling):
cp config/paths.example.json config/paths.json
# Leave keys empty for auto-detect when nested under local-llm-agent/tools/

# Postgres + sandbox (опционально, см. docker/)
# docker compose -f docker/postgres/docker-compose.yml up -d
# docker compose -f docker/sandbox/docker-compose.yml up -d

python bot.py
# или: bash scripts/restart_bot.sh
```

### Docker / GHCR

Две редакции из одного дерева (`main` / `test`) через `BOT_EDITION=paywall|personal` ([docs/editions.md](docs/editions.md)). Образы:

```text
ghcr.io/svergio/telegram-agent-bot/bot:paywall-<ver>
ghcr.io/svergio/telegram-agent-bot/web:paywall-<ver>
ghcr.io/svergio/telegram-agent-bot/bot:personal-<ver>
ghcr.io/svergio/telegram-agent-bot/web:personal-<ver>
```

Локально (core):

```bash
EDITION=paywall docker compose -f docker/docker-compose.yml up -d --build
```

Опциональные tool-sidecar'ы (SearXNG, Scrapling, Playwright MCP, Jupyter, DuckDB MCP, OpenOSINT) — upstream / официальные образы:

```bash
docker compose -f docker/docker-compose.yml -f docker/docker-compose.tools.yml up -d --build
```

Jupyter Lab в tools — **self-build** пример в [`docker/jupyter/`](./docker/jupyter/) (`scipy-notebook` + duckdb + `jupyter-mcp-tools`), не готовый продукт-образ. Локальные override'ы: `docker/docker-compose.*.local.yml` (в `.gitignore`).

Релизы: тег `v*`, см. [docs/release.md](docs/release.md).

Опциональный **web-админ** (FastAPI + Jinja, пользователи / jobs / usage):

```bash
pip install -r requirements-web.txt
uvicorn web.main:app --reload --port 8088
```

Тесты и lint-зависимости: `requirements-dev.txt`.

### Host layout / paths

Skills packs live **in-repo** at `.agents/skills` (VPS / standalone default). Optional host paths (vault, OpenOSINT, scrapling): env or `config/paths.json`.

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
| `web/` | Опциональный FastAPI-админ (статус, users, jobs, calendar; `/partners` только paywall) |
| `domain/access.py` | AccessPolicy factory (`BOT_EDITION`) |
| `infrastructure/policy_*.py` | UnlimitedPolicy / QuotaPolicy |

### Внешние зависимости

1. **Telegram** — токен BotFather в `.env`.
2. **LLM** — OpenAI-compatible `/v1` (локальный llama-swap / облако).
3. **Postgres** — профили, квоты (`docker/postgres`).
4. **Redis** — очередь/брокер ходов (опционально, но рекомендуется).
5. **Опционально:** Obsidian Local REST API, SearXNG / web tools, image backend, Jev classifier, Docker code sandbox, agent skills (ниже), `web/` dashboard.

## Agent skills

Skills **не входят в этот репозиторий**. Бот читает Cursor-style packs (`*/SKILL.md`) из внешнего каталога.

| Откуда | Как указать |
|---|---|
| VPS / clone (дефолт) | `.agents/skills` в репо |
| Override | `TELEGRAM_BOT_SKILLS_ROOT` или `paths.json` → `skills_root` |

Allowlist / preload: [`infrastructure/bot_skills.py`](./infrastructure/bot_skills.py). Подробности и upstream packs: [docs/skills.md](./docs/skills.md).

| Skill | Режим | Зачем |
|---|---|---|
| `telegram-web-research` | 3–4 | SearXNG → Scrapling |
| `jupyter-python` | 3–4 | Точный Python |
| `duckdb-analytics` | 3–4 | SQL-аналитика |
| `sdcpp-qwen-image` | 3–4 | Генерация изображений |
| `sandbox-coding` | 3–4 | Docker sandbox |
| `office-docs` | 3–4 | Документы |
| `frontend-design` | 3–4 | Визуальный дизайн UI / лендингов (load on demand) |
| `sdcpp-anime-wai` | 4 (MAX) | Расширенная image-lane |
| `openosint` | 4 (MAX) | Разведка по доменам/IP (Docker OpenOSINT) |

### Self-host: полный tool-стек

Минимум для живого бота: `.env` + LLM + Postgres (+ Redis). Для Mode 3–4 с tool-sidecar'ами:

1. Skills packs в `.agents/skills` (или `TELEGRAM_BOT_SKILLS_ROOT`).
2. `docker-compose.tools.yml`: SearXNG + Scrapling ([D4Vinci/Scrapling](https://github.com/D4Vinci/Scrapling)) + Playwright MCP (`mcr.microsoft.com/playwright/mcp`).
3. Jupyter self-build (`docker/jupyter`) + `datalayer/jupyter-mcp-server` + DuckDB MCP ([motherduckdb/mcp-server-motherduck](https://github.com/motherduckdb/mcp-server-motherduck)).
4. Image / sdcpp backend для `sdcpp-*` (свой endpoint в `.env`).
5. `docker/sandbox` для кода.
6. OpenOSINT ([OpenOSINT/OpenOSINT](https://github.com/OpenOSINT/OpenOSINT)) для MAX-разведки.
7. Опционально: Obsidian Local REST + vault / `VAULT_RAG_DB` для режима 2.

Без skills / tools бот стартует; специализированные workflows просто не появятся в каталоге. Секреты и URL LLM — только в локальном `.env` (см. `.env.example`).

## Ветки

| Ветка | Назначение |
|---|---|
| `main` | Стабильная линия, источник тегов `v*` |
| `test` | Фиксы и прогоны перед merge в `main` |

Редакции **не** ветки: `BOT_EDITION=paywall|personal` из одного checkout ([docs/editions.md](./docs/editions.md)).

## Тесты

```bash
.venv/bin/python -m pytest tests/ -q --tb=line
# CI: matrix BOT_EDITION=paywall|personal (skips redis/live/LLM-hang cases)
BOT_EDITION=personal PAYWALL_ENABLED=0 .venv/bin/python -m pytest tests/test_edition_isolation.py -q
```

## Документация

Оглавление (русский): [docs/README.md](./docs/README.md).

| Документ | Тема |
|---|---|
| [docs/editions.md](./docs/editions.md) | AccessPolicy, paywall / personal, «Сбросить», CI isolation |
| [docs/release.md](./docs/release.md) | Теги GHCR, публикация |
| [docs/skills.md](./docs/skills.md) | Откуда skills, allowlist, бэкенды «как у нас» |
| [docs/brand.md](./docs/brand.md) | Ребренд через `PRODUCT_NAME`; paywall → вклад + репорты |
| [docs/users.md](./docs/users.md) | Теги paywall-хостов |
| [docs/license.md](./docs/license.md) | MIT + политика хостинга |
| [CONTRIBUTING.md](./CONTRIBUTING.md) | Контрибьюты и обязательства paywall-хостов |
| [PRIVACY.md](./PRIVACY.md) | Данные и self-host |
| [SECURITY.md](./SECURITY.md) | Отчёты об уязвимостях |

## Лицензия, брендинг и приватность

- **License (код):** [LICENSE](./LICENSE) (MIT) — Copyright (c) 2026 svergio; обзор: [docs/license.md](./docs/license.md)  
- **Брендинг:** имя в UI задаётся `PRODUCT_NAME` / `PRODUCT_SHORT_NAME` (в т.ч. для paywall). **Paywall-хост** обязан участвовать в развитии, делиться проблемами и быть в [docs/users.md](./docs/users.md). Подробности: [docs/brand.md](./docs/brand.md), [CONTRIBUTING.md](./CONTRIBUTING.md).  
- **Privacy:** [PRIVACY.md](./PRIVACY.md) — self-hosted: оператор инстанса отвечает за данные пользователей  
- **Security:** [SECURITY.md](./SECURITY.md)

## Sandbox GitHub identity

MAX Cloud-Coder commits and PRs use the collaborator [`CEC-AgentBot`](https://github.com/CEC-AgentBot) (CEC Code Agent) with product co-author **Adamant Agent**.
