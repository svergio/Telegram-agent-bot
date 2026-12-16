---
name: pstack-principles
description: Core coding principles from pstack poteto-mode — laziness, attack premise, redesign, verifiable units, explain the number.
---

# Principles (bot)

Curated from [pstack poteto-mode](https://github.com/cursor/plugins/tree/main/pstack/skills/poteto-mode). Apply during complex coding turns.

## Laziness protocol

Bias to deletion and the smallest change that solves the problem. Prefer one clear module over layers of wrappers.

## Attack the premise

If two or more fixes that share one premise fail the same gate, write the premise down and test it directly before another fix that assumes it.

## Redesign from first principles

When a new requirement fights the current shape, redesign as if it had been foundational — do not keep stacking workarounds.

## Sequence verifiable units

Break multi-step work into small units that each end in a check. Verify each before the next. Order delivery so the sequence proves itself (`plan_write_` / `plan_update_` with path evidence).

## Explain the number

Before trusting a measured speedup, latency, or eval score: know what limits it and rule out that it measured the wrong work. Script the check when possible.

## Bot habits

- One coherent tool call → observe → fix if red.
- Skeleton ≤1.5k → append chunks for CSV/ETL (never one giant tool-arg).
- User answer = short RU summary + filenames on disk, not meta PASS tables.
