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
3. Try push to the clone remote:
   `git push -u origin HEAD`
4. **Always** open the PR next (do not stop at push):
   `gh pr create --title "…" --body $'## Summary\n- …\n\n## Test plan\n- …'`

Final user-facing answer = **2–4 sentence RU summary + PR URL**. Do not dump `.patch` files as the success answer.

### No Write on origin (403) — fork then PR

`@CEC-AgentBot` can fork without Write on the upstream. Prefer this over inviting Write:

```bash
# From repos/REPO (origin = upstream OWNER/REPO)
gh repo fork OWNER/REPO --remote --remote-name fork
git push -u fork HEAD
# REQUIRED after successful fork push — before any format-patch
gh pr create --repo OWNER/REPO --base test \
  --head CEC-AgentBot:$(git branch --show-current) \
  --title "…" --body $'## Summary\n- …\n\n## Test plan\n- …'
```

If fork already exists: `git remote add fork https://github.com/CEC-AgentBot/REPO.git` (or `gh repo sync`), then push + `gh pr create` as above.

After a successful `git push -u fork`, **do not** jump to `format-patch`. Run `gh pr create` first.

### Last resort — patch only (hard-fail)

Only if **`gh pr create` also fails** (private repo, blocked forks, API error) — save stderr into plan evidence, mark the PR plan step `failed`, then:

```bash
mkdir -p downloads
git format-patch -1 -o downloads/
# or: git diff origin/main...HEAD > downloads/REPO.patch
```

Never invent credentials; never print the token. Never mark a PR plan step `done` with only a patch path.

## Demo GIF / send_animation smoke

When verifying animated GIF delivery:

- Use a **real `.gif`**: `curl`/`fetch` from the net, assemble in jupyter, or a fixture under `downloads/`.
- **Never** use `generate_image_qwen` as a GIF source (qwen-image is static png/webp only).

## Hard rules

- Only act on repos the user pointed to (or clearly owns/shared).
- Prefer PR into the repo's integration branch (`test` / `develop` / `main` — match CONTRIBUTING).
- No force-push, no `--no-verify`, no rewriting published history.
- Do not commit secrets (`.env`, tokens, private keys).
