#!/usr/bin/env python3
"""Run Serena REPL code once against a project path. Used by telegram-agent-bot via docker exec."""
from __future__ import annotations

import json
import sys
import time


def main() -> int:
    project = (sys.argv[1] if len(sys.argv) > 1 else "").strip() or "."
    code = sys.stdin.read()
    if not code.strip():
        print(json.dumps({"ok": False, "error": "empty code"}, ensure_ascii=False))
        return 2
    try:
        from serena.agent import SerenaAgent
        from serena.config.serena_config import SerenaConfig
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"import: {exc}"}, ensure_ascii=False))
        return 1
    agent = None
    try:
        cfg = SerenaConfig.from_config_file()
        agent = SerenaAgent(project=project, serena_config=cfg)
        # Wait for async project/LSP init; LSP may fail offline — still expose fs/edit.
        try:
            agent.execute_task(lambda: True, name="oneshot_wait_init", timeout=45.0)
        except Exception:
            time.sleep(1.0)
        repl = agent.get_repl()
        out = repl.execute(code)
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    finally:
        if agent is not None:
            try:
                agent.on_shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
