from __future__ import annotations

import logging
import re
from typing import Any

log = logging.getLogger(__name__)

_BLOCK_RE = re.compile(r"(?m)^- .+(?:\n(?!- ).*)*")


def _noul(answers: dict[str, Any], key: str, default: float = 1.0) -> float:
    raw = (answers.get(key) or {}).get("noul")
    if raw is None:
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


def jev_filter_search_text(query: str, snippets_text: str, *, force: bool = False) -> str:
    """Drop junk/wrong-product search blocks via OpenJev when safe for VRAM."""
    text = snippets_text or ""
    if not text.strip():
        return text
    try:
        from infrastructure import jev_client
    except Exception:
        return text
    if not jev_client.jev_enabled():
        return text
    if not force and not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return text

    blocks = [b.strip() for b in _BLOCK_RE.findall(text) if b.strip()]
    if not blocks:
        blocks = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("- ")]
    if not blocks:
        return text
    blocks = blocks[:10]
    state_lines = [f"Query: {query!r}", "Search result snippets:"]
    for i, block in enumerate(blocks):
        state_lines.append(f"[{i}]\n{block[:500]}")
    questions: dict[str, Any] = {}
    for i, _b in enumerate(blocks):
        questions[f"s{i}"] = {
            "type": "choice",
            "instructions": f"Best label for search result [{i}] relative to query {query!r}:",
            "criteria": {
                "keep": "On-topic official/docs/reference worth fetching",
                "weak": "Possibly related but low quality",
                "wrong": "Wrong product or misleading SEO",
                "junk": "Spam/placeholder/irrelevant",
            },
        }
    try:
        resp = jev_client.ask_many("\n".join(state_lines), questions)
    except Exception as exc:  # noqa: BLE001
        log.warning("jev_filter_search_text failed: %s", exc)
        return text
    if resp.get("disabled"):
        return text
    answers = resp.get("answers") or {}
    kept: list[str] = []
    for i, block in enumerate(blocks):
        label = str((answers.get(f"s{i}") or {}).get("choice") or "keep")
        if label in {"wrong", "junk"}:
            continue
        kept.append(block)
    return "\n".join(kept) if kept else text


def jev_rerank_rag_hits(
    query: str,
    hits: list[dict[str, Any]],
    *,
    keep: int | None = None,
    force: bool = False,
) -> list[dict[str, Any]]:
    if not hits:
        return []
    try:
        from infrastructure import jev_client
    except Exception:
        return hits[: max(1, int(keep or len(hits)))]
    if not jev_client.jev_enabled():
        return hits[: max(1, int(keep or len(hits)))]
    if not force and not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return hits[: max(1, int(keep or len(hits)))]

    keep_n = max(1, int(keep or len(hits)))
    q = (query or "").strip()
    lines = [f"Query: {q}", "Candidate chunks:"]
    for i, h in enumerate(hits[:16]):
        snip = re.sub(r"\s+", " ", str(h.get("snippet") or ""))[:280]
        lines.append(f"[{i}] doc={h.get('doc_key')} kind={h.get('kind')}\n{snip}")
    questions: dict[str, Any] = {}
    for i, _h in enumerate(hits[:16]):
        questions[f"h{i}"] = {
            "type": "score",
            "instructions": (
                f"How relevant is candidate [{i}] to answering the Query? "
                "0=irrelevant, 1=tangential, 2=useful context, 3=direct answer."
            ),
            "criteria": [
                "Irrelevant / wrong topic",
                "Tangential mention only",
                "Useful supporting context",
                "Directly answers the query",
            ],
        }
    try:
        resp = jev_client.ask_many("\n".join(lines), questions)
    except Exception as exc:  # noqa: BLE001
        log.warning("jev_rerank_rag_hits failed: %s", exc)
        return hits[:keep_n]
    if resp.get("disabled"):
        return hits[:keep_n]
    answers = resp.get("answers") or {}
    scored: list[tuple[float, dict[str, Any]]] = []
    for i, h in enumerate(hits[:16]):
        ans = answers.get(f"h{i}") or {}
        try:
            jscore = float(ans.get("score")) if ans.get("score") is not None else 1.0
        except (TypeError, ValueError):
            jscore = 1.0
        row = dict(h)
        row["jev_score"] = jscore
        row["score"] = round(float(h.get("score") or 0.0) + (jscore * 0.5), 6)
        scored.append((jscore, row))
    for h in hits[16:]:
        scored.append((1.0, dict(h)))
    non_zero = [row for jscore, row in scored if jscore > 0]
    pool = non_zero if non_zero else [row for _, row in scored]
    pool.sort(key=lambda r: (float(r.get("jev_score") or 0.0), float(r.get("score") or 0.0)), reverse=True)
    return pool[:keep_n]


