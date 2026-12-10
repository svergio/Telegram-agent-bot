# Agent skills

Skills are **not vendored** in this repository. The bot loads Cursor-style Agent Skill packs from a host directory of `*/SKILL.md` folders (`list_skills` / `load_skill`, plus preload into the system prompt).

## Where they come from

| Layout | `skills_root` |
|---|---|
| Nested under `local-llm-agent/tools/Telegram-agent-bot` | Auto: `<workspace>/.agents/skills` (three levels up from the bot) |
| Standalone clone | Set `TELEGRAM_BOT_SKILLS_ROOT` or `config/paths.json` → `skills_root` |
| Explicit override | Env wins over `paths.json` |

Our production host keeps packs in the BibLLMsteak workspace tree:

```text
<workspace>/.agents/skills/<skill-name>/SKILL.md
```

Same packs are used by Cursor agents and other tools in that monorepo. SecondBrain-Agent ships a **subset** of skills inside its own repo; this bot expects an **external** skills root so image/OSINT/web packs can evolve with the host without republishing the bot.

Allowlist and preload lists live in [`infrastructure/bot_skills.py`](../infrastructure/bot_skills.py) (`SKILLS_MODE4_NORMAL` / `SKILLS_MODE4_MAX`, `PRELOAD_*`).

## Packs used by Adamat Agent

| Skill | Mode | Role | Upstream / notes |
|---|---|---|---|
| `telegram-web-research` | 4 / MAX | SearXNG → Scrapling → Playwright | Adapted from [jeanfbrito/agent-skills searxng-search](https://github.com/jeanfbrito/agent-skills/blob/main/searxng-search/SKILL.md) + host Scrapling rules |
| `jupyter-python` | 4 / MAX | Exact Python via Jupyter MCP | Host Jupyter stack |
| `duckdb-analytics` | 4 / MAX | SQL analytics via DuckDB MCP | Host DuckDB MCP |
| `sdcpp-qwen-image` | 4 / MAX | Qwen-image / sdcpp prompts | Host image backend |
| `sandbox-coding` | 4 / MAX | Docker code sandbox | `docker/sandbox` |
| `office-docs` | 4 / MAX | Office / document recipes | Host pack |
| `frontend-design` | 4 / MAX | Distinctive web UI / landing aesthetics (load on demand) | Adapted from Anthropic Frontend Design skill; pairs with host `modern-web-guidance` |
| `sdcpp-anime-wai` | MAX only | Extended image lane (load on explicit ask) | Host pack |
| `openosint` | MAX only | Domain/IP research via local OpenOSINT | Adapted from [OpenOSINT/OpenOSINT skills/osint](https://github.com/OpenOSINT/OpenOSINT/blob/main/skills/osint/SKILL.md); needs `../OpenOSINT` |

Missing packs are skipped: the bot still runs, but specialized workflows degrade.

## Install like our host

1. Clone or copy the skill packs you need into a directory (each folder must contain `SKILL.md`).
2. Point the bot at that directory:

```bash
# .env
TELEGRAM_BOT_SKILLS_ROOT=/absolute/path/to/.agents/skills

# or config/paths.json
# { "skills_root": "/absolute/path/to/.agents/skills" }
```

3. Wire backends the skills call (see README «Полная установка»):

| Skill | Typical backend |
|---|---|
| `telegram-web-research` | SearXNG (`SEARXNG_URL`), Scrapling CLI/MCP, optional Playwright MCP |
| `jupyter-python` | Jupyter MCP (`JUPYTER_MCP_URL`) |
| `duckdb-analytics` | DuckDB MCP (`DUCKDB_MCP_URL`) |
| `sdcpp-qwen-image` / `sdcpp-anime-wai` | Local image / sdcpp stack used by your host tools |
| `sandbox-coding` | `docker compose -f docker/sandbox/docker-compose.yml up -d` |
| `openosint` | OpenOSINT compose under `local-llm-agent/tools/OpenOSINT` (`OPENOSINT_URL`) |

Minimal bot (reminders + plain chat tools) does **not** require a skills root. Mode 4 quality matches our deploy only when the allowlisted packs and their backends are present.
