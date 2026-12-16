from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_PREVIEW_MAX = 4000
_OFFICE_EXTS = {".pdf", ".docx", ".xlsx"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_TEXT_EXTS = {
    ".md",
    ".txt",
    ".csv",
    ".py",
    ".js",
    ".ts",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".html",
    ".css",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".rs",
    ".go",
    ".sh",
    ".sql",
}

_OFFICE_TASK_RE = re.compile(
    r"(?i)\b("
    r"\.?docx|\.?xlsx|\.?pdf|excel|\bword\b|"
    r"реферат|отчет|отчёт|доклад|"
    r"файл[\-\s]?отч[её]т\w*|документ|"
    r"таблиц\w*|презентац\w*"
    r")\b"
)

_EXPLICIT_OFFICE_FILE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:docx|xlsx|pdf)\b|"
    r"\.docx|\.xlsx|\.pdf|"
    r"\bword\b|"
    r"реферат|"
    r"файл[\-\s]?отч[её]т\w*|"
    r"презентац\w*|"
    r"(?:сделай|нужен|нужна|создай|сгенерируй|выгрузи|сохрани)\s+"
    r"(?:в\s+)?(?:word|excel|docx|xlsx|pdf)\b|"
    r"(?:word|excel)\s+документ\w*"
    r")"
)

_CODE_DATA_NEGATE_RE = re.compile(
    r"(?i)\b("
    r"sql|etl|postgres|postgresql|clickhouse|duckdb|"
    r"dim_\w*|fact_\w*|streamlit|dbt|airflow|"
    r"sandbox|пайплайн|pipeline|скрипт\w*|код\w*|"
    r"jupyter|dataframe|staging|marts?|"
    r"data\s+platform|enterprise\s+data|"
    r"plotly|dashboard\.html|transform\.py|transactions\.csv|"
    r"analytics\.csv|data_quality|csv|pandas|pytest|"
    r"визуализац\w*|график\w*|тест\w*"
    r")\b"
)

_FILE_ARTIFACT_RE = re.compile(
    r"(?i)(?:"
    # dirs: no trailing \b after / (broke «положи в output/»)
    r"(?:downloads|output)/|"
    r"\.(?:csv|sql|html|json|py|js|ts|md|xlsx|docx|pdf)\b|"
    r"dashboard\.html|"
    r"артефакт\w*|витрин\w*|выгруз\w*|прикрепи|вложен\w*|"
    r"файл\w*\s+в\s+(?:downloads|output)|"
    r"положи\s+в\s+(?:downloads|output)|"
    r"(?:файл\w*|выгруз\w*|положи|пришли|выдай|создай|сгенерируй|скинь|прикреп\w*)"
    r".{0,40}\b(?:csv|sql|html|json|py|js|ts)\b|"
    r"\b(?:csv|sql|html|json)\b.{0,40}"
    r"(?:файл\w*|выгруз\w*|положи|пришли|выдай|создай|сгенерируй)"
    r")"
)
_DASHBOARD_ARTIFACT_RE = re.compile(
    r"(?i)\b(?:дашборд\w*|dashboard|визуализ\w*|plotly)\b"
)
_LANG_FILE_CUE_RE = re.compile(
    r"(?i)\b(?:"
    r"python|javascript|typescript|\.py\b|\.js\b|\.ts\b|fastapi|"
    r"скрипт\w*|pytest|sandbox|pipeline|пайплайн|etl|sql|jupyter"
    r")\b"
)

_OFFICE_NEGATE_RE = re.compile(
    r"(?i)(?:"
    r"не\s+надо\s+(?:docx|xlsx|pdf|word|excel|файл\w*|документ\w*)|"
    r"без\s+(?:docx|xlsx|pdf|word|excel)|"
    r"не\s+(?:в\s+)?файл\w*|"
    r"просто\s+(?:в\s+)?чат|"
    r"чисто\s+сводк|"
    r"только\s+(?:текст|сводк|в\s+чат)|"
    r"ответь\s+в\s+чат"
    r")"
)

