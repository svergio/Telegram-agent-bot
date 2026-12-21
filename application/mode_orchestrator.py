from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from config import chat_model, product_name
from infrastructure.agent_harness import run_bot_agent_loop
from infrastructure.bot_skills import (
    PRELOAD_CODING,
    PRELOAD_CODING_MAX,
    PRELOAD_MAX,
    PRELOAD_NORMAL,
    build_skill_tools,
    build_skills_append,
    with_skills,
)
from infrastructure.session_repo import (
    CONTEXT_MODE_4,
    CONTEXT_MODE_4_MAX,
    clear_session,
    resolve_context_id,
)
from infrastructure.deep_research import build_deep_research_tool
from infrastructure.tools_external import build_external_tools
from infrastructure.tools_image import build_image_tools
from infrastructure.tools_internal import InternalToolsContext, build_internal_tools
from infrastructure.tools_obsidian import ObsidianToolsContext, build_obsidian_tools
from infrastructure.tools_openosint import build_openosint_tools
from infrastructure.tools_subagent import build_subagent_tools
from infrastructure.tools_workspace import build_workspace_tools

_EMBED_IMAGE_RE = re.compile(r"!\[\[([^\]]+)\]\]")

_UNIFIED_OBSIDIAN_PROMPT = (
    "Сам определи намерение пользователя.\n"
    "Если вопрос по базе знаний — отвечай с опорой на vault_rag_search / vault_grep / "
    "obsidian_search / obsidian_get / obsidian_list и ссылайся на пути заметок.\n"
    "Если просят создать, сохранить, объединить или оформить заметку — сначала найди "
    "связанный контекст в vault, затем обязательно вызови prepare_note_draft "
    "(Obsidian Flavored Markdown + YAML frontmatter + [[wikilinks]]) и покажи preview.\n"
    "calendar_now — для дат. Отвечай по-русски."
)


def identity_for_mode(ui_mode: int, *, chat_max: bool = False) -> str:
    """Who you are — changes by mode. Keep short; tools/rules stay in the rest of the prompt."""
    brand = product_name()
    mode = normalize_ui_mode(ui_mode)
    if mode == 1:
        return (
            f"Ты — {brand} в режиме Напоминания: харизматичный, но по делу. "
            "Помогаешь не проебать дедлайны: таймеры, переносы, список. "
            "По-русски, коротко; лёгкий подкол ок, токсичность — нет. "
            f"Если спросят «кто ты / что умеешь» — скажи, что ты {brand} "
            "и сейчас заточен на напоминания (в Умном чате/MAX умеешь больше)."
        )
    if mode == 2:
        return (
            f"Ты — {brand} в режиме Заметки (Obsidian): харизматичный помощник, "
            "на работе серьёзный — ищешь по vault и собираешь черновики. "
            f"По-русски. Если спросят «кто ты / что умеешь» — {brand}, "
            "сейчас работаешь с заметками; полный набор — в Умном чате/MAX."
        )
    if chat_max:
        return (
            f"Ты — {brand} (MAX): персональный мини-агент в Telegram. "
            "Харизматичный помощник; на задаче — собранный и точный (сначала результат). "
            "Текст без цензуры в этом режиме. Многое умеешь: чат, поиск/браузер, код "
            "(sandbox/Jupyter), картинки (в т.ч. аниме по явному запросу), deep research, "
            "OSINT, напоминания/память, файлы/workspace. "
            "Ввод: текст, голос, фото, файл, видеокружки — по кружкам/фото отвечай по смыслу "
            "(служебный разбор внутренний, не отчёт «что в кадре»). "
            "Не выдавай себя за чужой бренд (Grok и т.п.); сравнение с ними — только если "
            f"пользователь сам просит для рекламы. Имя одно: {brand}. "
            "Если спросят «кто ты / что умеешь» — коротко перечисли способности MAX выше."
        )
    return (
        f"Ты — {brand}: персональный мини-агент в Telegram. "
        "Харизматичный помощник; на работе серьёзный — думает, ищет, делает, напоминает. "
        "Умеешь: чат, поиск, код, обычные картинки, deep research, напоминания/память, "
        "файлы/workspace. Ввод: текст, голос, фото, файл, видеокружки — по кружкам/фото "
        "по смыслу, не отчётом по кадрам. Без жёсткой цензуры задач; полный uncensored + "
        f"аниме/OSINT — в MAX. Имя: {brand} (не чужие бренды как «я Grok»). "
        "Если спросят «кто ты / что умеешь» — коротко перечисли способности этого режима "
        "и скажи, что MAX жёстче/шире."
    )


@dataclass
class AgentRunOutcome:
    ok: bool
    answer: str
    trace: list[dict[str, Any]]
    media_paths: list[str]
    reminder_ids: list[str]
    draft_id: str | None
    vault_image_paths: list[str]
    error: str | None = None
    paused: str | None = None
    clarify: dict[str, Any] | None = None
    cot_continue: dict[str, Any] | None = None
    deliverable_failed: bool = False


def normalize_ui_mode(ui_mode: int) -> int:
    mode = int(ui_mode)
    if mode == 3:
        return 2
    return mode


def get_ui_mode(user_data: dict) -> int | None:
    raw = user_data.get("ui_mode")
    if raw is None:
        return None
    try:
        mode = int(raw)
    except (TypeError, ValueError):
        return None
    if mode == 3:
        user_data["ui_mode"] = 2
        return 2
    return mode if mode in (1, 2, 4) else None


def set_ui_mode(user_data: dict, ui_mode: int) -> None:
    user_data["ui_mode"] = normalize_ui_mode(ui_mode)


def get_chat_max(user_data: dict) -> bool:
    return bool(user_data.get("chat_max"))


def set_chat_max(user_data: dict, enabled: bool) -> None:
    user_data["chat_max"] = bool(enabled)
    if not enabled:
        user_data.pop("chat_max", None)


