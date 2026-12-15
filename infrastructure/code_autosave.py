from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

SEED_REL = "scripts/etl_seed.py"
# Hard refuse for tool-arg blobs (JSON overflow on local Qwen). Not a micro-task cap.
TOOL_ARG_HARD_CAP = 16_000
PREFERRED_FILE_CHARS = 8_000
# Local tool-JSON often dies ~4k into a quoted docstring dump — refuse oneshots earlier.
WRITE_ONESHOT_SOFT_CAP = 3_500
_JUPYTER_SOFT_CAP = 8_000
TOOL_ARG_GUIDANCE = (
    f"CSV/data chunks ≤1.5k (skeleton→append); one code module ≤~{PREFERRED_FILE_CHARS // 1000}k "
    f"(hard max ~{TOOL_ARG_HARD_CAP // 1000}k); never multi-table dumps in one tool-arg"
)
# Local tool-JSON parsers die ~2–3k into a giant string — teach skeleton→append.
SKELETON_APPEND_RULE = (
    "SANDBOX WRITE RULE (mandatory for CSV/ETL/multi-file): "
    "1) workspace_write / s.fs.create_text_file a SHORT skeleton "
    "(shebang + imports + empty lists OR CSV header only, ≤1.5k). "
    "2) Then workspace_write(..., append=true) OR s.edit to add the next chunk "
    "(one table / one function / ≤1.5k). "
    "3) Never put 6 CSVs + full transform into ONE tool-arg — the JSON tool call "
    "will break and nothing lands on disk. "
    "4) After files exist: workspace_run the script; put finals in downloads/ or output/."
)

_CODE_MARKERS = (
    "import pandas",
    "import duckdb",
    "pd.read_csv",
    "customers =",
    "order_items =",
    "\"\"\"customer_id",
    "def transform",
    "os.makedirs",
)


def looks_like_code_data_blob(text: str) -> bool:
    raw = (text or "").strip()
    if len(raw) < 200:
        return False
    hits = sum(1 for m in _CODE_MARKERS if m in raw)
    if hits >= 2:
        return True
    if "import " in raw and raw.count("\\n") + raw.count("\n") > 25 and len(raw) > 800:
        return True
    return False


def extract_code_blob(blob: str) -> str:
    raw = blob or ""
    if not raw.strip():
        return ""

    m = re.search(r"last read:\s*'\"([\s\S]+)", raw, flags=re.IGNORECASE)
    if m:
        body = m.group(1)
        body = body.replace("\\n", "\n").replace('\\"', '"').replace("\\t", "\t")
        body = re.split(r"'\s*$", body)[0].strip()
        # Truncated tool-JSON often yields a partial script; keep any substantial remnant.
        if body and (
            looks_like_code_data_blob(body)
            or len(body) > 80
            or "import " in body
            or "def " in body
        ):
            return body

    m = re.search(
        r'"code"\s*:\s*"((?:\\.|[^"\\])*)',
        raw,
    )
    if m:
        try:
            import json

            body = json.loads(f'"{m.group(1)}"')
        except Exception:
            body = m.group(1).replace("\\n", "\n").replace('\\"', '"')
        if looks_like_code_data_blob(str(body)) or len(str(body)) > 600:
            return str(body).strip()

    m = re.search(
        r"<parameter\s*=\s*code\s*>\s*([\s\S]+?)(?:</parameter>|$)",
        raw,
        flags=re.IGNORECASE,
    )
    if m:
        body = m.group(1).strip()
        if looks_like_code_data_blob(body) or len(body) > 600:
            return body

    if looks_like_code_data_blob(raw):
        cleaned = re.sub(r"</?tool_call\s*>", "", raw, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"<function=[^>]+>|<parameter\s*=\s*[^>]+>|</parameter>|</function>",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        return cleaned.strip()
    return ""


def salvage_code_blob_to_script(
    user_id: str | int,
    *blobs: str,
    data_dir: Path | None = None,
    rel: str = SEED_REL,
) -> dict[str, Any] | None:
    body = ""
    for blob in blobs:
        body = extract_code_blob(str(blob or ""))
        if body:
            break
    if not body or len(body) < 80:
        return None
    try:
        from infrastructure.tools_workspace import ensure_workspace, rebuild_index

        root = ensure_workspace(user_id, data_dir=data_dir)
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
        try:
            rebuild_index(user_id, data_dir=data_dir)
        except Exception:
            pass
        log.info("[code_autosave] salvaged %s chars -> %s", len(body), rel)
        return {
            "ok": True,
            "path": rel,
            "chars": len(body),
            "bytes": dest.stat().st_size,
        }
    except Exception as exc:  # noqa: BLE001
        log.warning("[code_autosave] salvage failed: %s", exc)
        return None


def code_overflow_nudge(saved: dict[str, Any] | None) -> str:
    path = str((saved or {}).get("path") or SEED_REL)
    return (
        "[Harness] Tool-arg JSON BROKE — giant one-shot dump. "
        f"Partial body salvaged to `{path}` (may be truncated). "
        f"{SKELETON_APPEND_RULE} "
        f"NOW: workspace_read('{path}'); then ONLY workspace_write(..., append=true) "
        f"or workspace_edit — NEVER resend the full file in one tool-arg. "
        "Next: finish missing functions in ≤1.5k chunks; write CSV/PNG under output/; "
        "workspace_run / jupyter_exec only to produce output/ files; "
        "plan_update_ with evidence under output/|downloads/. "
        "Do NOT retry the same giant tool-arg."
    )


def workspace_write_oneshot_too_large(content: str, *, append: bool = False) -> str | None:
    if append:
        return None
    n = len(content or "")
    if n <= WRITE_ONESHOT_SOFT_CAP:
        return None
    return (
        f"TOOL_ERROR workspace_write: oneshot too large ({n} chars). "
        f"Max oneshot ~{WRITE_ONESHOT_SOFT_CAP}. "
        f"{SKELETON_APPEND_RULE} "
        "Use append=true or workspace_edit for the next chunk."
    )


def jupyter_code_too_large(code: str) -> str | None:
    raw = code or ""
    if len(raw) <= _JUPYTER_SOFT_CAP and not (
        looks_like_code_data_blob(raw) and len(raw) > 4000
    ):
        return None
    return (
        "TOOL_ERROR jupyter_exec: code too large / embedded multi-table CSV. "
        "Write files via serena_repl (s.fs.create_text_file) or workspace_write "
        f"({TOOL_ARG_GUIDANCE}) into scripts/, then workspace_run. "
        f"Cap ≈{_JUPYTER_SOFT_CAP} chars for jupyter_exec."
    )
