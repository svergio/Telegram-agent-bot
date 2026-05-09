#!/usr/bin/env bash
cd "$(dirname "$0")/.."
pkill -f "python.*bot.py" 2>/dev/null || true
sleep 1
.venv/bin/python bot.py &
