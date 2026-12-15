---
name: dev-coding-router
description: Router for coding/ETL/dashboard — maps Hermes/dev skills to bot tools; hard ban on office-docs for code work.
---

# Dev coding router

Use when the user wants **code, CSV, SQL, ETL, Plotly/dashboard.html, tests, transform.py, debugging** — not a Word/Excel document.

## Preloaded (always on coding turns)

| Job | Skill | Bot tools |
|-----|-------|-----------|
| Route | `dev-coding-router` | — |
| Tool discipline | `agent-tool-discipline` | native tool_calls only |
| TDD + writes | `sandbox-coding` + `SKELETON_APPEND.md` | `serena_repl`, `workspace_*` |
| Done gate | `verification-before-completion` | `workspace_list`, path evidence |
| Jupyter probes | `jupyter-python` | `jupyter_exec` (no multi-CSV dump) |
| SQL over CSV | `duckdb-analytics` | `duckdb_query` / `duckdb_schema` |
| UI taste | `frontend-design` | HTML/CSS |
| Docs / facts | `telegram-web-research` | `web_search`, `fetch_url` |

## load_skill when needed (not preloaded)

| Job | Skill |
|-----|-------|
| Iron TDD | `tdd-iron` |
| Debug root cause | `systematic-debugging` |
| Spike | `spike` |
| Simplify | `simplify-code` |
| Review checklist | `requesting-code-review` |
| Parallel subagents | `subagent-driven-development` |
| CSV schema check | `csv-data-contract` |
| Plotly HTML via script | `plotly-dashboard-html` |
| Modern web APIs | `modern-web-guidance` |

## Hard bans

- No `office-docs` / `scripts/content.md` as product for coding/ETL.
- «Отчёт» in ETL = `analysis.md` / CSV / HTML in `downloads/`|`output/`, not Word.
- No one-shot multi-CSV — skeleton ≤1.5k → append. Code module ≤~8k soft.

## Minimal loop

1. `plan_write_` (seed → transform → viz → tests → artifacts).
2. skeleton→append → `workspace_run`; TDD via `sandbox-coding` / `load_skill(tdd-iron)`.
3. Bugs → `load_skill(systematic-debugging)`.
4. `plan_update_` with **path evidence** on disk (not bare PASS).
5. `verification-before-completion` before final answer.
6. User answer = short RU summary + filenames.
