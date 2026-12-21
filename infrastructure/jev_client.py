from __future__ import annotations

import json
import logging
import os
import re
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Callable, Iterator

log = logging.getLogger(__name__)

# nemotron-decision runs with -np 1: concurrent systemone posts only queue or 503.
_SYSTEMONE_LOCK = threading.Lock()
_STATE_CLIP_MARK = "\n...[state clipped]...\n"
_INFLIGHT_DRAIN_SEC = 30.0

_LETTER_RE = re.compile(r"\b([A-Da-d])\b")
_LETTER_ONLY_RE = re.compile(r"^\s*([A-Da-d])\b")

NOUL_LETTER_VALUES = {
    "A": 1.0,
    "B": 0.75,
    "C": 0.25,
    "D": 0.0,
}

DEFAULT_JEV_MODEL = "nemotron-decision"
_LEGACY_JEV_ALIASES = frozenset({"openjev-2", "openjev", "jev", "decision", "nemotron"})


def jev_enabled() -> bool:
    try:
        from config import jev_enabled as cfg_enabled

        return bool(cfg_enabled())
    except Exception:
        raw = (os.getenv("JEV_ENABLED") or "1").strip().lower()
        return raw not in {"0", "false", "no", "off"}


def jev_model() -> str:
    try:
        from config import jev_model as cfg_model

        mid = (cfg_model() or DEFAULT_JEV_MODEL).strip() or DEFAULT_JEV_MODEL
    except Exception:
        mid = (os.getenv("JEV_MODEL") or DEFAULT_JEV_MODEL).strip() or DEFAULT_JEV_MODEL
    # llama-swap aliases: /running reports the canonical id, so alias names never match "ready".
    return DEFAULT_JEV_MODEL if mid.casefold() in _LEGACY_JEV_ALIASES else mid


def jev_mode() -> str:
    try:
        from config.llm import jev_mode as cfg_mode

        return cfg_mode()
    except Exception:
        return "chat" if (os.getenv("JEV_MODE") or "").strip().casefold() == "chat" else "systemone"


def _context_limit() -> int:
    try:
        from config.llm import jev_context_limit

        return int(jev_context_limit())
    except Exception:
        return 8192


def _max_tokens() -> int:
    try:
        from config import jev_max_tokens

        return int(jev_max_tokens())
    except Exception:
        raw = (os.getenv("JEV_MAX_TOKENS") or "4").strip()
        try:
            return max(1, min(16, int(raw)))
        except ValueError:
            return 4


def _timeout_sec() -> int:
    raw = (os.getenv("JEV_TIMEOUT_SEC") or "60").strip()
    try:
        return max(5, int(raw))
    except ValueError:
        return 60


def _chat_base_url() -> str:
    override = (os.getenv("JEV_CHAT_BASE_URL") or os.getenv("JEV_BASE_URL") or "").strip().rstrip("/")
    if override and not override.endswith("/systemone"):
        if override.endswith("/v1"):
            return override
        if override.endswith("/chat/completions"):
            return override[: -len("/chat/completions")]
        return override
    try:
        from config import api_base, api_key

        _ = api_key
        return (api_base() or "").strip().rstrip("/") or "http://127.0.0.1:9292/v1"
    except Exception:
        return "http://127.0.0.1:9292/v1"


def _api_key() -> str:
    key = (
        os.getenv("JEV_API_KEY")
        or os.getenv("TYPESAFE_API_KEY")
        or os.getenv("AI_GATEWAY_API_KEY")
        or ""
    ).strip()
    if key:
        return key
    try:
        from config import api_key

        return (api_key() or "").strip()
    except Exception:
        return ""


def parse_letter_answer(text: str) -> str | None:
    raw = (text or "").strip()
    if not raw:
        return None
    m = _LETTER_ONLY_RE.match(raw)
    if m:
        return m.group(1).upper()
    m = _LETTER_RE.search(raw)
    if m:
        return m.group(1).upper()
    return None


def _letters_for_count(n: int) -> list[str]:
    return [chr(ord("A") + i) for i in range(max(0, min(26, n)))]


