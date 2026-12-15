# Skeleton → append (mandatory for CSV/ETL/multi-file)

Local tool-JSON breaks if you stuff 6 CSVs + transform into ONE tool-arg.

## Pattern

1. `workspace_write('scripts/etl_seed.py', skeleton ≤1.5k)` — shebang, imports, `os.makedirs`, empty lists / CSV headers only.
2. `workspace_write(..., append=true)` **or** `serena_repl` `s.edit` — one table or one function per call (≤1.5k).
3. Or one file per call: `downloads/customers.csv`, then `products.csv`, …
4. `workspace_run('scripts/etl_seed.py')` / `workspace_run('scripts/transform.py')`.
5. Finals → `downloads/` via `workspace_write('downloads/…')` **or** `output/` via
   `workspace_write('output/…')` / script writes (harvested). Prefer script-generated
   HTML (`fig.write_html`) over pasting HTML into tool-args.
6. `plan_update_(…, evidence='downloads/….ext'|'output/….ext')` — real path, not bare PASS.
7. Pipelines: `workspace_run` from workspace root; use `ROOT = Path(__file__).resolve().parents[1]`.

## Forbidden

- One giant `serena_repl` / `jupyter_exec` / `workspace_write` with all tables.
- `scripts/content.md` as the product for a coding task.
- `office-docs` / docx/xlsx/pdf TWO-STEP unless the user explicitly asked for a Word/Excel/PDF document.