_HARNESS_BLOCK_RE = re.compile(
    r"(?is)\[(?:cot_continue|Harness|Deliverable\s+Gate|JEV\s+Plan\s+Gate|"
    r"Sandbox\s+Gate|planner|clarify|CODING\s+TASK|MEDIA\s+TASK|"
    r"JUPYTER\s+TASK|COMPLEX\s+CODING\s*->\s*QWEN4-CODER|"
    r"GIT\s+REPO\s*->\s*CLONE\s+SCOUT\s+THEN\s+CODE)\][^\[]*"
)

_GIT_REPO_TASK_RE = re.compile(
    r"(?i)(?:"
    r"github\.com/|gitlab\.com/|bitbucket\.org/|git@"
    r"|git\s+clone|fork\s+(?:repo|репо)|склониру|клониру"
    r"|pull\s+request|merge\s+request|\bpr\b|\bmr\b"
    r"|repos/[A-Za-z0-9_.-]+"
    r"|открой\s+pr|сделай\s+pr|создай\s+pr|форк"
    r")"
)

_CONDITIONAL_PATCH_FALLBACK_RE = re.compile(
    r"(?is)(?:если|if).{0,120}(?:невозможн|fail|403|нет\s+прав|no\s+write|не\s+удаст)"
    r".{0,120}downloads/[^\s\"']+\.(?:patch|diff)"
)

_REPO_SOURCE_PATH_RE = re.compile(
    r"(?i)\b(?:[A-Za-z0-9_./-]+?\.(?:py|ts|tsx|js|jsx|go|rs|java|kt|rb|php))\b"
)

_PR_OR_FORK_URL_RE = re.compile(
    r"(?i)https?://(?:github|gitlab)\.com/[^\s\"']+/(?:pull|merge_requests)/\d+"
    r"|https?://github\.com/[^/\s]+/[^/\s]+(?:\.git)?"
)

_PR_URL_STRICT_RE = re.compile(
    r"(?i)https?://(?:github|gitlab)\.com/[^\s\"']+/(?:pull|merge_requests)/\d+"
)

_PR_REQUEST_RE = re.compile(
    r"(?i)(?:"
    r"(?:открой|создай|сделай|open|create)\s+(?:a\s+)?(?:pr|mr|pull\s+request|merge\s+request)"
    r"|gh\s+pr\s+create"
    r"|pull\s+request|merge\s+request"
    r"|pr\s+в\s+(?:ветк|test|main|develop)"
    r"|в\s+ветку\s+test.{0,40}pr"
    r")"
)

_PATCH_PATH_RE = re.compile(
    r"(?i)(?:downloads|output)/[^\s\"']+\.(?:patch|diff)\b"
)


def strip_harness_task_noise(task: str) -> str:
    raw = re.sub(_HARNESS_BLOCK_RE, " ", task or "")
    return re.sub(r"\s+", " ", raw).strip()


def git_repo_deliverable_intent(task: str) -> bool:
    """True when the user asked for clone/fork/PR work in a git repo."""
    cleaned = strip_harness_task_noise(task or "")
    if not cleaned:
        return False
    return bool(_GIT_REPO_TASK_RE.search(cleaned))


def git_task_requires_pr(task: str) -> bool:
    """True when the brief asks to open a PR/MR (not just clone/patch)."""
    cleaned = strip_harness_task_noise(task or "")
    if not cleaned:
        return False
    return bool(_PR_REQUEST_RE.search(cleaned))


def office_intent(task: str) -> bool:
    cleaned = strip_harness_task_noise(task or "")
    if not cleaned:
        return False
    if _OFFICE_NEGATE_RE.search(cleaned):
        return False
    if not _OFFICE_TASK_RE.search(cleaned):
        return False
    # SQL/ETL/data-platform briefs often mention Excel/tables/отчёт without wanting Word/Excel files.
    if _CODE_DATA_NEGATE_RE.search(cleaned) and not _EXPLICIT_OFFICE_FILE_RE.search(cleaned):
        return False
    return True


