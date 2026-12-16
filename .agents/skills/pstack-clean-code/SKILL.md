---
name: pstack-clean-code
description: No redundant comments, minimize reader load, clean user-facing prose. Adapted from pstack no-comments, unslop, minimize-reader-load.
---

# Clean code (bot)

Adapted from [pstack no-comments](https://github.com/cursor/plugins/tree/main/pstack/skills/no-comments), unslop, and minimize-reader-load.

## Code

- No emojis in code/comments/logs.
- No docstrings or comments for obvious code; only WHY for non-obvious business rules.
- Collapse one-caller wrappers; shrink mutable scope; count layers of indirection.
- Prefer clear names over comments.

## Prose

- User-facing reply: short Russian, product + filenames — not AI filler, tag dumps, or Test/PASS meta tables.
- Strip marketing fluff and "as an AI" hedges from drafts.

## Review habits

- Before calling a turn done: delete dead paths, unused params, and comments that only restated the code.
- Keep a comment only when it encodes a constraint that code/types/tests cannot (and note why).