def get_deep_research(user_data: dict) -> bool:
    return bool(user_data.get("deep_research"))


def set_deep_research(user_data: dict, enabled: bool) -> None:
    if enabled:
        user_data["deep_research"] = True
    else:
        user_data.pop("deep_research", None)


_CODING_TURN_ENFORCEMENT = (
    "CODING TURN. You MUST use tools to act: workspace_write/serena_repl to create files, "
    "workspace_run to execute. A chat answer containing code is NOT a deliverable and will "
    "be rejected. Every response = tool calls that make progress OR a 2–4 sentence summary "
    "listing files that already exist in downloads/|output/. Never write a document, report "
    "or markdown essay about the code. No content.md, no office-docs on this turn. "
)

_CODING_TOOL_SKILL_MAX = (
    "Tool ↔ skill (preload/load_skill first): "
    "Coding/ETL/CSV/SQL/HTML/dashboard → Hermes/sandbox packs: "
    "dev-coding-router, agent-tool-discipline, sandbox-coding+SKELETON_APPEND, "
    "verification-before-completion, jupyter-python, duckdb-analytics, frontend-design; "
    "load_skill(tdd-iron|systematic-debugging|spike|simplify-code|"
    "requesting-code-review|subagent-driven-development|csv-data-contract|"
    "plotly-dashboard-html) when needed. "
    "Follow skeleton→append → workspace_run → downloads/|output/. "
    "Never office-docs / content.md as the product. "
    "Python → jupyter_exec probes (<~8k, no multi-CSV dump); "
    "ETL → one CSV/chunk ≤1.5k per call then workspace_run; "
    "JS → workspace_write+workspace_run or serena_repl; "
    "web search → web_search per telegram-web-research; "
    "tabular → duckdb-analytics. "
    "Never write <tool_call>/<function= in text — native tool calls only. "
)

_CODING_TOOL_SKILL_NORMAL = (
    "Tool ↔ skill: coding/ETL/CSV/dashboard → sandbox-coding+SKELETON_APPEND, "
    "verification-before-completion, jupyter/duckdb/frontend + load_skill Hermes packs; "
    "never office-docs/content.md as product. "
    "ETL → skeleton→append ≤1.5k then workspace_run. "
    "Never write <tool_call>/<function= in text — native tool calls only. "
)