def file_artifact_intent(task: str) -> bool:
    """True when the user asked for real files (CSV/SQL/HTML/PY/…) not chat-only.

    Git clone/fork/PR briefs that mention repo paths (*.py) or a conditional
    downloads/*.patch fallback must NOT force downloads/|output/ artifacts.
    """
    cleaned = strip_harness_task_noise(task or "")
    if not cleaned:
        return False
    if git_repo_deliverable_intent(cleaned):
        cleaned = _CONDITIONAL_PATCH_FALLBACK_RE.sub(" ", cleaned)
        cleaned = _REPO_SOURCE_PATH_RE.sub(" ", cleaned)
        cleaned = re.sub(r"(?i)\brepos/[^\s\"']+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned:
            return False
    if _FILE_ARTIFACT_RE.search(cleaned):
        return True
    if _DASHBOARD_ARTIFACT_RE.search(cleaned) and _LANG_FILE_CUE_RE.search(cleaned):
        return True
    return False


def git_task_has_valid_outcome(
    *,
    answer: str,
    media_paths: list[str] | None = None,
    previews: list[dict[str, Any]] | None = None,
    workspace: Path | None = None,
    task: str = "",
    require_pr: bool | None = None,
) -> bool:
    """Accept PR URL; for non-PR briefs also patch or repos/<name> work.

    When the user asked to open a PR/MR, only a github/gitlab pull URL counts.
    downloads/*.patch alone is not a full success (hard-fail fallback only).
    """
    text = (answer or "").strip()
    need_pr = bool(require_pr) if require_pr is not None else git_task_requires_pr(task)
    if need_pr:
        return bool(_PR_URL_STRICT_RE.search(text))
    if _PR_OR_FORK_URL_RE.search(text) or _PATCH_PATH_RE.search(text):
        return True
    paths = [str(p).strip() for p in (media_paths or []) if str(p).strip()]
    for p in paths:
        low = p.lower().replace("\\", "/")
        if low.endswith((".patch", ".diff")) and (
            "downloads/" in low or "output/" in low or low.startswith("downloads")
        ):
            return True
    for prev in previews or []:
        if not isinstance(prev, dict):
            continue
        ext = str(prev.get("ext") or "").lower()
        name = str(prev.get("name") or "").lower()
        if ext in {".patch", ".diff"} and prev.get("exists"):
            return True
        if name.endswith((".patch", ".diff")) and prev.get("exists"):
            return True
    if workspace is not None:
        repos = workspace / "repos"
        if repos.is_dir():
            for child in repos.iterdir():
                if child.is_dir() and (
                    (child / ".git").exists() or any(child.rglob("*.py"))
                ):
                    return True
    return False


def _truncate(text: str, limit: int = _PREVIEW_MAX) -> str:
    raw = (text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1].rstrip() + "…"


def resolve_media_path(path: str, *, workspace: Path | None = None) -> Path | None:
    raw = (path or "").strip()
    if not raw or raw.startswith("pg://"):
        return None
    p = Path(raw)
    if p.is_file():
        return p.resolve()
    if workspace is not None:
        rel = raw[2:] if raw.startswith("./") else raw
        cand = (workspace / rel).resolve()
        try:
            cand.relative_to(workspace.resolve())
        except ValueError:
            return None
        if cand.is_file():
            return cand
        if not Path(rel).is_absolute():
            alt = (workspace / "downloads" / Path(rel).name).resolve()
            try:
                alt.relative_to(workspace.resolve())
            except ValueError:
                return None
            if alt.is_file():
                return alt
    return None


def _preview_docx(path: Path) -> str:
    from docx import Document

    doc = Document(str(path))
    parts: list[str] = []
    for p in doc.paragraphs:
        t = (p.text or "").strip()
        if t:
            parts.append(t)
        if sum(len(x) for x in parts) > _PREVIEW_MAX:
            break
    return _truncate("\n".join(parts))


def _preview_xlsx(path: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True, data_only=True)
    try:
        ws = wb.active
        rows: list[str] = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= 40:
                break
            cells = ["" if c is None else str(c) for c in row[:12]]
            if any(cells):
                rows.append("\t".join(cells))
        return _truncate("\n".join(rows))
    finally:
        wb.close()


def _preview_pdf(path: Path) -> str:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    parts: list[str] = []
    for page in reader.pages[:6]:
        try:
            t = page.extract_text() or ""
        except Exception:
            t = ""
        if t.strip():
            parts.append(t.strip())
        if sum(len(x) for x in parts) > _PREVIEW_MAX:
            break
    return _truncate("\n\n".join(parts))


def _preview_text(path: Path) -> str:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"(read error: {exc})"
    return _truncate(raw)


def _what_i_see_from_trace(trace: list[dict[str, Any]] | None, path: str) -> str:
    name = Path(path).name.lower()
    for step in reversed(trace or []):
        if not isinstance(step, dict):
            continue
        blob = str(step.get("result") or "")
        if "what_i_see" not in blob:
            continue
        if name and name not in blob.lower() and path not in blob:
            # still accept last vision if path not echoed
            pass
        m = re.search(r'"what_i_see"\s*:\s*"((?:\\.|[^"\\])*)"', blob)
        if m:
            try:
                return _truncate(json.loads(f'"{m.group(1)}"'))
            except Exception:
                return _truncate(m.group(1))
        m2 = re.search(r"what_i_see[\"']?\s*[:=]\s*[\"'](.{20,800})", blob, re.I | re.S)
        if m2:
            return _truncate(m2.group(1))
    return ""


def preview_one(
    path: str,
    *,
    workspace: Path | None = None,
    trace: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw = str(path or "").strip()
    # Generated images live as pg://media/<id> — not on the workspace disk.
    if raw.startswith("pg://media/"):
        mid = raw[len("pg://media/") :].strip()
        info: dict[str, Any] = {
            "path": raw,
            "resolved": raw,
            "name": f"{mid[:12] or 'media'}.png",
            "ext": ".png",
            "exists": False,
            "size_bytes": 0,
            "preview": "",
            "error": "",
        }
        try:
            from infrastructure.postgres_db import load_media_blob

            blob = load_media_blob(raw, user_id=None, is_admin=True)
            if not blob:
                info["error"] = "missing"
                return info
            data = blob.get("data") or b""
            name = str(blob.get("filename") or info["name"])
            info["name"] = name
            info["ext"] = Path(name).suffix.lower() or ".png"
            info["exists"] = bool(data)
            info["size_bytes"] = len(data)
            if info["size_bytes"] <= 0:
                info["error"] = "empty"
                return info
            if info["ext"] in _IMAGE_EXTS:
                seen = _what_i_see_from_trace(trace, raw)
                info["preview"] = seen or f"(image {name}, {info['size_bytes']} bytes)"
            else:
                info["preview"] = f"(pg media {name}, {info['size_bytes']} bytes)"
            return info
        except Exception as exc:  # noqa: BLE001
            info["error"] = f"pg: {exc}"
            return info

    resolved = resolve_media_path(path, workspace=workspace)
    info = {
        "path": path,
        "resolved": str(resolved) if resolved else "",
        "name": Path(path).name,
        "ext": Path(path).suffix.lower(),
        "exists": bool(resolved and resolved.is_file()),
        "size_bytes": 0,
        "preview": "",
        "error": "",
    }
    if not resolved:
        info["error"] = "missing"
        return info
    try:
        info["size_bytes"] = int(resolved.stat().st_size)
    except OSError as exc:
        info["error"] = f"stat: {exc}"
        return info
    if info["size_bytes"] <= 0:
        info["error"] = "empty"
        return info
    ext = info["ext"]
    try:
        if ext == ".docx":
            info["preview"] = _preview_docx(resolved)
        elif ext == ".xlsx":
            info["preview"] = _preview_xlsx(resolved)
        elif ext == ".pdf":
            info["preview"] = _preview_pdf(resolved)
        elif ext in _TEXT_EXTS:
            info["preview"] = _preview_text(resolved)
        elif ext in _IMAGE_EXTS:
            seen = _what_i_see_from_trace(trace, path)
            info["preview"] = seen or f"(image {info['name']}, {info['size_bytes']} bytes)"
        else:
            info["preview"] = f"(binary {ext or 'unknown'}, {info['size_bytes']} bytes)"
    except Exception as exc:  # noqa: BLE001
        log.debug("preview failed path=%s: %s", path, exc)
        info["error"] = f"preview: {exc}"
        info["preview"] = ""
    return info


def preview_media_list(
    paths: list[str],
    *,
    workspace: Path | None = None,
    trace: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in paths or []:
        p = str(raw or "").strip()
        if not p:
            continue
        out.append(preview_one(p, workspace=workspace, trace=trace))
        if len(out) >= 12:
            break
    return out


def format_previews_for_jev(previews: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for i, p in enumerate(previews[:8]):
        lines.append(
            f"[{i}] name={p.get('name')} ext={p.get('ext')} "
            f"exists={p.get('exists')} size={p.get('size_bytes')} err={p.get('error') or '-'}"
        )
        prev = str(p.get("preview") or "").strip()
        if prev:
            lines.append(prev[:1500])
    return "\n".join(lines) if lines else "(no files)"


def heuristic_deliverable_check(
    *,
    task: str,
    answer: str,
    media_paths: list[str],
    previews: list[dict[str, Any]] | None = None,
    workspace: Path | None = None,
) -> dict[str, Any]:
    """Deterministic pre-send checks. ok=False → must repair/block."""
    text = (answer or "").strip()
    task_s = (task or "").strip()
    paths = [str(p).strip() for p in (media_paths or []) if str(p).strip()]
    previews = list(previews or [])
    reasons: list[str] = []
    git_task = git_repo_deliverable_intent(task_s)

    try:
        from infrastructure.agent_harness import (
            looks_like_tool_intention_monologue,
            looks_like_tool_json_overflow,
            looks_like_xml_tool_dump,
        )
    except Exception:  # noqa: BLE001
        looks_like_tool_intention_monologue = lambda _t: False  # noqa: E731
        looks_like_tool_json_overflow = lambda _t: False  # noqa: E731
        looks_like_xml_tool_dump = lambda _t: False  # noqa: E731

    if not text or len(text) < 8:
        reasons.append("empty_or_tiny_answer")
    if looks_like_xml_tool_dump(text):
        reasons.append("xml_tool_dump")
    if looks_like_tool_json_overflow(text):
        reasons.append("tool_json_overflow")
    if looks_like_tool_intention_monologue(text):
        reasons.append("tool_intention_monologue")

    try:
        from infrastructure.agent_harness import _strip_meta_test_report

        stripped = _strip_meta_test_report(text)
        if text and len(stripped) < max(40, len(text) // 5) and (
            "pass" in text.lower() or "vision-qa" in text.lower() or "тест" in text.lower()
        ):
            reasons.append("meta_report_only")
    except Exception:
        pass

    want_office = office_intent(task_s)
    office_ok = [
        p
        for p in previews
        if p.get("exists")
        and int(p.get("size_bytes") or 0) > 0
        and str(p.get("ext") or "").lower() in _OFFICE_EXTS
        and not p.get("error")
    ]
    any_ok = [
        p
        for p in previews
        if p.get("exists") and int(p.get("size_bytes") or 0) > 0 and not p.get("error")
    ]
    broken_office = [
        p
        for p in previews
        if str(p.get("ext") or "").lower() in _OFFICE_EXTS
        and (not p.get("exists") or int(p.get("size_bytes") or 0) <= 0 or p.get("error"))
    ]

    if want_office and not office_ok and not any(
        Path(p).suffix.lower() in _OFFICE_EXTS for p in paths
    ):
        reasons.append("office_intent_no_file")
    if want_office and paths and not office_ok and broken_office:
        reasons.append("office_file_broken")
    if want_office and not paths and len(text) > 900:
        reasons.append("office_wall_of_text_no_file")
    if office_ok and len(text) > 1200:
        reasons.append("chat_essay_despite_file")

    want_files = file_artifact_intent(task_s) and not want_office
    need_pr = git_task and git_task_requires_pr(task_s)
    git_ok = False
    if git_task and not want_files:
        git_ok = git_task_has_valid_outcome(
            answer=text,
            media_paths=paths,
            previews=previews,
            workspace=workspace,
            task=task_s,
        )
        if need_pr and not git_ok:
            reasons.append("git_pr_url_missing")
        if git_ok:
            # PR/fork/patch/repos work satisfies the turn — do not demand CSV/ETL.
            reasons = [
                r
                for r in reasons
                if r
                not in {
                    "empty_or_tiny_answer",
                    "meta_report_only",
                    "tool_intention_monologue",
                    "git_pr_url_missing",
                }
            ]
    if want_files and not any_ok and not paths:
        reasons.append("artifact_intent_no_file")
    if want_files and not any_ok and not paths and len(text) > 400:
        reasons.append("essay_without_artifacts")
    if git_task and not want_files and not git_ok and not any_ok and not paths and not need_pr:
        # Soft: progress report OK when PR was not required.
        pass

    ok = not reasons
    feedback = ""
    if not ok:
        bits = []
        if "office_intent_no_file" in reasons or "office_wall_of_text_no_file" in reasons:
            bits.append(
                "Нужен реальный файл в downloads/ (.docx/.xlsx/.pdf): "
                "TWO-STEP content.md (нормальные секции ≤~12k) → короткий build_*.py → "
                "workspace_run."
            )
        if "office_file_broken" in reasons:
            bits.append("Файл битый/пустой — пересобери бинарник через workspace_run.")
        if "chat_essay_despite_file" in reasons:
            bits.append("В чат только краткое резюме 2–4 предложения + имя файла.")
        if "git_pr_url_missing" in reasons:
            bits.append(
                "Нужна ссылка на открытый PR (github.com/.../pull/N) и 2–4 предложения "
                "сводки. downloads/*.patch не заменяет PR, если fork/push уже прошли — "
                "вызови gh pr create."
            )
        if "artifact_intent_no_file" in reasons or "essay_without_artifacts" in reasons:
            if git_task:
                bits.append(
                    "Для git/PR-задачи нужны: PR URL (если просили PR), "
                    "работа в repos/<name>, или downloads/<repo>.patch при hard-fail — "
                    "не CSV/ETL в downloads/."
                )
            else:
                bits.append(
                    "Нужны файлы в downloads/|output/ (CSV/SQL/HTML/PY/JSON) — не текстовый "
                    "отчёт вместо артефактов. CSV/данные: skeleton→append ≤1.5k за вызов; "
                    "один модуль кода ≤~8k (hard ~16k) через workspace_write/serena_repl, "
                    "потом workspace_run; plan_update_ только с path evidence на диске."
                )
        if "tool_json_overflow" in reasons or "xml_tool_dump" in reasons:
            bits.append("Не пихай весь документ в один tool-arg; исправь доставку файла.")
        if "tool_intention_monologue" in reasons or "meta_report_only" in reasons:
            bits.append("Убери монолог/мета-отчёт; отдай готовый продукт пользователю.")
        if "empty_or_tiny_answer" in reasons:
            bits.append("Ответ пустой — напиши короткое резюме после доставки.")
        feedback = "[Deliverable Gate]: " + " ".join(bits or reasons)
    return {
        "ok": ok,
        "reasons": reasons,
        "feedback": feedback,
        "office_intent": want_office,
        "office_files_ok": len(office_ok),
        "files_ok": len(any_ok),
    }