def _format_choice_prompt(qid: str, q: dict[str, Any]) -> tuple[str, dict[str, str]]:
    criteria = q.get("criteria") or {}
    if isinstance(criteria, dict):
        items = [(k, str(criteria[k])) for k in criteria.keys()]
    elif isinstance(criteria, list):
        items = [(str(i), str(v)) for i, v in enumerate(criteria)]
    else:
        items = []
    letters = _letters_for_count(len(items))
    mapping = {letters[i]: items[i][0] for i in range(len(letters))}
    lines = [
        f"Question id: {qid}",
        "Type: choice",
        str(q.get("instructions") or "").strip(),
        "Options:",
    ]
    for i, letter in enumerate(letters):
        lines.append(f"{letter}) {items[i][0]} — {items[i][1]}")
    lines.append("Answer with ONLY one letter.")
    return "\n".join(lines), mapping


def _format_score_prompt(qid: str, q: dict[str, Any]) -> tuple[str, dict[str, str]]:
    criteria = q.get("criteria") or []
    if isinstance(criteria, dict):
        items = [str(criteria[k]) for k in criteria.keys()]
    else:
        items = [str(x) for x in (criteria or [])]
    if not items:
        items = ["0", "1", "2", "3"]
    while len(items) < 4:
        items.append(f"level {len(items)}")
    items = items[:4]
    letters = _letters_for_count(4)
    mapping = {letters[i]: str(i) for i in range(4)}
    lines = [
        f"Question id: {qid}",
        "Type: score (0..3)",
        str(q.get("instructions") or "").strip(),
        "Levels:",
    ]
    for i, letter in enumerate(letters):
        lines.append(f"{letter}) {i} — {items[i]}")
    lines.append("Answer with ONLY one letter.")
    return "\n".join(lines), mapping


def _format_noul_prompt(qid: str, q: dict[str, Any]) -> tuple[str, dict[str, str]]:
    criteria = q.get("criteria") if isinstance(q.get("criteria"), dict) else {}
    yes = str((criteria or {}).get("true") or "Yes / true")
    no = str((criteria or {}).get("false") or "No / false")
    mapping = {"A": "1.0", "B": "0.75", "C": "0.25", "D": "0.0"}
    lines = [
        f"Question id: {qid}",
        "Type: noul (confidence)",
        str(q.get("instructions") or "").strip(),
        "Options:",
        f"A) Definitely yes — {yes}",
        f"B) Probably yes — {yes}",
        f"C) Probably no — {no}",
        f"D) Definitely no — {no}",
        "Answer with ONLY one letter.",
    ]
    return "\n".join(lines), mapping


def _decode_answer(qtype: str, letter: str | None, mapping: dict[str, str]) -> dict[str, Any]:
    if not letter or letter not in mapping:
        if qtype == "choice":
            return {"choice": None, "confidence": 0.0, "probabilities": {}}
        if qtype == "score":
            return {"score": None, "confidence": 0.0, "probabilities": {}}
        return {"noul": None, "confidence": 0.0}
    mapped = mapping[letter]
    if qtype == "choice":
        return {"choice": mapped, "confidence": 1.0, "probabilities": {mapped: 1.0}}
    if qtype == "score":
        try:
            score = float(mapped)
        except ValueError:
            score = float(ord(letter) - ord("A"))
        return {"score": score, "confidence": 1.0, "probabilities": {str(int(score)): 1.0}}
    noul = NOUL_LETTER_VALUES.get(letter, 0.0)
    return {"noul": noul, "confidence": 1.0}


def _post_json(url: str, payload: dict[str, Any], *, timeout: int, headers: dict[str, str] | None = None) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=data, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:800]
        raise RuntimeError(f"Jev HTTP {exc.code}: {detail or exc.reason}") from exc


def _extract_chat_text(resp: dict[str, Any]) -> str:
    choices = resp.get("choices") or []
    if not choices:
        return ""
    msg = choices[0].get("message") if isinstance(choices[0], dict) else None
    if isinstance(msg, dict):
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            bits = []
            for part in content:
                if isinstance(part, dict) and part.get("text"):
                    bits.append(str(part["text"]))
                else:
                    bits.append(str(part))
            return "\n".join(bits)
    text = choices[0].get("text") if isinstance(choices[0], dict) else ""
    return str(text or "")


