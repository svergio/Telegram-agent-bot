#!/usr/bin/env python3
"""Run Serena REPL code once against a project path. Used by telegram-agent-bot via docker exec."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import time
from pathlib import Path


def _compact(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def main() -> int:
    project = (sys.argv[1] if len(sys.argv) > 1 else "").strip() or "."
    code = sys.stdin.read()
    if not code.strip():
        print(json.dumps({"ok": False, "error": "empty code"}, ensure_ascii=False))
        return 2

    Path(project, ".serena").mkdir(parents=True, exist_ok=True)

    try:
        from serena.agent import SerenaAgent
        from serena.config.serena_config import SerenaConfig
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"import: {_compact(exc)}"}, ensure_ascii=False))
        return 1

    agent = None
    notes: list[str] = []
    try:
        err_buf = io.StringIO()
        try:
            with contextlib.redirect_stderr(err_buf):
                cfg = SerenaConfig.from_config_file()
                agent = SerenaAgent(project=project, serena_config=cfg)
                try:
                    agent.execute_task(lambda: True, name="oneshot_wait_init", timeout=45.0)
                except Exception as exc:  # noqa: BLE001
                    notes.append(f"init: {_compact(exc)}")
                    time.sleep(1.0)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"activate: {_compact(exc)}")
            if agent is None:
                print(
                    json.dumps(
                        {"ok": False, "error": notes[-1]},
                        ensure_ascii=False,
                    )
                )
                return 1

        if notes:
            print(
                json.dumps({"ok": True, "note": "; ".join(notes)}, ensure_ascii=False),
                file=sys.stderr,
            )

        repl = agent.get_repl()
        out = repl.execute(code)
        print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": _compact(exc)}, ensure_ascii=False))
        return 1
    finally:
        if agent is not None:
            try:
                agent.on_shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    def _hook(exc_type, exc, _tb) -> None:
        print(
            json.dumps(
                {"ok": False, "error": f"{getattr(exc_type, '__name__', 'Error')}: {exc}"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )

    sys.excepthook = _hook
    raise SystemExit(main())
