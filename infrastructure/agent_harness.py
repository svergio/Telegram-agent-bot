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

from infrastructure.context_compress import (
    HeadroomCompressMiddleware,
    compute_dynamic_output_limit,
    headroom_enabled,
    headroom_model_limit,
)
from infrastructure.session_repo import (
    append_session_turn,
    history_enabled,
    load_session_messages,
    maybe_aggressively_compress_session,
    resolve_context_id,
)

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
    "Continue from the exact character where you stopped."
)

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
    ) -> None:
        self.max_tool_steps = max(0, int(max_tool_steps))
        self.counter = counter
        self.on_step = on_step
        self._call_sigs: list[str] = []
        self._llm_rounds = 0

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
        result = handler(request)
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
        # Qwen often dumps <tool_call> XML when tool_choice=none; promote allowed tools.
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
            return content.strip()
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block, str):
                    parts.append(block)
            return "".join(parts).strip()
    content = getattr(resp, "content", "")
    return str(content or "").strip()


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


def looks_like_tool_intention_monologue(text: str) -> bool:
    raw = (text or "").strip()
    if len(raw) < 80:
        return False
    if looks_like_xml_tool_dump(raw):
        return False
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
_MEDIA_PATH_QUOTED_RE = re.compile(r'"(pg://media/[^"]+|[^"]+\.(?:png|jpg|jpeg|webp|gif|pdf|txt|md|csv|docx|xlsx|zip))"')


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
            if p.startswith("pg://") or p.startswith("downloads/") or Path(p).suffix.lower() in {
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
            }:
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


