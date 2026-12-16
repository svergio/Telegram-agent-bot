---
name: sandbox-coding
description: TDD in bot workspace — RED/GREEN/REFACTOR via workspace_write+workspace_run or serena_repl until PASS. Python/JS/C++/ETL. NOT for office/docx — use office-docs only if user asked Word/Excel/PDF. Adapted from Hermes test-driven-development.
---

# Sandbox coding (TDD)

Source pattern: [Hermes test-driven-development](https://github.com/NousResearch/hermes-agent/blob/main/skills/software-development/test-driven-development/SKILL.md).

## Not office

If the brief is CSV/SQL/ETL/dashboard/tests → this skill + sandbox.  
**Never** `office-docs` / `scripts/content.md` as the product.  
For write pattern: load `SKELETON_APPEND.md` (skeleton ≤1.5k → append chunks).

## Iron law

No solution code without a failing check first.  
`exit_code 0` alone is not success if stdout has `FAIL`.

## Cycle (vertical slices — one behavior at a time)

### RED

1. Write `scripts/…` with **asserts / PASS-FAIL prints first** (and a stub or missing impl that fails).
2. Run — confirm **FAIL** for the right reason (missing behavior, not a typo).

### GREEN

3. Minimal code to make that check pass. Hardcode OK for one step.
4. Run — all current lines `PASS`.

### REFACTOR

5. Clean names/dupes; keep tests green. Do not add new behavior without a new RED.

Then next behavior: RED→GREEN again. Do **not** write a pile of tests then implement all at once.

## Tools

Prefer for **multi-file** pipelines (create/edit/search/run in one sandbox IDE session):

- `serena_repl` — primary in-sandbox editor via `s.fs` / `s.edit` / `s.shell` / `s.lsp`
  (e.g. `s.fs.create_text_file`, `s.edit.replace_content`, `s.fs.search_for_pattern`,
  `s.lsp.find_symbol`, `s.shell.execute_shell_command`)

Prefer for **single-file / TDD micro-steps**:

- `workspace_write` / `workspace_edit` / `workspace_read` / `workspace_run`
- MAX: `workspace_bash`, `workspace_install` if a package is missing
- Repo clone / commit / PR → load `sandbox-github` (CEC-AgentBot + Adamant co-author)

Deliverables the user must receive → `downloads/` (or `output/`, auto-harvested).  
User-facing answer = final method/code after green — not a Тест/PASS meta-table.

`delegate_subagent(role=code|write|research)` is for **parallel independent workstreams**
(children also have `serena_repl`) — not a ban on parent `serena_repl` editing.

## Python (`scripts/*.py`)

```python
def solve(...):
    ...

if __name__ == "__main__":
    assert solve(...) == expected
    print("PASS example1")
```

Exact math / quick probes mid-loop → `jupyter_exec` (`jupyter-python`); keep durable solution in `scripts/`.

## JavaScript (`scripts/*.js`)

```js
function assertEq(a, b, name) {
  if (a !== b) { console.log("FAIL " + name); process.exitCode = 1; return; }
  console.log("PASS " + name);
}
```

## Hard O(log) / homework

- Slow oracle first + asserts on examples/edges.
- Then fast algorithm; keep the same asserts.
- Do **not** google the answer instead of running asserts.

## Median of two sorted arrays (sketch)

- Binary search partition on the **smaller** array.
- `max(leftA, leftB) <= min(rightA, rightB)`; ±inf sentinels.
- PASS at least: `[1,3]+[2]→2.0`, `[1,2]+[3,4]→2.5`, empty side.

## pytest in sandbox

1. Put tests under `scripts/tests/test_*.py` (or `scripts/test_*.py`) next to code.
2. Run: `workspace_run('scripts/run_tests.py')` where the runner does `pytest -q` / unittest, **or**
   `workspace_run` a script that imports tests and asserts.
3. Success = exit 0 and no FAIL in stdout. Evidence = path under `downloads/`|`output/` (or script path only for intermediate steps).
4. Do not invent host paths outside the workspace.

## Paths / cwd

Heavy pipelines: run via `workspace_run` (not jupyter for final file writes).

```python
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]  # workspace root when file is scripts/*.py
OUT = ROOT / "output"
OUT.mkdir(parents=True, exist_ok=True)
```

User-facing products → `output/` or `downloads/`. Bare `workspace_write("foo.csv")` lands in `scripts/` and is **not** sent.
