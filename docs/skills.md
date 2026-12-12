# Agent skills

Skills **не вендорятся** в этом репозитории. Бот подгружает Cursor-style packs (`*/SKILL.md`) с хоста (`list_skills` / `load_skill`, плюс preload в system prompt).

## Откуда берутся

| Раскладка | `skills_root` |
|---|---|
| Nest под `local-llm-agent/tools/Telegram-agent-bot` | Авто: `<workspace>/.agents/skills` (три уровня вверх от бота) |
| Отдельный clone | `TELEGRAM_BOT_SKILLS_ROOT` или `config/paths.json` → `skills_root` |
| Явный override | Env важнее `paths.json` |

На нашем хосте packs лежат в дереве BibLLMsteak:

```text
<workspace>/.agents/skills/<skill-name>/SKILL.md
```

Те же packs используют Cursor-агенты и другие tools монорепы. SecondBrain-Agent кладёт **подмножество** skills внутрь своего репо; этому боту нужен **внешний** skills root, чтобы image/OSINT/web packs жили с хостом без переиздания бота.

Allowlist и preload: [`infrastructure/bot_skills.py`](../infrastructure/bot_skills.py) (`SKILLS_MODE4_NORMAL` / `SKILLS_MODE4_MAX`, `PRELOAD_*`).

## Packs Adamat Agent

| Skill | Режим | Зачем | Upstream / заметки |
|---|---|---|---|
| `telegram-web-research` | 4 / MAX | SearXNG → Scrapling → Playwright | Адаптация [jeanfbrito/agent-skills searxng-search](https://github.com/jeanfbrito/agent-skills/blob/main/searxng-search/SKILL.md) + правила Scrapling хоста |
| `jupyter-python` | 4 / MAX | Точный Python через Jupyter MCP | Jupyter-стек хоста |
| `duckdb-analytics` | 4 / MAX | SQL-аналитика через DuckDB MCP | DuckDB MCP хоста |
| `sdcpp-qwen-image` | 4 / MAX | Промпты Qwen-image / sdcpp | Image backend хоста |
| `sandbox-coding` | 4 / MAX | Docker code sandbox | `docker/sandbox` |
| `office-docs` | 4 / MAX | Офис / документы | Pack хоста |
| `frontend-design` | 4 / MAX | Визуальный UI / лендинги (по запросу) | Адаптация Anthropic Frontend Design; рядом `modern-web-guidance` |
| `sdcpp-anime-wai` | только MAX | Расширенная image-lane (по явному запросу) | Pack хоста |
| `openosint` | только MAX | Разведка доменов/IP через локальный OpenOSINT | Адаптация [OpenOSINT skills/osint](https://github.com/OpenOSINT/OpenOSINT/blob/main/skills/osint/SKILL.md); нужен `../OpenOSINT` |

Нет pack — бот всё равно стартует; специализированные сценарии просто деградируют.

## Установка «как у нас»

1. Скопируй нужные packs в каталог (в каждой папке — `SKILL.md`).
2. Укажи боту путь:

```bash
# .env
TELEGRAM_BOT_SKILLS_ROOT=/absolute/path/to/.agents/skills

# или config/paths.json
# { "skills_root": "/absolute/path/to/.agents/skills" }
```

3. Подними бэкенды, которые зовут skills (см. README «Полная установка»):

| Skill | Типичный бэкенд |
|---|---|
| `telegram-web-research` | SearXNG (`SEARXNG_URL`), Scrapling CLI/MCP, опционально Playwright MCP |
| `jupyter-python` | Jupyter MCP (`JUPYTER_MCP_URL`) |
| `duckdb-analytics` | DuckDB MCP (`DUCKDB_MCP_URL`) |
| `sdcpp-qwen-image` / `sdcpp-anime-wai` | Локальный image / sdcpp стек хоста |
| `sandbox-coding` | `docker compose -f docker/sandbox/docker-compose.yml up -d` |
| `openosint` | OpenOSINT compose в `local-llm-agent/tools/OpenOSINT` (`OPENOSINT_URL`) |

Минимальный бот (напоминания + обычный чат) **не** требует skills root. Качество Mode 4 как на нашем деплое — только с allowlist packs и их бэкендами.