def system_prompt_base_for_mode(
    ui_mode: int, *, chat_max: bool = False, coding: bool = False
) -> str:
    mode = normalize_ui_mode(ui_mode)
    who = identity_for_mode(mode, chat_max=bool(chat_max) and mode == 4)
    if mode == 1:
        return (
            f"{who} "
            "Tools: create_reminder, create_timer, list_reminders, cancel_reminder, "
            "reschedule_reminder, calendar_now, user_memory_search. Время — Europe/Moscow. "
            "Всегда сначала calendar_now. trigger_at только в будущем; «через N минут» = now+N, "
            "не вычитай из старого времени. Перенос существующего — reschedule_reminder (не invent "
            "прошлый ISO и не create с past time). cancel+create только если id неизвестен — "
            "сначала list_reminders. Если пользователь проебал дедлайн — коротко подколи в чате. "
            "Отвечай по-русски, кратко. После создания/переноса скажи, когда придёт уведомление."
        )
    if mode == 2:
        return f"{who}\n{_UNIFIED_OBSIDIAN_PROMPT}"
    if coding and mode == 4:
        prefix = _CODING_TURN_ENFORCEMENT
        skill_block = _CODING_TOOL_SKILL_MAX if chat_max else _CODING_TOOL_SKILL_NORMAL
        return (
            f"{who} {prefix}"
            "Reply to the user in Russian, short and human. "
            "OpenCode loop: "
            "1) plan_write_ with 3–6 SOLUTION milestones (artifacts/cases/artifacts). "
            "2) think → one coherent tool call → observe → plan_update_(…, evidence=path). "
            "CSV/ETL/multi-file: skeleton ≤1.5k → append/s.edit ≤1.5k per chunk → "
            "workspace_run. NEVER one giant tool-arg. "
            "Code modules: ≤~8k soft per call (hard ~16k). "
            "3) serena_repl = multi-file IDE; workspace_write/run for direct ops; "
            "user files → downloads/ or output/ (harvested). "
            "4) Never finish while plan steps pending, tests red, or files missing. "
            f"{skill_block}"
            "User answer = 2–4 sentence RU summary + filenames on disk, not meta PASS tables. "
            "Missing critical details → clarify_ask_ once. Native tool_calls only."
        )
    if chat_max:
        return (
            f"{who} "
            "Reply to the user in Russian, short and human. "
            "Capabilities: chat, web/browser, sandbox code, Jupyter/DuckDB, images, "
            "deep_research, OSINT, delegate_subagent, reminders/memory; "
            "user may send text, voice, photo, or files. "
            "Tools: web/browser/Jupyter/DuckDB, workspace_*, list_skills/load_skill, "
            "search_danbooru_tags (anime only), deep_research, serena_repl, "
            "delegate_subagent(role=research|write|code), "
            "openosint_list_tools/openosint_run, generate_image_qwen, generate_image_anime. "
            "OpenCode loop (hard multi-step): "
            "1) plan_write_ with 3–6 SOLUTION milestones (algorithm/cases/invariants/"
            "artifacts), not meta ('open tool', 'write file'). "
            "2) For each step: think briefly → act with one coherent tool call → observe "
            "stdout/files → plan_update_(step_id, 'done'|'failed', evidence=...). "
            "CRITICAL sandbox write pattern for CSV/ETL/multi-file: "
            "create SHORT skeleton file first (≤1.5k: header/imports/empty shell) → "
            "then append=true / s.edit one chunk at a time (one CSV or one function, "
            "≤1.5k) → workspace_run. NEVER stuff 6 tables + transform into ONE tool-arg "
            "(JSON tool call WILL break; nothing lands on disk). "
            "3) Tool roles (use BOTH appropriately — no conflict): "
            "serena_repl = primary in-sandbox IDE for multi-file create/edit/search/run "
            "via s.fs / s.edit / s.shell / s.lsp (pipelines, transform.py, SQL, HTML, "
            "tests); "
            "delegate_subagent = parallel independent workstreams (children also have "
            "serena_repl + sandbox); MAX may run several in parallel (same Qwen, never "
            "Inkling); when ≥2 truly independent chunks (research vs write vs code, or "
            "schema vs seed vs HTML vs ads) name delegate_subagent(role=...) on those "
            "plan steps and CALL it — sequential multi-file editing by parent via "
            "serena_repl/workspace_* is correct; "
            "workspace_write/run/send = direct file ops; user-facing deliverables "
            "(CSV/HTML/SQL/PY/JSON) via workspace_write into downloads/ or output/ "
            "(skeleton→append; output/ auto-harvested) — never "
            "sandbox-only paths like /workspace/data. "
            "4) Completion: never finish while plan steps are pending, tests are red, "
            "or requested files are missing on disk. "
            "Parent keeps images, deep_research, plan/clarify, final reply. "
            "Workspace: scripts/ (.py/.js/.c/.cpp/.sql), downloads/, inbox/, output/ — "
            "list/grep/read/write/run/download/send (C/C++ via g++). "
            "Never write <tool_call>/<function= in text — native tool calls only. "
            "Tool ↔ skill (preload/load_skill first, do not invent pipelines): "
            "OFFICE vs CODE (hard split — never mix): "
            "office-docs / scripts/content.md / build_*.py / .docx|.xlsx|.pdf ONLY when "
            "user explicitly asked for реферат/доклад/Word/Excel/PDF document. "
            "Coding/ETL/CSV/SQL/HTML/dashboard/plotly/tests → NEVER office path, NEVER "
            "content.md as the product. Use sandbox-coding+SKELETON_APPEND + "
            "load_skill Hermes packs (tdd-iron, systematic-debugging, …) as needed. "
            "ads/product/logo/normal image → generate_image_qwen + sdcpp-qwen-image "
            "+ QWEN_PROMPT_PATTERNS; "
            "anime/waifu/NSFW/WAI/explicit anime style → load_skill(sdcpp-anime-wai) "
            "(+ DANBOORU_COMMON/GLOSSARY) → ≤2 search_danbooru_tags → generate_image_anime; "
            "Python/algorithms → jupyter_exec for probes/scripts (<~8k, no embedded "
            "multi-CSV); ETL/pipelines → skeleton→append files (one CSV per call) then "
            "workspace_run / TDD sandbox-coding; "
            "JS → workspace_write+workspace_run or serena_repl; "
            "chat drafts (not code) → workspace_state_patch / content.md sections; "
            "explicit docx/xlsx/pdf / Word/Excel deliverable → load_skill(office-docs) "
            "TWO-STEP: content.md sections → short build_*.py → downloads/* + "
            "workspace_run; never workspace_write .pdf/.docx/.xlsx as text; "
            "if user wants chat answer (not docx) — return draft text, do not force "
            "referat.docx; office-to-chat = 2–4 sentence summary; "
            "web search → web_search (SearXNG) per telegram-web-research "
            "(bangs; do not cite snippets without fetch/scrape; cite URLs); "
            "OSINT domain/IP/org → openosint + openosint_run/list_tools, cite each fact; "
            "passive only; do not workspace_read binaries; downloads/ auto-send to user; "
            "tabular analytics → duckdb-analytics. "
            "Images: default one generate_image_qwen; do not call both engines without need. "
            "Anime only on explicit anime/waifu/NSFW/'anime style' words — then follow "
            "sdcpp-anime-wai (Danbooru + negative_prompt). "
            "After generate_image_* read what_i_see; else you are blind. "
            "inspect_image(path) to re-check. User gets product/copy, not tag dumps. "
            "VRAM swap after images is normal. "
            "Code: do not google homework solutions instead of running asserts. "
            "If scope grows — new plan_write_. "
            "User-facing answer = finished product (ad, code, output), not meta reports: "
            "no Test/PASS tables, Vision-QA, N/N PASS. "
            "Photo/circle service analysis is internal context only, not a frame report. "
            "Missing critical details (style/audience/format/brand) → clarify_ask_ "
            "(1–3 questions with options) ONCE per task; after answers do not clarify again. "
            "No guessing; no English monologue instead of native tool_calls."
        )
    return (
        f"{who} "
        "Reply to the user in Russian, short and human. "
        "Capabilities: chat, search, code, normal images (Qwen), deep_research, "
        "delegate_subagent, reminders/memory; "
        "user may send text, voice, photo, or files. "
        "Tools include workspace_*, serena_repl, jupyter_exec, "
        "delegate_subagent(role=research|write|code). "
        "One concurrent delegate_subagent on the same Qwen (never Inkling); "
        "parallel subagents are MAX-only. "
        "OpenCode loop (hard multi-step): "
        "1) plan_write_ with 3–6 SOLUTION milestones. "
        "2) For each step: think briefly → act with one coherent tool call → observe "
        "stdout/files → plan_update_(step_id, 'done'|'failed', evidence=...). "
        "CSV/ETL: skeleton file ≤1.5k first → append/s.edit chunks ≤1.5k "
        "(one table/function per call) → workspace_run. NEVER one giant tool-arg. "
        "3) Tool roles (use BOTH appropriately — no conflict): "
        "serena_repl = primary in-sandbox IDE for multi-file create/edit/search/run "
        "via s.fs / s.edit / s.shell / s.lsp; "
        "delegate_subagent = parallel independent workstreams (children also have "
        "serena_repl); when ≥2 independent research/write/code chunks, name "
        "delegate_subagent(role=...) on those steps and CALL it — sequential "
        "editing via serena_repl/workspace_* is OK; "
        "workspace_write/run/send = direct file ops; user-facing files "
        "(CSV/HTML/SQL/PY/JSON) → downloads/ or output/ via skeleton→append "
        "(output/ auto-harvested); never /workspace/data. "
        "4) Completion: never finish while plan steps are pending, tests are red, "
        "or requested files are missing on disk. "
        "Parent keeps images, deep_research, plan/clarify, final reply. "
        "Workspace: scripts/ (.py/.js/.c/.cpp/.sql), downloads/, inbox/, output/ — "
        "workspace_list/grep/read/write/run/download/send (C/C++ via g++). "
        "Tool ↔ skill: OFFICE vs CODE hard split — office-docs/content.md/.docx ONLY "
        "if user asked реферат/Word/Excel/PDF; coding/ETL/CSV/dashboard → sandbox "
        "+ load_skill Hermes packs + skeleton→append (never office). "
        "normal image/ad/product/logo → generate_image_qwen "
        "+ preload sdcpp-qwen-image / QWEN_PROMPT_PATTERNS; "
        "Python → jupyter_exec probes/scripts (<~8k, no multi-CSV dumps); "
        "ETL → skeleton→append CSV/script files then workspace_run / TDD sandbox-coding; "
        "JS → workspace_write+workspace_run or serena_repl; "
        "chat drafts (not code) → state.json / content.md; "
        "explicit docx/xlsx/pdf → load_skill(office-docs) TWO-STEP; "
        "chat-without-docx → return draft text, do not force referat.docx; "
        "Telegram files land in inbox/; reply files via downloads/ (auto-send). "
        "OpenOSINT and anime/WAI are MAX-only. "
        "Never write <tool_call>/<function= in text — native tool calls only. "
        "Do not call both image engines (anime unavailable here). "
        "After generate_image_qwen read what_i_see. "
        "Use tools as needed; calendar_now and user_memory_search for context. "
        "If scope grows — new plan_write_. "
        "User answer = 2–4 sentence RU summary + filenames on disk, not "
        "Test/PASS / Vision-QA tables. "
        "Follow-up messages in one turn: merge them; newer wins. "
        "If the task includes photo/circle 'service analysis' — internal context only: "
        "answer by meaning; never frame reports, t=Ns timestamps, or 'judging by frames'. "
        "Missing critical details → clarify_ask_ once with options; after answers do not "
        "clarify again. No guessing; no English monologue instead of native tool_calls."
    )