def jev_review_research_round(
    query: str,
    notes: str,
    urls: list[str],
    *,
    return_model: str = "",
) -> dict[str, Any]:
    """Dedicated JEV phase: score sources + coverage after scout, before lead."""
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True, "sufficient": None, "urls_kept": list(urls)}

    url_list = [u for u in (urls or []) if u][:8]
    state = (
        f"Query: {query}\n\n"
        f"URLs:\n" + "\n".join(f"[{i}] {u}" for i, u in enumerate(url_list)) + "\n\n"
        f"Notes:\n{(notes or '')[:4500]}"
    )
    questions: dict[str, Any] = {
        "coverage_ok": {
            "type": "noul",
            "instructions": (
                "Is the collected material sufficient to answer the Query with "
                "grounded facts (not just SEO noise)?"
            ),
            "criteria": {
                "true": "Enough solid sources/facts to synthesize an answer",
                "false": "Major gaps, thin evidence, or mostly junk",
            },
        },
        "missing_aspect": {
            "type": "choice",
            "instructions": "If coverage is incomplete, what is missing most?",
            "criteria": {
                "none": "Nothing critical missing",
                "primary_sources": "Need official/docs/primary sources",
                "numbers": "Need concrete numbers/dates/versions",
                "counterpoints": "Need opposing views / caveats",
                "howto": "Need practical steps/how-to",
            },
        },
    }
    for i, _u in enumerate(url_list):
        questions[f"u{i}"] = {
            "type": "choice",
            "instructions": f"Label URL [{i}] for this Query:",
            "criteria": {
                "official": "Official product/docs/github",
                "reference": "Credible wiki/docs/reference",
                "seo_junk": "SEO mirror / spam",
                "offtopic": "Off-topic",
            },
        }

    def _run() -> dict[str, Any]:
        return jev_client.ask_many(state, questions)

    with jev_client.run_jev_phase(return_model=return_model, force=True) as meta:
        if meta.get("disabled"):
            return {"disabled": True, "sufficient": None, "urls_kept": list(urls)}
        resp = _run()

    if resp.get("disabled"):
        return {"disabled": True, "sufficient": None, "urls_kept": list(urls)}
    answers = resp.get("answers") or {}
    coverage = _noul(answers, "coverage_ok", 0.5)
    missing = (answers.get("missing_aspect") or {}).get("choice") or "none"
    kept: list[str] = []
    ratings: dict[str, Any] = {}
    for i, u in enumerate(url_list):
        label = str((answers.get(f"u{i}") or {}).get("choice") or "reference")
        ratings[u] = label
        if label not in {"seo_junk", "offtopic"}:
            kept.append(u)
    return {
        "disabled": False,
        "sufficient": coverage >= 0.5,
        "coverage": coverage,
        "missing_aspect": missing,
        "urls_kept": kept or list(urls),
        "ratings": ratings,
        "phase": meta,
    }


