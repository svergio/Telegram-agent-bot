---
name: jupyter-python
description: Stateful Python REPL via jupyter_exec. Exact math, probes, ETL snippets, algorithm checks. Prefer over mental arithmetic. Adapted from Hermes jupyter-notebook / hamelnb patterns.
---

# Jupyter Python (bot)

Inspired by [Hermes jupyter-notebook](https://github.com/NousResearch/hermes-agent) / hamelnb: treat the kernel as a **stateful REPL**.

## Tool

`jupyter_exec(code="...", timeout_sec=30)` → live Jupyter MCP (`127.0.0.1:4040/mcp`), fallback `python -c` if offline.

State **persists** across calls in the same turn/session when the kernel is up. Variables survive — build up step by step.

## When this vs sandbox-coding

| Need | Tool / skill |
|---|---|
| Iterative math, inspect arrays, try formulas, short ETL | `jupyter_exec` (this skill) |
| Durable homework/script with asserts the user keeps | `sandbox-coding` → `workspace_write` + `workspace_run` |
| Multi-file create/edit/search/run in sandbox | `serena_repl` (`s.fs` / `s.edit` / `s.shell` / `s.lsp`) |
| SQL / CSV aggregates | `duckdb-analytics` |
| Office files | `office-docs` |

Rule: if you'd open a notebook cell → Jupyter. If you need a file that exits PASS/FAIL → sandbox / serena.

## Workflow

1. Short self-contained cells; **print** the answer explicitly.
2. Reuse prior imports/vars on the next `jupyter_exec` (don't re-paste huge setup unless kernel restarted).
3. First call after cold start may timeout — retry once with higher `timeout_sec`.
4. Prefer stdlib + already-installed scientific stack; avoid interactive plots unless writing a file.
5. Cap with `timeout_sec`; split long jobs.
6. Cite printed numbers in the user reply — no hand-waved floats.

## Anti-patterns

- Mental arithmetic / guessing regex when Jupyter is available.
- Multi-thousand-line dump in one cell.
- Holding DuckDB write lock while `duckdb_query` also writes the same DB.
- Using Jupyter instead of web research / vault RAG for facts.
