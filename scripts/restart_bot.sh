#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

_dc() {
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
  else
    return 1
  fi
}

if command -v docker >/dev/null 2>&1; then
  if _dc -f docker/docker-compose.yml ps --services 2>/dev/null | grep -qx bot; then
    _dc -f docker/docker-compose.yml restart bot
    echo "bot restarted via docker compose"
    exit 0
  fi
  if docker ps --format '{{.Names}}' 2>/dev/null | grep -Eq '^(bot|.*-bot-1)$'; then
    name="$(docker ps --format '{{.Names}}' | grep -E '(^bot$|bot-1$)' | head -1)"
    docker restart "$name"
    echo "bot restarted via docker restart name=${name}"
    exit 0
  fi
fi

if [[ -x .venv/bin/python ]]; then
  pkill -f "[Pp]ython.*bot\.py" 2>/dev/null || true
  sleep 2
  pgrep -f "[Pp]ython.*bot\.py" >/dev/null 2>&1 && pkill -9 -f "[Pp]ython.*bot\.py" 2>/dev/null || true
  sleep 1
  .venv/bin/python - <<'PY'
import subprocess
from pathlib import Path
root = Path(".").resolve()
log = open(root / "bot.log", "a", encoding="utf-8")
proc = subprocess.Popen(
    [str(root / ".venv/bin/python"), "-u", "bot.py"],
    cwd=str(root),
    stdout=log,
    stderr=subprocess.STDOUT,
    stdin=subprocess.DEVNULL,
    start_new_session=True,
)
print(f"bot restarted pid={proc.pid}")
PY
  exit 0
fi

echo "No docker bot container and no .venv — cannot restart" >&2
exit 1