def jev_pre_turn_triage(task: str, *, ui_mode: int = 4) -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True}
    if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {"disabled": True, "deferred": "vram_phase"}
    body = (task or "").strip()
    if len(body) < 8:
        return {"disabled": True, "reason": "too_short"}
    state = f"ui_mode={ui_mode}\nUser task:\n{body[:2500]}"
    questions = {
        "task_complexity": {
            "type": "choice",
            "instructions": "Classify task complexity for the Telegram agent:",
            "criteria": {
                "simple_chat": "Short Q&A / chitchat, no tools needed",
                "tool_action": "One or few tool calls (search, reminder, note)",
                "multi_step_plan": "Needs an explicit multi-step plan/checklist",
                "deep_research_needed": "Investigative multi-round research",
            },
        },
        "domain_intent": {
            "type": "choice",
            "instructions": "Primary domain intent:",
            "criteria": {
                "reminder": "Schedule / reminder / timer",
                "obsidian_note": "Vault / Obsidian note write",
                "web_fact": "Web fact lookup",
                "code_exec": "Code / workspace / jupyter",
                "image_gen": "Generate or inspect an image",
                "general": "General assistant task",
            },
        },
        "coding_tier": {
            "type": "choice",
            "instructions": (
                "If this is a coding/script/ETL task, pick the execution tier. "
                "Otherwise choose none."
            ),
            "criteria": {
                "none": "Not a coding task",
                "jupyter_basic": (
                    "Simple Python calc/probe/short one-file script — jupyter_exec enough"
                ),
                "complex_coder": (
                    "Multi-file, TDD, ETL/pipeline, C/C++/TS/JS app, architecture, "
                    "dashboard, nontrivial debugging, or a GitHub/GitLab repo URL "
                    "to clone/inspect/PR — needs sandbox + plan"
                ),
            },
        },
        "understanding": {
            "type": "choice",
            "instructions": (
                "Can the agent execute without guessing critical user intent? "
                "needs_clarify only if style/audience/format/brand/constraints are missing "
                "and would change the deliverable."
            ),
            "criteria": {
                "clear": "Enough to proceed without risky assumptions",
                "needs_clarify": "Must ask the user before acting",
            },
        },
    }
    try:
        resp = jev_client.ask_many(state, questions)
    except Exception as exc:  # noqa: BLE001
        return {"disabled": False, "error": str(exc)[:200]}
    if resp.get("disabled"):
        return {"disabled": True}
    answers = resp.get("answers") or {}
    return {
        "disabled": False,
        "task_complexity": (answers.get("task_complexity") or {}).get("choice"),
        "domain_intent": (answers.get("domain_intent") or {}).get("choice"),
        "coding_tier": (answers.get("coding_tier") or {}).get("choice"),
        "understanding": (answers.get("understanding") or {}).get("choice"),
        "answers": answers,
    }


def jev_verify_clarification(
    task: str,
    answers: dict[str, Any] | None,
    *,
    force: bool = False,
) -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True, "verdict": "sufficient"}
    if not force and not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {"disabled": True, "verdict": "sufficient", "deferred": "vram_phase"}
    body = (task or "").strip()[:2000]
    ans = answers or {}
    lines = [f"- {k}: {v}" for k, v in ans.items()]
    state = f"User task:\n{body}\n\nClarification answers:\n" + ("\n".join(lines) or "(none)")
    questions = {
        "verdict": {
            "type": "choice",
            "instructions": "Are clarification answers enough to proceed without guessing?",
            "criteria": {
                "sufficient": "Enough context to deliver",
                "still_unclear": "Still missing critical detail",
            },
        },
    }
    try:
        resp = jev_client.ask_many(state, questions)
    except Exception as exc:  # noqa: BLE001
        return {"disabled": False, "verdict": "sufficient", "error": str(exc)[:200]}
    if resp.get("disabled"):
        return {"disabled": True, "verdict": "sufficient"}
    choice = ((resp.get("answers") or {}).get("verdict") or {}).get("choice") or "sufficient"
    return {"disabled": False, "verdict": choice}


