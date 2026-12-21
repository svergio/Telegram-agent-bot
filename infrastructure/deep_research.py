from __future__ import annotations

import json
import logging
import re
import urllib.request
from typing import Any, Callable

from config import chat_model, omlx_request_headers, research_scout_model
from infrastructure.local_llm import (
    extract_message_text,
    make_chat_openai,
    model_id_matches,
    model_is_ready,
    prepare_swap_for_model,
    resolve_model_profile,
    strip_think,
    track_inflight,
)

log = logging.getLogger(__name__)

_SCOUT_TOOL_NAMES = frozenset(
    {
        "web_search",
        "image_search",
        "fetch_url",
        "scrape_site",
        "browser_navigate",
        "browser_snapshot",
        "browser_click",
        "workspace_write",
        "workspace_run",
        "workspace_bash",
        "jupyter_exec",
    }
)

_URL_RE = re.compile(r"https?://[^\s\]\)\"'<>]+", re.IGNORECASE)
_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


def _emit(on_step: Callable[[dict[str, Any]], None] | None, payload: dict[str, Any]) -> None:
    if on_step is None:
        return
    try:
        on_step(payload)
    except Exception:  # noqa: BLE001
        log.debug("on_step failed", exc_info=True)


def _clamp_rounds(max_rounds: int) -> int:
    try:
        n = int(max_rounds)
    except (TypeError, ValueError):
        n = 3
    return max(2, min(n, 3))


def _list_api_models() -> list[str]:
    from config import api_base, api_key, normalize_api_base

    base = normalize_api_base(api_base()).rstrip("/")
    if not base:
        return []
    url = f"{base}/models"
    headers = omlx_request_headers(base, api_key_override=api_key())
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace") or "{}")
    except Exception:  # noqa: BLE001
        return []
    ids: list[str] = []
    for item in data.get("data") or []:
        if isinstance(item, dict):
            mid = str(item.get("id") or item.get("model") or "").strip()
            if mid:
                ids.append(mid)
    return ids


def resolve_scout_model(lead_model: str, *, chat_max: bool = False) -> str:
    lead = (lead_model or "").strip() or chat_model(chat_max=bool(chat_max))
    scout = (research_scout_model(chat_max=bool(chat_max)) or "").strip()
    if not scout or scout.lower() == lead.lower():
        return lead
    if model_is_ready(scout):
        return scout
    listed = _list_api_models()
    if any(model_id_matches(x, scout) for x in listed):
        return scout
    log.info("scout model %s unavailable; falling back to lead %s", scout, lead)
    return lead


def _invoke_text(llm: Any, prompt: str) -> str:
    from langchain_core.messages import HumanMessage

    with track_inflight(str(getattr(llm, "model_name", "") or "")):
        resp = llm.invoke([HumanMessage(content=prompt)])
    return extract_message_text(resp) or strip_think(str(getattr(resp, "content", "") or ""))


def _make_lead_llm(lead_name: str) -> Any:
    profile = resolve_model_profile(lead_name)
    return make_chat_openai(
        lead_name,
        thinking=bool(profile["thinking"]),
        reasoning_effort=profile["reasoning_effort"],
        temperature=float(profile.get("temperature", 0.2)),
        max_tokens=2400 if profile["thinking"] else 1800,
    )


def _parse_json_object(text: str) -> dict[str, Any] | None:
    raw = (text or "").strip()
    if not raw:
        return None
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        pass
    m = _JSON_BLOCK_RE.search(raw)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


def build_scout_tools(*, user_id: int, chat_max: bool = False) -> list[Any]:
    tools: list[Any] = []
    try:
        from infrastructure.tools_external import build_external_tools

        tools.extend(build_external_tools())
    except Exception:  # noqa: BLE001
        log.debug("external tools unavailable for scout", exc_info=True)
    try:
        from infrastructure.tools_workspace import build_workspace_tools

        tools.extend(build_workspace_tools(user_id, chat_max=bool(chat_max)))
    except Exception:  # noqa: BLE001
        log.debug("workspace tools unavailable for scout", exc_info=True)
    return [t for t in tools if getattr(t, "name", "") in _SCOUT_TOOL_NAMES]