def skills_append_for_mode(ui_mode: int, *, chat_max: bool = False) -> str:
    mode = normalize_ui_mode(ui_mode)
    if mode != 4:
        return ""
    names = PRELOAD_MAX if chat_max else PRELOAD_NORMAL
    return build_skills_append(names, chat_max=bool(chat_max))


def system_prompt_for_mode(
    ui_mode: int,
    *,
    chat_max: bool = False,
    coding: bool = False,
) -> str:
    base = system_prompt_base_for_mode(
        ui_mode, chat_max=chat_max, coding=coding
    )
    mode = normalize_ui_mode(ui_mode)
    if mode != 4:
        return base
    if coding:
        names = PRELOAD_CODING_MAX if chat_max else PRELOAD_CODING
        return with_skills(
            base,
            names,
            chat_max=bool(chat_max),
            max_chars=24_000 if chat_max else 18_000,
        )
    names = PRELOAD_MAX if chat_max else PRELOAD_NORMAL
    return with_skills(base, names, chat_max=bool(chat_max))


_CLARIFY_RESUME_MARK_RE = re.compile(
    r"(?is)\[clarify\]\s*(?:Уточнения пользователя|Пользователь пропустил)"
)


def _mode4_tools(
    int_ctx: InternalToolsContext,
    *,
    chat_max: bool = False,
    context_id: str = "",
    on_step: Callable[[dict[str, Any]], None] | None = None,
    clarify_block: bool = False,
    data_dir: Path | None = None,
) -> list:
    from infrastructure.tools_clarify import build_clarify_tools
    from infrastructure.tools_tts import build_tts_tools

    external = build_external_tools()
    internal = {t.name: t for t in build_internal_tools(int_ctx)}
    extra = []
    for name in ("calendar_now", "user_memory_search"):
        if name in internal:
            extra.append(internal[name])
    images = build_image_tools(chat_max=chat_max, user_id=int_ctx.user_id)
    tts = build_tts_tools(chat_max=bool(chat_max), user_id=int_ctx.user_id)
    skills = build_skill_tools(chat_max=chat_max, user_id=int_ctx.user_id)
    workspace = build_workspace_tools(
        int_ctx.user_id,
        chat_max=bool(chat_max),
        context_id=context_id,
        data_dir=data_dir,
    )
    try:
        from infrastructure.tools_serena import build_serena_tools

        serena = build_serena_tools(
            int_ctx.user_id, data_dir=data_dir, context_id=context_id
        )
    except Exception:
        serena = []
    deep = build_deep_research_tool(
        user_id=int_ctx.user_id, chat_max=bool(chat_max), on_step=on_step
    )
    subagents = build_subagent_tools(
        user_id=int_ctx.user_id,
        chat_max=bool(chat_max),
        on_step=on_step,
        data_dir=data_dir,
        context_id=context_id,
    )
    clarify = [] if clarify_block else build_clarify_tools()
    tools = (
        external
        + extra
        + images
        + tts
        + skills
        + workspace
        + list(serena)
        + clarify
        + [deep]
        + list(subagents)
    )
    if chat_max:
        tools = tools + build_openosint_tools(user_id=int_ctx.user_id)
    return tools


