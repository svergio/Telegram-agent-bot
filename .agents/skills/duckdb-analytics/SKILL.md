---
name: duckdb-analytics
description: Use when tabular math, CSV/JSON/Parquet analytics, cost/token aggregations, or comparison tables are needed. Prefer duckdb_query + duckdb_schema over Excel guesswork; respect DuckDB lock discipline with the Jupyter kernel.
---

# DuckDB Analytics (Excel replacement)

## When this applies

The agent needs exact aggregations, joins, window functions, or comparison tables over local data (CSV/JSON/Parquet, vault metrics, token/cost logs). Prefer `duckdb_query` / `duckdb_schema` over inventing spreadsheet results.

## Tools

1. `duckdb_schema(action="list_tables")` — discover tables.
2. `duckdb_schema(action="list_columns", table="...")` — inspect columns.
3. `duckdb_query(sql="...")` — run analytical SQL on `analytics.duckdb` via MCP (`127.0.0.1:4041/mcp`) with local DuckDB fallback.

## Workflow

1. List tables/columns before writing SQL.
2. Prefer `SELECT ... LIMIT` while exploring; then aggregate.
3. For CSV/Parquet on disk: `SELECT * FROM read_csv_auto('...')` / `read_parquet('...')`.
4. Return compact markdown tables in the dossier/note; do not dump raw 10k-row result sets.

## Lock discipline

- If Jupyter (`jupyter_exec`) also opens DuckDB, avoid concurrent writers on the same file.
- Prefer DuckDB for SQL analytics; use Jupyter for Python-only math that is awkward in SQL.
- Keep statements idempotent when writing staging tables (`CREATE OR REPLACE TABLE` / `INSERT OR REPLACE`).

## Anti-patterns

- Guessing totals from chat prose instead of querying.
- Opening Excel / Numbers for vault or token analytics.
- `SELECT *` without LIMIT on large tables in the agent loop.