_CODEISH_RE = re.compile(
    r"(?is)(код|скрипт|sandbox|песочниц|workspace_|leetcode|алгоритм|"
    r"compile|pytest|запусти|проверь\s+код|python|javascript|\.py\b|\.js\b|\.cpp\b)"
)


def _query_looks_codeish(query: str) -> bool:
    return bool(_CODEISH_RE.search(query or ""))


def _lead_plan(llm: Any, query: str, prior_notes: str, round_n: int) -> dict[str, Any]:
    code_hint = ""
    if _query_looks_codeish(query):
        code_hint = (
            "\nЕсли задача про код/проверку/запуск — в scout_brief явно требуй "
            "workspace_write/workspace_run/jupyter_exec ПЕРВЫМИ, web_search только "
            "если без доков нельзя.\n"
        )
    prompt = (
        "Ты ведущий аналитик Deep Research. Сформируй план раунда поиска.\n"
        f"Раунд: {round_n}\n"
        f"Запрос пользователя:\n{query}\n\n"
        f"Уже собранные заметки (может быть пусто):\n{prior_notes or '(нет)'}\n"
        f"{code_hint}\n"
        "Верни ТОЛЬКО JSON без markdown:\n"
        '{"directions":["...","..."],"scout_brief":"краткий бриф для разведчика на 3-8 предложений"}'
    )
    parsed = _parse_json_object(_invoke_text(llm, prompt)) or {}
    directions = [str(x).strip() for x in (parsed.get("directions") or []) if str(x).strip()]
    brief = str(parsed.get("scout_brief") or "").strip()
    if not directions:
        directions = [query.strip()][:1] or ["собрать ключевые факты по теме"]
    if not brief:
        brief = (
            "Найди достоверные источники, извлеки ключевые факты, цифры и URL. "
            f"Направления: {'; '.join(directions)}"
        )
    return {"directions": directions[:4], "scout_brief": brief}


def _lead_review(
    llm: Any,
    query: str,
    notes: str,
    *,
    round_n: int,
    max_rounds: int,
) -> dict[str, Any]:
    force_final = round_n >= max_rounds
    prompt = (
        "Ты ведущий аналитик. Оцени полноту собранных материалов для ответа пользователю.\n"
        f"Раунд {round_n}/{max_rounds}. force_final={force_final}.\n"
        f"Запрос:\n{query}\n\n"
        f"Материалы:\n{notes}\n\n"
        "Верни ТОЛЬКО JSON:\n"
        '{"sufficient": true|false, "gaps":["..."], "next_brief":"бриф для следующего раунда или пусто"}'
    )
    parsed = _parse_json_object(_invoke_text(llm, prompt)) or {}
    sufficient = bool(parsed.get("sufficient")) or force_final
    gaps = [str(x).strip() for x in (parsed.get("gaps") or []) if str(x).strip()]
    next_brief = str(parsed.get("next_brief") or "").strip()
    if force_final:
        sufficient = True
    return {"sufficient": sufficient, "gaps": gaps, "next_brief": next_brief}


def _lead_synthesize(llm: Any, query: str, notes: str) -> str:
    prompt = (
        "Собери финальную аналитическую сводку по запросу пользователя на русском.\n"
        "Требования: структура, факты с опорой на источники, цитаты в виде [Название](url), "
        "если URL есть; честно отмечай пробелы.\n\n"
        f"Запрос:\n{query}\n\n"
        f"Собранные материалы:\n{notes}\n"
    )
    return _invoke_text(llm, prompt).strip()


