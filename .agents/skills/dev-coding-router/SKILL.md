---
name: dev-coding-router
description: Router for coding/ETL/dashboard — maps Hermes/dev/pstack skills to bot tools; hard ban on office-docs for code work. MAX complex coding → qwen4-coder via delegate_subagent.
---

# Dev coding router

Use when the user wants **code, CSV, SQL, ETL, Plotly/dashboard.html, tests, transform.py, debugging** — not a Word/Excel document.

## Route: jupyter vs qwen4-coder (MAX)

| Tier | When | How |
|------|------|-----|
| `jupyter_basic` | Single Python calc/probe/short script, notebook-style | Lead model → `jupyter_exec` (skill `jupyter-python`) |
| `complex_coder` | Multi-file, TDD, ETL, C/C++/TS/JS app, architecture, dashboard, **or git/GitHub URL** | **MAX:** lead may scout; implementation → `delegate_subagent(role="code")` → **qwen4-coder**. Normal: sandbox on chat model |
| Git URL (always `complex_coder`) | User pasted `github.com/…` / asked to clone / PR | **Lead:** `git clone` + basic scout (`sandbox-github`) → **then** code subagent with clone path |

Do **not** spawn the code subagent for a one-cell arithmetic or regex probe.
Do **not** edit a remote repo before cloning it into `repos/`.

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

## MAX code subagent (qwen4-coder) preload

| Job | Skill |
|-----|-------|
| Shape first | `pstack-architect` |
| RED→GREEN | `pstack-tdd` |
| Principles | `pstack-principles` |
| Clean code/prose | `pstack-clean-code` |
| Clone / PR as CEC-AgentBot | `sandbox-github` |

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
2. MAX complex: `delegate_subagent(role="code", task=...)` then summarize paths.
3. Basic Python: `jupyter_exec` probes; durable script → `workspace_write` + `workspace_run`.
4. skeleton→append → `workspace_run`; TDD via `sandbox-coding` / `load_skill(tdd-iron)`.
5. Bugs → `load_skill(systematic-debugging)`.
6. `plan_update_` with **path evidence** on disk (not bare PASS).
7. `verification-before-completion` before final answer.
8. User answer = short RU summary + filenames.