def _ask_one_chat(
    *,
    state: str,
    qid: str,
    q: dict[str, Any],
    model: str,
    timeout: int,
) -> dict[str, Any]:
    qtype = str(q.get("type") or "choice").strip().lower()
    if qtype == "score":
        prompt, mapping = _format_score_prompt(qid, q)
    elif qtype == "noul":
        prompt, mapping = _format_noul_prompt(qid, q)
    else:
        qtype = "choice"
        prompt, mapping = _format_choice_prompt(qid, q)

    base = _chat_base_url()
    url = f"{base.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": _max_tokens(),
        "chat_template_kwargs": {"enable_thinking": False},
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are OpenJev, a precise classifier. "
                    "Read STATE carefully. Answer each question with a single letter only."
                ),
            },
            {
                "role": "user",
                "content": f"STATE:\n{state}\n\n{prompt}",
            },
        ],
    }
    key = _api_key()
    headers = {"Authorization": f"Bearer {key}"} if key else None
    resp = _post_json(url, payload, timeout=timeout, headers=headers)
    text = _extract_chat_text(resp)
    letter = parse_letter_answer(text)
    decoded = _decode_answer(qtype, letter, mapping)
    decoded["raw_text"] = text
    decoded["letter"] = letter
    return decoded


def _systemone_url() -> str:
    override = (os.getenv("JEV_BASE_URL") or "").strip().rstrip("/")
    if override.endswith("/systemone"):
        return override
    return f"{_chat_base_url().rstrip('/')}/systemone"


def _question_type(q: dict[str, Any]) -> str:
    qtype = str(q.get("type") or "choice").strip().lower()
    return qtype if qtype in {"score", "noul"} else "choice"


def systemone_question(q: dict[str, Any]) -> dict[str, Any]:
    qtype = _question_type(q)
    instructions = str(q.get("instructions") or "").strip() or "Answer the question about STATE."
    criteria = q.get("criteria")
    if qtype == "score":
        if isinstance(criteria, dict):
            levels = [str(v) for v in criteria.values()]
        elif isinstance(criteria, (list, tuple)):
            levels = [str(v) for v in criteria]
        else:
            levels = []
        if not levels:
            levels = ["0", "1", "2", "3"]
        while len(levels) < 2:
            levels.append(f"level {len(levels)}")
        return {"type": "score", "instructions": instructions, "criteria": levels[:256]}
    if qtype == "noul":
        out: dict[str, Any] = {"type": "noul", "instructions": instructions}
        if isinstance(criteria, dict) and criteria:
            out["criteria"] = {str(k): str(v) for k, v in criteria.items()}
        return out
    if isinstance(criteria, dict):
        options = {str(k): str(v) for k, v in criteria.items()}
    elif isinstance(criteria, (list, tuple)):
        options = {str(i): str(v) for i, v in enumerate(criteria)}
    else:
        options = {}
    return {"type": "choice", "instructions": instructions, "criteria": options or {"yes": "Yes", "no": "No"}}