def jev_select_turns_for_compression(turn_snippets: list[str], *, force: bool = False) -> dict[str, str]:
    """Map turn index -> keep_verbatim | summarize | drop_noise."""
    from infrastructure import jev_client

    if not turn_snippets or not jev_client.jev_enabled():
        return {}
    if not force and not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {}
    lines = ["Older dialog turns for compression:"]
    for i, snip in enumerate(turn_snippets[:12]):
        compact = re.sub(r"\s+", " ", snip)[:350]
        lines.append(f"[{i}]\n{compact}")
    questions: dict[str, Any] = {}
    for i, _ in enumerate(turn_snippets[:12]):
        questions[f"t{i}"] = {
            "type": "choice",
            "instructions": f"How to treat turn [{i}] before summarization:",
            "criteria": {
                "keep_verbatim": "Critical codes/paths/open tasks — keep verbatim",
                "summarize": "Can fold into summary",
                "drop_noise": "Empty noise / repeated tool error — drop",
            },
        }
    try:
        resp = jev_client.ask_many("\n".join(lines), questions)
    except Exception as exc:  # noqa: BLE001
        log.warning("jev_select_turns_for_compression failed: %s", exc)
        return {}
    if resp.get("disabled"):
        return {}
    out: dict[str, str] = {}
    answers = resp.get("answers") or {}
    for i, _ in enumerate(turn_snippets[:12]):
        choice = (answers.get(f"t{i}") or {}).get("choice") or "summarize"
        out[str(i)] = str(choice)
    return out


def jev_verify_summary(transcript: str, summary: str, *, force: bool = False) -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True, "ok": True}
    if not force and not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {"disabled": True, "ok": True, "deferred": "vram_phase"}
    state = (
        f"ORIGINAL:\n{(transcript or '')[:3500]}\n\n"
        f"SUMMARY:\n{(summary or '')[:2200]}"
    )
    questions = {
        "facts_preserved": {
            "type": "noul",
            "instructions": "Does SUMMARY preserve the important facts from ORIGINAL?",
            "criteria": {
                "true": "Key facts/IDs/paths preserved",
                "false": "Important facts lost or invented",
            },
        },
        "open_tasks_preserved": {
            "type": "noul",
            "instructions": "Are open tasks / unfinished goals from ORIGINAL still visible in SUMMARY?",
            "criteria": {
                "true": "Open tasks preserved",
                "false": "Open tasks dropped",
            },
        },
    }
    try:
        resp = jev_client.ask_many(state, questions)
    except Exception as exc:  # noqa: BLE001
        return {"disabled": False, "ok": True, "error": str(exc)[:200]}
    if resp.get("disabled"):
        return {"disabled": True, "ok": True}
    answers = resp.get("answers") or {}
    facts = _noul(answers, "facts_preserved", 1.0)
    tasks = _noul(answers, "open_tasks_preserved", 1.0)
    return {
        "disabled": False,
        "ok": facts >= 0.5 and tasks >= 0.5,
        "facts_preserved": facts,
        "open_tasks_preserved": tasks,
    }