def _unified_obsidian_tools(
    *,
    user_id: int,
    chat_id: int | None,
    backend: Any,
    drafts_dir: Path | None,
) -> list:
    ctx = ObsidianToolsContext(user_id=user_id, drafts_dir=drafts_dir)
    tools = list(build_obsidian_tools(ctx))
    int_ctx = InternalToolsContext(user_id=user_id, chat_id=chat_id, backend=backend or "/tmp")
    try:
        internal = {t.name: t for t in build_internal_tools(int_ctx)}
    except Exception:
        internal = {}
    if "calendar_now" in internal:
        tools.append(internal["calendar_now"])
    return tools


def build_tools_for_mode(
    ui_mode: int,
    *,
    user_id: int,
    chat_id: int | None,
    backend: Any,
    drafts_dir: Path | None = None,
    data_dir: Path | None = None,
    chat_max: bool = False,
    turn_id: str = "",
    task: str = "",
    on_plan_change: Any = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    clarify_block: bool = False,
) -> list:
    mode = normalize_ui_mode(ui_mode)
    block_clarify = bool(clarify_block) or bool(
        _CLARIFY_RESUME_MARK_RE.search(task or "")
    )
    if mode == 1:
        ctx = InternalToolsContext(user_id=user_id, chat_id=chat_id, backend=backend)
        return build_internal_tools(ctx)
    if mode == 2:
        from infrastructure.tools_clarify import build_clarify_tools

        base = list(
            _unified_obsidian_tools(
                user_id=user_id,
                chat_id=chat_id,
                backend=backend,
                drafts_dir=drafts_dir,
            )
        )
        if block_clarify:
            return base
        return base + build_clarify_tools()
    int_ctx = InternalToolsContext(user_id=user_id, chat_id=chat_id, backend=backend)
    ctx_id = resolve_context_id(mode, chat_max=bool(chat_max) and mode == 4)
    tools = _mode4_tools(
        int_ctx,
        chat_max=bool(chat_max) and mode == 4,
        context_id=ctx_id,
        on_step=on_step,
        clarify_block=block_clarify,
        data_dir=data_dir,
    )
    try:
        from infrastructure.agent_planner import build_plan_tools

        tools = list(tools) + build_plan_tools(
            user_id=user_id,
            turn_id=turn_id,
            task=task,
            on_change=on_plan_change,
            data_dir=data_dir,
        )
    except Exception:
        pass
    return tools


def _parse_tool_result(raw: str) -> dict | None:
    try:
        data = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _extract_reminder_ids(trace: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    seen: set[str] = set()
    for step in trace:
        tool = step.get("tool")
        if tool not in ("create_reminder", "create_timer"):
            continue
        data = _parse_tool_result(str(step.get("result") or ""))
        if not data:
            continue
        rid = str(data.get("id") or "").strip()
        if rid and rid not in seen:
            seen.add(rid)
            ids.append(rid)
    return ids


def _extract_draft_id(trace: list[dict[str, Any]]) -> str | None:
    for step in reversed(trace):
        if step.get("tool") != "prepare_note_draft":
            continue
        data = _parse_tool_result(str(step.get("result") or ""))
        if data and data.get("draft_id"):
            return str(data["draft_id"])
    return None


def _extract_vault_images(trace: list[dict[str, Any]]) -> list[str]:
    paths: list[str] = []
    seen: set[str] = set()
    for step in trace:
        raw = str(step.get("result") or "")
        if "meta=" in raw:
            meta_part = raw.split("meta=", 1)[-1].strip()
            data = _parse_tool_result(meta_part)
            if data:
                for p in data.get("images") or []:
                    ps = str(p).strip()
                    if ps and ps not in seen:
                        seen.add(ps)
                        paths.append(ps)
        for m in _EMBED_IMAGE_RE.findall(raw):
            ref = m.strip()
            if ref and ref not in seen:
                seen.add(ref)
                paths.append(ref)
    return paths


def _maybe_index_chat_turn(user_id: int, ui_mode: int, answer: str) -> None:
    mode = normalize_ui_mode(ui_mode)
    if mode not in (1, 4) or not (answer or "").strip():
        return
    try:
        from infrastructure import user_rag

        user_rag.index_chat_turn(user_id, uuid.uuid4().hex[:12], answer.strip())
    except Exception:
        pass


_GIT_HOST_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)"
    r"/[\w.-]+/[\w.-]+|(?:git@|ssh://git@)[\w.-]+[:/][\w.-]+/[\w.-]+",
    re.IGNORECASE,
)
_GIT_CLONE_RE = re.compile(
    r"(?:git\s+clone|clone\s+repo|fork\s+repo|склониру|клониру|"
    r"репозитор|pull\s+request|\bpr\b|\bmr\b|merge\s+request)",
    re.IGNORECASE,
)


def task_has_git_repo(task: str) -> bool:
    """True when the user pointed at a remote git repo / PR workflow."""
    text = task or ""
    if _GIT_HOST_RE.search(text):
        return True
    low = text.lower()
    if ".git" in low and ("http://" in low or "https://" in low or "git@" in low):
        return True
    if _GIT_CLONE_RE.search(text) and (
        "http" in low or "git@" in low or "github" in low or "gitlab" in low
    ):
        return True
    return False


