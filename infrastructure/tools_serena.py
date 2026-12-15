from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any

from config import env

log = logging.getLogger(__name__)

_OUT_MAX = 12_000
_DEFAULT_TIMEOUT = 90
_ONESHOT = "/opt/serena_oneshot.py"
_DELIVERABLE_EXTS = frozenset(
    {
        ".csv",
        ".html",
        ".htm",
        ".json",
        ".sql",
        ".pdf",
        ".docx",
        ".xlsx",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".txt",
        ".md",
        ".tsv",
    }
)


def _serena_enabled() -> bool:
    raw = (env("SERENA_ENABLED") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _chmod_writable(path: Path) -> None:
    try:
        path.chmod(0o777)
    except OSError:
        pass


def _ensure_serena_workspace(root: Path) -> Path:
    for sub in (".serena", "output", "downloads"):
        d = root / sub
        d.mkdir(parents=True, exist_ok=True)
        _chmod_writable(d)
    _chmod_writable(root)
    return root / ".serena"


def _harvest_output_to_downloads_local(root: Path) -> list[str]:
    """Copy deliverables from output/ into downloads/. Returns absolute dest paths."""
    out_dir = root / "output"
    dl_dir = root / "downloads"
    if not out_dir.is_dir():
        return []
    dl_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    root_res = root.resolve()
    for path in out_dir.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in _DELIVERABLE_EXTS:
            continue
        try:
            resolved = path.resolve()
            resolved.relative_to(root_res)
            rel = path.relative_to(out_dir)
        except (OSError, ValueError):
            continue
        dest = dl_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        need = True
        if dest.is_file():
            try:
                src_st = path.stat()
                dst_st = dest.stat()
                if (
                    dst_st.st_mtime_ns == src_st.st_mtime_ns
                    and dst_st.st_size == src_st.st_size
                ):
                    need = False
            except OSError:
                pass
        if not need:
            continue
        try:
            shutil.copy2(path, dest)
            copied.append(str(dest.resolve()))
        except OSError:
            continue
    return copied


def _run_harvest(root: Path, *, since_mtime_ns: int = 0) -> list[str]:
    try:
        from infrastructure.tools_workspace import harvest_workspace_deliverables

        try:
            return list(
                harvest_workspace_deliverables(root, since_mtime_ns=since_mtime_ns)
                or []
            )
        except TypeError:
            return list(harvest_workspace_deliverables(root) or [])
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.debug("harvest_workspace_deliverables failed: %s", exc)
    return _harvest_output_to_downloads_local(root)


def _rel_names(root: Path, paths: list[str]) -> list[str]:
    root_res = root.resolve()
    out: list[str] = []
    for raw in paths:
        p = Path(raw)
        try:
            out.append(str(p.resolve().relative_to(root_res)).replace("\\", "/"))
        except (OSError, ValueError):
            name = p.name
            if name:
                out.append(name)
    return out


def _union_changed_paths(root: Path, before: dict[str, int], harvested: list[str]) -> list[str]:
    from infrastructure.tools_workspace import _changed_download_paths

    changed = list(_changed_download_paths(root, before))
    seen = set(changed)
    root_res = root.resolve()
    for raw in harvested:
        s = str(raw or "").strip()
        if not s or s in seen:
            continue
        p = Path(s)
        try:
            if p.is_symlink() or not p.is_file():
                continue
            p.resolve().relative_to(root_res)
        except (OSError, ValueError):
            continue
        seen.add(s)
        changed.append(s)
    return changed


def _merge_serena_media(
    text: str,
    root: Path,
    changed: list[str],
    *,
    user_id: str | int,
    context_id: str,
    data_dir: Path | None,
) -> str:
    if not changed:
        return text
    from infrastructure.tools_workspace import _merge_media_attachments

    rels = _rel_names(root, changed)
    footer = f"[workspace files updated: {', '.join(rels)}]"
    body = (text or "").rstrip()
    if footer not in body:
        body = f"{body}\n{footer}".strip() if body else footer
    payload = json.dumps({"ok": True, "output": body}, ensure_ascii=False)
    return _merge_media_attachments(
        payload,
        changed,
        user_id=user_id,
        context_id=context_id,
        data_dir=data_dir,
    )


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
    from infrastructure.code_autosave import TOOL_ARG_GUIDANCE, TOOL_ARG_HARD_CAP

    # Hard refuse only pathological dumps (JSON overflow). Full modules ≤~16k OK.
    if len(src) > TOOL_ARG_HARD_CAP:
        return (
            f"TOOL_ERROR serena_repl: code too large (>{TOOL_ARG_HARD_CAP // 1000}k). "
            f"Prefer {TOOL_ARG_GUIDANCE}. "
            "Never paste a multi-table CSV ETL into one serena_repl arg — "
            "write CSV files separately, then a transform module."
        )
    if not _serena_enabled():
        return "TOOL_ERROR serena disabled"

    from infrastructure.tools_workspace import (
        _container_workdir,
        _docker_bin,
        _sandbox_container_name,
        _sandbox_ready,
        _snapshot_downloads,
        ensure_workspace,
    )

    root = ensure_workspace(user_id, data_dir=data_dir)
    _ensure_serena_workspace(root)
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

    before = _snapshot_downloads(root)
    since_ns = max(before.values()) if before else 0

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
    harvested = _run_harvest(root, since_mtime_ns=since_ns)
    changed = _union_changed_paths(root, before, harvested)
    if proc.returncode != 0 and not out:
        err_short = (err or "failed")[:800]
        if changed:
            return _merge_serena_media(
                f"TOOL_ERROR serena_repl: {err_short}",
                root,
                changed,
                user_id=user_id,
                context_id=ctx,
                data_dir=data_dir,
            )
        return f"TOOL_ERROR serena_repl: {err_short}"
    if err and "Failed to send usage" not in err:
        log.debug("serena stderr: %s", err[:400])

    text = (out or err or "(empty)")[:_OUT_MAX]
    return _merge_serena_media(
        text,
        root,
        changed,
        user_id=user_id,
        context_id=ctx,
        data_dir=data_dir,
    )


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
        """Primary IDE REPL for multi-file create/edit/search/run in the user workspace.

        Progressive disclosure: print(s.info()) or print(s.info('fs')) / s.info('edit') /
        s.info('lsp') / s.info('shell') then call the APIs below.

        Common APIs:
          s.fs.create_text_file(path, content)
          s.fs.read_file(path)
          s.fs.search_for_pattern(pattern, paths=None)
          s.edit.replace_content(path, old, new)  # or equivalent replace helpers
          s.lsp.find_symbol(name_path_pattern)
          s.shell.execute_shell_command(command)

        Put user deliverables under downloads/ or output/ (auto-harvested to downloads/
        and returned as media_attachments when files change). Iterate: write/edit ->
        run/check -> fix -> save artifacts.
        Prefer one coherent file/module per call (typical ≤12k, hard max ~16k);
        never paste a multi-table CSV ETL into one arg."""
        try:
            return serena_repl(uid, code, data_dir=ddir, context_id=ctx)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR serena_repl: {exc}"

    return [serena_repl_]