def _extract_urls(text: str) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        u = m.group(0).rstrip(".,);]")
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def _run_scout_round(
    *,
    scout_model: str,
    user_id: int,
    chat_max: bool,
    brief: str,
    directions: list[str],
    on_step: Callable[[dict[str, Any]], None] | None,
    llm: Any | None = None,
) -> dict[str, Any]:
    from infrastructure.agent_harness import run_bot_agent_loop

    tools = build_scout_tools(user_id=user_id, chat_max=chat_max)
    task = (
        "Ты разведчик Deep Research (scout). Выполни план поиска инструментами и верни "
        "сжатый конспект карточек источников: title, url, key_facts, numbers, images.\n"
        f"Бриф:\n{brief}\n\n"
        f"Направления:\n- " + "\n- ".join(directions)
    )
    system = (
        "Ты scout-агент. Используй доступные tools (web_search, image_search, fetch_url, "
        "scrape_site, browser_*, workspace_*, jupyter_exec). Не выдумывай URL. "
        "Если бриф про код/проверку/запуск — сначала workspace_write/run или jupyter_exec, "
        "не гугли решение задачи. В финале — структурированный текст с фактами и ссылками."
    )

    def _forward(step: dict[str, Any]) -> None:
        if isinstance(step, dict) and step.get("phase") in {"tool_start", "tool_done", "tool_result", "over_budget"}:
            _emit(on_step, step)

    if scout_model and scout_model != chat_model(chat_max=chat_max):
        try:
            prepare_swap_for_model(scout_model, wait_ready_sec=0.0)
        except Exception:  # noqa: BLE001
            log.debug("scout swap skipped", exc_info=True)

    result = run_bot_agent_loop(
        user_id=user_id,
        ui_mode=4,
        task=task,
        tools=tools,
        llm=llm,
        model=scout_model,
        system_prompt=system,
        max_steps=10,
        on_step=_forward,
        enable_history=False,
        enable_headroom=False,
        chat_max=bool(chat_max),
    )
    answer = str(result.get("answer") or "").strip()
    media = [str(p) for p in (result.get("media_attachments") or []) if str(p).strip()]
    urls = _extract_urls(answer)
    for step in result.get("trace") or []:
        if isinstance(step, dict):
            urls.extend(_extract_urls(str(step.get("result") or "")))
            urls.extend(_extract_urls(str(step.get("args") or "")))
    uniq_urls = list(dict.fromkeys(urls))
    return {
        "ok": bool(result.get("ok")),
        "notes": answer,
        "trace": list(result.get("trace") or []),
        "media_attachments": media,
        "urls": uniq_urls,
        "error": result.get("error"),
        "model": scout_model,
    }


