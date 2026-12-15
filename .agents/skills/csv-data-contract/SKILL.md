---
name: csv-data-contract
description: CSV header/types/utf-8/sep contract + duckdb count(*) check for multi-CSV ETL.
---

# CSV data contract

For each CSV in `downloads/` or `output/`:

1. UTF-8, comma (or documented sep), header row, no BOM junk.
2. Stable column names; one schema per entity (customers, products, …).
3. Write via skeleton→append (≤1.5k/call); never dump 5 tables in one tool-arg.
4. Verify: `duckdb_query` / `duckdb_schema` — `SELECT count(*) FROM read_csv_auto('…')`.
5. Evidence = path + row count, not essay.
