---
name: pstack-tdd
description: Failing executable check first, then minimal fix; verify real artifacts. Adapted from pstack tdd + prove-it-works + test-behavior principles.
---

# TDD (bot)

Adapted from [pstack tdd](https://github.com/cursor/plugins/tree/main/pstack/skills/tdd) and prove-it-works / test-behavior principles.

## When

Use when the bug/feature has a cheap local check (assert, pytest, PASS/FAIL print).
Skip a new test when the path is unclear, expensive, or mock-heavy — use the closest runnable check instead.

## Workflow

1. Understand intended vs current behavior and the smallest reproduction.
2. Write the **failing** check first (assert / test / script that prints FAIL for the right reason).
3. Run it — confirm red for the intended reason.
4. Minimal production change to make it green.
5. Re-run — all current checks PASS.
6. Prove it works against the **real artifact** (`downloads/`|`output/` file, stdout of the script) — not "it compiles" or a self-report.

## Behavior, not implementation

- Assert what callers can observe.
- Do not encode current internals so refactors falsely break tests.
- Prefer no new test over a bad test (mocks-only, timing, unrelated fixtures).

## Bot tools

- `workspace_write` / `workspace_run` for RED→GREEN scripts under `scripts/`.
- `jupyter_exec` for quick numeric probes mid-loop (not the durable deliverable).
- `serena_repl` for multi-file test+impl edits.
- Evidence for `plan_update_` = path on disk or concrete PASS lines, never bare claims.
