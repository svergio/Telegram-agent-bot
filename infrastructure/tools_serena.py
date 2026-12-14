from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import Any

from config import env

log = logging.getLogger(__name__)

_OUT_MAX = 12_000
_DEFAULT_TIMEOUT = 90
_ONESHOT = "/opt/serena_oneshot.py"


def _serena_enabled() -> bool:
    raw = (env("SERENA_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def serena_repl(
    user_id: str | int,
    code: str,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> str:
    src = (code or "").strip()
    if not src:
        return "TOOL_ERROR serena_repl: empty code"
    if len(src) > 20_000:
        return "TOOL_ERROR serena_repl: code too large"
    if not _serena_enabled():
        return "TOOL_ERROR serena disabled"

    from infrastructure.tools_workspace import (
        _container_workdir,
        _docker_bin,
        _sandbox_container_name,
        _sandbox_ready,
        ensure_workspace,
    )

    ensure_workspace(user_id, data_dir=data_dir)
    ctx = (context_id or "").strip()
    if ctx:
        try:
            from infrastructure.workspace_session_files import hydrate_workspace

            hydrate_workspace(user_id, ctx, data_dir=data_dir)
        except Exception:
            pass
    if not _sandbox_ready():
        return "TOOL_ERROR sandbox unavailable"
    docker = _docker_bin()
    if not docker:
        return "TOOL_ERROR docker unavailable"

    wd = _container_workdir(user_id)
    name = _sandbox_container_name()
    timeout = int(env("SERENA_TIMEOUT") or _DEFAULT_TIMEOUT)
    cmd = [
        docker,
        "exec",
        "-i",
        "-w",
        wd,
        "-e",
        "HOME=/home/sandbox",
        "-e",
        "UV_CACHE_DIR=/opt/uv-cache",
        "-e",
        "XDG_CACHE_HOME=/opt/uv-cache",
        name,
        "/opt/uv-tools/serena-agent/bin/python",
        _ONESHOT,
        wd,
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=src,
            capture_output=True,
            text=True,
            timeout=max(30, timeout),
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "TOOL_ERROR serena_repl: timeout"
    except OSError as exc:
        return f"TOOL_ERROR serena_repl: {exc}"

    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0 and not out:
        return f"TOOL_ERROR serena_repl: {(err or 'failed')[:800]}"
    if err and "Failed to send usage" not in err:
        log.debug("serena stderr: %s", err[:400])
    return (out or err or "(empty)")[:_OUT_MAX]


def build_serena_tools(
    user_id: int,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> list[Any]:
    if not _serena_enabled():
        return []
    try:
        from langchain_core.tools import tool
    except ImportError:
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    ddir = data_dir
    ctx = (context_id or "").strip()

    @tool("serena_repl")
    def serena_repl_(code: str) -> str:
        """Serena IDE REPL for LSP/refactor on files ALREADY in the user workspace.
        Prefer over blind workspace_edit for symbol-aware Python/JS/Markdown/JSON edits.
        NOT for greenfield multi-artifact jobs (schema+seed+HTML+ads) — use
        delegate_subagent(role=code|write|research) for those workstreams.
        OK for section edits of scripts/state.json / content.md after they exist.
        Progressive disclosure: print(s.info('lsp.find_symbol')) then call APIs.
        Do NOT use for office binary builds (docx/pdf) or downloads/ deliverables."""
        try:
            return serena_repl(uid, code, data_dir=ddir, context_id=ctx)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR serena_repl: {exc}"

    return [serena_repl_]
