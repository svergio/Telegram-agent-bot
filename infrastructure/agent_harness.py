from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from config.llm import llm_slot_context_limit
from infrastructure.context_compress import (
    HeadroomCompressMiddleware,
    compute_dynamic_output_limit,
    headroom_enabled,
    headroom_model_limit,
)
from infrastructure.local_llm import strip_think, track_inflight
from infrastructure.session_repo import (
    append_session_turn,
    history_enabled,
    load_session_messages,
    maybe_aggressively_compress_session,
    resolve_context_id,
)
from infrastructure.turn_cancel import TurnCancelledError, raise_if_cancelled
from infrastructure.turn_cancel import TurnCancelledError, raise_if_cancelled

log = logging.getLogger(__name__)

TOOL_BUDGET_LANDING_MSG = (
    "CRITICAL - MAXIMUM STEPS REACHED\n"
    "The maximum number of steps allowed for this task has been reached. "
    "Tools are disabled until next user input. Respond with text only.\n"
)

DOOM_LOOP_LANDING_MSG = (
    "CRITICAL - DOOM LOOP DETECTED\n"
    "The same tool was called with identical arguments 3 times. "
    "Tools are disabled. Respond with text only."
)

CONTINUE_AFTER_OUTPUT_LIMIT = (
    "Your last response hit the output token limit (finish_reason: length). "
    "Continue from the exact character where you stopped. "
    "Plain text only — no tool calls, no code dumps inside JSON args."
)

TOOL_JSON_OVERFLOW_REPAIR_MSG = (
    "[Harness] Previous tool call JSON broke (too much text in one arg / truncated string). "
    "Office: skeleton scripts/content.md → append sections → short build_*.py → "
    "workspace_run → downloads/*.docx|xlsx|pdf. "
    "Code/ETL/CSV: NEVER dump multi-table CSV / full generator into one tool-arg. "
    "SANDBOX: create SHORT skeleton file first (≤1.5k), then append=true / s.edit "
    "chunks (one CSV or one function per call), then workspace_run. "
    "Finals in downloads/ or output/. Chat = short summary + filenames."
)

OFFICE_AUTOSAVE_SUMMARY_RU = "Готово: документ сохранён."

TOOL_INTENTION_REPAIR_MSG = (
    "[Harness] Stop narrating. Do NOT write English planning prose. "
    "Emit native tool_calls now (e.g. plan_write_, generate_image_qwen, clarify_ask_). "
    "No 'let me call' / 'actually wait' text."
)

COT_FINISH_PLAN_MSG = (
    "[Harness] Previous AI turn was tool-intention monologue and was discarded. "
    "Emit native tool_calls only. Finish unfinished plan / deliverables "
    "(generate_image_qwen, workspace_write, workspace_send, inspect_image). "
    "No English planning prose, no 'let me call'."
)

OPENCODE_PLAN_INCOMPLETE_HEADER = "[OpenCode Loop — Plan Incomplete]"
OPENCODE_ARTIFACTS_MISSING_HEADER = "[OpenCode Loop — Artifacts Missing]"
_OFFICE_MEDIA_EXTS = {".pdf", ".docx", ".xlsx"}
_VALID_ARTIFACT_MIN_BYTES = 64
_HARVEST_OK_MIN_BYTES = 400

SANDBOX_GATE_MSG = (
    "[Sandbox Gate]: тесты красные (FAIL/AssertionError/Traceback в stdout). "
    "Чини код через workspace_edit/write + workspace_run; "
    "не закрывай план и не отвечай пользователю, пока нет PASS."
)

XML_TOOL_FALLBACK_RU = (
    "Не удалось корректно завершить вызов инструмента. "
    "Повтори запрос или уточни задачу."
)

COT_MONOLOGUE_FALLBACK_RU = (
    "Сбился на рассуждениях вместо вызова инструментов. "
    "Повтори запрос — или нажми Сбросить и сформулируй короче."
)

COT_CONTINUE_FALLBACK_RU = (
    "Сбился на рассуждениях вместо вызова инструментов. "
    "Нажми «Продолжить» — дожму с того же плана без полного рестарта, "
    "или «Сбросить» и сформулируй короче."
)

DELIVERABLE_GATE_FAIL_RU = (
    "Не смог корректно собрать ответ/файл к отправке. "
    "Повтори запрос или уточни формат (например: docx + краткое резюме)."
)

DELIVERABLE_GATE_FAIL_CODE_RU = (
    "Не смог доставить артефакты в чат: в downloads/ пусто или ответ сломался на tool-call. "
    "Повтори: пиши CSV/HTML/SQL/PY через workspace_write/serena_repl в downloads/ "
    "(один нормальный файл/модуль ≤~12k, не микро-куски; не в /workspace/data)."
)

_TOOL_INTENTION_RE = re.compile(
    r"(?is)(?:let me (?:call|make|write|invoke)|i(?:'ll| will) (?:call|make)|"
    r"actually[, ]+(?:i |let |wait)|i need to (?:call|check|be careful)|"
    r"now let me call|making the tool calls|"
    r"plan_write_|generate_image_qwen|generate_image_anime|clarify_ask_)"
)

_SANDBOX_FAIL_MARKERS = (
    "FAIL",
    "AssertionError",
    "Traceback",
    "SyntaxError",
    "NameError",
    "TypeError",
    "FAILED",
)

_SANDBOX_TOOL_NAMES = frozenset(
    {"workspace_run", "workspace_bash", "workspace_run_", "workspace_bash_"}
)
_EMPTY_RUN_TOOLS = frozenset(
    {
        "workspace_run",
        "workspace_bash",
        "workspace_run_",
        "workspace_bash_",
        "jupyter_exec",
        "serena_repl",
    }
)

_XML_RECOVER_PAST_BUDGET = frozenset(
    {
        "generate_image_anime",
        "generate_image_qwen",
        "plan_update_",
        "plan_write_",
        "workspace_write",
        "workspace_edit",
        "workspace_run",
        "workspace_bash",
        "workspace_read",
        "workspace_send",
        "serena_repl",
        "delegate_subagent",
        "jupyter_exec",
        "duckdb_query",
    }
)

_MEDIA_PATH_RE = re.compile(
    r"(?:^|[\s\"'({\[<])([A-Za-z0-9_./\-~]+?\.(?:png|jpg|jpeg|webp|gif))(?:[\s\"')}\]>]|$)",
    re.IGNORECASE,
)
_PARAMETER_LOOSE_RE = re.compile(
    r"<parameter\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)(?=</parameter\s*>|<parameter\s*=|</function\s*>|</tool_call\s*>|$)",
    re.DOTALL | re.IGNORECASE,
)
_TOOL_CALL_OPEN_RE = re.compile(r"<tool_call\b[^>]*>(.*)$", re.DOTALL | re.IGNORECASE)

# Qwen sometimes emits textual XML instead of OpenAI tool_calls — recover so the loop continues.
_TOOL_CALL_BLOCK_RE = re.compile(
    r"<tool_call\b[^>]*>(.*?)</tool_call\s*>",
    re.DOTALL | re.IGNORECASE,
)
_FUNCTION_BLOCK_RE = re.compile(
    r"<function\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)</function\s*>",
    re.DOTALL | re.IGNORECASE,
)
_PARAMETER_RE = re.compile(
    r"<parameter\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)</parameter\s*>",
    re.DOTALL | re.IGNORECASE,
)
_BARE_FUNCTION_RE = re.compile(
    r"<function\s*=\s*([A-Za-z0-9_.-]+)\s*>(.*?)(?:</function\s*>|$)",
    re.DOTALL | re.IGNORECASE,
)


def _canonical_tool_args(args: Any) -> str:
    try:
        raw = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, default=str)
    except TypeError:
        raw = str(args)
    return hashlib.sha1(raw.encode("utf-8", errors="replace")).hexdigest()[:16]


def _coerce_tool_arg(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        return ""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    if re.fullmatch(r"-?\d+", text):
        try:
            return int(text)
        except ValueError:
            return text
    if re.fullmatch(r"-?\d+\.\d+", text):
        try:
            return float(text)
        except ValueError:
            return text
    low = text.lower()
    if low in {"true", "false"}:
        return low == "true"
    return text


def _new_tool_call_id(index: int = 0) -> str:
    return f"xml_call_{index}_{hashlib.sha1(str(index).encode()).hexdigest()[:8]}"


def sandbox_result_failed(result: str) -> bool:
    """True if sandbox/tool output shows a failed test or traceback (even exit_code 0)."""
    raw = (result or "").strip()
    if not raw:
        return False
    blob = raw
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, dict):
        if data.get("ok") is False:
            return True
        try:
            if int(data.get("exit_code") or 0) != 0:
                return True
        except (TypeError, ValueError):
            pass
        blob = "\n".join(
            str(data.get(k) or "") for k in ("stdout", "stderr", "error", "raw")
        )
        if not blob.strip():
            blob = raw
    for marker in _SANDBOX_FAIL_MARKERS:
        if marker in blob:
            return True
    return False


def trace_has_sandbox_failures(trace: list[dict[str, Any]] | None) -> bool:
    for step in trace or []:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or "").strip()
        if "workspace_run" not in tool and "workspace_bash" not in tool:
            continue
        if sandbox_result_failed(str(step.get("result") or "")):
            return True
    return False


def sandbox_fail_summary(trace: list[dict[str, Any]] | None, *, limit: int = 400) -> str:
    chunks: list[str] = []
    for step in trace or []:
        if not isinstance(step, dict):
            continue
        tool = str(step.get("tool") or "")
        if "workspace_run" not in tool and "workspace_bash" not in tool:
            continue
        result = str(step.get("result") or "")
        if sandbox_result_failed(result):
            chunks.append(result[:limit])
    return "\n---\n".join(chunks)[:limit]


def parse_xml_tool_calls(text: str) -> list[dict[str, Any]]:
    """Parse Qwen/Hermes-style <tool_call><function=name><parameter=k>v into tool_calls."""
    raw = text or ""
    if "<tool_call" not in raw.lower() and "<function=" not in raw.lower():
        return []
    out: list[dict[str, Any]] = []
    blocks = _TOOL_CALL_BLOCK_RE.findall(raw)
    if not blocks:
        # Truncated dump: open <tool_call> without closing tag, or bare <function=
        open_m = _TOOL_CALL_OPEN_RE.search(raw)
        if open_m:
            blocks = [open_m.group(1)]
        elif "<function=" in raw.lower():
            blocks = [raw]

    for block in blocks:
        funcs = _FUNCTION_BLOCK_RE.findall(block)
        if not funcs:
            funcs = _BARE_FUNCTION_RE.findall(block)
        for name, body in funcs:
            args: dict[str, Any] = {}
            # Prefer loose regex: closed OR truncated </parameter> at end of dump.
            params = _PARAMETER_LOOSE_RE.findall(body or "") or _PARAMETER_RE.findall(
                body or ""
            )
            for key, val in params:
                args[str(key)] = _coerce_tool_arg(val)
            if not str(name).strip():
                continue
            # JSON payload inside tool_call without function= tags
            if not args:
                try:
                    parsed = json.loads((block or "").strip())
                    if isinstance(parsed, dict) and parsed.get("name"):
                        name = str(parsed.get("name"))
                        raw_args = parsed.get("arguments") or parsed.get("args") or {}
                        if isinstance(raw_args, str):
                            try:
                                raw_args = json.loads(raw_args)
                            except json.JSONDecodeError:
                                raw_args = {"input": raw_args}
                        if isinstance(raw_args, dict):
                            args = raw_args
                except (json.JSONDecodeError, TypeError):
                    pass
            out.append(
                {
                    "name": str(name).strip(),
                    "args": args,
                    "id": _new_tool_call_id(len(out)),
                    "type": "tool_call",
                }
            )
    return out


