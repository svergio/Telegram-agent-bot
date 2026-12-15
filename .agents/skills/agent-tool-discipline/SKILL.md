---
name: agent-tool-discipline
description: Native tool_calls only — no XML/prose fakes; sandbox writes skeleton→append; plan evidence on disk. Use on every coding turn.
---

# Agent tool discipline (Telegram bot)

## Native tools only

- Emit OpenAI-style `tool_calls`. Never write `<tool_call>` / `<function=` in chat text.
- No English monologue «let me call…» — call the tool.
- One coherent act per step; observe stdout/files; then next tool.

## Sandbox writes

- CSV/ETL/multi-file: skeleton ≤1.5k → `append=true` / `s.edit` chunks (see `SKELETON_APPEND.md`).
- Never dump 6 tables into one JSON tool-arg (parser breaks → empty disk).
- Deliverables → `downloads/` or `output/`.

## Plan

- Hard tasks: `plan_write_` → `plan_update_(id, done, evidence=downloads/…|output/…|scripts/…)`.
- Bare `PASS` / `workspace_run` without a path → rejected. No `content.md` / `inbox/` as evidence.

## OFFICE vs CODE

- Coding/ETL → `sandbox-coding` / Hermes packs. Never `office-docs` unless user asked docx/xlsx/pdf.
