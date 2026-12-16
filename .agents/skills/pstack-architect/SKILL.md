---
name: pstack-architect
description: Sketch types, signatures, and module structure before multi-file code. Adapted from cursor/plugins pstack architect + type/state principles.
---

# Architect (bot)

Use for non-trivial coding where jumping straight into files would lock the wrong shape.
Adapted from [pstack architect](https://github.com/cursor/plugins/tree/main/pstack/skills/architect).

## Before writing code

1. Trace every system/module the change touches (inputs, outputs, shared state).
2. Sketch **two** shapes (types / signatures / module boundaries).
3. Pick the one where each piece of state has one owner, each task has one path, and callers need to know least.
4. Redesign instead of patching if the same workaround would repeat.

## Type / state discipline

- Make illegal states unrepresentable; brand primitives at boundaries.
- Parse external data (JSON, CSV, HTTP) at the edge; trust internal types.
- Concurrent writers on one file/key/object: eliminate sharing first, then serialize if needed.

## Bot mapping

- Own development plan → `plan_write_` (3–6 solution milestones) then `plan_update_` with path/PASS evidence; rewrite if scope grows.
- Multi-file create/edit → `serena_repl` (`s.fs` / `s.edit` / `s.lsp`).
- Single-file TDD micro-steps → `workspace_write` / `workspace_edit` / `workspace_run`.
- User deliverables → `downloads/` or `output/` (harvested).
- Keep architecture notes short in the plan; do not dump design essays as the product.
