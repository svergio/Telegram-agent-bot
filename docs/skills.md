# Agent skills

Skills **вендорятся** в репозитории: `.agents/skills/<name>/SKILL.md`. Так бот самодостаточен на VPS / standalone clone без nest BibLLMsteak.

Бот подгружает packs через `list_skills` / `load_skill` и preload в system prompt.

## Откуда берутся

| Приоритет | `skills_root` |
|---|---|
| 1 | `TELEGRAM_BOT_SKILLS_ROOT` / `config/paths.json` → `skills_root` |
| 2 | **In-repo** `.agents/skills` (дефолт для VPS) |
| 3 | Legacy nest: `<workspace>/.agents/skills` (если каталога in-repo нет) |

Allowlist и preload: [`infrastructure/bot_skills.py`](../infrastructure/bot_skills.py) (`SKILLS_MODE4_NORMAL` / `SKILLS_MODE4_MAX`, `PRELOAD_*`).

## Packs в репо

| Skill | Режим | Зачем |
|---|---|---|
| `telegram-web-research` | 4 / MAX | SearXNG → Scrapling → Playwright |
| `jupyter-python` | 4 / MAX | Python через Jupyter MCP |
| `duckdb-analytics` | 4 / MAX | SQL через DuckDB MCP |
| `sdcpp-qwen-image` | 4 / MAX | Промпты Qwen-image / sdcpp |
| `sandbox-coding` | 4 / MAX | Docker code sandbox |
| `office-docs` | 4 / MAX | Офис / документы |
| `frontend-design` | 4 / MAX | UI / лендинги (+ `modern-web-guidance`) |
| `sdcpp-anime-wai` | только MAX | Anime image-lane |
| `openosint` | только MAX | OSINT через OpenOSINT |

Нет pack на диске — бот стартует; сценарий просто деградирует.

## VPS / деплой

1. Clone репо (skills уже внутри `.agents/skills`).
2. Подними бэкенды под skills (см. README):

| Skill | Типичный бэкенд |
|---|---|
| `telegram-web-research` | SearXNG, Scrapling, опционально Playwright |
| `jupyter-python` | Jupyter MCP |
| `duckdb-analytics` | DuckDB MCP |
| `sdcpp-qwen-image` / `sdcpp-anime-wai` | image / sdcpp |
| `sandbox-coding` | `docker compose -f docker/sandbox/docker-compose.yml up -d` |
| `openosint` | OpenOSINT (`OPENOSINT_URL`) |

Override пути только если packs лежат вне репо: `TELEGRAM_BOT_SKILLS_ROOT=...`.
