---
name: verification-before-completion
description: Before claiming done — list downloads/output, every promised file exists and >0 bytes, runs exit 0.
---

# Verification before completion

Before final user answer or `plan_update_(done)`:

1. `workspace_list` on `downloads/` and `output/`.
2. Every file you promised exists, size > 0. No `scripts/content.md` as product.
3. Last `workspace_run` / pytest exit 0 (include path in evidence).
4. `plan_update_(…, evidence='downloads/….ext')` — path on disk, never bare `PASS`.
5. User reply = 2–4 RU sentences + filenames only.

If any check fails — fix with tools, do not narrate.
