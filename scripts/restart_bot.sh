#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
pkill -f "[Pp]ython.*bot\.py" 2>/dev/null || true
sleep 2
# leftover zombies / path variants
pgrep -f "[Pp]ython.*bot\.py" >/dev/null 2>&1 && pkill -9 -f "[Pp]ython.*bot\.py" 2>/dev/null || true
sleep 1
nohup .venv/bin/python bot.py >> bot.log 2>&1 &
echo "bot restarted pid=$!"