def _float_map(raw: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                out[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
    return out


def map_systemone_answer(qtype: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        out = _decode_answer(qtype, None, {})
        out["error"] = "missing answer"
        return out
    probs = _float_map(raw.get("probabilities"))
    try:
        conf = float(raw.get("confidence")) if raw.get("confidence") is not None else None
    except (TypeError, ValueError):
        conf = None
    if qtype == "choice":
        choice = raw.get("choice")
        return {
            "choice": str(choice) if choice is not None else None,
            "confidence": conf if conf is not None else float(probs.get(str(choice), 0.0)),
            "probabilities": probs,
        }
    if qtype == "score":
        try:
            score = float(raw.get("score")) if raw.get("score") is not None else None
        except (TypeError, ValueError):
            score = None
        out = {"score": score, "confidence": conf or 0.0, "probabilities": probs}
        if isinstance(raw.get("legend"), dict):
            out["legend"] = raw["legend"]
        return out
    try:
        val = float(raw.get("noul")) if raw.get("noul") is not None else None
    except (TypeError, ValueError):
        val = None
    if conf is None:
        conf = abs(val - 0.5) * 2.0 if val is not None else 0.0
    return {"noul": val, "confidence": conf}


def clip_state_for_systemone(state: str, questions_payload: dict[str, Any]) -> str:
    q_chars = len(json.dumps(questions_payload, ensure_ascii=False))
    # ~2 chars/token keeps RU/code/URL-heavy STATE (2.5-3.5 chars/token measured) under n_ctx.
    budget = max(1_000, int((_context_limit() - 512) * 2) - q_chars)
    if len(state) <= budget:
        return state
    keep = max(200, budget - len(_STATE_CLIP_MARK))
    head = keep * 2 // 3
    return state[:head] + _STATE_CLIP_MARK + state[-(keep - head):]


def _ask_systemone(state: str, questions: dict[str, Any], *, model: str, timeout: int) -> dict[str, Any]:
    payload_q: dict[str, Any] = {}
    types: dict[str, str] = {}
    for qid, q in (questions or {}).items():
        if not isinstance(q, dict):
            continue
        types[str(qid)] = _question_type(q)
        payload_q[str(qid)] = systemone_question(q)
    meta: dict[str, Any] = {"model": model, "mode": "systemone", "state_chars": len(state)}
    if not payload_q:
        return {"answers": {}, **meta}
    clipped = clip_state_for_systemone(state, payload_q)
    key = _api_key()
    headers = {"Authorization": f"Bearer {key}"} if key else None
    url = _systemone_url()
    resp: dict[str, Any] = {}
    error = ""
    with _SYSTEMONE_LOCK:
        for attempt in range(2):
            try:
                resp = _post_json(
                    url,
                    {"model": model, "state": clipped, "questions": payload_q},
                    timeout=timeout,
                    headers=headers,
                )
                error = ""
                break
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                n = len(clipped)
                if attempt == 0 and "too large" in error.lower() and n > 2_000:
                    clipped = clipped[: n // 3] + _STATE_CLIP_MARK + clipped[-(n // 6) :]
                    continue
                break
    meta["state_chars_sent"] = len(clipped)
    if error:
        log.warning("Jev systemone failed: %s", error[:300])
        return {"answers": {qid: {"error": error[:300]} for qid in payload_q}, "error": error[:300], **meta}
    raw_answers = resp.get("answers") if isinstance(resp.get("answers"), dict) else {}
    answers = {qid: map_systemone_answer(types[qid], raw_answers.get(qid)) for qid in payload_q}
    if isinstance(resp.get("usage"), dict):
        meta["usage"] = resp["usage"]
    return {"answers": answers, **meta}


def ask_many(state: str, questions: dict[str, Any], *, timeout: int | None = None) -> dict[str, Any]:
    """Batch questions with identical STATE prefix (one POST on /systemone)."""
    if not jev_enabled():
        return {"disabled": True, "answers": {}, "model": jev_model()}
    model = jev_model()
    to = int(timeout) if timeout is not None else _timeout_sec()
    state_s = (state or "").strip()
    if jev_mode() == "systemone":
        return _ask_systemone(state_s, questions, model=model, timeout=to)
    answers: dict[str, Any] = {}
    for qid, q in (questions or {}).items():
        if not isinstance(q, dict):
            continue
        try:
            answers[str(qid)] = _ask_one_chat(
                state=state_s,
                qid=str(qid),
                q=q,
                model=model,
                timeout=to,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("Jev question %s failed: %s", qid, exc)
            answers[str(qid)] = {"error": str(exc)}
    return {"answers": answers, "model": model, "mode": "chat_completions", "state_chars": len(state_s)}


def choice(state: str, question_id: str, instructions: str, criteria: dict[str, str]) -> dict[str, Any]:
    resp = ask_many(
        state,
        {question_id: {"type": "choice", "instructions": instructions, "criteria": criteria}},
    )
    if resp.get("disabled"):
        return {"disabled": True, "choice": None, "confidence": 0.0, "probabilities": {}}
    ans = (resp.get("answers") or {}).get(question_id) or {}
    return {
        "choice": ans.get("choice"),
        "confidence": float(ans.get("confidence") or 0.0),
        "probabilities": ans.get("probabilities") or {},
        "raw": ans,
    }


def score(state: str, question_id: str, instructions: str, criteria: list[str]) -> dict[str, Any]:
    resp = ask_many(
        state,
        {question_id: {"type": "score", "instructions": instructions, "criteria": criteria}},
    )
    if resp.get("disabled"):
        return {"disabled": True, "score": None, "confidence": 0.0, "probabilities": {}}
    ans = (resp.get("answers") or {}).get(question_id) or {}
    return {
        "score": ans.get("score"),
        "confidence": float(ans.get("confidence") or 0.0),
        "probabilities": ans.get("probabilities") or {},
        "raw": ans,
    }


def noul(
    state: str,
    question_id: str,
    instructions: str,
    criteria: dict[str, str] | None = None,
) -> dict[str, Any]:
    q: dict[str, Any] = {"type": "noul", "instructions": instructions}
    if criteria:
        q["criteria"] = criteria
    resp = ask_many(state, {question_id: q})
    if resp.get("disabled"):
        return {"disabled": True, "noul": None}
    ans = (resp.get("answers") or {}).get(question_id) or {}
    return {"noul": ans.get("noul"), "raw": ans}


def jev_can_run_without_thrash(*, allow_if_unloaded: bool = False) -> bool:
    """True if calling JEV now will not unload another heavy model from VRAM."""
    if not jev_enabled():
        return False
    try:
        from infrastructure.local_llm import (
            fetch_running_models,
            model_id_matches,
            other_models_inflight,
        )

        mid = jev_model()
        if other_models_inflight(mid):
            return False
        snap = fetch_running_models()
        if not snap.get("ok"):
            return bool(allow_if_unloaded)
        ready = [str(x) for x in (snap.get("ready") or [])]
        if any(model_id_matches(r, mid) for r in ready):
            return True
        if allow_if_unloaded:
            return len(ready) == 0
        return False
    except Exception:  # noqa: BLE001
        return bool(allow_if_unloaded)


@contextmanager
def run_jev_phase(*, return_model: str = "", force: bool = False, wait_ready_sec: float = 45.0) -> Iterator[dict[str, Any]]:
    """Rotate to OpenJev for a batch, then optionally rotate back."""
    meta: dict[str, Any] = {"model": jev_model(), "rotated_in": False, "rotated_back": False}
    if not jev_enabled():
        meta["disabled"] = True
        yield meta
        return
    from infrastructure.local_llm import (
        other_models_inflight,
        prepare_swap_for_model,
        wait_other_models_idle,
    )

    mid = jev_model()
    parent = (return_model or "").strip()
    need_swap = force or not jev_can_run_without_thrash(allow_if_unloaded=False)
    try:
        if need_swap and other_models_inflight(mid):
            if not force or not wait_other_models_idle(mid, timeout=_INFLIGHT_DRAIN_SEC):
                # Any systemone POST would make llama-swap evict the streaming model anyway.
                meta["deferred"] = "inflight"
                meta["disabled"] = True
                need_swap = False
        if need_swap:
            meta["swap_in"] = prepare_swap_for_model(mid, wait_ready_sec=float(wait_ready_sec or 0.0))
            meta["rotated_in"] = True
        yield meta
    finally:
        if parent and parent != mid and not meta.get("deferred"):
            try:
                meta["swap_out"] = prepare_swap_for_model(parent, wait_ready_sec=float(wait_ready_sec or 0.0))
                meta["rotated_back"] = True
            except Exception as exc:  # noqa: BLE001
                log.warning("jev phase rotate back to %s failed: %s", parent, exc)
                meta["rotate_back_error"] = str(exc)[:200]


def run_with_jev_phase(fn: Callable[[], Any], *, return_model: str = "", force: bool = False) -> Any:
    with run_jev_phase(return_model=return_model, force=force) as meta:
        if meta.get("disabled"):
            return fn()
        return fn()
