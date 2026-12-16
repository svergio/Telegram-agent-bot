#!/bin/bash
set -euo pipefail

NAME="${SANDBOX_GIT_USER_NAME:-CEC Code Agent}"
EMAIL="${SANDBOX_GIT_USER_EMAIL:-369844411+CEC-AgentBot@users.noreply.github.com}"
COAUTHOR="${SANDBOX_GIT_COAUTHOR:-Adamant Agent <369844411+CEC-AgentBot@users.noreply.github.com>}"
TOKEN="${SANDBOX_GITHUB_TOKEN:-${GH_TOKEN:-${GITHUB_TOKEN:-}}}"

git config --global user.name "$NAME"
git config --global user.email "$EMAIL"
git config --global init.defaultBranch main
git config --global --add safe.directory '*' || true

mkdir -p "${HOME}/.adamat"
printf '%s\n' "$COAUTHOR" > "${HOME}/.adamat/coauthor.txt"
cat > "${HOME}/.adamat/commit-trailer.txt" <<EOF

Co-authored-by: $COAUTHOR
EOF

if [[ -n "${TOKEN}" ]]; then
  export SANDBOX_GITHUB_TOKEN="$TOKEN"
  export GH_TOKEN="$TOKEN"
  export GITHUB_TOKEN="$TOKEN"
  # Env-backed helper: no token written to disk under ~/.git-credentials.
  git config --global credential.helper \
    '!f() { echo "username=x-access-token"; echo "password=${SANDBOX_GITHUB_TOKEN:-${GH_TOKEN:-${GITHUB_TOKEN:-}}}"; }; f'
fi

exec "$@"
