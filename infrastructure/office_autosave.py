from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CONTENT_REL = "scripts/content.md"
BUILD_REL = "scripts/build_doc.py"
OUT_REL = "downloads/referat.docx"

# Soft: oversized doc bodies get autosaved to content.md (not a micro-edit force).
TOOL_CONTENT_SOFT_CAP = 12_000

_DEFAULT_BUILD = '''\
from pathlib import Path
from docx import Document
from docx.shared import Pt

SRC = Path("scripts/content.md")
OUT = Path("downloads/referat.docx")

text = SRC.read_text(encoding="utf-8") if SRC.is_file() else ""
doc = Document()
style = doc.styles["Normal"]
style.font.name = "Times New Roman"
style.font.size = Pt(12)

buf_table: list[list[str]] = []


def flush_table() -> None:
    global buf_table
    if len(buf_table) < 2:
        buf_table = []
        return
    rows = [r for r in buf_table if not all(set(c) <= set("-: ") for c in r)]
    if not rows:
        buf_table = []
        return
    table = doc.add_table(rows=1, cols=len(rows[0]))
    table.style = "Table Grid"
    for j, cell in enumerate(rows[0]):
        table.rows[0].cells[j].paragraphs[0].add_run(cell).bold = True
    for row in rows[1:]:
        cells = table.add_row().cells
        for j, cell in enumerate(row):
            if j < len(cells):
                cells[j].paragraphs[0].add_run(cell)
    buf_table = []


for raw in text.splitlines():
    line = raw.rstrip()
    if line.startswith("|"):
        cells = [c.strip() for c in line.strip("|").split("|")]
        buf_table.append(cells)
        continue
    if buf_table:
        flush_table()
    if not line.strip():
        continue
    if line.startswith("# "):
        doc.add_heading(line[2:].strip(), level=0)
    elif line.startswith("## "):
        doc.add_heading(line[3:].strip(), level=1)
    elif line.startswith("### "):
        doc.add_heading(line[4:].strip(), level=2)
    elif line.startswith("- "):
        doc.add_paragraph(line[2:].strip(), style="List Bullet")
    else:
        doc.add_paragraph(line)

if buf_table:
    flush_table()

OUT.parent.mkdir(parents=True, exist_ok=True)
doc.save(str(OUT))
print("PASS wrote " + str(OUT))
'''


def _looks_like_code_not_document(text: str) -> bool:
    raw = (text or "").strip()
    if not raw:
        return False
    try:
        from infrastructure.code_autosave import looks_like_code_data_blob

        if looks_like_code_data_blob(raw):
            return True
    except Exception:
        pass
    head = raw.lstrip()[:240]
    if head.startswith("#!") or head.startswith("import ") or head.startswith("from "):
        return True
    if "def " in raw[:1200] and ("os.makedirs" in raw or "csv" in raw.lower()):
        return True
    return False


def looks_like_document_body(text: str) -> bool:
    raw = (text or "").strip()
    if len(raw) < 500:
        return False
    # Python/ETL dumps must NOT become scripts/content.md.
    if _looks_like_code_not_document(raw):
        return False
    head = raw[:800]
    if head.lstrip().startswith("#") and "import " not in head:
        return True
    markers = (
        "РЕФЕРАТ",
        "ВВЕДЕНИЕ",
        "Заключение",
        "## ",
        "from docx import",
        "Document()",
    )
    hits = sum(1 for m in markers if m in raw)
    if hits >= 2:
        return True
    if len(raw) > 2500 and (raw.count("\n") + raw.count("\\n")) > 35:
        if _looks_like_code_not_document(raw):
            return False
        return True
    return False


