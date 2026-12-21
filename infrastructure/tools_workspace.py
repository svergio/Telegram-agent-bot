from __future__ import annotations

import base64
import fnmatch
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from config import PROJECT_ROOT, env
from infrastructure.tools_external import _pack_tool_result

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(name_or_func=None, **_kwargs):  # type: ignore[misc]
        def _wrap(func):
            func.name = (
                name_or_func
                if isinstance(name_or_func, str) and name_or_func
                else func.__name__
            )
            func.description = (func.__doc__ or "").strip()

            def invoke(args: dict | None = None, config=None):
                args = args or {}
                return func(**args)

            func.invoke = invoke
            return func

        if callable(name_or_func):
            return _wrap(name_or_func)
        return _wrap

log = logging.getLogger(__name__)

_WRITE_EXTS = {
    ".py",
    ".js",
    ".mjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".css",
    ".scss",
    ".sh",
    ".json",
    ".csv",
    ".txt",
    ".md",
    ".html",
    ".c",
    ".cc",
    ".cpp",
    ".cxx",
    ".h",
    ".hpp",
    ".sql",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".xml",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".rb",
    ".php",
    ".cfg",
    ".example",
    ".gitignore",
    ".dockerfile",
    ".patch",
    ".diff",
}
_BINARY_DELIVER_EXTS = {".pdf", ".docx", ".xlsx"}
_HARVEST_EXTS = {
    ".csv",
    ".html",
    ".json",
    ".sql",
    ".pdf",
    ".docx",
    ".xlsx",
    ".png",
    ".patch",
    ".diff",
}
# .py only when under output/ (not scripts/ or random root scripts).
_HARVEST_OUTPUT_ONLY_EXTS = {".py"}
_WORKSPACE_SUBDIRS = ("scripts", "downloads", "inbox", "output", "repos", ".serena")
_IGNORED_WORKSPACE_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        ".pylibs",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".build",
        ".serena",
        ".tmp",
        ".tox",
        "dist",
        "build",
        ".next",
        ".turbo",
    }
)
_RUN_EXTS = {".py", ".js", ".mjs", ".ts"}
_CXX_EXTS = {".c", ".cc", ".cpp", ".cxx"}
_LOCAL_ENV_WHITELIST = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "PYTHONPATH", "NODE_PATH")
_GC_MAX_AGE_SEC = 7 * 24 * 3600
_READ_MAX = 50_000
_READ_MAX_CHAT_MAX = 120_000
_OUT_MAX = 12_000
_DOWNLOAD_MAX = 20 * 1024 * 1024
_ATTACH_MAX_BYTES = 45 * 1024 * 1024
_GREP_MAX_HITS = 40
_GREP_MAX_FILE = 2_000_000
_RUN_TIMEOUT_DEFAULT = 30
_RUN_TIMEOUT_MAX_NORMAL = 60
_RUN_TIMEOUT_MAX_CHAT_MAX = 300
_BASH_TIMEOUT_DEFAULT = 60
_BASH_TIMEOUT_MAX_NORMAL = 60
_BASH_TIMEOUT_MAX_CHAT_MAX = 300


def _workspace_uid(user_id: str | int) -> str:
    """Stable workspace folder name. Numeric ids prefer int() to drop path taint."""
    raw = str(user_id).strip()
    try:
        return str(int(raw))
    except ValueError:
        cleaned = re.sub(r"[^0-9A-Za-z_-]", "_", raw)
        cleaned = os.path.basename(cleaned)
        if not cleaned or cleaned in (".", "..") or not re.fullmatch(
            r"[0-9A-Za-z_-]+", cleaned
        ):
            return "anon"
        return cleaned


def workspace_root(user_id: str | int, *, data_dir: Path | None = None) -> Path:
    try:
        from config import workspace_dir as cfg_workspace_dir

        if data_dir is None and not env("TELEGRAM_BOT_WORKSPACE_DIR"):
            base = cfg_workspace_dir()
        else:
            base = Path(
                env("TELEGRAM_BOT_WORKSPACE_DIR")
                or str((data_dir or PROJECT_ROOT / "data") / "tmp" / "workspace")
            )
    except Exception:
        base = Path(
            env("TELEGRAM_BOT_WORKSPACE_DIR")
            or str((data_dir or PROJECT_ROOT / "data") / "tmp" / "workspace")
        )
    base_res = base.resolve()
    uid = _workspace_uid(user_id)
    base_s = str(base_res)
    # Normalize then prefix-check (CodeQL-recommended containment pattern).
    fullpath = os.path.normpath(os.path.join(base_s, uid))
    if fullpath != base_s and not fullpath.startswith(base_s + os.sep):
        raise ValueError("workspace path escapes base")
    return Path(fullpath)


def _sandbox_container_name() -> str:
    return (env("CODE_SANDBOX_CONTAINER") or "bot-code-sandbox").strip() or "bot-code-sandbox"


def _sandbox_compose_file() -> Path:
    return PROJECT_ROOT / "docker" / "sandbox" / "docker-compose.yml"


def _docker_bin() -> str | None:
    return shutil.which("docker")