def collect_media_attachments_current_turn(messages: list[Any]) -> list[str]:
    """Only ToolMessage media after the latest HumanMessage — not stale plots from session history."""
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
) -> tuple[str, list[Any]]:
    answer = _extract_answer(messages)
    if not answer:
        return answer, messages
    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage)), None)
    if last_ai is None:
        return answer, messages
    reason = finish_reason_of(last_ai)
    if reason not in {"length", "max_tokens", "max_length"}:
        return answer, messages
    # Narrating tool calls then hitting length → do NOT glue more CoT.
    if looks_like_tool_intention_monologue(answer):
        log.info("[harness] skip length-continue for tool-intention monologue")
        return answer, messages

    chunks = [answer]
    working = list(messages)
    for i in range(max_continuations):
        log.info("[harness] output-limit continuation %s/%s", i + 1, max_continuations)
        cont_msgs = working + [HumanMessage(content=CONTINUE_AFTER_OUTPUT_LIMIT)]
        try:
            resp = llm.invoke(cont_msgs)
        except Exception as exc:  # noqa: BLE001
            log.warning("[harness] continuation failed: %s", exc)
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
        if looks_like_tool_intention_monologue(piece):
            log.info("[harness] stop length-continue: continuation is monologue")
            break
        chunks.append(piece)
        working = cont_msgs + [resp]
        if finish_reason_of(resp) not in {"length", "max_tokens", "max_length"}:
            break
    return "".join(chunks), working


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
) -> Any:
    if llm is not None:
        return llm
    from infrastructure.local_llm import make_chat_openai

    chosen = (model or "").strip() or "qwen4-35b-iq2"
    return make_chat_openai(
        chosen,
        temperature=0.2,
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
    dyn_max = compute_dynamic_output_limit(
        max_tokens,
        input_tokens=est_input,
        context_limit=headroom_model_limit(),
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
    )
    budget_mw = ToolBudgetMiddleware(
        max_tool_steps=max_steps,
        counter=tool_step,
        on_step=on_step,
    )

    middleware: list[Any] = []
    use_headroom = headroom_enabled() if enable_headroom is None else bool(enable_headroom)
    if use_headroom:
        middleware.append(
            HeadroomCompressMiddleware(model_name=chosen, protect_recent=4, enabled=True)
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
    invoke_messages: list[Any] = list(prior) + [HumanMessage(content=task)]

    try:
        result = agent.invoke(
            {"messages": invoke_messages},
            config={"recursion_limit": max(64, max_steps * 12)},
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "error": f"langgraph error: {exc}",
            "context_id": context_id,
            "ui_mode": ui_mode,
            "trace": [],
            "media_attachments": [],
        }

    messages = list(result.get("messages") or [])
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
    answer, messages = _continue_truncated_answer(
        llm=resolved_llm,
        messages=messages,
        max_continuations=max(0, int(max_continuations)),
    )
    media_attachments = collect_media_attachments_current_turn(messages)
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
            answer, messages = _continue_truncated_answer(
                llm=resolved_llm,
                messages=messages,
                max_continuations=1,
            )
            media_attachments = collect_media_attachments_current_turn(messages)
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
        if plan and plan.get("steps"):
            plan_gate = agent_planner.verify_plan_completion_with_jev(
                user_id,
                turn_id=tid,
                draft_answer=answer or _extract_answer(messages),
                trace=trace,
                return_model=chosen,
            )
            if isinstance(plan_gate, dict) and plan_gate.get("ok") is False:
                failed = list(plan_gate.get("failed_steps") or [])
                feedback = agent_planner.feedback_for_failed_steps(plan, failed)
                if trace_has_sandbox_failures(trace):
                    feedback = (
                        f"{feedback}\n[Sandbox Gate]: {sandbox_fail_summary(trace)}"
                    )
                for idx in failed:
                    agent_planner.plan_update(
                        user_id, int(idx), "pending", turn_id=tid, evidence="jev_gate_reopen"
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
                # One repair round with plan gate feedback.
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
                    answer, messages = _continue_truncated_answer(
                        llm=resolved_llm,
                        messages=messages,
                        max_continuations=1,
                    )
                    media_attachments = collect_media_attachments_current_turn(messages)
                    plan_gate = agent_planner.verify_plan_completion_with_jev(
                        user_id,
                        turn_id=tid,
                        draft_answer=answer or _extract_answer(messages),
                        trace=trace,
                        return_model=chosen,
                    )
                except Exception as exc:  # noqa: BLE001
                    log.warning("plan gate repair failed: %s", exc)
    except Exception:  # noqa: BLE001
        log.debug("plan gate skipped", exc_info=True)

    cot_continue_payload: dict[str, Any] | None = None
    try:
        from infrastructure import agent_planner

        plan_now = agent_planner.get_plan(user_id, turn_id=tid)
        open_titles = _open_plan_step_titles(plan_now)
        still_mono = _last_ai_is_monologue(messages) or looks_like_tool_intention_monologue(
            answer or _extract_answer(messages)
        )
        if still_mono and open_titles:
            if on_step:
                try:
                    on_step(
                        {
                            "phase": "cot_repair",
                            "detail": "plan_open_steps_after_monologue",
                        }
                    )
                except Exception:
                    pass
            open_nudge = (
                "[Plan unfinished] Open steps:\n- "
                + "\n- ".join(open_titles[:8])
                + "\nFinish them with native tool_calls; then deliver files via workspace_send."
            )
            messages, answer = _repair_tool_intention_monologue(
                agent=agent,
                messages=messages,
                max_steps=max_steps,
                on_step=on_step,
                max_attempts=1,
                extra_nudge=open_nudge,
            )
            trace = _build_trace(messages)
            answer, messages = _continue_truncated_answer(
                llm=resolved_llm,
                messages=messages,
                max_continuations=1,
            )
            media_attachments = collect_media_attachments_current_turn(messages)
            plan_now = agent_planner.get_plan(user_id, turn_id=tid)
            open_titles = _open_plan_step_titles(plan_now)
            still_mono = _last_ai_is_monologue(messages) or looks_like_tool_intention_monologue(
                answer or _extract_answer(messages)
            )
        if still_mono:
            cot_continue_payload = {
                "paused": "cot_continue",
                "summary": COT_CONTINUE_FALLBACK_RU,
                "open_steps": open_titles,
                "turn_id": tid,
                # task filled by Telegram deliver from last_user_task
                "task": "",
            }
    except Exception:  # noqa: BLE001
        log.debug("cot continue gate skipped", exc_info=True)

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

    if not cot_continue_payload:
        try:
            from infrastructure import agent_planner

            agent_planner.plan_clear(user_id, turn_id=tid)
        except Exception:
            pass

    final_answer = _safe_user_answer(answer, messages)
    if clarify_payload and clarify_payload.get("questions"):
        final_answer = ""
    elif cot_continue_payload:
        final_answer = COT_CONTINUE_FALLBACK_RU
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
    return out