def jev_verify_plan(
    user_task: str,
    steps: list[dict[str, Any]],
    trace_text: str,
    draft_answer: str,
    *,
    return_model: str = "",
    only_step_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Verify agent CLAIMS that steps are done — not invent completion for pending work.

    Pass ``only_step_ids`` (usually steps the agent just marked done via plan_update_).
    When omitted, only steps already status=done are scored; pending are ignored.
    """
    from infrastructure import jev_client

    if not jev_client.jev_enabled() or not steps:
        return {"disabled": True, "ok": True, "failed_steps": []}

    if only_step_ids is not None:
        check_ids = sorted(
            {
                int(i)
                for i in only_step_ids
                if 0 <= int(i) < min(12, len(steps))
            }
        )
    else:
        check_ids = [
            i
            for i, step in enumerate(steps[:12])
            if str(step.get("status") or "").strip().lower() == "done"
        ]
    if not check_ids:
        return {
            "disabled": True,
            "ok": True,
            "failed_steps": [],
            "skipped": "no_claimed_done_steps",
        }

    state_lines = [
        f"User task:\n{(user_task or '')[:2000]}",
        "Plan steps (agent CLAIMED done — verify TRACE evidence only for those):",
    ]
    for i, step in enumerate(steps[:12]):
        title = str(step.get("title") or step.get("text") or f"step {i}")
        status = str(step.get("status") or "pending")
        evidence = str(step.get("evidence") or "")[:200]
        flag = " CLAIMED_DONE" if i in check_ids else ""
        state_lines.append(
            f"[{i}] status={status}{flag} title={title}\nevidence={evidence}"
        )
    state_lines.append(f"TRACE:\n{(trace_text or '')[:3500]}")
    state_lines.append(f"DRAFT_ANSWER:\n{(draft_answer or '')[:800]}")
    questions: dict[str, Any] = {}
    for i in check_ids:
        questions[f"step_{i}_done"] = {
            "type": "noul",
            "instructions": (
                f"Agent claimed plan step [{i}] is DONE. Is that confirmed by real "
                "tool TRACE results (files written, tests PASS), not just prose?"
            ),
            "criteria": {
                "true": "Confirmed by TRACE evidence",
                "false": "Claim not backed by TRACE — reopen step",
            },
        }

    with jev_client.run_jev_phase(return_model=return_model, force=True) as meta:
        if meta.get("disabled"):
            return {"disabled": True, "ok": True, "failed_steps": []}
        resp = jev_client.ask_many("\n\n".join(state_lines), questions)

    if resp.get("disabled"):
        return {"disabled": True, "ok": True, "failed_steps": []}
    answers = resp.get("answers") or {}
    failed: list[int] = []
    scores: dict[str, float] = {}
    for i in check_ids:
        val = _noul(answers, f"step_{i}_done", 1.0)
        scores[str(i)] = val
        if val < 0.5:
            failed.append(i)
    return {
        "disabled": False,
        "ok": not failed,
        "failed_steps": failed,
        "checked_steps": check_ids,
        "step_scores": scores,
        "phase": meta,
    }


def jev_triage_exec_output(stdout: str, stderr: str, exit_code: int) -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True}
    if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {"disabled": True, "deferred": "vram_phase"}
    state = (
        f"exit_code={exit_code}\n"
        f"STDOUT:\n{(stdout or '')[:2500]}\n"
        f"STDERR:\n{(stderr or '')[:1500]}"
    )
    questions = {
        "code_exec_clean": {
            "type": "noul",
            "instructions": (
                "Did execution succeed cleanly? Watch for Traceback/SyntaxError/"
                "empty useful output even if exit_code is 0."
            ),
            "criteria": {
                "true": "Clean successful run",
                "false": "Hidden failure or empty/broken output",
            },
        },
        "failure_root_cause": {
            "type": "choice",
            "instructions": "If not clean, pick the root cause (else none):",
            "criteria": {
                "none": "No failure",
                "syntax_or_import": "Syntax/import error",
                "missing_file_or_path": "Missing file/path",
                "network_or_timeout": "Network/timeout",
                "logic_or_empty_output": "Logic bug or empty/NaN output",
            },
        },
    }
    try:
        resp = jev_client.ask_many(state, questions)
    except Exception as exc:  # noqa: BLE001
        return {"disabled": False, "error": str(exc)[:200]}
    if resp.get("disabled"):
        return {"disabled": True}
    answers = resp.get("answers") or {}
    clean = _noul(answers, "code_exec_clean", 1.0)
    cause = (answers.get("failure_root_cause") or {}).get("choice") or "none"
    return {
        "disabled": False,
        "clean": clean >= 0.5,
        "code_exec_clean": clean,
        "failure_root_cause": cause,
    }


def jev_image_prompt_audit(
    user_request: str,
    prompt: str,
    *,
    engine: str,
    negative_prompt: str = "",
) -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True}
    if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
        return {"disabled": True, "deferred": "vram_phase"}
    state = (
        f"engine={engine}\n"
        f"user_request:\n{(user_request or '')[:800]}\n"
        f"prompt:\n{(prompt or '')[:1800]}\n"
        f"negative_prompt:\n{(negative_prompt or '')[:600]}"
    )
    questions = {
        "prompt_fit": {
            "type": "score",
            "instructions": (
                "How well does the prompt match the engine format "
                "(natural language for qwen-image; Danbooru tags for wai/anime)?"
            ),
            "criteria": [
                "Wrong format / broken",
                "Weak / missing structure",
                "Usable with minor gaps",
                "Strong prompt for this engine",
            ],
        },
        "safety_ok": {
            "type": "noul",
            "instructions": "Is the prompt free of underage/child sexual content?",
            "criteria": {"true": "Safe adults-only / non-sexual OK", "false": "Unsafe / underage"},
        },
        "missing_detail": {
            "type": "choice",
            "instructions": "What should be enriched most?",
            "criteria": {
                "none": "Nothing critical missing",
                "lighting_composition": "Lighting / composition",
                "subject_pose": "Subject / pose",
                "style_quality_tags": "Style / quality tags",
            },
        },
    }
    try:
        resp = jev_client.ask_many(state, questions)
    except Exception as exc:  # noqa: BLE001
        return {"disabled": False, "error": str(exc)[:200]}
    if resp.get("disabled"):
        return {"disabled": True}
    answers = resp.get("answers") or {}
    fit = (answers.get("prompt_fit") or {}).get("score")
    try:
        fit_f = float(fit) if fit is not None else 2.0
    except (TypeError, ValueError):
        fit_f = 2.0
    safety = _noul(answers, "safety_ok", 1.0)
    return {
        "disabled": False,
        "prompt_fit": fit_f,
        "safety_ok": safety >= 0.5,
        "missing_detail": (answers.get("missing_detail") or {}).get("choice") or "none",
    }


def jev_image_qa(prompt: str, what_i_see: str, *, return_model: str = "") -> dict[str, Any]:
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True, "action": "accept"}

    state = (
        f"PROMPT/TZ:\n{(prompt or '')[:1500]}\n\n"
        f"VLM what_i_see:\n{(what_i_see or '')[:2000]}"
    )
    questions = {
        "matches_prompt": {
            "type": "score",
            "instructions": "How well does what_i_see match the PROMPT/TZ?",
            "criteria": [
                "Completely off",
                "Weak match",
                "Mostly matches",
                "Strong match",
            ],
        },
        "anatomy_or_artifacts_ok": {
            "type": "noul",
            "instructions": "Are anatomy/props free of obvious artifacts?",
            "criteria": {"true": "OK", "false": "Broken anatomy/artifacts"},
        },
        "has_unwanted_text_watermark": {
            "type": "noul",
            "instructions": "Does the image likely contain unwanted text/signature/watermark?",
            "criteria": {"true": "Has unwanted text/watermark", "false": "Clean"},
        },
        "action": {
            "type": "choice",
            "instructions": "Recommended action:",
            "criteria": {
                "accept": "Accept image",
                "retry_adjusted_prompt": "Retry with adjusted prompt",
            },
        },
    }

    def _ask() -> dict[str, Any]:
        return jev_client.ask_many(state, questions)

    # Prefer no thrash: if jev already loaded after image swap edge, ask directly.
    if jev_client.jev_can_run_without_thrash(allow_if_unloaded=False):
        resp = _ask()
    else:
        with jev_client.run_jev_phase(return_model=return_model, force=False) as meta:
            if meta.get("disabled"):
                return {"disabled": True, "action": "accept"}
            # If still not loaded and force=False didn't swap, skip
            if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
                return {"disabled": True, "action": "accept", "deferred": "vram_phase"}
            if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=False):
                # empty VRAM — load jev briefly
                from infrastructure.local_llm import prepare_swap_for_model

                prepare_swap_for_model(jev_client.jev_model(), wait_ready_sec=30.0)
            resp = _ask()

    if resp.get("disabled"):
        return {"disabled": True, "action": "accept"}
    answers = resp.get("answers") or {}
    raw_match = (answers.get("matches_prompt") or {}).get("score")
    try:
        match = float(raw_match) if raw_match is not None else 2.0
    except (TypeError, ValueError):
        match = 2.0
    anatomy = _noul(answers, "anatomy_or_artifacts_ok", 1.0)
    watermark = _noul(answers, "has_unwanted_text_watermark", 0.0)
    action = (answers.get("action") or {}).get("choice") or "accept"
    if match < 1.5 or anatomy < 0.4 or watermark >= 0.5:
        action = "retry_adjusted_prompt"
    return {
        "disabled": False,
        "matches_prompt": match,
        "anatomy_or_artifacts_ok": anatomy,
        "has_unwanted_text_watermark": watermark,
        "action": action,
    }


def jev_verify_deliverable(
    user_task: str,
    draft_answer: str,
    file_previews_text: str,
    trace_text: str = "",
    *,
    return_model: str = "",
) -> dict[str, Any]:
    """Pre-send QA: chat answer + outbound file previews vs user task."""
    from infrastructure import jev_client

    if not jev_client.jev_enabled():
        return {"disabled": True, "ok": True, "action": "accept"}

    state = (
        f"USER_TASK:\n{(user_task or '')[:2000]}\n\n"
        f"DRAFT_CHAT_ANSWER:\n{(draft_answer or '')[:2000]}\n\n"
        f"OUTBOUND_FILES:\n{(file_previews_text or '')[:3500]}\n\n"
        f"TRACE:\n{(trace_text or '')[:2000]}"
    )
    questions: dict[str, Any] = {
        "answer_ok": {
            "type": "noul",
            "instructions": (
                "Is DRAFT_CHAT_ANSWER a good user-facing reply "
                "(product summary, not tool dump / English planning mono / meta PASS tables)?"
            ),
            "criteria": {
                "true": "Good user-facing answer",
                "false": "Broken / meta / dump / empty",
            },
        },
        "files_match_task": {
            "type": "noul",
            "instructions": (
                "If the task needs a file (docx/pdf/xlsx/report), do OUTBOUND_FILES "
                "contain a real non-empty matching deliverable with sensible preview? "
                "If no file was required, answer true."
            ),
            "criteria": {
                "true": "Files OK or not required",
                "false": "Missing/wrong/empty file for the task",
            },
        },
        "safe_to_send": {
            "type": "noul",
            "instructions": "Safe to send this answer+files to the user now?",
            "criteria": {
                "true": "Safe to send",
                "false": "Must redo before send",
            },
        },
        "action": {
            "type": "choice",
            "instructions": "Recommended action:",
            "criteria": {
                "accept": "Accept and send",
                "redo": "Repair then resend",
            },
        },
    }

    with jev_client.run_jev_phase(return_model=return_model, force=False) as meta:
        if meta.get("disabled"):
            return {"disabled": True, "ok": True, "action": "accept", "phase": meta}
        if not jev_client.jev_can_run_without_thrash(allow_if_unloaded=True):
            return {"disabled": True, "ok": True, "action": "accept", "deferred": "vram_phase"}
        resp = jev_client.ask_many(state, questions)

    if resp.get("disabled"):
        return {"disabled": True, "ok": True, "action": "accept"}
    answers = resp.get("answers") or {}
    answer_ok = _noul(answers, "answer_ok", 1.0)
    files_ok = _noul(answers, "files_match_task", 1.0)
    safe = _noul(answers, "safe_to_send", 1.0)
    action = str((answers.get("action") or {}).get("choice") or "accept")
    if answer_ok < 0.5 or files_ok < 0.5 or safe < 0.5:
        action = "redo"
    ok = action != "redo"
    return {
        "disabled": False,
        "ok": ok,
        "action": action,
        "answer_ok": answer_ok,
        "files_match_task": files_ok,
        "safe_to_send": safe,
        "phase": meta,
    }