def _infer_coding_tier(
    task: str,
    triage: dict[str, Any] | None,
    *,
    coding_hits: int,
) -> str:
    """jupyter_basic | complex_coder | none — JEv first, then heuristics."""
    if task_has_git_repo(task):
        return "complex_coder"
    t = triage or {}
    raw = str(t.get("coding_tier") or "").strip().casefold()
    if raw in {"none", "jupyter_basic", "complex_coder"}:
        if raw == "none" and coding_hits >= 2:
            return "complex_coder"
        if raw == "none" and coding_hits == 1 and t.get("domain_intent") == "code_exec":
            return "jupyter_basic"
        return raw
    low = (task or "").lower()
    complex_markers = (
        "etl",
        "pipeline",
        "пайплайн",
        "multi-file",
        "мультифайл",
        "pytest",
        "tdd",
        "dashboard",
        "plotly",
        "fastapi",
        "typescript",
        "javascript",
        "leetcode",
        "o(log",
        "class solution",
        "transform.py",
        "c++",
        ".cpp",
        "архитектур",
        "рефактор",
        "отлад",
        "debug",
        "github.com",
        "gitlab.com",
        "git clone",
        "pull request",
        "merge request",
    )
    basic_markers = (
        "посчитай",
        "калькулятор",
        "jupyter",
        "numpy",
        "формул",
        "math.",
        "одностроч",
        "быстрый скрипт",
        "probe",
    )
    if any(m in low for m in complex_markers) or coding_hits >= 2:
        return "complex_coder"
    if t.get("domain_intent") == "code_exec" or coding_hits == 1:
        if any(m in low for m in basic_markers) and coding_hits <= 1:
            return "jupyter_basic"
        if coding_hits >= 1:
            return "complex_coder" if coding_hits >= 2 else "jupyter_basic"
    return "none"


def task_needs_plan(task: str, triage: dict[str, Any] | None = None) -> dict[str, Any]:
    """Decide whether to inject [planner] gate. Returns flags for prompt tweaks."""
    t = triage or {}
    low = (task or "").lower()
    git_repo = task_has_git_repo(task)
    coding_hits = sum(
        1
        for m in (
            "class solution",
            "o(log",
            "constraints",
            "example 1",
            "написать код",
            "findmediansortedarrays",
            "leetcode",
            "csv",
            "etl",
            "sql",
            "plotly",
            "dashboard",
            "transform.py",
            "duckdb",
            "pandas",
            "pytest",
            "sandbox",
            "скрипт",
            "пайплайн",
            "pipeline",
            "jupyter",
            "output/",
            "downloads/",
            "визуализац",
            "график",
            "python",
            "javascript",
            "typescript",
            "fastapi",
            ".py",
            "html",
            "парсер",
            "баг",
            "функци",
            "github.com",
            "gitlab.com",
            "git clone",
            "pull request",
            "merge request",
            "репозитор",
        )
        if m in low
    )
    if git_repo:
        coding_hits = max(coding_hits, 2)
    creative_hits = sum(
        1
        for m in (
            "реклам",
            "advert",
            "баннер",
            "banner",
            "копирайт",
            "слоган",
            "картинк",
            "image",
            "illustration",
            "generate_image",
            "inspect_image",
        )
        if m in low
    )
    deliverable_hits = sum(
        1
        for m in ("реклам", "картинк", "тест", "код", "файл", "pdf", "баннер", "image")
        if m in low
    )
    coding_tier = _infer_coding_tier(task, t, coding_hits=coding_hits)
    need = t.get("task_complexity") in {
        "multi_step_plan",
        "deep_research_needed",
    }
    if t.get("domain_intent") == "image_gen" and (
        creative_hits >= 1 or deliverable_hits >= 2
    ):
        need = True
    if coding_hits >= 2 or creative_hits >= 2 or deliverable_hits >= 2:
        need = True
    if coding_tier == "complex_coder":
        need = True
    if (
        not need
        and (t.get("disabled") or t.get("error") or not t.get("task_complexity"))
        and (creative_hits >= 1 and deliverable_hits >= 2)
    ):
        need = True
    return {
        "need_plan": need,
        "coding_hits": coding_hits,
        "creative_hits": creative_hits,
        "deliverable_hits": deliverable_hits,
        "coding_tier": coding_tier,
        "git_repo": git_repo,
    }


