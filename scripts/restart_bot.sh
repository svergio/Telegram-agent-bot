#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
pkill -f "[Pp]ython.*bot\.py" 2>/dev/null || true
sleep 2
# leftover zombies / path variants
pgrep -f "[Pp]ython.*bot\.py" >/dev/null 2>&1 && pkill -9 -f "[Pp]ython.*bot\.py" 2>/dev/null || true
sleep 1
# new session so IDE/agent shell teardown does not SIGTERM the bot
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
