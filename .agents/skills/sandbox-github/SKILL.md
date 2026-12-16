---
name: sandbox-github
description: Clone/read GitHub repos in sandbox as CEC-AgentBot; commit with Adamant co-author trailer; open PR/MR via gh when asked.
---

# Sandbox GitHub (CEC-AgentBot)

Identity is preconfigured in `bot-code-sandbox` when `SANDBOX_GITHUB_TOKEN` is set.

- GitHub user: **CEC-AgentBot** (`CEC Code Agent`)
- Product co-author: **Adamant Agent**
- Tools: `git`, `gh` (uses `GH_TOKEN` from container env)
- Never print/log/echo the token. Never write it into repo files.

## When

User shared a repo URL / asked to clone, inspect, patch, and open a PR/MR.

## MAX harness order (lead → coder)

1. **Lead** clones into `repos/<name>` and does a **basic scout** (tree, README, entrypoints).
2. **Then** `delegate_subagent(role="code", task=...)` with clone path + user brief → **qwen4-coder**.
3. Coder implements / tests; PR/MR via this skill when asked.

Do not skip clone. Do not dump the whole repo into chat — short scout only.

## Clone / read

```bash
git clone https://github.com/OWNER/REPO.git repos/REPO
cd repos/REPO
```

HTTPS clone uses the sandbox credential helper. Prefer `repos/` under the user workspace.

## Commit (always co-author)

Author is CEC-AgentBot. Always append the product trailer:

```bash
TRAILER=$(cat "$HOME/.adamat/commit-trailer.txt")
git commit -m "$(cat <<EOF
Short why-focused message.

${TRAILER}
EOF
)"
```

Trailer file content is already `Co-authored-by: Adamant Agent <…noreply…>`.

## Branch + PR / MR

Default flow when the user wants a change merged:

1. `git checkout -b fix/short-topic` (or `feat/…`)
2. Edit → test → commit with co-author trailer
3. `git push -u origin HEAD`
4. `gh pr create --title "…" --body $'## Summary\n- …\n\n## Test plan\n- …'`

If push/PR is **403** (no Write for **@CEC-AgentBot**):

```bash
mkdir -p downloads
git format-patch -1 -o downloads/
# or: git diff origin/main...HEAD > downloads/REPO.patch
```

Tell the user to invite **@CEC-AgentBot** with Write (or apply the patch). Never invent credentials; never print the token.

## Hard rules

- Only act on repos the user pointed to (or clearly owns/shared).
- Prefer PR into the repo's integration branch (`test` / `develop` / `main` — match CONTRIBUTING).
- No force-push, no `--no-verify`, no rewriting published history.
- Do not commit secrets (`.env`, tokens, private keys).