def run_deep_research(
    query: str,
    *,
    user_id: int,
    chat_max: bool = False,
    max_rounds: int = 3,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    lead_llm: Any | None = None,
    scout_llm: Any | None = None,
) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query required", "answer": "", "trace": [], "media_attachments": []}

    rounds = _clamp_rounds(max_rounds)
    lead_name = chat_model(chat_max=bool(chat_max))
    scout_name = resolve_scout_model(lead_name, chat_max=bool(chat_max))
    lead = lead_llm or _make_lead_llm(lead_name)

    all_notes: list[str] = []
    all_trace: list[dict[str, Any]] = []
    all_media: list[str] = []
    all_urls: list[str] = []
    next_brief = ""

    from infrastructure.turn_cancel import raise_if_cancelled

    try:
        for round_n in range(1, rounds + 1):
            raise_if_cancelled(user_id)
            prior = "\n\n".join(all_notes) if all_notes else ""
            plan = _lead_plan(lead, q, prior + (("\n" + next_brief) if next_brief else ""), round_n)
            directions = plan["directions"]
            brief = next_brief or plan["scout_brief"]

            raise_if_cancelled(user_id)
            scout_out = _run_scout_round(
                scout_model=scout_name,
                user_id=int(user_id),
                chat_max=bool(chat_max),
                brief=brief,
                directions=directions,
                on_step=on_step,
                llm=scout_llm,
            )
            notes = str(scout_out.get("notes") or "").strip() or "(scout не вернул текст)"
            all_notes.append(f"### Раунд {round_n}\nНаправления: {', '.join(directions)}\n\n{notes}")
            all_trace.extend(list(scout_out.get("trace") or []))
            for p in scout_out.get("media_attachments") or []:
                if p and p not in all_media:
                    all_media.append(p)
            for u in scout_out.get("urls") or []:
                if u and u not in all_urls:
                    all_urls.append(u)

            sources_count = len(all_urls) or len(all_notes)
            _emit(
                on_step,
                {
                    "phase": "research_round",
                    "round": round_n,
                    "max_rounds": rounds,
                    "sources_count": sources_count,
                },
            )

            # JEV phase between scout and lead: filter URLs + coverage gate (batch-first).
            jev_review = None
            try:
                from infrastructure.jev_gates import jev_review_research_round

                jev_review = jev_review_research_round(
                    q,
                    "\n\n".join(all_notes),
                    all_urls,
                    return_model=lead_name,
                )
                if isinstance(jev_review, dict) and jev_review.get("urls_kept"):
                    all_urls[:] = list(jev_review["urls_kept"])
                _emit(
                    on_step,
                    {
                        "phase": "jev_research",
                        "round": round_n,
                        "sufficient": (jev_review or {}).get("sufficient"),
                        "coverage": (jev_review or {}).get("coverage"),
                    },
                )
            except Exception:  # noqa: BLE001
                log.debug("jev research review skipped", exc_info=True)

            # Prefer lead model VRAM for review/synth if scout/JEV swapped weights.
            if scout_name != lead_name:
                try:
                    prepare_swap_for_model(lead_name, wait_ready_sec=0.0)
                except Exception:  # noqa: BLE001
                    pass

            if isinstance(jev_review, dict) and jev_review.get("sufficient") is True and round_n < rounds:
                break
            if isinstance(jev_review, dict) and jev_review.get("sufficient") is False:
                missing = str(jev_review.get("missing_aspect") or "none")
                if missing and missing != "none":
                    next_brief = f"Закрой пробел ({missing}); отфильтрованы слабые URL."
                    continue

            raise_if_cancelled(user_id)
            review = _lead_review(
                lead,
                q,
                "\n\n".join(all_notes),
                round_n=round_n,
                max_rounds=rounds,
            )
            if review.get("sufficient"):
                break
            next_brief = str(review.get("next_brief") or "").strip()
            if not next_brief and review.get("gaps"):
                next_brief = "Закрой пробелы: " + "; ".join(review["gaps"][:4])

        raise_if_cancelled(user_id)
        summary = _lead_synthesize(lead, q, "\n\n".join(all_notes))
        if not summary:
            summary = "\n\n".join(all_notes)
        return {
            "ok": True,
            "answer": summary,
            "summary": summary,
            "trace": all_trace,
            "media_attachments": all_media,
            "media_paths": all_media,
            "sources": all_urls,
            "sources_count": len(all_urls),
            "rounds": min(len(all_notes), rounds),
            "lead_model": lead_name,
            "scout_model": scout_name,
        }
    except Exception as exc:  # noqa: BLE001
        from infrastructure.turn_cancel import TurnCancelledError

        if isinstance(exc, TurnCancelledError):
            raise
        log.exception("run_deep_research failed")
        return {
            "ok": False,
            "error": str(exc),
            "answer": "",
            "summary": "",
            "trace": all_trace,
            "media_attachments": all_media,
            "media_paths": all_media,
            "sources": all_urls,
        }


def build_deep_research_tool(
    *,
    user_id: int,
    chat_max: bool = False,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> Any:
    try:
        from langchain_core.tools import tool
    except ImportError:  # pragma: no cover
        from infrastructure.tools_external import tool  # type: ignore

    uid = int(user_id)
    max_mode = bool(chat_max)

    @tool
    def deep_research(topic: str, depth: int = 2) -> str:
        """Deep multi-round research (scout + synthesizer). Use for complex investigative questions."""
        rounds = _clamp_rounds(depth)
        result = run_deep_research(
            topic,
            user_id=uid,
            chat_max=max_mode,
            max_rounds=rounds,
            on_step=on_step,
        )
        if not result.get("ok"):
            return f"TOOL_ERROR deep_research: {result.get('error') or 'failed'}"
        body = {
            "summary": result.get("summary") or result.get("answer") or "",
            "sources": result.get("sources") or [],
            "rounds": result.get("rounds"),
            "scout_model": result.get("scout_model"),
            "lead_model": result.get("lead_model"),
        }
        payload = json.dumps(body, ensure_ascii=False)
        media = list(result.get("media_attachments") or [])
        if media:
            return json.dumps(
                {"text": payload, "media_attachments": media},
                ensure_ascii=False,
            )
        return payload

    return deep_research