def _sandbox_container_running() -> bool:
    docker = _docker_bin()
    if not docker:
        return False
    name = _sandbox_container_name()
    try:
        proc = subprocess.run(
            [docker, "inspect", "-f", "{{.State.Running}}", name],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and (proc.stdout or "").strip().lower() == "true"


def _ensure_sandbox_container() -> bool:
    if _sandbox_container_running():
        return True
    if not _docker_bin():
        return False
    auto = (env("CODE_SANDBOX_AUTO_START") or "1").strip().lower()
    if auto in ("0", "false", "no", "off"):
        return False
    compose = _sandbox_compose_file()
    if not compose.is_file():
        log.debug("sandbox compose missing: %s", compose)
        return False
    docker = _docker_bin()
    try:
        subprocess.run(
            [docker, "compose", "-f", str(compose), "up", "-d"],
            cwd=str(compose.parent),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("sandbox auto-start failed: %s", exc)
        return False
    return _sandbox_container_running()


def _sandbox_ready() -> bool:
    if _sandbox_container_running():
        return True
    return _ensure_sandbox_container()


def _sandbox_require() -> bool:
    raw = (env("CODE_SANDBOX_REQUIRE") or "").strip().lower()
    if raw:
        return raw not in ("0", "false", "no", "off")
    try:
        from domain.access import get_access_policy

        if get_access_policy().paywall_active():
            return True
    except Exception:
        pass
    edition = (env("BOT_EDITION") or "").strip().lower()
    return edition == "paywall"


def _sandbox_unavailable_error() -> str:
    log.info("workspace backend=denied")
    return "TOOL_ERROR sandbox unavailable"


def _container_workdir(user_id: str | int) -> str:
    return f"/workspace/{_workspace_uid(user_id)}"


def _sandbox_env_shell_prefix(user_id: str | int) -> str:
    wd = _container_workdir(user_id)
    return (
        f'export NODE_PATH="{wd}/node_modules${{NODE_PATH:+:$NODE_PATH}}"; '
        f'export PYTHONPATH="{wd}/.pylibs${{PYTHONPATH:+:$PYTHONPATH}}"; '
    )


def _local_env(user_id: str | int, *, data_dir: Path | None = None) -> dict[str, str]:
    root = ensure_workspace(user_id, data_dir=data_dir)
    merged: dict[str, str] = {}
    for key in _LOCAL_ENV_WHITELIST:
        val = os.environ.get(key)
        if val:
            merged[key] = val
    if "PATH" not in merged:
        merged["PATH"] = "/usr/bin:/bin"
    if "HOME" not in merged:
        merged["HOME"] = str(root)
    if "TMPDIR" not in merged:
        merged["TMPDIR"] = str(root / ".tmp")
        (root / ".tmp").mkdir(parents=True, exist_ok=True)
    pylibs = root / ".pylibs"
    node_modules = root / "node_modules"
    if pylibs.is_dir():
        merged["PYTHONPATH"] = str(pylibs) + (
            f":{merged['PYTHONPATH']}" if merged.get("PYTHONPATH") else ""
        )
    if node_modules.is_dir():
        merged["NODE_PATH"] = str(node_modules) + (
            f":{merged['NODE_PATH']}" if merged.get("NODE_PATH") else ""
        )
    venv_bin = root / ".venv" / "bin"
    if venv_bin.is_dir():
        merged["PATH"] = f"{venv_bin}{os.pathsep}{merged.get('PATH', '')}"
    return merged


def _path_inside_root(root: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _is_ignored_workspace_path(rel_parts: tuple[str, ...] | list[str]) -> bool:
    for part in rel_parts:
        if part in _IGNORED_WORKSPACE_DIRS:
            return True
    return False


def _rmtree_force(path: Path) -> None:
    def _onerror(func, p, _exc_info):  # noqa: ANN001
        try:
            Path(p).chmod(0o700)
            func(p)
        except OSError:
            pass

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onerror=_onerror)
    elif path.exists() or path.is_symlink():
        try:
            path.chmod(0o700)
        except OSError:
            pass
        path.unlink(missing_ok=True)


_DOTFILE_ALLOW = frozenset(
    {".gitignore", ".dockerignore", ".env.example", ".editorconfig", ".gitattributes"}
)


def _safe_nested_rel(
    raw: str,
    *,
    allowed_roots: tuple[str, ...] = ("scripts", "repos", "output", "downloads"),
) -> list[str]:
    """Return safe relative parts under allowed top-level dirs. Raises ValueError."""
    text = (raw or "").strip().replace("\\", "/").lstrip("/")
    while text.startswith("./"):
        text = text[2:]
    parts = [p for p in text.split("/") if p and p not in (".",)]
    if not parts or ".." in parts:
        raise ValueError("path escapes workspace")
    if parts[0] not in allowed_roots:
        raise ValueError(f"path must start with {'|'.join(allowed_roots)}")
    if ".git" in parts:
        raise ValueError("writing under .git is forbidden")
    for part in parts[:-1]:
        if part in _IGNORED_WORKSPACE_DIRS:
            raise ValueError(f"path under ignored dir: {part}")
    safe: list[str] = []
    for i, part in enumerate(parts):
        if i == len(parts) - 1:
            if part in _DOTFILE_ALLOW:
                safe.append(part)
                continue
            # Dockerfile / Makefile without extension
            if part in {"Dockerfile", "Makefile", "Procfile", "LICENSE", "README"}:
                safe.append(part)
                continue
            if part.startswith("."):
                raise ValueError("invalid filename")
            # allow known write exts; also allow no-ext config names already handled
            ext = Path(part).suffix.lower()
            if ext and ext not in _WRITE_EXTS:
                # .env.example ends with .example which is in _WRITE_EXTS
                raise ValueError(f"extension not allowed: {ext}")
            name = _safe_name(part, allowed_exts=None)
            safe.append(name)
        else:
            cleaned = re.sub(r"[^\w.\-]+", "_", part)[:64]
            if not cleaned or cleaned in {".", ".."}:
                raise ValueError("invalid path segment")
            safe.append(cleaned)
    return safe


def _iter_harvest_candidates(root: Path) -> list[Path]:
    """Deliverables under output/ (any depth) or directly in workspace root."""
    root_res = root.resolve()
    found: list[Path] = []
    output = root / "output"
    if output.is_dir():
        for path in output.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            ext = path.suffix.lower()
            if ext not in _HARVEST_EXTS and ext not in _HARVEST_OUTPUT_ONLY_EXTS:
                continue
            try:
                path.resolve().relative_to(root_res)
            except (OSError, ValueError):
                continue
            found.append(path)
    try:
        for path in root.iterdir():
            if path.is_symlink() or not path.is_file():
                continue
            if path.name == "index.json":
                continue
            if path.suffix.lower() not in _HARVEST_EXTS:
                continue
            try:
                path.resolve().relative_to(root_res)
            except (OSError, ValueError):
                continue
            found.append(path)
    except OSError:
        pass
    return found


def _mirror_deliverable_to_downloads(root: Path, src: Path) -> Path | None:
    dl = root / "downloads"
    try:
        dl.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    name = src.name
    dest = dl / name
    try:
        src_res = src.resolve()
        if dest.exists():
            try:
                if dest.resolve() == src_res:
                    return dest
            except OSError:
                pass
            try:
                if (
                    dest.is_file()
                    and src.is_file()
                    and dest.stat().st_size == src.stat().st_size
                    and dest.read_bytes() == src.read_bytes()
                ):
                    return dest
            except OSError:
                pass
            stem, ext = dest.stem, dest.suffix
            dest = dl / f"{stem}_{int(time.time())}{ext}"
        shutil.copy2(src, dest)
        return dest
    except OSError as exc:
        log.debug("harvest mirror failed %s -> downloads/: %s", src, exc)
        return None


def harvest_workspace_deliverables(
    root: Path,
    *,
    since_mtime_ns: int = 0,
    before: dict[str, int] | None = None,
) -> list[str]:
    """Copy fresh deliverables from output/ and workspace root into downloads/.

    Returns absolute paths under downloads/ suitable for media_attachments.
    """
    floor = max(0, int(since_mtime_ns or 0))
    mirrored: list[str] = []
    seen: set[str] = set()
    for path in _iter_harvest_candidates(root):
        try:
            st = path.stat()
            key = str(path.resolve())
            if before is not None:
                if before.get(key) == int(st.st_mtime_ns):
                    continue
            elif int(st.st_mtime_ns) < floor:
                continue
            if st.st_size <= 0 or st.st_size > _ATTACH_MAX_BYTES:
                continue
        except OSError:
            continue
        dest = _mirror_deliverable_to_downloads(root, path)
        if dest is None:
            continue
        dest_s = str(dest.resolve())
        if dest_s in seen:
            continue
        seen.add(dest_s)
        mirrored.append(dest_s)
    return mirrored


def _snapshot_downloads(root: Path) -> dict[str, int]:
    """mtime map of downloads/ plus harvest sources (for change detection)."""
    out: dict[str, int] = {}
    root_res = root.resolve()
    dl = root / "downloads"
    if dl.is_dir():
        for path in dl.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                resolved = path.resolve()
                resolved.relative_to(root_res)
                out[str(resolved)] = path.stat().st_mtime_ns
            except (OSError, ValueError):
                continue
    for path in _iter_harvest_candidates(root):
        try:
            resolved = path.resolve()
            resolved.relative_to(root_res)
            out[str(resolved)] = path.stat().st_mtime_ns
        except (OSError, ValueError):
            continue
    return out


def _changed_download_paths(root: Path, before: dict[str, int]) -> list[str]:
    harvest_workspace_deliverables(root, before=before)
    after = _snapshot_downloads(root)
    paths: list[str] = []
    root_res = root.resolve()
    dl_res = (root / "downloads").resolve()
    for path_str, mtime_ns in after.items():
        if before.get(path_str) == mtime_ns:
            continue
        try:
            p = Path(path_str)
            if p.is_symlink() or not _path_inside_root(root_res, p):
                continue
            # Only return paths under downloads/ (harvest sources are mirrored first).
            p.resolve().relative_to(dl_res)
            size = p.stat().st_size
        except (OSError, ValueError):
            continue
        if size <= 0 or size > _ATTACH_MAX_BYTES:
            continue
        paths.append(path_str)
    return paths


def list_fresh_downloads(
    root: Path,
    *,
    since_mtime_ns: int = 0,
) -> list[str]:
    """Absolute paths under downloads/ with mtime_ns >= since_mtime_ns.

    Also harvests fresh deliverables from output/ and workspace root into downloads/.
    """
    harvest_workspace_deliverables(root, since_mtime_ns=since_mtime_ns)
    dl = root / "downloads"
    if not dl.is_dir():
        return []
    out: list[str] = []
    root_res = root.resolve()
    floor = max(0, int(since_mtime_ns or 0))
    for path in dl.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            resolved = path.resolve()
            resolved.relative_to(root_res)
            st = path.stat()
            if int(st.st_mtime_ns) < floor:
                continue
            if st.st_size <= 0 or st.st_size > _ATTACH_MAX_BYTES:
                continue
        except (OSError, ValueError):
            continue
        out.append(str(resolved))
    out.sort(key=lambda p: Path(p).stat().st_mtime_ns if Path(p).is_file() else 0, reverse=True)
    return out


def _merge_media_attachments(
    result_json: str,
    paths: list[str],
    *,
    user_id: str | int | None = None,
    context_id: str = "",
    data_dir: Path | None = None,
) -> str:
    if not paths:
        return result_json
    try:
        data = json.loads(result_json)
    except json.JSONDecodeError:
        return result_json
    if not isinstance(data, dict):
        return result_json
    attach = list(paths)
    if user_id is not None and context_id:
        try:
            from infrastructure.workspace_session_files import promote_paths

            attach = promote_paths(user_id, context_id, paths, data_dir=data_dir)
        except Exception:  # noqa: BLE001
            attach = list(paths)
    existing = [str(p) for p in (data.get("media_attachments") or []) if str(p).strip()]
    for path in attach:
        if path not in existing:
            existing.append(path)
    data["media_attachments"] = existing
    return json.dumps(data, ensure_ascii=False)


def _docker_exec_bash(
    user_id: str | int,
    bash_body: str,
    *,
    timeout: int,
) -> subprocess.CompletedProcess[str] | None:
    docker = _docker_bin()
    if not docker:
        return None
    name = _sandbox_container_name()
    wd = _container_workdir(user_id)
    script = _sandbox_env_shell_prefix(user_id) + bash_body
    try:
        return subprocess.run(
            [docker, "exec", "-w", wd, name, "bash", "-lc", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise
    except OSError:
        return None


def _format_exec_result(
    proc: subprocess.CompletedProcess[str] | None,
    *,
    path: str = "",
    timeout: int | None = None,
    backend: str = "local",
) -> str:
    if proc is None:
        return json.dumps(
            {"ok": False, "error": "execution failed", "path": path, "backend": backend},
            ensure_ascii=False,
        )
    stdout = (proc.stdout or "")[:_OUT_MAX]
    stderr = (proc.stderr or "")[:_OUT_MAX]
    payload: dict = {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "path": path,
        "stdout": stdout,
        "stderr": stderr,
        "backend": backend,
        **({"timeout_sec": timeout} if timeout is not None else {}),
    }
    try:
        from infrastructure.jev_gates import jev_triage_exec_output

        triage = jev_triage_exec_output(stdout, stderr, int(proc.returncode or 0))
        if isinstance(triage, dict) and not triage.get("disabled"):
            payload["jev_triage"] = triage
            if triage.get("clean") is False:
                payload["ok"] = False
                payload["jev_flag"] = triage.get("failure_root_cause") or "logic_or_empty_output"
    except Exception:
        pass
    return json.dumps(payload, ensure_ascii=False)


def ensure_workspace(user_id: str | int, *, data_dir: Path | None = None) -> Path:
    root = workspace_root(user_id, data_dir=data_dir)
    root.mkdir(parents=True, exist_ok=True)
    for sub in _WORKSPACE_SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    # Host bot container often creates these as root; sandbox USER is uid 1000
    # (PermissionError on .serena without world-writable dirs).
    for path in (root, *(root / s for s in _WORKSPACE_SUBDIRS)):
        try:
            path.chmod(0o777)
        except OSError:
            pass
    _gc_old_files(root)
    return root


def wipe_user_workspace(
    user_id: str | int,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Remove all host workspace files for the user and best-effort clear sandbox mirror."""
    root = workspace_root(user_id, data_dir=data_dir)
    removed_entries = 0
    if root.is_dir():
        root_res = root.resolve()
        for child in list(root.iterdir()):
            try:
                child.resolve().relative_to(root_res)
            except ValueError:
                continue
            try:
                _rmtree_force(child)
                removed_entries += 1
            except OSError as exc:
                log.warning("wipe_user_workspace host unlink failed: %s", exc)
    ensure_workspace(user_id, data_dir=data_dir)

    sandbox_ok = False
    if _sandbox_container_running():
        docker = _docker_bin()
        name = _sandbox_container_name()
        wd = _container_workdir(user_id)
        if docker and name and wd.startswith("/workspace/"):
            subdirs = ", ".join(repr(s) for s in _WORKSPACE_SUBDIRS)
            script = (
                "import os, pathlib, shutil, signal, sys\n"
                f"wd = {wd!r}\n"
                "p = pathlib.Path(wd)\n"
                "# Kill leftover user processes rooted in this workspace.\n"
                "try:\n"
                "    for proc in pathlib.Path('/proc').iterdir():\n"
                "        if not proc.name.isdigit():\n"
                "            continue\n"
                "        pid = int(proc.name)\n"
                "        if pid <= 1 or pid == os.getpid():\n"
                "            continue\n"
                "        try:\n"
                "            cwd = (proc / 'cwd').resolve()\n"
                "            cmdline = (proc / 'cmdline').read_bytes().decode('utf-8', 'replace')\n"
                "        except OSError:\n"
                "            continue\n"
                "        hit = str(cwd).startswith(wd + '/') or cwd == p or wd in cmdline\n"
                "        if hit:\n"
                "            try:\n"
                "                os.kill(pid, signal.SIGKILL)\n"
                "            except OSError:\n"
                "                pass  # process may already be gone\n"
                "except Exception:\n"
                "    pass  # /proc walk is best-effort inside sandbox\n"
                "def _onerror(func, path, _info):\n"
                "    try:\n"
                "        os.chmod(path, 0o700)\n"
                "        func(path)\n"
                "    except OSError:\n"
                "        pass  # ignore stubborn paths after chmod\n"
                "if p.is_dir():\n"
                "    try:\n"
                "        for c in list(p.rglob('*')):\n"
                "            try:\n"
                "                if c.is_file() or c.is_symlink():\n"
                "                    c.chmod(0o700)\n"
                "                elif c.is_dir():\n"
                "                    c.chmod(0o700)\n"
                "            except OSError:\n"
                "                pass\n"
                "    except OSError:\n"
                "        pass\n"
                "    for c in list(p.iterdir()):\n"
                "        try:\n"
                "            if c.is_dir() and not c.is_symlink():\n"
                "                shutil.rmtree(c, onerror=_onerror)\n"
                "            else:\n"
                "                try:\n"
                "                    c.chmod(0o700)\n"
                "                except OSError:\n"
                "                    pass\n"
                "                c.unlink(missing_ok=True)\n"
                "        except OSError:\n"
                "            pass\n"
                f"for sub in ({subdirs},):\n"
                "    d = p / sub\n"
                "    d.mkdir(parents=True, exist_ok=True)\n"
                "    try:\n"
                "        d.chmod(0o777)\n"
                "    except OSError:\n"
                "        pass\n"
                "try:\n"
                "    p.chmod(0o777)\n"
                "except OSError:\n"
                "    pass\n"
                "print('ok')\n"
            )
            try:
                proc = subprocess.run(
                    [docker, "exec", name, "python3", "-c", script],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                sandbox_ok = proc.returncode == 0 and "ok" in (proc.stdout or "")
                if not sandbox_ok:
                    log.warning(
                        "wipe_user_workspace sandbox clear rc=%s err=%s",
                        proc.returncode,
                        (proc.stderr or "")[:300],
                    )
            except (OSError, subprocess.TimeoutExpired) as exc:
                log.warning("wipe_user_workspace sandbox clear failed: %s", exc)

    return {
        "ok": True,
        "removed_entries": removed_entries,
        "sandbox_cleared": sandbox_ok,
        "root": str(root),
    }


def _gc_old_files(root: Path) -> None:
    cutoff = time.time() - _GC_MAX_AGE_SEC
    root_res = root.resolve()
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file() or path.name == "index.json":
            continue
        try:
            if not _path_inside_root(root_res, path):
                continue
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def _safe_name(name: str, *, allowed_exts: set[str] | None = None) -> str:
    raw = (name or "").strip().replace("\\", "/")
    base = Path(raw).name
    if not base or base in {".", ".."} or base.startswith("."):
        raise ValueError("invalid filename")
    if "/" in base or "\\" in base:
        raise ValueError("invalid filename")
    if allowed_exts is not None:
        ext = Path(base).suffix.lower()
        if ext not in allowed_exts:
            raise ValueError(f"extension not allowed: {ext or '(none)'}")
    return base


def resolve_in_workspace(
    user_id: str | int,
    rel: str,
    *,
    data_dir: Path | None = None,
    must_exist: bool = False,
) -> Path:
    root = ensure_workspace(user_id, data_dir=data_dir)
    text = (rel or "").strip().replace("\\", "/")
    if not text or text.startswith("/") or ".." in Path(text).parts:
        raise ValueError("path escapes workspace")
    candidate = root / text
    if candidate.is_symlink():
        raise ValueError("symlinks are not allowed in workspace paths")
    target = candidate.resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("path escapes workspace") from exc
    if must_exist and not target.is_file():
        raise FileNotFoundError(f"not found: {text}")
    return target


def _rel_to_root(root: Path, path: Path) -> str:
    return str(path.resolve().relative_to(root)).replace("\\", "/")


def rebuild_index(user_id: str | int, *, data_dir: Path | None = None) -> list[dict[str, Any]]:
    root = ensure_workspace(user_id, data_dir=data_dir)
    root_res = root.resolve()
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file() or path.name == "index.json":
            continue
        try:
            if not _path_inside_root(root_res, path):
                continue
            rel = _rel_to_root(root, path)
            if _is_ignored_workspace_path(Path(rel).parts):
                continue
            st = path.stat()
        except (OSError, ValueError):
            continue
        if rel.startswith("scripts/"):
            source = "scripts"
        elif rel.startswith("downloads/"):
            source = "downloads"
        elif rel.startswith("inbox/"):
            source = "inbox"
        elif rel.startswith("output/"):
            source = "output"
        elif rel.startswith("repos/"):
            source = "repos"
        else:
            source = "other"
        entries.append(
            {
                "path": rel,
                "size": int(st.st_size),
                "mtime": int(st.st_mtime),
                "source": source,
            }
        )
    index_path = root / "index.json"
    index_path.write_text(
        json.dumps({"files": entries, "updated_at": int(time.time())}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return entries


def save_user_document(
    user_id: str | int,
    filename: str,
    data: bytes,
    *,
    data_dir: Path | None = None,
) -> Path:
    root = ensure_workspace(user_id, data_dir=data_dir)
    name = _safe_name(filename)
    dest = root / "inbox" / name
    if dest.exists():
        stem, ext = dest.stem, dest.suffix
        dest = root / "inbox" / f"{stem}_{int(time.time())}{ext}"
    dest.write_bytes(data)
    rebuild_index(user_id, data_dir=data_dir)
    return dest


def workspace_list(user_id: str | int, *, data_dir: Path | None = None) -> str:
    entries = rebuild_index(user_id, data_dir=data_dir)
    if not entries:
        return "(workspace empty — scripts/, downloads/, inbox/, output/, repos/)"
    lines = [f"{e['path']}\t{e['size']}B\tmtime={e['mtime']}\t{e['source']}" for e in entries]
    return "\n".join(lines)


def workspace_grep(
    user_id: str | int,
    query: str,
    *,
    path_glob: str = "*",
    data_dir: Path | None = None,
) -> str:
    q = (query or "").strip()
    if not q:
        return "TOOL_ERROR empty query"
    root = ensure_workspace(user_id, data_dir=data_dir)
    root_res = root.resolve()
    pattern = (path_glob or "*").strip() or "*"
    hits: list[str] = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file() or path.name == "index.json":
            continue
        try:
            if not _path_inside_root(root_res, path):
                continue
            rel = _rel_to_root(root, path)
            if _is_ignored_workspace_path(Path(rel).parts):
                continue
        except ValueError:
            continue
        if not fnmatch.fnmatch(rel, pattern) and not fnmatch.fnmatch(path.name, pattern):
            continue
        try:
            if path.stat().st_size > _GREP_MAX_FILE:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            if q.lower() in line.lower():
                hits.append(f"{rel}:{i}:{line.strip()[:200]}")
                if len(hits) >= _GREP_MAX_HITS:
                    return "\n".join(hits) + "\n…(truncated)"
    return "\n".join(hits) if hits else f"(no hits for {q!r})"


def _read_cap(*, chat_max: bool = False) -> int:
    raw = (env("WORKSPACE_READ_MAX_CHARS") or "").strip()
    if raw:
        try:
            return max(8_000, min(500_000, int(raw)))
        except ValueError:
            pass
    return _READ_MAX_CHAT_MAX if chat_max else _READ_MAX


def workspace_read(
    user_id: str | int,
    path: str,
    *,
    data_dir: Path | None = None,
    chat_max: bool = False,
) -> str:
    target = resolve_in_workspace(user_id, path, data_dir=data_dir, must_exist=True)
    data = target.read_bytes()
    text = data.decode("utf-8", errors="replace")
    cap = _read_cap(chat_max=chat_max)
    if len(text) > cap:
        return text[:cap] + "\n…(truncated)"
    return text


def _sandbox_write_bytes(user_id: str | int, container_rel: str, data: bytes) -> bool:
    """Write bytes under /workspace/<uid>/ via docker exec. Returns True on success."""
    if not _sandbox_ready():
        return False
    b64 = base64.b64encode(data).decode("ascii")
    # Chunk if huge — still one python process; b64 in env-less heredoc via stdin pipe.
    rel = container_rel.lstrip("/")
    script = (
        "import base64,sys\n"
        "from pathlib import Path\n"
        f"p=Path({rel!r})\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        "p.write_bytes(base64.b64decode(sys.stdin.buffer.read()))\n"
        "print(p.stat().st_size)\n"
    )
    docker = _docker_bin()
    if not docker:
        return False
    name = _sandbox_container_name()
    wd = _container_workdir(user_id)
    try:
        proc = subprocess.run(
            [
                docker,
                "exec",
                "-i",
                "-w",
                wd,
                name,
                "python3",
                "-c",
                script,
            ],
            input=b64.encode("ascii"),
            capture_output=True,
            timeout=60,
            check=False,
        )
        return proc.returncode == 0
    except Exception as exc:  # noqa: BLE001
        log.debug("sandbox write failed: %s", exc)
        return False


def _write_text_file(
    user_id: str | int,
    dest: Path,
    content: str,
    *,
    data_dir: Path | None = None,
) -> None:
    raw = (content or "").encode("utf-8")
    root = ensure_workspace(user_id, data_dir=data_dir)
    try:
        rel = str(dest.resolve().relative_to(root.resolve())).replace("\\", "/")
    except ValueError:
        rel = dest.name
    # Host path is source of truth (bind-mount for real deploys; tmp_path in tests).
    # CODE_SANDBOX_REQUIRE gates run/bash, not host text writes.
    # Mirror only if container already up — never auto-start docker from a text write.
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    if _sandbox_container_running():
        _sandbox_write_bytes(user_id, rel, raw)


def _normalize_workspace_rel(raw: str, user_id: str | int) -> str:
    """Strip ./ and /workspace/<uid>/ so output/downloads branches match."""
    path = (raw or "").strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = path.lstrip("/")
    uid = str(user_id).strip()
    for prefix in (
        f"workspace/{uid}/",
        f"workspace/{uid}",
    ):
        if path.startswith(prefix):
            path = path[len(prefix) :].lstrip("/")
            break
    # Absolute-looking leftover: .../output/x or .../downloads/x
    for marker in ("/output/", "/downloads/", "/scripts/"):
        idx = path.find(marker)
        if idx >= 0:
            path = path[idx + 1 :]  # drop leading slash via marker[1:]
            break
    return path


def workspace_write(
    user_id: str | int,
    filename: str,
    content: str,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
    append: bool = False,
) -> str:
    raw = _normalize_workspace_rel(filename, user_id)
    root = ensure_workspace(user_id, data_dir=data_dir)
    text = content or ""
    try:
        from infrastructure.code_autosave import workspace_write_oneshot_too_large

        oversized = workspace_write_oneshot_too_large(text, append=bool(append))
        if oversized:
            return oversized
    except Exception:
        pass
    # Coding seed must not hide as content.md
    if Path(raw).name.lower() == "content.md" or (
        Path(raw).suffix.lower() == ".md" and raw.startswith("scripts/")
    ):
        head = text.lstrip()[:80]
        codeish = head.startswith("#!") or head.startswith("import ") or head.startswith(
            "from "
        )
        if not codeish:
            try:
                from infrastructure.code_autosave import looks_like_code_data_blob

                codeish = looks_like_code_data_blob(text)
            except Exception:
                codeish = False
        if codeish:
            return (
                "TOOL_ERROR python/code must be scripts/<name>.py — "
                "not content.md (office draft path)"
            )
    if raw.startswith("downloads/"):
        ext = Path(raw).suffix.lower()
        if ext in _BINARY_DELIVER_EXTS:
            return (
                f"TOOL_ERROR cannot text-write binary {ext}; "
                "use office-docs + scripts/ + workspace_run "
                "(write real bytes under downloads/)"
            )
        try:
            safe_parts = _safe_nested_rel(raw, allowed_roots=("downloads",))
        except ValueError as exc:
            return f"TOOL_ERROR {exc}"
        dest = root.joinpath(*safe_parts)
        rel = "/".join(safe_parts)
        deliver = True
    elif raw.startswith("output/"):
        try:
            safe_parts = _safe_nested_rel(raw, allowed_roots=("output",))
        except ValueError as exc:
            return f"TOOL_ERROR {exc}"
        dest = root.joinpath(*safe_parts)
        rel = "/".join(safe_parts)
        deliver = True
    elif raw.startswith("repos/"):
        try:
            safe_parts = _safe_nested_rel(raw, allowed_roots=("repos",))
        except ValueError as exc:
            return f"TOOL_ERROR {exc}"
        if len(safe_parts) < 2:
            return "TOOL_ERROR repos/ path needs repos/<name>/file"
        dest = root.joinpath(*safe_parts)
        rel = "/".join(safe_parts)
        deliver = False
    elif raw.startswith("scripts/") and "/" in raw[len("scripts/") :]:
        try:
            safe_parts = _safe_nested_rel(raw, allowed_roots=("scripts",))
        except ValueError as exc:
            return f"TOOL_ERROR {exc}"
        dest = root.joinpath(*safe_parts)
        rel = "/".join(safe_parts)
        deliver = False
    else:
        name = _safe_name(Path(raw).name, allowed_exts=_WRITE_EXTS)
        dest = root / "scripts" / name
        rel = f"scripts/{name}"
        deliver = False
    if append and dest.is_file():
        try:
            prev = dest.read_text(encoding="utf-8")
            if prev:
                sep = "" if prev.endswith("\n") or not text else "\n"
                text = prev + sep + text
        except OSError:
            pass
    try:
        _write_text_file(user_id, dest, text, data_dir=data_dir)
    except RuntimeError as exc:
        return f"TOOL_ERROR {exc}"
    rebuild_index(user_id, data_dir=data_dir)
    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "bytes": dest.stat().st_size,
        "append": bool(append),
    }
    if context_id:
        try:
            from infrastructure.workspace_session_files import promote_workspace_file

            uri = promote_workspace_file(
                user_id, context_id, dest, data_dir=data_dir
            )
            if uri:
                payload["pg_uri"] = uri
        except Exception:  # noqa: BLE001
            pass
    if deliver:
        attach = payload.get("pg_uri") or str(dest.resolve())
        payload["media_attachments"] = [attach]
        payload["hint"] = "file will be sent to the user; optional workspace_send for explicit resend"
    elif Path(rel).suffix.lower() in {".csv", ".html", ".sql", ".json"}:
        payload["hint"] = (
            "NOT delivered to user (scripts/). Product files must be written to "
            "output/ by a script via workspace_run (or workspace_write downloads/|output/)."
        )
    return json.dumps(payload, ensure_ascii=False)


def workspace_state_patch(
    user_id: str | int,
    patch_json: str,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> str:
    raw = (patch_json or "").strip()
    if not raw:
        return json.dumps({"ok": False, "error": "empty patch"}, ensure_ascii=False)
    try:
        patch = json.loads(raw)
    except json.JSONDecodeError as exc:
        return json.dumps(
            {"ok": False, "error": f"invalid JSON: {exc}"},
            ensure_ascii=False,
        )
    if not isinstance(patch, dict):
        return json.dumps(
            {"ok": False, "error": "patch must be a JSON object"},
            ensure_ascii=False,
        )
    try:
        from infrastructure.workspace_session_files import patch_workspace_state

        info = patch_workspace_state(
            user_id, patch, data_dir=data_dir, context_id=context_id
        )
        return json.dumps(info, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return f"TOOL_ERROR workspace_state_patch: {exc}"


def workspace_edit(
    user_id: str | int,
    path: str,
    old_string: str,
    new_string: str,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> str:
    if old_string == "":
        raise ValueError("old_string must be non-empty")
    target = resolve_in_workspace(user_id, path, data_dir=data_dir, must_exist=True)
    text = target.read_text(encoding="utf-8")
    count = text.count(old_string)
    if count == 0:
        raise ValueError("old_string not found in file")
    if count > 1:
        raise ValueError(f"old_string matches {count} times; must be unique")
    updated = text.replace(old_string, new_string, 1)
    _write_text_file(user_id, target, updated, data_dir=data_dir)
    rebuild_index(user_id, data_dir=data_dir)
    rel = _rel_to_root(ensure_workspace(user_id, data_dir=data_dir), target)
    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "bytes": target.stat().st_size,
    }
    if context_id:
        try:
            from infrastructure.workspace_session_files import promote_workspace_file

            uri = promote_workspace_file(user_id, context_id, target, data_dir=data_dir)
            if uri:
                payload["pg_uri"] = uri
        except Exception:  # noqa: BLE001
            pass
    return json.dumps(payload, ensure_ascii=False)


def _python_bin(user_id: str | int, *, data_dir: Path | None = None) -> str:
    root = ensure_workspace(user_id, data_dir=data_dir)
    venv_py = root / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return str(venv_py)
    cand = PROJECT_ROOT / ".venv" / "bin" / "python"
    if cand.is_file():
        return str(cand)
    return os.environ.get("PYTHON", "python3")


def _node_bin() -> str:
    return shutil.which("node") or "node"


def _clip_run_timeout(timeout_sec: int, *, chat_max: bool = False) -> int:
    cap = _RUN_TIMEOUT_MAX_CHAT_MAX if chat_max else _RUN_TIMEOUT_MAX_NORMAL
    return max(5, min(int(timeout_sec or _RUN_TIMEOUT_DEFAULT), cap))


def _clip_bash_timeout(timeout_sec: int, *, chat_max: bool = False) -> int:
    cap = _BASH_TIMEOUT_MAX_CHAT_MAX if chat_max else _BASH_TIMEOUT_MAX_NORMAL
    return max(5, min(int(timeout_sec or _BASH_TIMEOUT_DEFAULT), cap))


def _cxx_compiler(ext: str) -> str:
    return "gcc" if ext == ".c" else "g++"


def _cxx_compile_and_run_cmd(src: str, out_bin: str, *, ext: str) -> str:
    cc = _cxx_compiler(ext)
    std = "-std=c11" if ext == ".c" else "-std=c++17"
    return (
        f"{cc} -O2 {std} -o {shlex.quote(out_bin)} {shlex.quote(src)} "
        f"&& {shlex.quote(out_bin)}"
    )


def _run_script_local(
    user_id: str | int,
    target: Path,
    root: Path,
    *,
    timeout: int,
    data_dir: Path | None = None,
    argv: str = "",
) -> str:
    ext = target.suffix.lower()
    rel = _rel_to_root(root, target)
    env_local = _local_env(user_id, data_dir=data_dir)
    extra_parts = shlex.split(argv) if argv else []
    if ext == ".py":
        cmd = [_python_bin(user_id, data_dir=data_dir), str(target), *extra_parts]
    elif ext == ".sh":
        cmd = ["bash", str(target), *extra_parts]
    elif ext in _CXX_EXTS:
        cc = _cxx_compiler(ext)
        if not shutil.which(cc):
            return json.dumps(
                {
                    "ok": False,
                    "error": f"{cc} not found on PATH (install g++/gcc or use Docker sandbox)",
                    "path": rel,
                    "backend": "local",
                },
                ensure_ascii=False,
            )
        build_dir = root / ".build"
        build_dir.mkdir(parents=True, exist_ok=True)
        out_bin = build_dir / f"{target.stem}_{os.getpid()}"
        std = "-std=c11" if ext == ".c" else "-std=c++17"
        extra = (" " + " ".join(shlex.quote(p) for p in extra_parts)) if extra_parts else ""
        shell = (
            f"{cc} -O2 {std} -o {shlex.quote(str(out_bin))} {shlex.quote(str(target))} "
            f"&& {shlex.quote(str(out_bin))}{extra}"
        )
        try:
            proc = subprocess.run(
                ["bash", "-lc", shell],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=env_local,
            )
        except subprocess.TimeoutExpired:
            return json.dumps(
                {"ok": False, "error": f"timeout after {timeout}s", "path": rel, "backend": "local"},
                ensure_ascii=False,
            )
        finally:
            try:
                out_bin.unlink(missing_ok=True)
            except OSError:
                pass
        return _format_exec_result(proc, path=rel, timeout=timeout, backend="local")
    else:
        node = _node_bin()
        if not shutil.which(node) and node == "node":
            return "TOOL_ERROR node not found on PATH"
        cmd = [node, str(target), *extra_parts]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env_local,
        )
    except subprocess.TimeoutExpired:
        return json.dumps(
            {"ok": False, "error": f"timeout after {timeout}s", "path": rel, "backend": "local"},
            ensure_ascii=False,
        )
    return _format_exec_result(proc, path=rel, timeout=timeout, backend="local")


def _run_script_sandbox(
    user_id: str | int,
    rel_path: str,
    *,
    timeout: int,
    ext: str,
    argv: str = "",
) -> str:
    wd = _container_workdir(user_id)
    container_script = f"{wd}/{rel_path}"
    extra = f" {argv}" if argv else ""
    if ext == ".py":
        runner = (
            f'if [ -x "{wd}/.venv/bin/python" ]; then '
            f'"{wd}/.venv/bin/python" {shlex.quote(container_script)}{extra}; '
            f"else python3 {shlex.quote(container_script)}{extra}; fi"
        )
    elif ext == ".sh":
        runner = f"bash {shlex.quote(container_script)}{extra}"
    elif ext in _CXX_EXTS:
        out_bin = f"{wd}/.build/{Path(rel_path).stem}_$$"
        # Compile once; run binary with argv (compile cmd has no argv).
        runner = (
            f'mkdir -p "{wd}/.build" && '
            f"{_cxx_compiler(ext)} -O2 "
            f"{'-std=c11' if ext == '.c' else '-std=c++17'} "
            f"-o {shlex.quote(out_bin)} {shlex.quote(container_script)} && "
            f"{shlex.quote(out_bin)}{extra}; "
            f"ec=$?; rm -f {shlex.quote(out_bin)}; exit $ec"
        )
    else:
        runner = f"node {shlex.quote(container_script)}{extra}"
    try:
        proc = _docker_exec_bash(user_id, runner, timeout=timeout)
    except subprocess.TimeoutExpired:
        return json.dumps(
            {
                "ok": False,
                "error": f"timeout after {timeout}s",
                "path": rel_path,
                "backend": "docker",
            },
            ensure_ascii=False,
        )
    if proc is None:
        return json.dumps(
            {"ok": False, "error": "docker exec failed", "path": rel_path, "backend": "docker"},
            ensure_ascii=False,
        )
    return _format_exec_result(proc, path=rel_path, timeout=timeout, backend="docker")


def _safe_cli_args(args: str) -> str:
    raw = (args or "").strip()
    if not raw:
        return ""
    try:
        parts = shlex.split(raw)
    except ValueError as exc:
        raise ValueError(f"invalid argv: {exc}") from exc
    if len(parts) > 32:
        raise ValueError("too many argv tokens (max 32)")
    for p in parts:
        if len(p) > 512:
            raise ValueError("argv token too long")
    return " ".join(shlex.quote(p) for p in parts)


def workspace_run(
    user_id: str | int,
    path: str,
    *,
    timeout_sec: int = _RUN_TIMEOUT_DEFAULT,
    data_dir: Path | None = None,
    chat_max: bool = False,
    args: str = "",
    context_id: str = "",
) -> str:
    target = resolve_in_workspace(user_id, path, data_dir=data_dir, must_exist=True)
    root = ensure_workspace(user_id, data_dir=data_dir)
    try:
        target.relative_to(root / "scripts")
    except ValueError as exc:
        raise ValueError("run only allowed for scripts/*") from exc
    ext = target.suffix.lower()
    if ext == ".md":
        raise ValueError(
            "cannot workspace_run .md — save code as scripts/<name>.py and run that"
        )
    if ext not in _RUN_EXTS and ext != ".sh" and ext not in _CXX_EXTS:
        raise ValueError("only .py / .js / .mjs / .ts / .sh / .c / .cc / .cpp / .cxx")
    timeout = _clip_run_timeout(timeout_sec, chat_max=chat_max)
    rel = _rel_to_root(root, target)
    argv_q = _safe_cli_args(args)

    before = _snapshot_downloads(root)
    merge_kw = {
        "user_id": user_id,
        "context_id": context_id,
        "data_dir": data_dir,
    }
    if _sandbox_ready():
        log.info("workspace backend=docker path=%s", rel)
        result = _run_script_sandbox(
            user_id, rel, timeout=timeout, ext=ext, argv=argv_q
        )
        return _merge_media_attachments(
            result, _changed_download_paths(root, before), **merge_kw
        )
    if _sandbox_require():
        return _sandbox_unavailable_error()
    log.info("workspace backend=local path=%s", rel)
    result = _run_script_local(
        user_id, target, root, timeout=timeout, data_dir=data_dir, argv=argv_q
    )
    return _merge_media_attachments(
        result, _changed_download_paths(root, before), **merge_kw
    )


def workspace_bash(
    user_id: str | int,
    command: str,
    *,
    timeout_sec: int = _BASH_TIMEOUT_DEFAULT,
    data_dir: Path | None = None,
    chat_max: bool = False,
    context_id: str = "",
) -> str:
    cmd = (command or "").strip()
    if not cmd:
        return "TOOL_ERROR empty command"
    timeout = _clip_bash_timeout(timeout_sec, chat_max=chat_max)
    root = ensure_workspace(user_id, data_dir=data_dir)
    before = _snapshot_downloads(root)
    merge_kw = {
        "user_id": user_id,
        "context_id": context_id,
        "data_dir": data_dir,
    }

    if _sandbox_ready():
        log.info("workspace backend=docker")
        body = cmd
        try:
            proc = _docker_exec_bash(user_id, body, timeout=timeout)
        except subprocess.TimeoutExpired:
            return json.dumps(
                {"ok": False, "error": f"timeout after {timeout}s", "backend": "docker"},
                ensure_ascii=False,
            )
        if proc is None:
            return json.dumps(
                {"ok": False, "error": "docker exec failed", "backend": "docker"},
                ensure_ascii=False,
            )
        result = _format_exec_result(proc, path="", timeout=timeout, backend="docker")
        return _merge_media_attachments(
            result, _changed_download_paths(root, before), **merge_kw
        )

    if _sandbox_require():
        return _sandbox_unavailable_error()

    log.info("workspace backend=local")
    env_local = _local_env(user_id, data_dir=data_dir)
    try:
        proc = subprocess.run(
            ["bash", "-lc", cmd],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env=env_local,
        )
    except subprocess.TimeoutExpired:
        return json.dumps(
            {"ok": False, "error": f"timeout after {timeout}s", "backend": "local"},
            ensure_ascii=False,
        )
    result = _format_exec_result(proc, path="", timeout=timeout, backend="local")
    return _merge_media_attachments(
        result, _changed_download_paths(root, before), **merge_kw
    )


def _parse_packages(packages: str) -> list[str]:
    raw = (packages or "").strip()
    if not raw:
        return []
    parts = re.split(r"[\s,]+", raw)
    return [p for p in parts if p]


def workspace_install(
    user_id: str | int,
    packages: str,
    *,
    manager: str = "pip",
    data_dir: Path | None = None,
    chat_max: bool = False,
) -> str:
    del chat_max
    pkgs = _parse_packages(packages)
    if not pkgs:
        return "TOOL_ERROR empty packages"
    mgr = (manager or "pip").strip().lower()
    if mgr not in ("pip", "npm"):
        return "TOOL_ERROR manager must be pip or npm"
    quoted = " ".join(shlex.quote(p) for p in pkgs)

    if _sandbox_ready():
        log.info("workspace backend=docker action=install")
        wd = _container_workdir(user_id)
        if mgr == "pip":
            body = (
                f'mkdir -p "{wd}/.pylibs" && '
                f'if [ ! -x "{wd}/.venv/bin/pip" ]; then python3 -m venv "{wd}/.venv"; fi && '
                f'"{wd}/.venv/bin/pip" install --no-cache-dir {quoted} && '
                f'"{wd}/.venv/bin/pip" install --no-cache-dir --target "{wd}/.pylibs" {quoted}'
            )
        else:
            body = f'mkdir -p "{wd}/node_modules" && npm install --prefix "{wd}" --no-audit --no-fund {quoted}'
        try:
            proc = _docker_exec_bash(user_id, body, timeout=180)
        except subprocess.TimeoutExpired:
            return json.dumps({"ok": False, "error": "timeout", "backend": "docker"}, ensure_ascii=False)
        if proc is None:
            return json.dumps({"ok": False, "error": "docker exec failed", "backend": "docker"}, ensure_ascii=False)
        return _format_exec_result(proc, backend="docker")

    if _sandbox_require():
        return _sandbox_unavailable_error()

    log.info("workspace backend=local action=install")
    root = ensure_workspace(user_id, data_dir=data_dir)
    env_local = _local_env(user_id, data_dir=data_dir)
    if mgr == "pip":
        py = _python_bin(user_id, data_dir=data_dir)
        venv_dir = root / ".venv"
        if not (venv_dir / "bin" / "pip").is_file():
            subprocess.run([py, "-m", "venv", str(venv_dir)], check=False, capture_output=True)
        pip_path = venv_dir / "bin" / "pip"
        pip_inv = shlex.quote(str(pip_path)) if pip_path.is_file() else f"{shlex.quote(py)} -m pip"
        pylibs = shlex.quote(str(root / ".pylibs"))
        local_cmd = (
            f"mkdir -p {pylibs} && "
            f"{pip_inv} install --no-cache-dir {quoted} && "
            f"{pip_inv} install --no-cache-dir --target {pylibs} {quoted}"
        )
    else:
        local_cmd = f"npm install --prefix {shlex.quote(str(root))} --no-audit --no-fund {quoted}"
    try:
        proc = subprocess.run(
            ["bash", "-lc", local_cmd],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
            env=env_local,
        )
    except subprocess.TimeoutExpired:
        return json.dumps({"ok": False, "error": "timeout", "backend": "local"}, ensure_ascii=False)
    return _format_exec_result(proc, backend="local")


def workspace_download(
    user_id: str | int,
    url: str,
    filename: str = "",
    *,
    data_dir: Path | None = None,
) -> str:
    try:
        from infrastructure.tools_external import validate_public_http_url

        raw_url = validate_public_http_url(url)
    except ValueError as exc:
        return f"TOOL_ERROR {exc}"
    parsed = urllib.parse.urlparse(raw_url)
    root = ensure_workspace(user_id, data_dir=data_dir)
    if filename.strip():
        name = _safe_name(filename.strip())
    else:
        name = _safe_name(Path(parsed.path).name or f"download_{int(time.time())}")
    dest = root / "downloads" / name
    req = urllib.request.Request(
        raw_url,
        headers={"User-Agent": "telegram-agent-bot-workspace/1.0"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            chunks: list[bytes] = []
            total = 0
            while True:
                block = resp.read(64 * 1024)
                if not block:
                    break
                total += len(block)
                if total > _DOWNLOAD_MAX:
                    return "TOOL_ERROR download exceeds 20MB"
                chunks.append(block)
    except Exception as exc:  # noqa: BLE001
        return f"TOOL_ERROR download: {type(exc).__name__}: {exc}"
    dest.write_bytes(b"".join(chunks))
    rebuild_index(user_id, data_dir=data_dir)
    return json.dumps(
        {
            "ok": True,
            "path": f"downloads/{name}",
            "bytes": dest.stat().st_size,
            "url": raw_url,
        },
        ensure_ascii=False,
    )


def workspace_send(
    user_id: str | int,
    path: str,
    *,
    data_dir: Path | None = None,
    context_id: str = "",
) -> str:
    target = resolve_in_workspace(user_id, path, data_dir=data_dir, must_exist=True)
    root = ensure_workspace(user_id, data_dir=data_dir)
    rel = _rel_to_root(root, target)
    attach = str(target)
    if context_id:
        try:
            from infrastructure.workspace_session_files import promote_workspace_file

            uri = promote_workspace_file(
                user_id, context_id, target, data_dir=data_dir
            )
            if uri:
                attach = uri
        except Exception:  # noqa: BLE001
            pass
    return _pack_tool_result(
        f"Sending {rel} ({target.stat().st_size} bytes)",
        media_attachments=[attach],
    )


def build_workspace_tools(
    user_id: str | int,
    *,
    data_dir: Path | None = None,
    chat_max: bool = False,
    context_id: str = "",
) -> list:
    uid = user_id
    ddir = data_dir
    max_mode = chat_max
    ctx = (context_id or "").strip()

    @tool("workspace_list")
    def workspace_list_() -> str:
        """List files in your scratch workspace (scripts/, downloads/, inbox/)."""
        try:
            return workspace_list(uid, data_dir=ddir)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_list: {exc}"

    @tool("workspace_grep")
    def workspace_grep_(query: str, path_glob: str = "*") -> str:
        """Search text inside workspace files. path_glob e.g. scripts/*.py or *."""
        try:
            return workspace_grep(uid, query, path_glob=path_glob, data_dir=ddir)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_grep: {exc}"

    @tool("workspace_read")
    def workspace_read_(path: str) -> str:
        """Read a text file from workspace (e.g. scripts/foo.py). Not for .pdf/.xlsx/.docx — use office-docs + jupyter_exec."""
        try:
            return workspace_read(uid, path, data_dir=ddir, chat_max=max_mode)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_read: {exc}"

    @tool("workspace_write")
    def workspace_write_(filename: str, content: str, append: bool = False) -> str:
        """Write text file. downloads/name.ext for user deliverables (auto-sent).
        scripts/name.ext for code/drafts/JSON. For CSV/ETL: create SHORT skeleton first
        (≤1.5k), then append=true chunks (one table/function per call). Never put
        multi-CSV generators into one call — JSON will break. Rejects .pdf/.docx/.xlsx
        — use office-docs + workspace_run."""
        try:
            return workspace_write(
                uid,
                filename,
                content,
                data_dir=ddir,
                context_id=ctx,
                append=bool(append),
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_write: {exc}"

    @tool("workspace_state_patch")
    def workspace_state_patch_(patch_json: str) -> str:
        """Deep-merge a JSON object into scripts/state.json (scratchpad for facts/ads/data).
        Use instead of holding large structured data in chat memory. Dual-synced to Postgres when available.
        patch_json: JSON object string, e.g. {"era":{"4C":{"m3h":97}}}."""
        try:
            return workspace_state_patch(
                uid, patch_json, data_dir=ddir, context_id=ctx
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_state_patch: {exc}"

    @tool("workspace_edit")
    def workspace_edit_(path: str, old_string: str, new_string: str) -> str:
        """Patch a workspace file (unique old_string→new_string). Follow sandbox-coding / office-docs as relevant."""
        try:
            return workspace_edit(
                uid, path, old_string, new_string, data_dir=ddir, context_id=ctx
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_edit: {exc}"

    @tool("workspace_run")
    def workspace_run_(
        path: str,
        argv: str = "",
        timeout_sec: int = _RUN_TIMEOUT_DEFAULT,
    ) -> str:
        """Run scripts/*.py|.js|.ts|.mjs|.sh|.c|.cpp in Docker sandbox (C/C++ via g++/gcc).
        Follow skill sandbox-coding: exit_code 0 + FAIL in stdout = still failure; iterate until PASS.
        argv: optional CLI args string (shell-split, max 32 tokens)."""
        try:
            return workspace_run(
                uid,
                path,
                timeout_sec=timeout_sec,
                data_dir=ddir,
                chat_max=max_mode,
                args=argv,
                context_id=ctx,
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_run: {exc}"

    @tool("workspace_bash")
    def workspace_bash_(command: str, timeout_sec: int = _BASH_TIMEOUT_DEFAULT) -> str:
        """Run a shell command in the per-user workspace (Docker sandbox preferred)."""
        try:
            return workspace_bash(
                uid,
                command,
                timeout_sec=timeout_sec,
                data_dir=ddir,
                chat_max=max_mode,
                context_id=ctx,
            )
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_bash: {exc}"

    @tool("workspace_install")
    def workspace_install_(packages: str, manager: str = "pip") -> str:
        """Install pip/npm into workspace. Office: openpyxl python-docx pypdf (skill office-docs)."""
        try:
            return workspace_install(uid, packages, manager=manager, data_dir=ddir, chat_max=max_mode)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_install: {exc}"

    @tool("workspace_download")
    def workspace_download_(url: str, filename: str = "") -> str:
        """Download http(s) URL into downloads/. Optional filename."""
        try:
            return workspace_download(uid, url, filename=filename, data_dir=ddir)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_download: {exc}"

    @tool("workspace_send")
    def workspace_send_(path: str) -> str:
        """Send a workspace file to the user in Telegram (downloads/ after office-docs / scripts)."""
        try:
            return workspace_send(uid, path, data_dir=ddir, context_id=ctx)
        except Exception as exc:  # noqa: BLE001
            return f"TOOL_ERROR workspace_send: {exc}"

    tools = [
        workspace_list_,
        workspace_grep_,
        workspace_read_,
        workspace_write_,
        workspace_state_patch_,
        workspace_edit_,
        workspace_run_,
        workspace_download_,
        workspace_send_,
    ]
    if max_mode:
        tools.extend([workspace_bash_, workspace_install_])
    return tools