def extract_overflow_document_body(blob: str) -> str:
    """Pull essay/docx-script body out of broken tool-JSON / XML / exception text."""
    raw = blob or ""
    if not raw.strip():
        return ""

    m = re.search(r"last read:\s*'\"([\s\S]+)", raw, flags=re.IGNORECASE)
    if m:
        body = m.group(1)
        body = body.replace("\\n", "\n").replace('\\"', '"')
        body = re.split(r"'\s*$", body)[0].strip()
        if _looks_like_code_not_document(body):
            return ""
        if looks_like_document_body(body) or (
            len(body) > 800 and not _looks_like_code_not_document(body)
        ):
            return body

    m = re.search(
        r"<parameter\s*=\s*content\s*>\s*([\s\S]+?)(?:</parameter>|$)",
        raw,
        flags=re.IGNORECASE,
    )
    if m:
        body = m.group(1).strip()
        if _looks_like_code_not_document(body):
            return ""
        if looks_like_document_body(body) or (
            len(body) > 800 and not _looks_like_code_not_document(body)
        ):
            return body

    m = re.search(r'"content"\s*:\s*"((?:\\.|[^"\\])*)', raw)
    if m:
        try:
            body = json.loads(f'"{m.group(1)}"')
        except json.JSONDecodeError:
            body = m.group(1).replace("\\n", "\n").replace('\\"', '"')
        body_s = str(body).strip()
        if _looks_like_code_not_document(body_s):
            return ""
        if looks_like_document_body(body_s) or (
            len(body_s) > 800 and not _looks_like_code_not_document(body_s)
        ):
            return body_s

    if looks_like_document_body(raw):
        cleaned = re.sub(r"</?tool_call\s*>", "", raw, flags=re.IGNORECASE)
        cleaned = re.sub(
            r"<function=[^>]+>|<parameter\s*=\s*[^>]+>|</parameter>|</function>",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        return cleaned.strip()

    return ""


def _local_write(
    user_id: str | int,
    rel: str,
    text: str,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Direct FS write — bypass sandbox (harness emergency path must not depend on Docker)."""
    from infrastructure.tools_workspace import ensure_workspace

    root = ensure_workspace(user_id, data_dir=data_dir)
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = (text or "").encode("utf-8")
    dest.write_bytes(raw)
    try:
        from infrastructure.tools_workspace import rebuild_index

        rebuild_index(user_id, data_dir=data_dir)
    except Exception:
        pass
    return {"ok": True, "path": rel, "bytes": len(raw)}


def ensure_default_build_script(
    user_id: str | int,
    *,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    return _local_write(user_id, BUILD_REL, _DEFAULT_BUILD, data_dir=data_dir)


def autosave_document_body(
    user_id: str | int,
    body: str,
    *,
    data_dir: Path | None = None,
    append: bool = False,
    ensure_builder: bool = True,
    context_id: str = "",
) -> dict[str, Any]:
    """Write essay/draft body to scripts/content.md (harness-side, no LLM JSON)."""
    from infrastructure.tools_workspace import ensure_workspace

    text = (body or "").strip()
    if not text:
        return {"ok": False, "error": "empty body"}

    root = ensure_workspace(user_id, data_dir=data_dir)
    dest = root / CONTENT_REL
    if append and dest.is_file():
        try:
            prev = dest.read_text(encoding="utf-8")
            if prev.strip():
                text = prev.rstrip() + "\n\n" + text
        except Exception:
            pass

    payload = _local_write(user_id, CONTENT_REL, text, data_dir=data_dir)

    build_info: dict[str, Any] | None = None
    if ensure_builder:
        try:
            build_path = root / BUILD_REL
            existing = ""
            if build_path.is_file():
                existing = build_path.read_text(encoding="utf-8")
            if (
                not existing
                or "content.md" not in existing
                or len(existing) > 8000
            ):
                build_info = ensure_default_build_script(user_id, data_dir=data_dir)
            else:
                build_info = {"ok": True, "path": BUILD_REL, "kept": True}
        except Exception as exc:  # noqa: BLE001
            log.warning("ensure build_doc failed: %s", exc)
            build_info = {"ok": False, "error": str(exc)[:200]}

    pg_uri = None
    ctx = (context_id or "").strip()
    if ctx and payload.get("ok"):
        try:
            from infrastructure.workspace_session_files import promote_workspace_file

            pg_uri = promote_workspace_file(
                user_id, ctx, dest, data_dir=data_dir, role="work"
            )
        except Exception:
            pass

    return {
        "ok": bool(payload.get("ok")),
        "path": CONTENT_REL,
        "bytes": int(payload.get("bytes") or len(text.encode("utf-8"))),
        "chars": len(text),
        "build": build_info,
        "out": OUT_REL if ensure_builder else "",
        "mode": "office" if ensure_builder else "draft",
        "draft_text": text if not ensure_builder else "",
        "pg_uri": pg_uri,
    }


def draft_summary_ru(info: dict[str, Any] | None) -> str:
    """Neutral Russian summary for autosaved office/draft artifacts."""
    if not info or not info.get("ok"):
        return "Черновик сохранён."
    built = str(info.get("built_path") or "").strip()
    path = str(info.get("path") or CONTENT_REL)
    name = Path(built).name if built else Path(path).name
    title = ""
    draft = str(info.get("draft_text") or "")
    if not draft and path:
        # best-effort: first markdown heading already in chars metadata only
        pass
    for line in draft.splitlines()[:12]:
        s = line.strip()
        if s.startswith("#"):
            title = s.lstrip("#").strip()[:80]
            break
    if built:
        if title:
            return f"Готово: документ «{title}». Файл: `{name}`."
        return f"Готово: документ сохранён. Файл: `{name}`."
    if title:
        return f"Черновик «{title}» сохранён (`{path}`)."
    chars = int(info.get("chars") or 0)
    return f"Черновик сохранён в `{path}` ({chars} символов)."


def repair_nudge_after_autosave(info: dict[str, Any]) -> str:
    chars = int(info.get("chars") or 0)
    path = str(info.get("path") or CONTENT_REL)
    build = BUILD_REL
    out = str(info.get("out") or OUT_REL)
    built = info.get("built_path") or ""
    mode = str(info.get("mode") or ("office" if info.get("out") else "draft"))
    if built:
        return (
            f"[Harness] AUTO-SAVED ({chars} chars) → `{path}` and BUILT `{built}`. "
            f"Do NOT rewrite the essay. Reply to the user in Russian: 2–4 sentences + filename only."
        )
    if mode != "office":
        return (
            f"[Harness] AUTO-SAVED draft ({chars} chars) → `{path}`. "
            f"Do NOT call workspace_write with the full text again. "
            f"Deliver the product to the user in chat now "
            f"(workspace_read('{path}') if you need the text)."
        )
    return (
        f"[Harness] AUTO-SAVED document body ({chars} chars) → `{path}`. "
        f"Builder ready: `{build}` → `{out}`. "
        f"Do NOT rewrite the essay / do NOT call workspace_write with the full text again. "
        f"ONLY: workspace_run('{build}') then 2–4 sentence Russian summary + filename for the user."
    )


def autosave_and_build_docx(
    user_id: str | int,
    body: str,
    *,
    data_dir: Path | None = None,
    chat_max: bool = False,
    context_id: str = "",
) -> dict[str, Any]:
    """Autosave markdown body and run default builder — no LLM tool JSON involved."""
    from infrastructure.tools_workspace import workspace_run

    info = autosave_document_body(
        user_id,
        body,
        data_dir=data_dir,
        ensure_builder=True,
        context_id=context_id,
    )
    if not info.get("ok"):
        return info
    try:
        raw = workspace_run(
            user_id,
            BUILD_REL,
            data_dir=data_dir,
            chat_max=chat_max,
            timeout_sec=120,
        )
        try:
            run_payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            run_payload = {"ok": False, "raw": str(raw)[:500]}
        info["run"] = run_payload
        media = list(run_payload.get("media_attachments") or [])
        if media:
            info["built_path"] = media[0]
            info["media_attachments"] = media
        elif run_payload.get("ok") or "PASS" in str(run_payload.get("stdout") or ""):
            info["built_path"] = OUT_REL
            info["media_attachments"] = [OUT_REL]
        else:
            info["build_error"] = str(run_payload.get("stderr") or run_payload.get("raw") or "")[:400]
    except Exception as exc:  # noqa: BLE001
        log.warning("autosave build failed: %s", exc)
        info["build_error"] = str(exc)[:400]
    info["mode"] = "office"
    return info


def try_autosave_from_blobs(
    user_id: str | int,
    *blobs: str,
    data_dir: Path | None = None,
    chat_max: bool = False,
    build: bool = True,
    context_id: str = "",
) -> dict[str, Any] | None:
    body = ""
    for blob in blobs:
        body = extract_overflow_document_body(str(blob or ""))
        if body and len(body) >= 400:
            break
    if not body or len(body) < 400:
        return None
    if _looks_like_code_not_document(body):
        log.info("[office_autosave] skip: body looks like code/ETL, not a document")
        return None
    if build:
        return autosave_and_build_docx(
            user_id,
            body,
            data_dir=data_dir,
            chat_max=chat_max,
            context_id=context_id,
        )
    return autosave_document_body(
        user_id,
        body,
        data_dir=data_dir,
        ensure_builder=False,
        context_id=context_id,
    )


def maybe_rewrite_oversized_workspace_tool_calls(
    msg: Any,
    *,
    user_id: str | int,
    data_dir: Path | None = None,
    build: bool = True,
    context_id: str = "",
) -> tuple[Any, dict[str, Any] | None]:
    """If native/XML tool_calls dump a huge body, autosave and drop that call."""
    calls = list(getattr(msg, "tool_calls", None) or [])
    if not calls:
        return msg, None
    new_calls: list[dict[str, Any]] = []
    saved: dict[str, Any] | None = None
    for call in calls:
        if not isinstance(call, dict):
            new_calls.append(call)
            continue
        name = str(call.get("name") or "")
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        content = str((args or {}).get("content") or "")
        fname = str((args or {}).get("filename") or (args or {}).get("path") or "")
        is_write = "workspace_write" in name
        body = content.replace("\\n", "\n")
        if is_write and body and _looks_like_code_not_document(body):
            try:
                from infrastructure.code_autosave import salvage_code_blob_to_script

                code_info = salvage_code_blob_to_script(
                    user_id, body, data_dir=data_dir
                )
                if code_info and code_info.get("ok"):
                    saved = {
                        "ok": True,
                        "path": code_info.get("path"),
                        "chars": code_info.get("chars"),
                        "mode": "code",
                        "draft_text": "",
                    }
                    log.info(
                        "[harness] routed oversized code workspace_write -> %s chars=%s",
                        code_info.get("path"),
                        code_info.get("chars"),
                    )
                    continue
            except Exception as exc:  # noqa: BLE001
                log.debug("code route from workspace_write failed: %s", exc)
        too_big = len(content) > TOOL_CONTENT_SOFT_CAP
        doc_like = looks_like_document_body(content) or looks_like_document_body(body)
        if is_write and (too_big or (doc_like and len(content) > 1200)):
            info = autosave_document_body(
                user_id,
                body,
                data_dir=data_dir,
                ensure_builder=bool(build),
                context_id=context_id,
            )
            if info.get("ok"):
                saved = info
                log.info(
                    "[harness] autosaved oversized workspace_write chars=%s path=%s mode=%s",
                    info.get("chars"),
                    fname or CONTENT_REL,
                    info.get("mode"),
                )
                continue
        new_calls.append(call)
    if saved is None:
        return msg, None
    updater = getattr(msg, "model_copy", None)
    if callable(updater):
        return updater(update={"tool_calls": new_calls}), saved
    try:
        msg.tool_calls = new_calls
    except Exception:
        pass
    return msg, saved