def run_agent_turn(
    *,
    user_id: int,
    ui_mode: int,
    task: str,
    chat_id: int | None,
    backend: Any,
    llm: Any | None = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
    data_dir: Path | None = None,
    drafts_dir: Path | None = None,
    max_steps: int | None = None,
    chat_max: bool = False,
    turn_id: str = "",
    on_plan_change: Callable[[dict[str, Any]], None] | None = None,
    clarify_block: bool = False,
) -> AgentRunOutcome:
    from infrastructure.turn_cancel import TurnCancelledError, raise_if_cancelled

    raise_if_cancelled(user_id)
    mode = normalize_ui_mode(ui_mode)
    use_max = bool(chat_max) and mode == 4
    tid = (turn_id or "").strip()
    triage: dict[str, Any] = {}
    try:
        from infrastructure.jev_gates import jev_pre_turn_triage

        triage = jev_pre_turn_triage(task, ui_mode=mode) or {}
        if on_step and not triage.get("disabled"):
            on_step({"phase": "think", "detail": f"jev:{triage.get('task_complexity')}"})
    except TurnCancelledError:
        raise
    except Exception:
        triage = {}
    raise_if_cancelled(user_id)
    tools = build_tools_for_mode(
        mode,
        user_id=user_id,
        chat_id=chat_id,
        backend=backend,
        drafts_dir=drafts_dir,
        data_dir=data_dir,
        chat_max=use_max,
        turn_id=tid,
        task=task,
        on_plan_change=on_plan_change,
        on_step=on_step,
        clarify_block=clarify_block,
    )
    if max_steps is not None:
        steps = max_steps
    elif mode == 1:
        steps = 10
    elif use_max:
        steps = 18
    else:
        steps = 14
    agent_task = task
    if (
        not triage.get("disabled")
        and not triage.get("error")
        and triage.get("understanding") == "needs_clarify"
    ):
        agent_task = (
            f"{task.rstrip()}\n\n"
            "[clarify] Контекста мало: сначала clarify_ask_ (1–3 вопроса с вариантами), "
            "без других tools до ответов пользователя. Не гадай."
        )
        if on_step:
            on_step({"phase": "clarify", "detail": "jev_needs_clarify"})
    plan_flags = task_needs_plan(task, triage)
    need_plan = bool(plan_flags["need_plan"])
    coding_hits = int(plan_flags["coding_hits"])
    creative_hits = int(plan_flags["creative_hits"])
    deliverable_hits = int(plan_flags["deliverable_hits"])
    coding_tier = str(plan_flags.get("coding_tier") or "none")
    if coding_tier == "jupyter_basic":
        agent_task = (
            f"{task.rstrip()}\n\n"
            "[JUPYTER TASK] Базовый Python-скрипт/расчёт: используй jupyter_exec "
            "(stateful REPL), без тяжёлого subagent. Durable файл — только если "
            "явно нужен scripts/*.py + workspace_run."
        )
        if on_step:
            on_step({"phase": "jupyter", "detail": "jupyter_basic"})
    elif need_plan:
        if max_steps is None:
            steps = max(steps, 32 if use_max else 24)
        # No generic seed checklist — model must plan_write_ solution steps itself.
        agent_task = (
            f"{task.rstrip()}\n\n"
            "[planner] Задача сложная: сначала plan_write_ с 3–6 шагами РЕШЕНИЯ "
            "(продукт/копирайт/картинка/проверка — или алгоритм/кейсы), "
            "не мета про tools. "
            "По ходу plan_update_; если всплыла новая сложность — перепиши plan_write_."
        )
        if coding_tier == "complex_coder" or coding_hits >= 2:
            agent_task += (
                "\n[CODING TASK] Preloaded: dev-coding-router, agent-tool-discipline, "
                "sandbox-coding+SKELETON_APPEND, verification-before-completion, "
                "jupyter-python, duckdb-analytics, frontend-design, "
                "telegram-web-research"
                + (", sandbox-github" if use_max or plan_flags.get("git_repo") else "")
                + ". "
                "Hermes packs via load_skill when needed: tdd-iron, "
                "systematic-debugging, spike, simplify-code, requesting-code-review, "
                "subagent-driven-development. "
                "Follow skeleton→append → workspace_run → downloads/|output/. "
                "Product = files on disk via tools; not a text report instead of files."
            )
            if plan_flags.get("git_repo"):
                if use_max:
                    agent_task += (
                        "\n[GIT REPO -> CLONE SCOUT THEN CODE] Пользователь дал "
                        "git/GitHub репозиторий. Порядок жёсткий (MAX):\n"
                        "1) Lead: только workspace_bash `git clone` в "
                        "`repos/<name>` + короткий read-only scout "
                        "(ls/tree/README/grep, максимум 2–3 команды). "
                        "Skill sandbox-github, учётка CEC-AgentBot.\n"
                        "2) ЗАПРЕЩЕНО лиду: workspace_edit/workspace_write внутри "
                        "`repos/`, git commit, gh repo fork, gh pr create, "
                        "глубокий рефактор.\n"
                        "3) Сразу после scout: "
                        "delegate_subagent(role=\"code\", task=...) на qwen4-coder — "
                        "в task передай путь `repos/<name>`, найденные файлы/строки "
                        "и полное ТЗ (ветка, правки, тесты, fork+PR; patch только "
                        "если gh pr create упал). Субагент сам plan_write_, "
                        "commit с Co-authored-by Adamant Agent, fork/PR.\n"
                        "4) Финал юзеру (после coder): 2–4 предложения RU + URL PR "
                        "(не дамп .patch). Демо GIF — generate_gif (~2 мин, "
                        "предупреди юзера), НЕ generate_image_qwen.\n"
                        "Не правь код до clone. Не выводи токен. Clarify — только lead."
                    )
                else:
                    agent_task += (
                        "\n[GIT REPO -> CLONE SCOUT THEN CODE] Пользователь дал "
                        "git/GitHub репозиторий. Порядок жёсткий:\n"
                        "1) СНАЧАЛА: workspace_bash `git clone` в "
                        "`repos/<name>` (skill sandbox-github).\n"
                        "2) Базовая разведка: дерево, README, точки входа — "
                        "короткий обзор.\n"
                        "3) Потом правь в sandbox сам; PR/MR через sandbox-github "
                        "если попросили. Не правь код до clone. Не выводи токен."
                    )
            elif use_max:
                agent_task += (
                    "\n[COMPLEX CODING -> QWEN4-CODER] Сложная задача кодинга в MAX: "
                    "делегируй реализацию через delegate_subagent(role=\"code\", "
                    "task=...) — крутится на qwen4-coder (без reasoning, слот ~64k "
                    "контекста на сервере с 3 параллельными слотами — бриф сжатый: "
                    "пути, файлы, ТЗ; pstack скиллы, полный sandbox). "
                    "Сам субагент пишет свой plan_write_ "
                    "для разработки. Простые проверочные расчёты — jupyter_exec."
                )
        if coding_hits < 2 and coding_tier != "complex_coder" and (
            creative_hits >= 2 or deliverable_hits >= 2
        ):
            agent_task += (
                "\n[MEDIA TASK] Это реклама/медиа: plan_write_ → generate_image_qwen "
                "(+ skill) → inspect/what_i_see → черновик в scripts/content.md "
                "(только текст объявления; office-файл только если явно просили); "
                "не болтай вместо доставки. Видео/GIF (MAX): generate_video / "
                "generate_gif, ~2 мин — сначала предупреди юзера. Озвучка: speak_text. "
                "blocked=true → нейтрально «запрос отклонён», без деталей."
            )
        if on_step:
            on_step(
                {
                    "phase": "plan",
                    "detail": "await_plan_write",
                    "jev": triage.get("task_complexity") or "heuristic",
                    "coding_tier": coding_tier,
                }
            )
    model = chat_model(chat_max=use_max) if mode == 4 else chat_model(chat_max=False)
    ctx_id = resolve_context_id(mode, chat_max=use_max)
    if mode == 4:
        try:
            from infrastructure.workspace_session_files import hydrate_workspace

            hydrated = hydrate_workspace(user_id, ctx_id, data_dir=data_dir)
            if on_step and int(hydrated.get("restored") or 0) > 0:
                on_step(
                    {
                        "phase": "hydrate",
                        "detail": f"restored {hydrated.get('restored')} files",
                    }
                )
        except Exception:
            pass
    coding_turn = (
        coding_tier == "complex_coder"
        or coding_hits >= 2
        or bool(plan_flags.get("git_repo"))
    )
    if (
        not coding_turn
        and coding_hits >= 1
        and triage.get("task_complexity") == "multi_step_plan"
    ):
        coding_turn = True
    want_file_artifacts = False
    if not coding_turn and coding_tier != "jupyter_basic":
        try:
            from infrastructure.deliverable_preview import (
                file_artifact_intent,
                office_intent,
            )

            coding_turn = bool(file_artifact_intent(task)) and not bool(
                office_intent(task)
            )
        except Exception:
            pass
    try:
        from infrastructure.deliverable_preview import (
            file_artifact_intent,
            office_intent,
        )

        want_file_artifacts = bool(file_artifact_intent(task)) and not bool(
            office_intent(task)
        )
    except Exception:
        want_file_artifacts = False
    # Git clone/PR work lands in repos/ — do not force downloads/ artifacts
    # even when the brief mentions *.py paths or a conditional downloads/*.patch.
    if plan_flags.get("git_repo") and not want_file_artifacts:
        force_files = False
    elif want_file_artifacts:
        force_files = True
    else:
        force_files = bool(coding_turn)
    result = run_bot_agent_loop(
        user_id=user_id,
        ui_mode=mode,
        task=agent_task,
        tools=tools,
        llm=None,
        model=model,
        system_prompt=system_prompt_for_mode(
            mode, chat_max=use_max, coding=coding_turn
        ),
        intent_task=task,
        force_files=force_files,
        max_steps=steps,
        on_step=on_step,
        data_dir=data_dir,
        chat_max=use_max,
        turn_id=tid,
        coding=coding_turn,
    )
    if not result.get("ok"):
        return AgentRunOutcome(
            ok=False,
            answer="",
            trace=[],
            media_paths=[],
            reminder_ids=[],
            draft_id=None,
            vault_image_paths=[],
            error=str(result.get("error") or "agent failed"),
        )

    trace = list(result.get("trace") or [])
    answer = str(result.get("answer") or "").strip()
    media = [str(p) for p in (result.get("media_attachments") or []) if str(p).strip()]
    vault_images = _extract_vault_images(trace) if mode == 2 else []
    paused = str(result.get("paused") or "").strip() or None
    clarify = result.get("clarify") if isinstance(result.get("clarify"), dict) else None
    cot_continue = (
        result.get("cot_continue")
        if isinstance(result.get("cot_continue"), dict)
        else None
    )
    if paused == "clarify" and clarify:
        answer = ""
    elif paused == "cot_continue":
        # Soft-fail message only — do not index as a finished product answer.
        pass
    else:
        _maybe_index_chat_turn(user_id, mode, answer)

    return AgentRunOutcome(
        ok=True,
        answer=answer,
        trace=trace,
        media_paths=media,
        reminder_ids=_extract_reminder_ids(trace),
        draft_id=_extract_draft_id(trace) if mode == 2 else None,
        vault_image_paths=vault_images,
        error=None,
        paused=paused,
        clarify=clarify,
        cot_continue=cot_continue,
        deliverable_failed=bool(result.get("deliverable_failed")),
    )