def strip_xml_tool_calls(text: str) -> str:
    cleaned = _TOOL_CALL_BLOCK_RE.sub("", text or "")
    cleaned = _FUNCTION_BLOCK_RE.sub("", cleaned)
    cleaned = re.sub(r"</?tool_call\s*>", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def looks_like_xml_tool_dump(text: str) -> bool:
    low = (text or "").lower()
    return "<tool_call" in low or "<function=" in low


def recover_aimessage_xml_tool_calls(msg: AIMessage) -> AIMessage | None:
    """If content has XML tool markup and no native tool_calls, promote to structured calls."""
    native = list(getattr(msg, "tool_calls", None) or [])
    if native:
        return None
    text = extract_message_text(msg)
    if not looks_like_xml_tool_dump(text):
        return None
    recovered = parse_xml_tool_calls(text)
    if not recovered:
        return None
    cleaned = strip_xml_tool_calls(text)
    return msg.model_copy(update={"content": cleaned, "tool_calls": recovered})


def _maybe_recover_model_response(resp: Any) -> Any:
    if isinstance(resp, AIMessage):
        fixed = recover_aimessage_xml_tool_calls(resp)
        return fixed if fixed is not None else resp
    result = getattr(resp, "result", None)
    if not isinstance(result, list) or not result:
        return resp
    last = result[-1]
    if not isinstance(last, AIMessage):
        return resp
    fixed = recover_aimessage_xml_tool_calls(last)
    if fixed is None:
        return resp
    new_result = list(result[:-1]) + [fixed]
    try:
        return ModelResponse(
            result=new_result,
            structured_response=getattr(resp, "structured_response", None),
        )
    except Exception:  # noqa: BLE001
        return resp


class ToolBudgetMiddleware(AgentMiddleware):
    tools = ()

    def __init__(
        self,
        *,
        max_tool_steps: int,
        counter: dict[str, int],
        on_step: Callable[[dict[str, Any]], None] | None = None,
        user_id: str | int | None = None,
        data_dir: Path | None = None,
        chat_max: bool = False,
        turn_id: str = "",
        has_delegate_subagent: bool = False,
    ) -> None:
        self.max_tool_steps = max(0, int(max_tool_steps))
        self.counter = counter
        self.on_step = on_step
        self.user_id = user_id
        self.data_dir = data_dir
        self.chat_max = bool(chat_max)
        self.turn_id = (turn_id or "").strip()
        self.has_delegate_subagent = bool(has_delegate_subagent)
        self._call_sigs: list[str] = []
        self._llm_rounds = 0
        self._empty_run_streak = 0
        self._pending_empty_run_nudge = ""
        self._saw_delegate_code = False

    def _emit(self, payload: dict[str, Any]) -> None:
        if not self.on_step:
            return
        try:
            self.on_step(payload)
        except Exception:  # noqa: BLE001
            log.debug("on_step failed", exc_info=True)

    def note_tool_call(self, name: str, args: Any = None) -> bool:
        sig = f"{name}:{_canonical_tool_args(args)}"
        self._call_sigs.append(sig)
        if len(self._call_sigs) >= 3 and self._call_sigs[-1] == self._call_sigs[-2] == self._call_sigs[-3]:
            self.counter["doom_loop"] = 1
            return True
        if (
            len(self._call_sigs) >= 4
            and self._call_sigs[-1] == self._call_sigs[-3]
            and self._call_sigs[-2] == self._call_sigs[-4]
            and self._call_sigs[-1] != self._call_sigs[-2]
        ):
            self.counter["doom_loop"] = 1
            return True
        return False

    def before_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        raise_if_cancelled(self.user_id)
        self._llm_rounds += 1
        self._emit(
            {
                "step": int(self.counter.get("n") or 0),
                "max_steps": self.max_tool_steps,
                "phase": "llm",
                "detail": f"llm_round={self._llm_rounds}",
            }
        )
        return None

    def after_model(self, state: Any, runtime: Any) -> dict[str, Any] | None:
        raise_if_cancelled(self.user_id)
        msgs = list((state or {}).get("messages") or [])
        last = next((m for m in reversed(msgs) if isinstance(m, AIMessage)), None)
        if last is None:
            return None
        try:
            from infrastructure.local_llm import extract_prompt_cache_stats

            stats = extract_prompt_cache_stats(last)
            if stats.get("prompt_tokens") or stats.get("cached_tokens"):
                log.info(
                    "[harness] prompt_cache hit=%s prompt=%s completion=%s round=%s",
                    int(stats.get("cached_tokens") or 0),
                    int(stats.get("prompt_tokens") or 0),
                    int(stats.get("completion_tokens") or 0),
                    self._llm_rounds,
                )
                self._emit(
                    {
                        "step": int(self.counter.get("n") or 0),
                        "max_steps": self.max_tool_steps,
                        "phase": "prompt_cache",
                        "detail": (
                            f"hit={int(stats.get('cached_tokens') or 0)}/"
                            f"{int(stats.get('prompt_tokens') or 0)}"
                        ),
                    }
                )
        except Exception:  # noqa: BLE001
            log.debug("prompt_cache stats failed", exc_info=True)
        reasoning = ""
        ak = getattr(last, "additional_kwargs", None) or {}
        for key in ("reasoning_content", "reasoning"):
            val = ak.get(key)
            if isinstance(val, str) and val.strip():
                reasoning = val.strip()
                break
        text = extract_message_text(last)
        tool_calls = getattr(last, "tool_calls", None) or []
        if reasoning:
            self._emit(
                {
                    "step": int(self.counter.get("n") or 0),
                    "max_steps": self.max_tool_steps,
                    "phase": "think",
                    "thinking": reasoning[:400],
                }
            )
        elif text and not tool_calls:
            self._emit(
                {
                    "step": int(self.counter.get("n") or 0),
                    "max_steps": self.max_tool_steps,
                    "phase": "answer",
                    "detail": text[:160],
                }
            )
        # Tool progress is emitted from wrap_tool_call (tool_start/tool_done) to avoid duplicates.
        return None

    def _soft_limit(self) -> int:
        return self.max_tool_steps

    def _hard_limit(self) -> int:
        return max(self.max_tool_steps, self.max_tool_steps * 2)

    def grant_repair_budget(self, extra_steps: int = 6) -> None:
        """Allow gate repair rounds to call tools after the main loop hit the soft/hard cap."""
        bump = max(0, int(extra_steps))
        if bump <= 0:
            return
        self.max_tool_steps = int(self.max_tool_steps) + bump
        self.counter.pop("over_budget_emitted", None)
        self.counter["doom_loop"] = 0

    def _maybe_emit_over_budget(self, n: int) -> None:
        soft = self._soft_limit()
        if n <= soft or self.counter.get("over_budget_emitted"):
            return
        self.counter["over_budget_emitted"] = 1
        self._emit(
            {
                "step": n,
                "max_steps": soft,
                "soft_limit": soft,
                "hard_limit": self._hard_limit(),
                "phase": "over_budget",
            }
        )

    def wrap_tool_call(self, request: Any, handler: Callable[[Any], Any]) -> Any:
        raise_if_cancelled(self.user_id)
        tool_call = getattr(request, "tool_call", None) or {}
        name = str(
            (tool_call.get("name") if isinstance(tool_call, dict) else getattr(tool_call, "name", None))
            or getattr(request, "tool_name", None)
            or "tool"
        )
        args = (
            tool_call.get("args")
            if isinstance(tool_call, dict)
            else getattr(tool_call, "args", None)
        ) or getattr(request, "args", None) or {}
        self.note_tool_call(name, args)
        self.counter["n"] = int(self.counter.get("n") or 0) + 1
        n = int(self.counter["n"])
        self._maybe_emit_over_budget(n)
        self._emit(
            {
                "step": n,
                "max_steps": self.max_tool_steps,
                "phase": "tool_start",
                "tool": name,
                "args": args,
            }
        )
        if name == "delegate_subagent" and isinstance(args, dict):
            role = str(args.get("role") or "").strip().casefold()
            if role in {"code", "script", "coding"}:
                self._saw_delegate_code = True
        # MAX lead must not edit repos/ before handing off to qwen4-coder.
        if (
            self.chat_max
            and self.has_delegate_subagent
            and not self.turn_id.startswith("subagent-")
            and not self._saw_delegate_code
            and name in {"workspace_edit", "workspace_write", "workspace_write_"}
            and isinstance(args, dict)
        ):
            path_hint = str(
                args.get("path")
                or args.get("filename")
                or args.get("file")
                or args.get("target")
                or ""
            ).replace("\\", "/")
            if path_hint.startswith("repos/") or "/repos/" in path_hint:
                refuse = (
                    "TOOL_REDIRECT: In MAX mode, do not edit files inside repos/ "
                    "directly from lead. Call delegate_subagent(role=\"code\", "
                    "task=\"...\") so qwen4-coder performs the branch, edits, "
                    "tests, fork, and PR."
                )
                from langchain_core.messages import ToolMessage as _TM

                tc_id = ""
                if isinstance(tool_call, dict):
                    tc_id = str(tool_call.get("id") or "")
                result = _TM(
                    content=refuse,
                    tool_call_id=tc_id or f"redirect_{n}",
                    name=name,
                )
                self._emit(
                    {
                        "step": n,
                        "max_steps": self.max_tool_steps,
                        "phase": "tool_done",
                        "tool": name,
                        "result": refuse[:400],
                    }
                )
                return result
        # Refuse only pathological dumps (JSON overflow). Full modules ≤~16k are OK.
        if isinstance(args, dict):
            from infrastructure.code_autosave import TOOL_ARG_GUIDANCE, TOOL_ARG_HARD_CAP

            blob = ""
            if name in {"jupyter_exec", "serena_repl"}:
                blob = str(args.get("code") or "")
            elif name in {"workspace_write", "workspace_write_"}:
                blob = str(args.get("content") or "")
            if blob and len(blob) > TOOL_ARG_HARD_CAP:
                refuse = (
                    f"TOOL_ERROR {name}: argument too large ({len(blob)} chars). "
                    f"Hard max ~{TOOL_ARG_HARD_CAP // 1000}k — {TOOL_ARG_GUIDANCE}. "
                    "Never paste a multi-table CSV ETL into one arg; "
                    "split huge dumps: file A → plan_update_ → file B → workspace_run."
                )
                from langchain_core.messages import ToolMessage as _TM

                tc_id = ""
                if isinstance(tool_call, dict):
                    tc_id = str(tool_call.get("id") or "")
                result = _TM(content=refuse, tool_call_id=tc_id or f"refuse_{n}", name=name)
                self._emit(
                    {
                        "step": n,
                        "max_steps": self.max_tool_steps,
                        "phase": "tool_done",
                        "tool": name,
                        "result": refuse[:400],
                    }
                )
                return result
        before_keys: set[str] | None = None
        if name in _EMPTY_RUN_TOOLS and self.user_id is not None:
            before_keys = self._deliverable_snapshot_keys()
        result = handler(request)
        raise_if_cancelled(self.user_id)
        raise_if_cancelled(self.user_id)
        content = ""
        if isinstance(result, ToolMessage):
            content = result.content if isinstance(result.content, str) else str(result.content or "")
        elif hasattr(result, "content"):
            content = str(getattr(result, "content") or "")
        else:
            content = str(result or "")
        if name in _SANDBOX_TOOL_NAMES and sandbox_result_failed(content):
            fails = int(self.counter.get("sandbox_fix_fails") or 0) + 1
            self.counter["sandbox_fix_fails"] = fails
            self.counter["sandbox_fail_pending"] = 1
            self.counter["sandbox_fail_summary"] = content[:500]
            self._emit(
                {
                    "step": n,
                    "max_steps": self.max_tool_steps,
                    "phase": "sandbox_fail",
                    "tool": name,
                    "detail": f"fix_loop={fails}/3",
                }
            )
        if before_keys is not None:
            after_keys = self._deliverable_snapshot_keys() or set()
            if after_keys - before_keys:
                self._empty_run_streak = 0
                self._pending_empty_run_nudge = ""
            else:
                self._empty_run_streak += 1
                if self._empty_run_streak >= 4:
                    has_repos = False
                    try:
                        from infrastructure.tools_workspace import ensure_workspace

                        root = ensure_workspace(self.user_id, data_dir=self.data_dir)
                        has_repos = (root / "repos").is_dir() and any(
                            (root / "repos").iterdir()
                        )
                    except Exception:
                        has_repos = False
                    if has_repos:
                        self._pending_empty_run_nudge = (
                            f"[empty-run {self._empty_run_streak}] "
                            "4+ runs without NEW changes under repos/|downloads/|output/. "
                            "For git tasks: edit files in repos/<name>, run tests, "
                            "commit/push/PR (or downloads/<repo>.patch). "
                            "Do not invent CSV/PNG ETL mid git/PR work."
                        )
                    else:
                        self._pending_empty_run_nudge = (
                            f"[empty-run {self._empty_run_streak}] "
                            "4+ runs without NEW files in output/|downloads/ "
                            "(scripts/*.py alone does NOT count). "
                            "OUT=Path('output'); OUT.mkdir(exist_ok=True); "
                            "write CSV via to_csv(OUT/'…') and PNG via savefig(OUT/'…'); "
                            "workspace_list('output'); fix paths — do not repeat the same run."
                        )
                    self._emit(
                        {
                            "step": n,
                            "max_steps": self.max_tool_steps,
                            "phase": "empty_run_storm",
                            "tool": name,
                            "detail": f"streak={self._empty_run_streak}",
                        }
                    )
        if name == "clarify_ask_":
            try:
                from infrastructure.tools_clarify import parse_clarify_tool_result

                payload = parse_clarify_tool_result(content)
                if payload and payload.get("questions"):
                    self.counter["clarify_pause"] = payload
                    # Force next model call to land without more tools.
                    self.counter["n"] = self._hard_limit()
            except Exception:
                pass
        self._emit(
            {
                "step": n,
                "max_steps": self.max_tool_steps,
                "phase": "tool_done",
                "tool": name,
                "result": content[:400],
            }
        )
        return result

    def _deliverable_snapshot_keys(self) -> set[str]:
        keys: set[str] = set()
        if self.user_id is None:
            return keys
        try:
            from infrastructure.tools_workspace import ensure_workspace

            root = ensure_workspace(self.user_id, data_dir=self.data_dir)
        except Exception:
            return keys
        skip_dir_names = {
            "node_modules",
            ".venv",
            "venv",
            "__pycache__",
            ".mypy_cache",
            ".pytest_cache",
            ".ruff_cache",
            ".tox",
            ".eggs",
            "dist",
            "build",
            ".serena",
            ".pylibs",
        }
        for sub in ("output", "downloads", "repos"):
            base = root / sub
            if not base.is_dir():
                continue
            for p in base.rglob("*"):
                if not p.is_file():
                    continue
                try:
                    rel_parts = p.relative_to(root).parts
                except ValueError:
                    continue
                if any(part in skip_dir_names for part in rel_parts):
                    continue
                if ".git" in rel_parts and p.name not in {"HEAD", "index"}:
                    continue
                try:
                    st = p.stat()
                    if st.st_size <= 0 and p.name not in {"HEAD", "index"}:
                        continue
                    rel = str(p.relative_to(root)).replace("\\", "/")
                    keys.add(f"{rel}:{st.st_mtime_ns}:{st.st_size}")
                except OSError:
                    continue
        return keys

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        raw_msgs = list(request.messages or [])
        msgs: list[Any] = []
        for m in raw_msgs:
            if isinstance(m, AIMessage) and getattr(m, "name", None):
                m = m.model_copy(update={"name": None})
            msgs.append(m)

        sigs: list[str] = []
        for m in msgs:
            if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
                for call in m.tool_calls or []:
                    sigs.append(f"{call.get('name') or ''}:{_canonical_tool_args(call.get('args'))}")
        doom = False
        if len(sigs) >= 3 and sigs[-1] == sigs[-2] == sigs[-3]:
            doom = True
        elif (
            len(sigs) >= 4
            and sigs[-1] == sigs[-3]
            and sigs[-2] == sigs[-4]
            and sigs[-1] != sigs[-2]
        ):
            doom = True
        if doom:
            self.counter["doom_loop"] = 1

        n = int(self.counter.get("n") or 0)
        doom = bool(self.counter.get("doom_loop"))
        hard_limit = self._hard_limit()
        self._maybe_emit_over_budget(n)

        fail_n = int(self.counter.get("sandbox_fix_fails") or 0)
        if (
            n < hard_limit
            and not doom
            and int(self.counter.get("sandbox_fail_pending") or 0)
            and 0 < fail_n <= 3
        ):
            summary = str(self.counter.get("sandbox_fail_summary") or "")[:400]
            inject = (
                f"[fix-loop {fail_n}/3] Предыдущий run красный:\n{summary}\n"
                "Сделай workspace_read → edit/write → workspace_run. Не финальный ответ."
            )
            last_h = msgs[-1] if msgs and isinstance(msgs[-1], HumanMessage) else None
            last_txt = str(getattr(last_h, "content", "") or "") if last_h else ""
            if "[fix-loop" not in last_txt:
                msgs = msgs + [HumanMessage(content=inject)]
            self.counter["sandbox_fail_pending"] = 0
            self._emit(
                {
                    "step": n,
                    "max_steps": self.max_tool_steps,
                    "phase": "fix_loop",
                    "detail": f"{fail_n}/3",
                }
            )

        empty_nudge = str(self._pending_empty_run_nudge or "").strip()
        if n < hard_limit and not doom and empty_nudge:
            last_h = msgs[-1] if msgs and isinstance(msgs[-1], HumanMessage) else None
            last_txt = str(getattr(last_h, "content", "") or "") if last_h else ""
            if "[empty-run" not in last_txt:
                msgs = msgs + [HumanMessage(content=empty_nudge)]
            self._pending_empty_run_nudge = ""

        if n < hard_limit and not doom:
            resp = handler(request.override(messages=msgs))
            recovered = _maybe_recover_model_response(resp)
            if recovered is not resp:
                log.info("[harness] recovered XML tool_call(s) into native tool_calls")
                self._emit(
                    {
                        "step": n,
                        "max_steps": self.max_tool_steps,
                        "phase": "xml_tool_recover",
                        "detail": "promoted textual <tool_call> to tool_calls",
                    }
                )
            return recovered

        landing = DOOM_LOOP_LANDING_MSG if doom else TOOL_BUDGET_LANDING_MSG
        if not (
            msgs
            and isinstance(msgs[-1], HumanMessage)
            and (
                TOOL_BUDGET_LANDING_MSG in str(getattr(msgs[-1], "content", "") or "")
                or DOOM_LOOP_LANDING_MSG in str(getattr(msgs[-1], "content", "") or "")
            )
        ):
            msgs = msgs + [HumanMessage(content=landing)]
        resp = handler(request.override(messages=msgs, tool_choice="none"))
        # Past hard_limit / doom_loop: never re-promote XML tool calls into execution.
        if doom or n >= hard_limit:
            return resp
        recovered = _maybe_recover_model_response(resp)
        if recovered is resp:
            return resp
        result = getattr(recovered, "result", None)
        last: AIMessage | None = None
        if isinstance(recovered, AIMessage):
            last = recovered
        elif isinstance(result, list) and result and isinstance(result[-1], AIMessage):
            last = result[-1]
        if last is None:
            return resp
        allowed = [
            c
            for c in (getattr(last, "tool_calls", None) or [])
            if str((c.get("name") if isinstance(c, dict) else getattr(c, "name", "")) or "")
            in _XML_RECOVER_PAST_BUDGET
        ]
        if not allowed:
            return resp
        fixed = last.model_copy(update={"tool_calls": allowed})
        log.info(
            "[harness] recovered XML tool_call(s) past budget n=%s doom=%s tools=%s",
            n,
            doom,
            [c.get("name") if isinstance(c, dict) else getattr(c, "name", "") for c in allowed],
        )
        self._emit(
            {
                "step": n,
                "max_steps": self.max_tool_steps,
                "phase": "xml_tool_recover",
                "detail": "promoted <tool_call> past tool budget",
            }
        )
        if isinstance(recovered, AIMessage):
            return fixed
        try:
            return ModelResponse(
                result=list(result[:-1]) + [fixed],
                structured_response=getattr(recovered, "structured_response", None),
            )
        except Exception:  # noqa: BLE001
            return fixed


def finish_reason_of(resp: Any) -> str:
    rm = getattr(resp, "response_metadata", None) or {}
    for key in ("finish_reason", "stop_reason"):
        v = rm.get(key)
        if v:
            return str(v).strip().lower()
    body = rm.get("body") if isinstance(rm.get("body"), dict) else {}
    choice = (body.get("choices") or [{}])[0]
    for key in ("finish_reason", "stop_reason"):
        v = choice.get(key)
        if v:
            return str(v).strip().lower()
    return ""


def extract_message_text(resp: Any) -> str:
    if isinstance(resp, AIMessage):
        content = resp.content
        if isinstance(content, str):
            return strip_think(content)
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            return strip_think("".join(parts))
    content = getattr(resp, "content", "")
    return strip_think(str(content or ""))


def _llm_model_name(llm: Any) -> str:
    return str(getattr(llm, "model_name", None) or getattr(llm, "model", None) or "")


class InflightMiddleware(AgentMiddleware):
    tools = ()

    def __init__(self, *, model_name: str) -> None:
        self.model_name = (model_name or "").strip()

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        raise_if_cancelled()
        with track_inflight(self.model_name):
            resp = handler(request)
        raise_if_cancelled()
        return resp


def _extract_answer(messages: list[Any]) -> str:
    for msg in reversed(messages):
        if isinstance(msg, AIMessage):
            raw = extract_message_text(msg)
            if looks_like_xml_tool_dump(raw) and not getattr(msg, "tool_calls", None):
                cleaned = strip_xml_tool_calls(raw)
                if cleaned and not looks_like_xml_tool_dump(cleaned):
                    return cleaned
                continue
            text = strip_xml_tool_calls(raw)
            if text and not looks_like_xml_tool_dump(text):
                return text
    return ""


_META_TEST_TABLE_RE = re.compile(
    r"(?is)(?:^|\n)\s*(?:✅\s*)?тест\b.*?(?:\n\|[^\n]+\|){2,}.*?(?:\n|$)"
    r"|(?:^|\n)\s*\|\s*#\s*\|\s*тест\s*\|.*?(?:\n\|[^\n]+\|)+.*?(?:\n|$)"
    r"|(?:^|\n)\s*\d+\s*/\s*\d+\s*pass\b[^\n]*"
    r"|(?:^|\n)[^\n]*vision-qa[^\n]*(?:\n|$)",
)


def _strip_meta_test_report(text: str) -> str:
    raw = (text or "").strip()
    if not raw:
        return ""
    cleaned = raw
    for _ in range(4):
        nxt = _META_TEST_TABLE_RE.sub("\n", cleaned)
        if nxt == cleaned:
            break
        cleaned = nxt
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    lines = [
        ln
        for ln in cleaned.splitlines()
        if not re.match(r"(?i)^\s*(?:✅\s*)?тест\s*$", ln)
        and not re.match(r"(?i)^\s*\d+\s*/\s*\d+\s*pass\b", ln)
        and "vision-qa" not in ln.lower()
    ]
    return "\n".join(lines).strip()


def looks_like_tool_json_overflow(text: str) -> bool:
    """Huge office/builder script or markdown essay dumped into one tool-arg (breaks JSON)."""
    raw = (text or "").strip()
    if len(raw) < 400:
        return False
    markers = (
        "from docx import",
        "Document()",
        "openpyxl",
        "reportlab",
        "fpdf",
        "matplotlib.pyplot",
        "workspace_write(",
        "jupyter_exec",
    )
    hits = sum(1 for m in markers if m in raw)
    if hits >= 2 and len(raw) > 1500:
        return True
    if ("from docx import" in raw or "Document()" in raw) and len(raw) > 800:
        return True
    if len(raw) > 2500 and raw.count("\\n") > 40 and (
        "add_heading" in raw or "add_paragraph" in raw or "Worksheet" in raw
    ):
        return True
    # Long markdown essay (реферат) inside a tool arg / truncated dump
    nl = raw.count("\n") + raw.count("\\n")
    if len(raw) > 2800 and nl > 30:
        head = raw.lstrip()[:600]
        if (
            head.startswith("#")
            or "РЕФЕРАТ" in raw.upper()
            or "## " in raw[:1200]
            or "ВВЕДЕНИЕ" in raw
        ):
            return True
    if "parse tool call arguments" in raw.lower() and (
        "last read" in raw.lower() or len(raw) > 2000
    ):
        return True
    try:
        from infrastructure.code_autosave import looks_like_code_data_blob

        if looks_like_code_data_blob(raw) and len(raw) > 1200:
            return True
    except Exception:
        pass
    return False


def _code_rescue_from_blobs(
    user_id: str | int,
    *blobs: str,
    data_dir: Path | None = None,
) -> dict[str, Any] | None:
    try:
        from infrastructure.code_autosave import salvage_code_blob_to_script

        return salvage_code_blob_to_script(user_id, *blobs, data_dir=data_dir)
    except Exception as exc:  # noqa: BLE001
        log.warning("[harness] code rescue failed: %s", exc)
        return None


def _overflow_nudge_for_task(
    *,
    want_office: bool,
    office_rescue: dict[str, Any] | None = None,
    code_rescue: dict[str, Any] | None = None,
) -> str:
    if code_rescue and code_rescue.get("ok"):
        try:
            from infrastructure.code_autosave import code_overflow_nudge

            return code_overflow_nudge(code_rescue)
        except Exception:
            pass
    if office_rescue and office_rescue.get("ok"):
        try:
            from infrastructure.office_autosave import repair_nudge_after_autosave

            return repair_nudge_after_autosave(office_rescue)
        except Exception:
            pass
    if want_office:
        return TOOL_JSON_OVERFLOW_REPAIR_MSG
    try:
        from infrastructure.code_autosave import code_overflow_nudge

        return code_overflow_nudge(None)
    except Exception:
        return TOOL_JSON_OVERFLOW_REPAIR_MSG


def _office_rescue_from_blobs(
    user_id: str | int,
    *blobs: str,
    data_dir: Path | None = None,
    chat_max: bool = False,
    build: bool = True,
    context_id: str = "",
) -> dict[str, Any] | None:
    try:
        from infrastructure.office_autosave import try_autosave_from_blobs

        return try_autosave_from_blobs(
            user_id,
            *blobs,
            data_dir=data_dir,
            chat_max=chat_max,
            build=bool(build),
            context_id=context_id,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("[harness] office rescue failed: %s", exc)
        return None


def _merge_office_rescue(
    *,
    media_attachments: list[str],
    answer: str,
    rescue: dict[str, Any] | None,
    want_office: bool = False,
) -> tuple[list[str], str, bool]:
    """Returns (media, answer, rescued)."""
    if not rescue or not rescue.get("ok"):
        return media_attachments, answer, False
    media = list(media_attachments or [])
    for p in rescue.get("media_attachments") or []:
        sp = str(p).strip()
        if sp and sp not in media:
            media.append(sp)
    built = str(rescue.get("built_path") or "").strip()
    if built and built not in media:
        media.append(built)
    draft = str(rescue.get("draft_text") or "").strip()
    mode = str(rescue.get("mode") or "")
    office_media = [
        p
        for p in media
        if Path(str(p)).suffix.lower() in _OFFICE_MEDIA_EXTS
    ]
    bad_answer = (
        not (answer or "").strip()
        or looks_like_tool_json_overflow(answer or "")
        or looks_like_xml_tool_dump(answer or "")
        or looks_like_tool_intention_monologue(answer or "")
    )
    if bad_answer:
        # Never ship content.md essay as success when the user asked for office files.
        if want_office or mode == "office":
            if office_media:
                try:
                    from infrastructure.office_autosave import draft_summary_ru

                    answer = draft_summary_ru(rescue)
                except Exception:
                    name = Path(str(office_media[-1])).name
                    answer = f"{OFFICE_AUTOSAVE_SUMMARY_RU} Файл: `{name}`."
        elif media:
            try:
                from infrastructure.office_autosave import draft_summary_ru

                answer = draft_summary_ru(rescue)
            except Exception:
                name = Path(str(media[-1])).name
                answer = f"{OFFICE_AUTOSAVE_SUMMARY_RU} Файл: `{name}`."
        elif draft and len(draft) >= 40:
            answer = draft
    rescued = bool(office_media) if (want_office or mode == "office") else bool(media or draft)
    return media, answer, rescued


def _answer_looks_usable(answer: str) -> bool:
    text = (answer or "").strip()
    if len(text) < 8 or text in {
        DELIVERABLE_GATE_FAIL_RU,
        DELIVERABLE_GATE_FAIL_CODE_RU,
    }:
        return False
    if looks_like_xml_tool_dump(text) or looks_like_tool_json_overflow(text):
        return False
    if looks_like_tool_intention_monologue(text):
        return False
    return True


def _salvage_answer_prefix(answer: str) -> str:
    """Keep a short human prefix when the model appended a tool/code dump."""
    text = (answer or "").strip()
    if not text:
        return ""
    cut_at = len(text)
    for sep in (
        "\n{",
        "\nimport ",
        "\nfrom ",
        "\n```",
        "\nworkspace_write",
        "\n<tool_call>",
        "\ndef ",
        '\n{"',
        "\nos.makedirs",
    ):
        i = text.find(sep)
        if 40 <= i < cut_at:
            cut_at = i
    if cut_at >= len(text):
        return text if _answer_looks_usable(text) else ""
    prefix = text[:cut_at].strip()
    if _answer_looks_usable(prefix):
        return prefix
    return ""


def _deliverable_fail_fallback(
    *,
    user_id: str | int,
    task: str,
    answer: str,
    media_attachments: list[str],
    data_dir: Path | None,
    want_office: bool,
    want_files: bool = False,
) -> tuple[str, list[str]]:
    """Prefer short salvage + real media; never treat content.md as success for file tasks."""
    media = list(media_attachments or [])
    office_media = [
        p for p in media if Path(str(p)).suffix.lower() in _OFFICE_MEDIA_EXTS
    ]
    draft = ""
    # Chat-only drafts OK; for office/artifact intent drafts are not a deliverable.
    if not want_office and not want_files:
        try:
            from infrastructure.workspace_session_files import DRAFT_REL, read_draft_text

            draft = (read_draft_text(user_id, data_dir=data_dir, rel=DRAFT_REL) or "").strip()
        except Exception:
            draft = ""
        if not draft:
            try:
                from infrastructure.tools_workspace import ensure_workspace

                root = ensure_workspace(user_id, data_dir=data_dir)
                dl = root / "downloads"
                if dl.is_dir():
                    for p in sorted(dl.glob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
                        if p.suffix.lower() in {
                            ".md",
                            ".txt",
                            ".json",
                            ".sql",
                            ".csv",
                            ".html",
                            ".py",
                        } and p.is_file():
                            try:
                                text = p.read_text(encoding="utf-8").strip()
                            except OSError:
                                continue
                            if len(text) >= 40:
                                draft = text
                                break
            except Exception:
                pass
    salvaged = _salvage_answer_prefix(answer)
    if salvaged:
        return salvaged, media
    if _answer_looks_usable(answer):
        return (answer or "").strip(), media
    if draft and len(draft) >= 40:
        return draft, media
    if media and not want_office:
        return (
            "Собрал материалы (см. вложения). Краткий текст ответа не собрался — "
            "повтори запрос или уточни формат.",
            media,
        )
    if office_media and want_office:
        try:
            from infrastructure.office_autosave import draft_summary_ru

            return (
                draft_summary_ru(
                    {"ok": True, "built_path": office_media[-1], "path": office_media[-1]}
                ),
                media,
            )
        except Exception:
            name = Path(str(office_media[-1])).name
            return f"{OFFICE_AUTOSAVE_SUMMARY_RU} Файл: `{name}`.", media
    if want_office:
        return DELIVERABLE_GATE_FAIL_RU, media
    if want_files:
        return DELIVERABLE_GATE_FAIL_CODE_RU, media
    return DELIVERABLE_GATE_FAIL_CODE_RU, media


def looks_like_tool_intention_monologue(text: str) -> bool:
    raw = (text or "").strip()
    if len(raw) < 80:
        return False
    if looks_like_xml_tool_dump(raw):
        return False
    if looks_like_tool_json_overflow(raw):
        return True
    hits = len(_TOOL_INTENTION_RE.findall(raw))
    if hits >= 2:
        return True
    low = raw.lower()
    if hits >= 1 and (
        "actually" in low
        or "let me call" in low
        or "tool calls" in low
        or "i'll call" in low
        or "i will call" in low
    ):
        return True
    # Long English planning dump with tool names, almost no Cyrillic product text
    cyr = sum(1 for ch in raw if "а" <= ch.lower() <= "я" or ch in "ёЁ")
    if hits >= 1 and len(raw) > 1200 and cyr < max(40, len(raw) // 20):
        return True
    return False


def _tool_args_look_overflowed(msg: AIMessage) -> bool:
    for call in getattr(msg, "tool_calls", None) or []:
        if not isinstance(call, dict):
            continue
        args = call.get("args")
        if isinstance(args, dict):
            blob = json.dumps(args, ensure_ascii=False)
        else:
            blob = str(args or "")
        if looks_like_tool_json_overflow(blob) or len(blob) > 6000:
            return True
    return False


def _parse_tool_json_error(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return "parse tool call arguments" in msg or "failed to parse tool call" in msg


def _drop_trailing_monologue_ai(messages: list[Any]) -> list[Any]:
    out = list(messages)
    while out:
        last = out[-1]
        if not isinstance(last, AIMessage):
            break
        if getattr(last, "tool_calls", None):
            break
        text = extract_message_text(last)
        if looks_like_tool_intention_monologue(text) or looks_like_xml_tool_dump(text):
            out.pop()
            continue
        break
    return out


def _last_ai_is_monologue(messages: list[Any]) -> bool:
    last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last is None or getattr(last, "tool_calls", None):
        return False
    return looks_like_tool_intention_monologue(extract_message_text(last))


def _open_plan_step_titles(plan: dict[str, Any] | None) -> list[str]:
    if not plan:
        return []
    out: list[str] = []
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        st = str(step.get("status") or "").strip().lower()
        if st in {"done"}:
            continue
        title = str(step.get("title") or "").strip()
        if title:
            out.append(title[:120])
    return out


def _done_plan_step_titles(plan: dict[str, Any] | None) -> list[str]:
    if not plan:
        return []
    out: list[str] = []
    for step in plan.get("steps") or []:
        if not isinstance(step, dict):
            continue
        st = str(step.get("status") or "").strip().lower()
        if st != "done":
            continue
        title = str(step.get("title") or "").strip()
        if title:
            out.append(title[:120])
    return out


def opencode_plan_incomplete_message(
    plan: dict[str, Any] | None,
    open_titles: list[str],
    *,
    workspace_summary: str = "",
) -> str:
    done = _done_plan_step_titles(plan)
    lines = [
        OPENCODE_PLAN_INCOMPLETE_HEADER,
        "Completed steps:",
        ("- " + "\n- ".join(done[:8])) if done else "(none)",
        "Next pending step(s):",
        "- " + "\n- ".join((open_titles or [])[:8] or ["(unknown)"]),
    ]
    ws = (workspace_summary or "").strip()
    empty_ws = (not ws) or "(workspace empty" in ws.lower()
    has_repos = bool(ws) and "repos/" in ws.lower()
    if ws:
        lines.append("Current workspace files:")
        lines.append(ws[:800] + ("\n...(truncated)" if len(ws) > 800 else ""))
    if empty_ws:
        lines.append(
            "CRITICAL: workspace is EMPTY — you have NOT done sandbox work yet. "
            "Do NOT write a user-facing summary. "
            "If this is a git/PR task: workspace_bash `git clone` into repos/<name>, "
            "then (in MAX) delegate_subagent(role=\"code\", ...). "
            "If this is CSV/ETL: one short skeleton ≤1.5k "
            "(workspace_write downloads/… or scripts/…), then append chunks. "
            "Then plan_update_ with the path as evidence."
        )
    elif has_repos:
        lines.append(
            "Do NOT write a final answer yet. Continue in repos/<name>: edit, test, "
            "commit, fork/PR (or downloads/<repo>.patch). "
            "plan_update_ with repos/… or PR URL evidence. No CSV/ETL digression."
        )
    else:
        lines.append(
            "Do NOT write a final answer yet. Skeleton→append (≤1.5k per tool-arg) "
            "or workspace_run. Verify files on disk, plan_update_ with path evidence. "
            "Never re-dump multi-CSV into one tool-arg."
        )
    return "\n".join(lines)


def _merge_workspace_harvest(
    media_attachments: list[str] | None,
    *,
    user_id: str | int,
    data_dir: Path | None,
    since_mtime_ns: int,
) -> list[str]:
    media = list(media_attachments or [])
    try:
        from infrastructure.tools_workspace import ensure_workspace

        root = ensure_workspace(user_id, data_dir=data_dir)
        harvest_fn: Callable[..., list[str]] | None = None
        try:
            from infrastructure.tools_workspace import (  # type: ignore[attr-defined]
                harvest_workspace_deliverables as harvest_fn,
            )
        except ImportError:
            harvest_fn = None
        if harvest_fn is None:
            from infrastructure.tools_workspace import list_fresh_downloads as harvest_fn

        fresh = harvest_fn(root, since_mtime_ns=since_mtime_ns)
        if fresh:
            media = list(dict.fromkeys([*media, *[str(p) for p in fresh if str(p).strip()]]))
    except Exception:
        log.debug("workspace harvest merge skipped", exc_info=True)
    return media


def _path_is_fresh_file(path: str | Path, *, since_mtime_ns: int, min_bytes: int) -> bool:
    try:
        p = Path(path)
        if not p.is_file():
            return False
        st = p.stat()
        if int(st.st_size) < int(min_bytes):
            return False
        floor = max(0, int(since_mtime_ns or 0))
        if floor and int(st.st_mtime_ns) < floor:
            return False
        return True
    except OSError:
        return False


_PROMOTE_EXTS = frozenset({".csv", ".html", ".sql", ".json"})
_PROMOTE_SKIP_NAMES = frozenset({"content.md"})


def _promote_scripts_intermediates(
    *,
    user_id: str | int,
    data_dir: Path | None,
    since_mtime_ns: int,
) -> tuple[list[str], str]:
    """Copy fresh scripts/* deliverable-like files into downloads/ as last resort."""
    try:
        from infrastructure.tools_workspace import ensure_workspace

        root = ensure_workspace(user_id, data_dir=data_dir)
    except Exception:
        return [], ""
    scripts = root / "scripts"
    downloads = root / "downloads"
    if not scripts.is_dir():
        return [], ""
    downloads.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for p in scripts.iterdir():
        if not p.is_file():
            continue
        name = p.name
        low = name.lower()
        if low in _PROMOTE_SKIP_NAMES:
            continue
        if low.startswith("test_") or low.endswith("_test.py") or low.endswith("_test.js"):
            continue
        if p.suffix.lower() not in _PROMOTE_EXTS:
            continue
        if not _path_is_fresh_file(
            p, since_mtime_ns=since_mtime_ns, min_bytes=_HARVEST_OK_MIN_BYTES
        ):
            continue
        dest = downloads / name
        try:
            if dest.exists() and dest.stat().st_size > 0:
                copied.append(str(dest.resolve()))
                continue
            dest.write_bytes(p.read_bytes())
            copied.append(str(dest.resolve()))
        except OSError:
            continue
    if not copied:
        return [], ""
    note = (
        "Продукт в output/ не собран — прикладываю промежуточные файлы из scripts/ "
        f"({len(copied)} шт.)."
    )
    return copied, note


def filter_valid_turn_artifacts(
    media_paths: list[str] | None,
    *,
    want_office: bool,
    want_files: bool,
    since_mtime_ns: int = 0,
    min_bytes: int | None = None,
) -> list[str]:
    """Keep only real turn deliverables (mtime + size); drop content.md stubs for file tasks."""
    floor_bytes = (
        int(min_bytes)
        if min_bytes is not None
        else (_HARVEST_OK_MIN_BYTES if (want_office or want_files) else _VALID_ARTIFACT_MIN_BYTES)
    )
    out: list[str] = []
    for raw in media_paths or []:
        sp = str(raw or "").strip()
        if not sp or sp.startswith("pg://"):
            # pg:// images are valid non-file media when not requiring downloads/
            if sp.startswith("pg://") and not want_office and not want_files:
                out.append(sp)
            continue
        p = Path(sp)
        if p.name.lower() == "content.md" and (want_office or want_files):
            continue
        if want_office:
            if p.suffix.lower() not in _OFFICE_MEDIA_EXTS:
                continue
            if not _path_is_fresh_file(p, since_mtime_ns=since_mtime_ns, min_bytes=_VALID_ARTIFACT_MIN_BYTES):
                continue
        elif want_files:
            if not _path_is_fresh_file(p, since_mtime_ns=since_mtime_ns, min_bytes=floor_bytes):
                continue
        else:
            if not sp.startswith("pg://") and not _path_is_fresh_file(
                p, since_mtime_ns=since_mtime_ns, min_bytes=_VALID_ARTIFACT_MIN_BYTES
            ):
                continue
        out.append(sp)
    return out


def turn_missing_required_artifacts(
    *,
    user_id: str | int,
    data_dir: Path | None,
    media_attachments: list[str] | None,
    want_office: bool,
    want_files: bool,
    since_mtime_ns: int,
) -> bool:
    if not want_office and not want_files:
        return False
    media = _merge_workspace_harvest(
        list(media_attachments or []),
        user_id=user_id,
        data_dir=data_dir,
        since_mtime_ns=since_mtime_ns,
    )
    valid = filter_valid_turn_artifacts(
        media,
        want_office=want_office,
        want_files=want_files,
        since_mtime_ns=since_mtime_ns,
    )
    return not bool(valid)


def opencode_missing_artifacts_message(
    *,
    want_office: bool,
    workspace_summary: str = "",
) -> str:
    kind = "office (.docx/.xlsx/.pdf)" if want_office else "downloads/ artifacts (CSV/SQL/HTML/PY/…)"
    lines = [
        OPENCODE_ARTIFACTS_MISSING_HEADER,
        f"Plan may look 'done' but this turn has no valid {kind} on disk.",
        "Do NOT write a user-facing essay. Do NOT dump a giant ETL into one tool-arg.",
        "Create SHORT skeleton file(s) ≤1.5k → append chunks → workspace_run → "
        "plan_update_(id, 'done', evidence='downloads/….ext').",
    ]
    ws = (workspace_summary or "").strip()
    if ws:
        lines.append("Current workspace files:")
        lines.append(ws[:800] + ("\n...(truncated)" if len(ws) > 800 else ""))
    return "\n".join(lines)


def _safe_user_answer(answer: str, messages: list[Any]) -> str:
    text = (answer or "").strip() or _extract_answer(messages)
    if not text:
        last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
        if last is not None and looks_like_xml_tool_dump(extract_message_text(last)):
            return XML_TOOL_FALLBACK_RU
        return ""
    if looks_like_xml_tool_dump(text) or text.lstrip().lower().startswith("<tool_call"):
        cleaned = strip_xml_tool_calls(text)
        if cleaned and not looks_like_xml_tool_dump(cleaned):
            return _strip_meta_test_report(cleaned)
        return XML_TOOL_FALLBACK_RU
    if looks_like_tool_intention_monologue(text):
        return COT_MONOLOGUE_FALLBACK_RU
    return _strip_meta_test_report(text)


def _replace_last_ai(messages: list[Any], new_ai: AIMessage) -> list[Any]:
    out = list(messages)
    for i in range(len(out) - 1, -1, -1):
        if isinstance(out[i], AIMessage):
            out[i] = new_ai
            return out
    out.append(new_ai)
    return out


def _continue_after_xml_tool_dump(
    *,
    agent: Any,
    messages: list[Any],
    max_steps: int,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> list[Any]:
    last = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last is None:
        return messages
    if getattr(last, "tool_calls", None):
        return messages
    text = extract_message_text(last)
    if not looks_like_xml_tool_dump(text):
        return messages
    recovered = recover_aimessage_xml_tool_calls(last)
    if recovered is None or not getattr(recovered, "tool_calls", None):
        return messages
    if on_step:
        try:
            on_step(
                {
                    "phase": "xml_tool_recover",
                    "detail": "post-invoke promote + continue",
                }
            )
        except Exception:
            pass
    cont_msgs = _replace_last_ai(messages, recovered)
    try:
        nxt = agent.invoke(
            {"messages": cont_msgs},
            config={"recursion_limit": max(32, max_steps * 6)},
        )
        return list(nxt.get("messages") or cont_msgs)
    except Exception as exc:  # noqa: BLE001
        log.warning("[harness] xml dump continue failed: %s", exc)
        return cont_msgs


def _build_trace(messages: list[Any]) -> list[dict[str, Any]]:
    trace: list[dict[str, Any]] = []
    step = 0
    pending_calls: dict[str, dict[str, Any]] = {}
    for msg in messages:
        if isinstance(msg, AIMessage):
            text_preview = extract_message_text(msg)[:400]
            if getattr(msg, "tool_calls", None):
                for call in msg.tool_calls or []:
                    step += 1
                    call_id = str(call.get("id") or call.get("name") or step)
                    entry = {
                        "step": step,
                        "tool": call.get("name"),
                        "args": json.dumps(call.get("args") or {}, ensure_ascii=False)[:500],
                        "result": "",
                        "text": text_preview,
                    }
                    pending_calls[call_id] = entry
                    trace.append(entry)
            elif text_preview:
                step += 1
                trace.append({"step": step, "tool": None, "args": "", "result": "", "text": text_preview})
        elif isinstance(msg, ToolMessage):
            call_id = str(getattr(msg, "tool_call_id", "") or "")
            entry = pending_calls.get(call_id)
            content = msg.content if isinstance(msg.content, str) else str(msg.content)
            if entry is not None:
                entry["result"] = content[:1500]
            else:
                step += 1
                trace.append(
                    {
                        "step": step,
                        "tool": getattr(msg, "name", "tool"),
                        "args": "",
                        "result": content[:1500],
                        "text": "",
                    }
                )
    return trace


def _collect_media_from_text(text: str, out: list[str]) -> None:
    for match in _MEDIA_PATH_RE.finditer(text):
        path = match.group(1)
        if path.startswith("~"):
            path = str(Path.home() / path[1:].lstrip("/"))
        if Path(path).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            out.append(path)


_MEDIA_ATTACH_RE = re.compile(
    r'"media_attachments"\s*:\s*\[(.*?)\]',
    re.DOTALL,
)
_MEDIA_PATH_QUOTED_RE = re.compile(
    r'"(pg://media/[^"]+|[^"]+\.(?:png|jpg|jpeg|webp|gif|pdf|txt|md|csv|docx|xlsx|zip|'
    r'py|sql|json|yaml|yml|html|toml|xml|mp4|webm|mov|ogg|oga|opus|mp3|wav|m4a))"'
)
_MEDIA_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".pdf",
    ".docx",
    ".xlsx",
    ".txt",
    ".md",
    ".csv",
    ".py",
    ".sql",
    ".json",
    ".yaml",
    ".yml",
    ".html",
    ".zip",
    ".toml",
    ".xml",
    ".mp4",
    ".webm",
    ".mov",
    ".ogg",
    ".oga",
    ".opus",
    ".mp3",
    ".wav",
    ".m4a",
}


def collect_media_attachments(messages: list[Any]) -> list[str]:
    seen: set[str] = set()
    paths: list[str] = []

    def _add(p: str) -> None:
        item = (p or "").strip()
        if not item or item in seen:
            return
        # Skip JSON relative script paths without media meaning unless absolute/pg/workspace file.
        if item.startswith("scripts/") and not Path(item).is_file():
            return
        seen.add(item)
        paths.append(item)

    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue
        raw = msg.content if isinstance(msg.content, str) else str(msg.content or "")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            data = None
        if isinstance(data, dict):
            extras = data.get("media_attachments") or data.get("images") or []
            if isinstance(extras, list):
                for item in extras:
                    _add(str(item))
            for key in ("image_path", "screenshot_path"):
                _add(str(data.get(key) or ""))
            # path only if it looks like media / downloads deliverable
            p = str(data.get("path") or "").strip()
            if (
                p.startswith("pg://")
                or p.startswith("downloads/")
                or Path(p).suffix.lower() in _MEDIA_SUFFIXES
            ):
                if p.startswith("downloads/") or p.startswith("pg://") or Path(p).is_file():
                    _add(p)
        else:
            # Compacted/broken JSON: salvage media_attachments array if still present.
            m = _MEDIA_ATTACH_RE.search(raw)
            if m:
                for q in _MEDIA_PATH_QUOTED_RE.finditer(m.group(1)):
                    _add(q.group(1))
        buf: list[str] = []
        _collect_media_from_text(raw, buf)
        for p in buf:
            _add(p)
    return paths


def collect_media_attachments_current_turn(
    messages: list[Any],
    *,
    after_index: int | None = None,
) -> list[str]:
    """ToolMessage media for this turn.

    Prefer ``after_index`` = len(prior) so gate/repair HumanMessages do not drop
    files produced earlier in the same turn. Falls back to the last HumanMessage
    only when after_index is unset.
    """
    if after_index is not None:
        start = max(0, int(after_index))
        return collect_media_attachments(messages[start:])
    start = 0
    for i, msg in enumerate(messages):
        if isinstance(msg, HumanMessage):
            start = i
    return collect_media_attachments(messages[start:])


def _continue_truncated_answer(
    *,
    llm: Any,
    messages: list[Any],
    max_continuations: int = 2,
) -> tuple[str, list[Any], bool, str]:
    """Returns (answer, messages, needs_tool_json_repair, overflow_blob)."""
    answer = _extract_answer(messages)
    overflow_blob = ""
    if not answer:
        return answer, messages, False, ""
    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last_ai is None:
        return answer, messages, False, ""
    reason = finish_reason_of(last_ai)
    if reason not in {"length", "max_tokens", "max_length"}:
        return answer, messages, False, ""
    overflow = looks_like_tool_json_overflow(answer) or _tool_args_look_overflowed(last_ai)
    if overflow:
        log.info("[harness] skip length-continue: tool-arg JSON overflow / office dump")
        return answer, messages, True, answer
    # Narrating tool calls then hitting length → do NOT glue more CoT.
    if looks_like_tool_intention_monologue(answer):
        log.info("[harness] skip length-continue for tool-intention monologue")
        return answer, messages, True, ""

    chunks = [answer]
    working = list(messages)
    needs_repair = False
    cont_llm = llm
    try:
        if hasattr(llm, "bind"):
            cont_llm = llm.bind(tool_choice="none")
    except Exception:  # noqa: BLE001
        cont_llm = llm
    for i in range(max_continuations):
        log.info("[harness] output-limit continuation %s/%s", i + 1, max_continuations)
        cont_msgs = working + [HumanMessage(content=CONTINUE_AFTER_OUTPUT_LIMIT)]
        try:
            with track_inflight(_llm_model_name(llm)):
                resp = cont_llm.invoke(cont_msgs)
        except Exception as exc:  # noqa: BLE001
            log.warning("[harness] continuation failed: %s", exc)
            if _parse_tool_json_error(exc) or looks_like_tool_json_overflow(str(exc)):
                needs_repair = True
                overflow_blob = str(exc)
            break
        try:
            from infrastructure.local_llm import extract_prompt_cache_stats

            stats = extract_prompt_cache_stats(resp)
            if stats.get("prompt_tokens") or stats.get("cached_tokens"):
                log.info(
                    "[harness] prompt_cache hit=%s prompt=%s completion=%s cont=%s",
                    int(stats.get("cached_tokens") or 0),
                    int(stats.get("prompt_tokens") or 0),
                    int(stats.get("completion_tokens") or 0),
                    i + 1,
                )
        except Exception:  # noqa: BLE001
            pass
        piece = extract_message_text(resp)
        if not piece:
            break
        if looks_like_tool_json_overflow(piece) or looks_like_tool_intention_monologue(piece):
            log.info("[harness] stop length-continue: continuation is overflow/monologue")
            needs_repair = True
            overflow_blob = piece
            break
        chunks.append(piece)
        working = cont_msgs + [resp]
        if finish_reason_of(resp) not in {"length", "max_tokens", "max_length"}:
            break
    return "".join(chunks), working, needs_repair, overflow_blob


def _repair_tool_intention_monologue(
    *,
    agent: Any,
    messages: list[Any],
    max_steps: int,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    max_attempts: int = 2,
    extra_nudge: str = "",
) -> tuple[list[Any], str]:
    attempts = max(1, int(max_attempts))
    for attempt in range(attempts):
        if not _last_ai_is_monologue(messages):
            break
        if on_step:
            try:
                on_step(
                    {
                        "phase": "cot_repair",
                        "detail": f"tool_intention_monologue:{attempt + 1}/{attempts}",
                    }
                )
            except Exception:
                pass
        messages = _drop_trailing_monologue_ai(messages)
        nudge = TOOL_INTENTION_REPAIR_MSG if attempt == 0 else COT_FINISH_PLAN_MSG
        if extra_nudge and attempt == attempts - 1:
            nudge = f"{nudge}\n{extra_nudge.strip()}"
        repair_messages = list(messages) + [HumanMessage(content=nudge)]
        try:
            repair = agent.invoke(
                {"messages": repair_messages},
                config={"recursion_limit": max(24, max_steps * 4)},
            )
            messages = list(repair.get("messages") or messages)
            messages = _continue_after_xml_tool_dump(
                agent=agent,
                messages=messages,
                max_steps=max_steps,
                on_step=on_step,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("[harness] cot repair failed attempt=%s: %s", attempt + 1, exc)
            break
    return messages, _extract_answer(messages)


def _resolve_llm(
    llm: Any | None,
    *,
    model: str,
    max_tokens: int,
    prompt_cache_key: str = "",
    role: str = "",
    coding: bool = False,
) -> Any:
    if llm is not None:
        return llm
    from infrastructure.local_llm import make_chat_openai, resolve_model_profile

    chosen = (model or "").strip() or "qwen4-35b-iq2"
    profile = resolve_model_profile(chosen, role=role, coding=coding)
    return make_chat_openai(
        chosen,
        thinking=bool(profile["thinking"]),
        reasoning_effort=profile["reasoning_effort"],
        temperature=float(profile.get("temperature", 0.2)),
        max_tokens=max_tokens,
        prompt_cache_key=prompt_cache_key,
    )


def run_bot_agent_loop(
    *,
    user_id: str | int,
    ui_mode: int,
    task: str,
    tools: list[Any],
    llm: Any | None = None,
    model: str = "",
    system_prompt: str = "",
    max_steps: int = 12,
    max_tokens: int = 1200,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    enable_history: bool | None = None,
    enable_headroom: bool | None = None,
    data_dir: Path | None = None,
    max_continuations: int = 2,
    chat_max: bool = False,
    turn_id: str = "",
    intent_task: str | None = None,
    force_files: bool = False,
    context_limit: int | None = None,
    coding: bool = False,
    role: str = "",
) -> dict[str, Any]:
    try:
        from infrastructure.tools_external import set_media_user_id

        set_media_user_id(int(user_id))
    except Exception:
        pass
    context_id = resolve_context_id(ui_mode, chat_max=bool(chat_max) and int(ui_mode) == 4)
    use_history = history_enabled() if enable_history is None else bool(enable_history)
    tool_step: dict[str, Any] = {"n": 0, "doom_loop": 0}
    chosen = (model or "").strip() or "qwen4-35b-iq2"
    tid = (turn_id or "").strip()
    est_input = max(500, (len(system_prompt) + len(task)) // 4)
    use_max_ctx = bool(chat_max) and int(ui_mode) == 4
    model_ctx = min(
        (
            int(context_limit)
            if context_limit is not None and int(context_limit) > 0
            else headroom_model_limit(chat_max=use_max_ctx)
        ),
        llm_slot_context_limit(),
    )
    dyn_max = compute_dynamic_output_limit(
        max_tokens,
        input_tokens=est_input,
        context_limit=model_ctx,
    )
    # One key for the whole turn so every LLM round / repair shares the same prefix route.
    # Headroom may shorten history mid-turn; system+tools schemas stay a stable prefix.
    try:
        from infrastructure.local_llm import build_prompt_cache_key

        cache_key = build_prompt_cache_key(
            user_id,
            ui_mode,
            chat_max=bool(chat_max) and int(ui_mode) == 4,
            model=chosen,
        )
    except Exception:
        cache_key = ""
    resolved_llm = _resolve_llm(
        llm,
        model=chosen,
        max_tokens=dyn_max,
        prompt_cache_key=cache_key,
        role=role,
        coding=coding,
    )
    tool_names = {
        str(getattr(t, "name", None) or getattr(t, "__name__", "") or "")
        for t in (tools or [])
    }
    budget_mw = ToolBudgetMiddleware(
        max_tool_steps=max_steps,
        counter=tool_step,
        on_step=on_step,
        user_id=user_id,
        data_dir=data_dir,
        chat_max=bool(chat_max) and int(ui_mode) == 4,
        turn_id=tid,
        has_delegate_subagent="delegate_subagent" in tool_names,
    )

    middleware: list[Any] = [InflightMiddleware(model_name=chosen)]
    use_headroom = headroom_enabled() if enable_headroom is None else bool(enable_headroom)
    if use_headroom:
        middleware.append(
            HeadroomCompressMiddleware(
                model_name=chosen,
                model_limit=model_ctx,
                protect_recent=4,
                enabled=True,
            )
        )
    middleware.append(budget_mw)

    agent = create_agent(
        model=resolved_llm,
        tools=list(tools),
        system_prompt=system_prompt or "You are a helpful Telegram assistant.",
        middleware=middleware,
    )

    prior: list[Any] = []
    if use_history:
        try:
            maybe_aggressively_compress_session(
                user_id,
                context_id,
                data_dir=data_dir,
                model=chosen,
                reason="pre_turn_full",
            )
        except Exception:  # noqa: BLE001
            pass
        prior = load_session_messages(user_id, context_id, data_dir=data_dir)
    prior_len = len(prior)
    invoke_messages: list[Any] = list(prior) + [HumanMessage(content=task)]
    turn_start_mtime_ns = 0
    try:
        import time as _time

        turn_start_mtime_ns = int(_time.time_ns())
    except Exception:
        turn_start_mtime_ns = 0

    # Intent from original user task only — harness tails ([CODING TASK] etc.) must not
    # flip office_intent via words like docx/реферат in the ban text.
    intent_src = (intent_task if intent_task is not None else task) or ""
    try:
        from infrastructure.deliverable_preview import (
            file_artifact_intent as _file_artifact_intent,
            office_intent as _office_intent,
            strip_harness_task_noise as _strip_intent,
        )

        intent_clean = _strip_intent(intent_src) or intent_src
        want_office = bool(_office_intent(intent_clean))
        want_files = (
            bool(_file_artifact_intent(intent_clean)) or bool(force_files)
        ) and not want_office
    except Exception:
        want_office = False
        want_files = bool(force_files)

    office_rescue: dict[str, Any] | None = None
    code_rescue: dict[str, Any] | None = None
    try:
        raise_if_cancelled(user_id)
        result = agent.invoke(
            {"messages": invoke_messages},
            config={"recursion_limit": max(64, max_steps * 12)},
        )
    except TurnCancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        if _parse_tool_json_error(exc) or looks_like_tool_json_overflow(str(exc)):
            log.warning("[harness] invoke tool-JSON parse fail; rescue: %s", exc)
            if want_office:
                office_rescue = _office_rescue_from_blobs(
                    user_id,
                    str(exc),
                    data_dir=data_dir,
                    chat_max=bool(chat_max),
                    build=want_office,
                    context_id=context_id,
                )
            code_rescue = _code_rescue_from_blobs(
                user_id, str(exc), data_dir=data_dir
            )
            nudge = _overflow_nudge_for_task(
                want_office=want_office,
                office_rescue=office_rescue,
                code_rescue=code_rescue,
            )
            try:
                result = agent.invoke(
                    {
                        "messages": list(invoke_messages)
                        + [HumanMessage(content=nudge)]
                    },
                    config={"recursion_limit": max(64, max_steps * 12)},
                )
            except Exception as exc2:  # noqa: BLE001
                if office_rescue and (
                    office_rescue.get("media_attachments")
                    or office_rescue.get("draft_text")
                ):
                    media = list(office_rescue.get("media_attachments") or [])
                    try:
                        from infrastructure.office_autosave import draft_summary_ru

                        ans = draft_summary_ru(office_rescue)
                    except Exception:
                        name = Path(str(media[-1])).name if media else "content.md"
                        ans = f"{OFFICE_AUTOSAVE_SUMMARY_RU} Файл: `{name}`."
                    draft = str(office_rescue.get("draft_text") or "").strip()
                    if not want_office and draft and len(draft) >= 40:
                        ans = draft
                    return {
                        "ok": True,
                        "answer": ans,
                        "steps": 0,
                        "trace": [],
                        "context_id": context_id,
                        "ui_mode": ui_mode,
                        "model": chosen,
                        "max_tokens": dyn_max,
                        "doom_loop": False,
                        "media_attachments": media,
                        "office_rescue": office_rescue,
                    }
                if code_rescue and code_rescue.get("ok"):
                    return {
                        "ok": True,
                        "answer": (
                            f"Сохранил черновик скрипта в `{code_rescue.get('path')}`. "
                            "Повтори/продолжи — не пихай CSV в jupyter_exec."
                        ),
                        "steps": 0,
                        "trace": [],
                        "context_id": context_id,
                        "ui_mode": ui_mode,
                        "model": chosen,
                        "max_tokens": dyn_max,
                        "doom_loop": False,
                        "media_attachments": [],
                        "code_rescue": code_rescue,
                    }
                return {
                    "ok": False,
                    "error": f"langgraph error: {exc2}",
                    "context_id": context_id,
                    "ui_mode": ui_mode,
                    "trace": [],
                    "media_attachments": [],
                }
        else:
            return {
                "ok": False,
                "error": f"langgraph error: {exc}",
                "context_id": context_id,
                "ui_mode": ui_mode,
                "trace": [],
                "media_attachments": [],
            }

    messages = list(result.get("messages") or [])
    # Salvage oversized native/XML workspace_write tool_calls before more loops.
    try:
        from infrastructure.office_autosave import (
            maybe_rewrite_oversized_workspace_tool_calls,
            repair_nudge_after_autosave,
        )

        for i in range(len(messages) - 1, -1, -1):
            msg = messages[i]
            if not isinstance(msg, AIMessage):
                continue
            fixed, saved = maybe_rewrite_oversized_workspace_tool_calls(
                msg,
                user_id=user_id,
                data_dir=data_dir,
                build=want_office,
                context_id=context_id,
            )
            if saved and saved.get("ok"):
                messages[i] = fixed
                saved_mode = str(saved.get("mode") or "").strip().lower()
                # NEVER route code/ETL salvage into office_rescue / content.md path.
                if saved_mode == "code" or (not want_office and want_files):
                    if code_rescue is None:
                        code_rescue = {
                            "ok": True,
                            "path": saved.get("path") or "scripts/etl_seed.py",
                            "chars": saved.get("chars"),
                        }
                    if on_step:
                        try:
                            on_step(
                                {
                                    "phase": "code_autosave",
                                    "detail": (
                                        f"chars={saved.get('chars')} "
                                        f"path={saved.get('path')}"
                                    ),
                                }
                            )
                        except Exception:
                            pass
                    try:
                        from infrastructure.code_autosave import code_overflow_nudge

                        messages = list(messages) + [
                            HumanMessage(content=code_overflow_nudge(code_rescue))
                        ]
                    except Exception:
                        pass
                elif want_office:
                    if office_rescue is None:
                        try:
                            from infrastructure.office_autosave import (
                                CONTENT_REL,
                                autosave_and_build_docx,
                            )
                            from infrastructure.tools_workspace import workspace_read

                            body = workspace_read(
                                user_id, CONTENT_REL, data_dir=data_dir
                            )
                            if body and not str(body).startswith("TOOL_ERROR"):
                                office_rescue = autosave_and_build_docx(
                                    user_id,
                                    str(body),
                                    data_dir=data_dir,
                                    chat_max=bool(chat_max),
                                    context_id=context_id,
                                )
                            else:
                                office_rescue = saved
                        except Exception as exc:  # noqa: BLE001
                            log.warning("[harness] rebuild after rewrite failed: %s", exc)
                            office_rescue = saved
                    if on_step:
                        try:
                            on_step(
                                {
                                    "phase": "office_autosave",
                                    "detail": (
                                        f"chars={saved.get('chars')} "
                                        f"mode={saved.get('mode') or 'office'}"
                                    ),
                                }
                            )
                        except Exception:
                            pass
                    if office_rescue and (
                        office_rescue.get("media_attachments")
                        or office_rescue.get("draft_text")
                        or office_rescue.get("ok")
                    ):
                        messages = list(messages) + [
                            HumanMessage(
                                content=repair_nudge_after_autosave(office_rescue)
                            )
                        ]
                else:
                    # Chat draft only — still not office binaries.
                    if on_step:
                        try:
                            on_step(
                                {
                                    "phase": "draft_autosave",
                                    "detail": f"chars={saved.get('chars')}",
                                }
                            )
                        except Exception:
                            pass
            break
    except Exception:  # noqa: BLE001
        log.debug("oversized tool rewrite skipped", exc_info=True)

    messages = _continue_after_xml_tool_dump(
        agent=agent,
        messages=messages,
        max_steps=max_steps,
        on_step=on_step,
    )
    messages, _ = _repair_tool_intention_monologue(
        agent=agent,
        messages=messages,
        max_steps=max_steps,
        on_step=on_step,
        max_attempts=2,
    )
    trace = _build_trace(messages)
    answer, messages, need_json_repair, overflow_blob = _continue_truncated_answer(
        llm=resolved_llm,
        messages=messages,
        max_continuations=max(0, int(max_continuations)),
    )
    if need_json_repair or looks_like_tool_json_overflow(answer or "") or overflow_blob:
        if on_step:
            try:
                on_step(
                    {
                        "phase": "tool_json_repair",
                        "detail": "office" if want_office else "sandbox_code",
                    }
                )
            except Exception:
                pass
        overflow_bits = (
            overflow_blob,
            answer or "",
            extract_message_text(
                next(
                    (m for m in reversed(messages) if isinstance(m, AIMessage)),
                    AIMessage(content=""),
                )
            ),
        )
        # Code/ETL tasks: ONLY code salvage. Office path is for explicit docx/xlsx/pdf.
        if not want_office:
            if code_rescue is None:
                code_rescue = _code_rescue_from_blobs(
                    user_id, *overflow_bits, data_dir=data_dir
                )
        elif office_rescue is None:
            office_rescue = _office_rescue_from_blobs(
                user_id,
                *overflow_bits,
                data_dir=data_dir,
                chat_max=bool(chat_max),
                build=True,
                context_id=context_id,
            )
        messages = _drop_trailing_monologue_ai(messages)
        nudge = _overflow_nudge_for_task(
            want_office=want_office,
            office_rescue=office_rescue if want_office else None,
            code_rescue=code_rescue,
        )
        # Summary-only when office binary already built (never for code tasks).
        _rescue_media = [
            str(p)
            for p in (office_rescue or {}).get("media_attachments") or []
            if str(p).strip()
        ]
        _office_built = any(
            Path(p).suffix.lower() in _OFFICE_MEDIA_EXTS for p in _rescue_media
        )
        ready_summary = bool(want_office and office_rescue and _office_built)
        if ready_summary:
            try:
                cont_llm = resolved_llm
                if hasattr(resolved_llm, "bind"):
                    cont_llm = resolved_llm.bind(tool_choice="none")
                with track_inflight(chosen):
                    resp = cont_llm.invoke(
                        list(messages) + [HumanMessage(content=nudge)]
                    )
                piece = extract_message_text(resp)
                if piece and not looks_like_tool_json_overflow(piece):
                    answer = piece
                    messages = list(messages) + [resp]
                elif not want_office:
                    draft = str((office_rescue or {}).get("draft_text") or "").strip()
                    if draft:
                        answer = draft
            except Exception as exc:  # noqa: BLE001
                log.warning("[harness] summary-after-autosave failed: %s", exc)
                if not want_office:
                    draft = str((office_rescue or {}).get("draft_text") or "").strip()
                    if draft:
                        answer = draft
        else:
            repair_messages = list(messages) + [HumanMessage(content=nudge)]
            try:
                repair = agent.invoke(
                    {"messages": repair_messages},
                    config={"recursion_limit": max(48, max_steps * 8)},
                )
                messages = list(repair.get("messages") or messages)
                messages = _continue_after_xml_tool_dump(
                    agent=agent,
                    messages=messages,
                    max_steps=max_steps,
                    on_step=on_step,
                )
                messages, _ = _repair_tool_intention_monologue(
                    agent=agent,
                    messages=messages,
                    max_steps=max_steps,
                    on_step=on_step,
                    max_attempts=1,
                    extra_nudge=nudge,
                )
                trace = _build_trace(messages)
                answer, messages, _, _ = _continue_truncated_answer(
                    llm=resolved_llm,
                    messages=messages,
                    max_continuations=1,
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("[harness] tool-JSON overflow repair failed: %s", exc)
                if want_office and office_rescue is None:
                    office_rescue = _office_rescue_from_blobs(
                        user_id,
                        str(exc),
                        answer or "",
                        data_dir=data_dir,
                        chat_max=bool(chat_max),
                        build=True,
                        context_id=context_id,
                    )
                elif not want_office and code_rescue is None:
                    code_rescue = _code_rescue_from_blobs(
                        user_id, str(exc), answer or "", data_dir=data_dir
                    )
                # Stop retrying the same giant write this turn — salvage is enough.
                if (
                    not want_office
                    and code_rescue
                    and code_rescue.get("ok")
                    and (
                        not (answer or "").strip()
                        or looks_like_tool_json_overflow(answer or "")
                    )
                ):
                    path = str(code_rescue.get("path") or "scripts/etl_seed.py")
                    answer = (
                        f"Сохранил черновик скрипта в `{path}`. "
                        "Продолжи через append/workspace_edit; CSV/PNG пиши в `output/`."
                    )
    media_attachments = collect_media_attachments_current_turn(messages, after_index=prior_len)
    if want_office:
        media_attachments, answer, _rescued = _merge_office_rescue(
            media_attachments=media_attachments,
            answer=answer or "",
            rescue=office_rescue,
            want_office=True,
        )
        if _rescued and on_step:
            try:
                on_step({"phase": "office_rescue", "detail": "docx_built"})
            except Exception:
                pass
    elif code_rescue and code_rescue.get("ok") and on_step:
        try:
            on_step(
                {
                    "phase": "code_autosave",
                    "detail": f"path={code_rescue.get('path')}",
                }
            )
        except Exception:
            pass
    clarify_payload = None
    try:
        from infrastructure.tools_clarify import extract_clarify_from_trace

        clarify_payload = extract_clarify_from_trace(trace)
        if not clarify_payload:
            clarify_payload = tool_step.get("clarify_pause")
    except Exception:
        clarify_payload = tool_step.get("clarify_pause")
    plan_gate: dict[str, Any] | None = None
    sandbox_gate: dict[str, Any] | None = None

    if trace_has_sandbox_failures(trace):
        budget_mw.grant_repair_budget(6)
        sandbox_gate = {"ok": False, "summary": sandbox_fail_summary(trace)}
        if on_step:
            try:
                on_step({"phase": "sandbox_gate", "detail": sandbox_gate["summary"][:160]})
            except Exception:
                pass
        repair_messages = list(messages) + [HumanMessage(content=SANDBOX_GATE_MSG)]
        try:
            repair = agent.invoke(
                {"messages": repair_messages},
                config={"recursion_limit": max(32, max_steps * 6)},
            )
            messages = list(repair.get("messages") or messages)
            messages = _continue_after_xml_tool_dump(
                agent=agent,
                messages=messages,
                max_steps=max_steps,
                on_step=on_step,
            )
            trace = _build_trace(messages)
            answer, messages, _, _ = _continue_truncated_answer(
                llm=resolved_llm,
                messages=messages,
                max_continuations=1,
            )
            media_attachments = collect_media_attachments_current_turn(messages, after_index=prior_len)
            sandbox_gate = {
                "ok": not trace_has_sandbox_failures(trace),
                "summary": sandbox_fail_summary(trace),
                "repaired": True,
            }
        except Exception as exc:  # noqa: BLE001
            log.warning("sandbox gate repair failed: %s", exc)

    try:
        from infrastructure import agent_planner

        plan = agent_planner.get_plan(user_id, turn_id=tid)
        # JEV only audits steps the agent already marked done — never invents done
        # from TRACE/essay, and never auto-closes pending steps.
        if plan and plan.get("steps"):
            claimed = []
            for i, s in enumerate(plan.get("steps") or []):
                if not isinstance(s, dict):
                    continue
                if str(s.get("status") or "").strip().lower() != "done":
                    continue
                claimed.append(int(s.get("id")) if s.get("id") is not None else i)
            if claimed:
                plan_gate = agent_planner.verify_plan_completion_with_jev(
                    user_id,
                    turn_id=tid,
                    draft_answer=answer or _extract_answer(messages),
                    trace=trace,
                    return_model=chosen,
                    only_step_ids=claimed,
                )
                if isinstance(plan_gate, dict) and plan_gate.get("ok") is False:
                    budget_mw.grant_repair_budget(6)
                    failed = list(plan_gate.get("failed_steps") or [])
                    feedback = agent_planner.feedback_for_failed_steps(plan, failed)
                    if trace_has_sandbox_failures(trace):
                        feedback = (
                            f"{feedback}\n[Sandbox Gate]: {sandbox_fail_summary(trace)}"
                        )
                    agent_planner.apply_jev_plan_scores(
                        user_id, plan_gate, turn_id=tid
                    )
                    if on_step:
                        try:
                            on_step(
                                {
                                    "phase": "plan",
                                    "plan": agent_planner.get_plan(user_id, turn_id=tid),
                                }
                            )
                        except Exception:
                            pass
                    repair_messages = list(messages) + [HumanMessage(content=feedback)]
                    try:
                        repair = agent.invoke(
                            {"messages": repair_messages},
                            config={"recursion_limit": max(32, max_steps * 6)},
                        )
                        messages = list(repair.get("messages") or messages)
                        messages = _continue_after_xml_tool_dump(
                            agent=agent,
                            messages=messages,
                            max_steps=max_steps,
                            on_step=on_step,
                        )
                        trace = _build_trace(messages)
                        answer, messages, _, _ = _continue_truncated_answer(
                            llm=resolved_llm,
                            messages=messages,
                            max_continuations=1,
                        )
                        media_attachments = collect_media_attachments_current_turn(
                            messages, after_index=prior_len
                        )
                        plan_gate = agent_planner.verify_plan_completion_with_jev(
                            user_id,
                            turn_id=tid,
                            draft_answer=answer or _extract_answer(messages),
                            trace=trace,
                            return_model=chosen,
                        )
                        if isinstance(plan_gate, dict):
                            agent_planner.apply_jev_plan_scores(
                                user_id, plan_gate, turn_id=tid
                            )
                    except Exception as exc:  # noqa: BLE001
                        log.warning("plan gate repair failed: %s", exc)
                elif isinstance(plan_gate, dict) and on_step:
                    try:
                        on_step(
                            {
                                "phase": "plan",
                                "plan": agent_planner.get_plan(user_id, turn_id=tid),
                            }
                        )
                    except Exception:
                        pass
    except Exception:  # noqa: BLE001
        log.debug("plan gate skipped", exc_info=True)

    cot_continue_payload: dict[str, Any] | None = None
    open_titles: list[str] = []
    try:
        from infrastructure import agent_planner

        plan_now = agent_planner.get_plan(user_id, turn_id=tid)
        open_titles = _open_plan_step_titles(plan_now)
        missing_artifacts = turn_missing_required_artifacts(
            user_id=user_id,
            data_dir=data_dir,
            media_attachments=media_attachments,
            want_office=want_office,
            want_files=want_files,
            since_mtime_ns=turn_start_mtime_ns,
        )
        # Open steps OR fake-done without files: continue even without CoT monologue.
        if open_titles or missing_artifacts:
            for round_i in range(2):
                plan_now = agent_planner.get_plan(user_id, turn_id=tid)
                open_titles = _open_plan_step_titles(plan_now)
                missing_artifacts = turn_missing_required_artifacts(
                    user_id=user_id,
                    data_dir=data_dir,
                    media_attachments=media_attachments,
                    want_office=want_office,
                    want_files=want_files,
                    since_mtime_ns=turn_start_mtime_ns,
                )
                if not open_titles and not missing_artifacts:
                    break
                detail = (
                    f"opencode_plan_incomplete:{round_i + 1}/2"
                    if open_titles
                    else f"opencode_artifacts_missing:{round_i + 1}/2"
                )
                if on_step:
                    try:
                        on_step({"phase": "cot_repair", "detail": detail})
                    except Exception:
                        pass
                budget_mw.grant_repair_budget(8)
                ws_summary = ""
                try:
                    from infrastructure.tools_workspace import workspace_list

                    ws_summary = workspace_list(user_id, data_dir=data_dir)
                except Exception:
                    ws_summary = ""
                if open_titles:
                    nudge = opencode_plan_incomplete_message(
                        plan_now,
                        open_titles,
                        workspace_summary=ws_summary,
                    )
                    if missing_artifacts:
                        nudge = (
                            nudge
                            + "\n"
                            + opencode_missing_artifacts_message(
                                want_office=want_office,
                                workspace_summary="",
                            )
                        )
                else:
                    nudge = opencode_missing_artifacts_message(
                        want_office=want_office,
                        workspace_summary=ws_summary,
                    )
                messages = _drop_trailing_monologue_ai(messages)
                repair_messages = list(messages) + [HumanMessage(content=nudge)]
                try:
                    repair = agent.invoke(
                        {"messages": repair_messages},
                        config={"recursion_limit": max(48, max_steps * 8)},
                    )
                    messages = list(repair.get("messages") or messages)
                    messages = _continue_after_xml_tool_dump(
                        agent=agent,
                        messages=messages,
                        max_steps=max_steps,
                        on_step=on_step,
                    )
                    messages, _ = _repair_tool_intention_monologue(
                        agent=agent,
                        messages=messages,
                        max_steps=max_steps,
                        on_step=on_step,
                        max_attempts=1,
                    )
                    trace = _build_trace(messages)
                    answer, messages, _, _ = _continue_truncated_answer(
                        llm=resolved_llm,
                        messages=messages,
                        max_continuations=1,
                    )
                    media_attachments = collect_media_attachments_current_turn(
                        messages, after_index=prior_len
                    )
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "[harness] opencode plan-incomplete round %s failed: %s",
                        round_i + 1,
                        exc,
                    )
                    if _parse_tool_json_error(exc) or looks_like_tool_json_overflow(
                        str(exc)
                    ):
                        code_rescue = _code_rescue_from_blobs(
                            user_id, str(exc), data_dir=data_dir
                        ) or code_rescue
                        if want_office and not office_rescue:
                            office_rescue = _office_rescue_from_blobs(
                                user_id,
                                str(exc),
                                data_dir=data_dir,
                                chat_max=bool(chat_max),
                                build=want_office,
                                context_id=context_id,
                            )
                        salvage_nudge = _overflow_nudge_for_task(
                            want_office=want_office,
                            office_rescue=office_rescue,
                            code_rescue=code_rescue,
                        )
                        try:
                            budget_mw.grant_repair_budget(6)
                            repair2 = agent.invoke(
                                {
                                    "messages": list(messages)
                                    + [HumanMessage(content=salvage_nudge)]
                                },
                                config={"recursion_limit": max(48, max_steps * 8)},
                            )
                            messages = list(repair2.get("messages") or messages)
                            messages = _continue_after_xml_tool_dump(
                                agent=agent,
                                messages=messages,
                                max_steps=max_steps,
                                on_step=on_step,
                            )
                            trace = _build_trace(messages)
                            answer, messages, _, _ = _continue_truncated_answer(
                                llm=resolved_llm,
                                messages=messages,
                                max_continuations=1,
                            )
                            media_attachments = collect_media_attachments_current_turn(
                                messages, after_index=prior_len
                            )
                            continue
                        except Exception as exc3:  # noqa: BLE001
                            log.warning(
                                "[harness] opencode salvage retry failed: %s",
                                exc3,
                            )
                    break
            plan_now = agent_planner.get_plan(user_id, turn_id=tid)
            open_titles = _open_plan_step_titles(plan_now)
    except Exception:  # noqa: BLE001
        log.debug("opencode incomplete loop skipped", exc_info=True)

    media_attachments = _merge_workspace_harvest(
        media_attachments,
        user_id=user_id,
        data_dir=data_dir,
        since_mtime_ns=turn_start_mtime_ns,
    )

    if want_files and not want_office:
        still_missing = turn_missing_required_artifacts(
            user_id=user_id,
            data_dir=data_dir,
            media_attachments=media_attachments,
            want_office=False,
            want_files=True,
            since_mtime_ns=turn_start_mtime_ns,
        )
        if still_missing:
            promoted, promo_note = _promote_scripts_intermediates(
                user_id=user_id,
                data_dir=data_dir,
                since_mtime_ns=turn_start_mtime_ns,
            )
            if promoted:
                media_attachments = list(
                    dict.fromkeys([*promoted, *(media_attachments or [])])
                )
                if promo_note:
                    answer = (
                        f"{(answer or '').strip()}\n\n{promo_note}".strip()
                        if (answer or "").strip()
                        else promo_note
                    )
                if on_step:
                    try:
                        on_step(
                            {
                                "phase": "fallback_promote",
                                "detail": f"promoted={len(promoted)}",
                            }
                        )
                    except Exception:
                        pass

    deliverable_gate: dict[str, Any] | None = None
    clarify_paused = bool(clarify_payload and clarify_payload.get("questions"))
    # Always run deliverable QA before cot_continue (filesystem truth).
    # Clarify pause still checks missing artifacts when want_files — do not fake success.
    if (not clarify_paused) or want_files or want_office:
        try:
            from infrastructure.agent_planner import format_trace_for_jev
            from infrastructure.deliverable_preview import (
                format_previews_for_jev,
                heuristic_deliverable_check,
                preview_media_list,
            )
            from infrastructure.jev_gates import jev_verify_deliverable
            from infrastructure.tools_workspace import workspace_root

            ws = workspace_root(user_id, data_dir=data_dir)
            previews = preview_media_list(
                list(media_attachments or []),
                workspace=ws,
                trace=trace,
            )
            heur = heuristic_deliverable_check(
                task=intent_src,
                answer=answer or _extract_answer(messages),
                media_paths=list(media_attachments or []),
                previews=previews,
                workspace=ws,
            )
            if clarify_paused:
                # Soft check only — no repair loop while waiting for clarify answers.
                deliverable_gate = {
                    "ok": bool(heur.get("ok")),
                    "heuristic": heur,
                    "jev": {"disabled": True, "ok": True, "action": "accept"},
                    "repaired": False,
                    "clarify_paused": True,
                }
                if on_step:
                    try:
                        on_step(
                            {
                                "phase": "deliverable_gate",
                                "detail": "clarify_pause,"
                                + (",".join(heur.get("reasons") or []) or "ok")[:140],
                            }
                        )
                    except Exception:
                        pass
                need_repair = False
            else:
                need_repair = True  # overwritten below
            jev_d: dict[str, Any] = {"disabled": True, "ok": True, "action": "accept"}
            if not clarify_paused and heur.get("ok"):
                try:
                    jev_d = jev_verify_deliverable(
                        task,
                        answer or _extract_answer(messages),
                        format_previews_for_jev(previews),
                        format_trace_for_jev(trace),
                        return_model=chosen,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.debug("deliverable jev skipped: %s", exc)
            media_before_gate = list(media_attachments or [])
            has_media = bool(media_before_gate) or int(heur.get("files_ok") or 0) > 0
            # Image/pg creatives already attached: ignore JEV "redo" (it was wiping memes).
            jev_redo = (
                not clarify_paused
                and not jev_d.get("disabled")
                and jev_d.get("action") == "redo"
                and not (bool(heur.get("ok")) and has_media and not want_office)
            )
            if not clarify_paused:
                need_repair = (not heur.get("ok")) or jev_redo
                deliverable_gate = {
                    "ok": not need_repair,
                    "heuristic": heur,
                    "jev": jev_d,
                    "repaired": False,
                }
                if on_step:
                    try:
                        detail = ",".join(heur.get("reasons") or []) or str(
                            jev_d.get("action") or "ok"
                        )
                        on_step(
                            {
                                "phase": "deliverable_gate",
                                "detail": detail[:160],
                            }
                        )
                    except Exception:
                        pass
            if need_repair and not clarify_paused:
                budget_mw.grant_repair_budget(6)
                feedback = str(heur.get("feedback") or "").strip()
                if not feedback:
                    if want_office:
                        feedback = (
                            "[Deliverable Gate]: Ответ/файлы не готовы к отправке. "
                            "Перечитай downloads/, почини deliverable "
                            "(office TWO-STEP), в чат — краткое резюме."
                        )
                    else:
                        feedback = (
                            "[Deliverable Gate]: Ответ/файлы не готовы к отправке. "
                            "Нужны файлы в downloads/|output/ через workspace_write/"
                            "serena_repl (skeleton→append), потом workspace_run; "
                            "в чат — краткое резюме + имена файлов."
                        )
                messages = _drop_trailing_monologue_ai(messages)
                repair_messages = list(messages) + [HumanMessage(content=feedback)]
                try:
                    repair = agent.invoke(
                        {"messages": repair_messages},
                        config={"recursion_limit": max(48, max_steps * 8)},
                    )
                    messages = list(repair.get("messages") or messages)
                    messages = _continue_after_xml_tool_dump(
                        agent=agent,
                        messages=messages,
                        max_steps=max_steps,
                        on_step=on_step,
                    )
                    messages, _ = _repair_tool_intention_monologue(
                        agent=agent,
                        messages=messages,
                        max_steps=max_steps,
                        on_step=on_step,
                        max_attempts=1,
                    )
                    trace = _build_trace(messages)
                    answer, messages, _, _ = _continue_truncated_answer(
                        llm=resolved_llm,
                        messages=messages,
                        max_continuations=1,
                    )
                    # Gate HumanMessage truncates "current turn" — keep prior media.
                    media_after = collect_media_attachments_current_turn(messages, after_index=prior_len)
                    media_attachments = list(
                        dict.fromkeys([*media_before_gate, *media_after])
                    )
                    previews = preview_media_list(
                        list(media_attachments or []),
                        workspace=ws,
                        trace=trace,
                    )
                    heur2 = heuristic_deliverable_check(
                        task=intent_src,
                        answer=answer or _extract_answer(messages),
                        media_paths=list(media_attachments or []),
                        previews=previews,
                        workspace=ws,
                    )
                    jev2: dict[str, Any] = {"disabled": True, "ok": True, "action": "accept"}
                    if heur2.get("ok"):
                        try:
                            jev2 = jev_verify_deliverable(
                                task,
                                answer or _extract_answer(messages),
                                format_previews_for_jev(previews),
                                format_trace_for_jev(trace),
                                return_model=chosen,
                            )
                        except Exception:  # noqa: BLE001
                            pass
                    has_media2 = bool(media_attachments) or int(
                        heur2.get("files_ok") or 0
                    ) > 0
                    jev2_redo = (
                        not jev2.get("disabled")
                        and jev2.get("action") == "redo"
                        and not (
                            bool(heur2.get("ok")) and has_media2 and not want_office
                        )
                    )
                    still_bad = (not heur2.get("ok")) or jev2_redo
                    deliverable_gate = {
                        "ok": not still_bad,
                        "heuristic": heur2,
                        "jev": jev2,
                        "repaired": True,
                    }
                    if still_bad:
                        media_attachments = _merge_workspace_harvest(
                            media_attachments,
                            user_id=user_id,
                            data_dir=data_dir,
                            since_mtime_ns=turn_start_mtime_ns,
                        )
                        valid_harvest = filter_valid_turn_artifacts(
                            media_attachments,
                            want_office=want_office,
                            want_files=want_files,
                            since_mtime_ns=turn_start_mtime_ns,
                        )
                        if valid_harvest:
                            media_attachments = list(
                                dict.fromkeys([*valid_harvest, *media_attachments])
                            )
                            deliverable_gate = {
                                "ok": True,
                                "heuristic": heur2,
                                "jev": jev2,
                                "repaired": True,
                                "harvested": True,
                            }
                        else:
                            answer, media_attachments = _deliverable_fail_fallback(
                                user_id=user_id,
                                task=task,
                                answer=answer or "",
                                media_attachments=list(media_attachments or []),
                                data_dir=data_dir,
                                want_office=want_office,
                                want_files=want_files,
                            )
                except Exception as exc:  # noqa: BLE001
                    log.warning("[harness] deliverable gate repair failed: %s", exc)
                    media_attachments = _merge_workspace_harvest(
                        media_before_gate or media_attachments,
                        user_id=user_id,
                        data_dir=data_dir,
                        since_mtime_ns=turn_start_mtime_ns,
                    )
                    valid_harvest = filter_valid_turn_artifacts(
                        media_attachments,
                        want_office=want_office,
                        want_files=want_files,
                        since_mtime_ns=turn_start_mtime_ns,
                    )
                    if valid_harvest:
                        media_attachments = list(
                            dict.fromkeys([*valid_harvest, *media_attachments])
                        )
                        deliverable_gate = {
                            "ok": True,
                            "heuristic": heur,
                            "jev": jev_d,
                            "repaired": False,
                            "harvested": True,
                            "error": str(exc)[:200],
                        }
                    else:
                        deliverable_gate = {
                            "ok": False,
                            "heuristic": heur,
                            "jev": jev_d,
                            "repaired": False,
                            "error": str(exc)[:200],
                        }
                        answer, media_attachments = _deliverable_fail_fallback(
                            user_id=user_id,
                            task=task,
                            answer=answer or "",
                            media_attachments=list(
                                media_before_gate or media_attachments or []
                            ),
                            data_dir=data_dir,
                            want_office=want_office,
                            want_files=want_files,
                        )
        except Exception:  # noqa: BLE001
            log.debug("deliverable gate skipped", exc_info=True)

    # cot_continue only after deliverable_gate — never skip filesystem QA.
    try:
        from infrastructure import agent_planner as _ap_cot

        plan_now = _ap_cot.get_plan(user_id, turn_id=tid)
        open_titles = _open_plan_step_titles(plan_now)
        still_mono = _last_ai_is_monologue(messages) or looks_like_tool_intention_monologue(
            answer or _extract_answer(messages)
        )
        missing_after = turn_missing_required_artifacts(
            user_id=user_id,
            data_dir=data_dir,
            media_attachments=media_attachments,
            want_office=want_office,
            want_files=want_files,
            since_mtime_ns=turn_start_mtime_ns,
        )
        gate_failed = bool(
            deliverable_gate is not None and deliverable_gate.get("ok") is False
        )
        need_continue = bool(
            open_titles
            or missing_after
            or still_mono
            or (gate_failed and (want_office or want_files or open_titles))
        )
        if need_continue and not (clarify_payload and clarify_payload.get("questions")):
            cot_continue_payload = {
                "paused": "cot_continue",
                "summary": COT_CONTINUE_FALLBACK_RU,
                "open_steps": open_titles,
                "turn_id": tid,
                "task": "",
                "missing_artifacts": missing_after,
                "gate_failed": gate_failed,
            }
            answer = COT_CONTINUE_FALLBACK_RU
    except Exception:  # noqa: BLE001
        log.debug("cot continue decision skipped", exc_info=True)

    raise_if_cancelled(user_id)
    if use_history:
        hist_messages = (
            _drop_trailing_monologue_ai(messages) if cot_continue_payload else messages
        )
        new_tail = hist_messages[len(prior) :] if prior else hist_messages
        if new_tail:
            try:
                append_session_turn(
                    user_id,
                    context_id,
                    new_tail,
                    data_dir=data_dir,
                    meta={"ui_mode": ui_mode, "model": chosen},
                )
            except Exception:  # noqa: BLE001
                pass

    # Plan stays active until telegram_handlers finishes batch_rethink / finally clear.

    media_attachments = _merge_workspace_harvest(
        media_attachments,
        user_id=user_id,
        data_dir=data_dir,
        since_mtime_ns=turn_start_mtime_ns,
    )

    rescued_final = False
    if want_office and office_rescue:
        media_attachments, answer, rescued_final = _merge_office_rescue(
            media_attachments=list(media_attachments or []),
            answer=answer or "",
            rescue=office_rescue,
            want_office=True,
        )
    final_answer = _safe_user_answer(answer, messages)
    if clarify_payload and clarify_payload.get("questions"):
        # Keep clarify card path (empty answer) unless files were required and missing.
        missing_now = False
        if want_files or want_office:
            try:
                missing_now = turn_missing_required_artifacts(
                    user_id=user_id,
                    data_dir=data_dir,
                    media_attachments=media_attachments,
                    want_office=want_office,
                    want_files=want_files,
                    since_mtime_ns=turn_start_mtime_ns,
                )
            except Exception:
                missing_now = bool(want_files or want_office) and not media_attachments
        if missing_now and not media_attachments:
            final_answer = (
                "Нужны уточнения, но файлов в downloads/|output/ пока нет — "
                "после ответов продолжу сборку артефактов."
            )
        else:
            final_answer = ""
    elif cot_continue_payload:
        final_answer = COT_CONTINUE_FALLBACK_RU
    elif want_office and rescued_final and filter_valid_turn_artifacts(
        media_attachments,
        want_office=True,
        want_files=False,
        since_mtime_ns=turn_start_mtime_ns,
        min_bytes=_VALID_ARTIFACT_MIN_BYTES,
    ):
        if (
            not final_answer
            or looks_like_tool_json_overflow(final_answer)
            or looks_like_xml_tool_dump(final_answer)
            or looks_like_tool_intention_monologue(final_answer)
            or final_answer == DELIVERABLE_GATE_FAIL_RU
            or final_answer == DELIVERABLE_GATE_FAIL_CODE_RU
        ):
            try:
                from infrastructure.office_autosave import draft_summary_ru

                final_answer = draft_summary_ru(office_rescue)
            except Exception:
                name = Path(str(media_attachments[-1])).name if media_attachments else "doc"
                final_answer = f"{OFFICE_AUTOSAVE_SUMMARY_RU} Файл: `{name}`."
    elif answer in {DELIVERABLE_GATE_FAIL_RU, DELIVERABLE_GATE_FAIL_CODE_RU}:
        final_answer = answer
    deliverable_failed = (
        final_answer
        in {
            DELIVERABLE_GATE_FAIL_RU,
            DELIVERABLE_GATE_FAIL_CODE_RU,
            XML_TOOL_FALLBACK_RU,
            COT_MONOLOGUE_FALLBACK_RU,
            COT_CONTINUE_FALLBACK_RU,
        }
        and not media_attachments
        and not (clarify_payload and clarify_payload.get("questions"))
    )
    out = {
        "ok": True,
        "answer": final_answer,
        "steps": max(tool_step["n"], len(trace)),
        "trace": trace,
        "context_id": context_id,
        "ui_mode": ui_mode,
        "model": chosen,
        "max_tokens": dyn_max,
        "doom_loop": bool(tool_step.get("doom_loop")),
        "media_attachments": media_attachments,
        "deliverable_failed": bool(deliverable_failed),
    }
    if office_rescue:
        out["office_rescue"] = {
            "ok": bool(office_rescue.get("ok")),
            "chars": office_rescue.get("chars"),
            "built_path": office_rescue.get("built_path"),
        }
    if clarify_payload and clarify_payload.get("questions"):
        out["paused"] = "clarify"
        out["clarify"] = clarify_payload
    if cot_continue_payload:
        out["paused"] = "cot_continue"
        out["cot_continue"] = cot_continue_payload
    if plan_gate is not None:
        out["plan_gate"] = plan_gate
    if sandbox_gate is not None:
        out["sandbox_gate"] = sandbox_gate
    if deliverable_gate is not None:
        out["deliverable_gate"] = deliverable_gate
    return out