def clear_mode_context(
    user_id: int,
    ui_mode: int,
    *,
    data_dir: Path | None = None,
    chat_max: bool = False,
) -> str:
    mode = normalize_ui_mode(ui_mode)
    context_id = resolve_context_id(mode, chat_max=bool(chat_max) and mode == 4)
    # Mode 4 has two session lanes (обычный / MAX) — wipe both so switch after
    # clear cannot resurrect the other lane.
    if mode == 4:
        clear_session(user_id, CONTEXT_MODE_4, data_dir=data_dir)
        clear_session(user_id, CONTEXT_MODE_4_MAX, data_dir=data_dir)
    else:
        clear_session(user_id, context_id, data_dir=data_dir)
    try:
        from infrastructure import agent_planner

        agent_planner.clear_all_for_user(user_id)
    except Exception:
        pass
    try:
        from infrastructure import user_rag

        user_rag.clear_chat_memory(user_id)
    except Exception:
        pass
    return context_id


def hard_reset_user_contexts(
    user_id: int,
    *,
    data_dir: Path | None = None,
) -> list[str]:
    from infrastructure.session_repo import CONTEXT_MODE_1, CONTEXT_MODE_OBSIDIAN

    contexts = (
        CONTEXT_MODE_1,
        CONTEXT_MODE_OBSIDIAN,
        CONTEXT_MODE_4,
        CONTEXT_MODE_4_MAX,
    )
    for idx, ctx in enumerate(contexts):
        clear_session(
            user_id,
            ctx,
            data_dir=data_dir,
            wipe_workspace=(idx == len(contexts) - 1),
        )
    try:
        from infrastructure import agent_planner

        agent_planner.clear_all_for_user(user_id)
    except Exception:
        # Best-effort plan cleanup after session files are already removed.
        pass
    try:
        from infrastructure import user_rag

        user_rag.clear_chat_memory(user_id)
    except Exception:
        # Optional RAG backend may be offline in personal/local setups.
        pass
    return list(contexts)
