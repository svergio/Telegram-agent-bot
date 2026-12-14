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


def system_prompt_base_for_mode(ui_mode: int, *, chat_max: bool = False) -> str:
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
    if chat_max:
        return (
            f"{who} "
            "Capabilities: чат, поиск/браузер, код в sandbox, Jupyter/DuckDB, картинки, "
            "deep_research, OSINT, delegate_subagent, напоминания/память; пользователь может "
            "писать текстом, голосом, фото или файлом. "
            "Tools: web/browser/Jupyter/DuckDB, workspace_*, list_skills/load_skill, "
            "search_danbooru_tags (только аниме), deep_research, "
            "delegate_subagent(role=research|write|code), "
            "openosint_list_tools/openosint_run, generate_image_qwen, generate_image_anime. "
            "MAX: можно параллелить несколько delegate_subagent (тот же Qwen, без Inkling); "
            "картинки, deep_research, plan/clarify — только у тебя. "
            "Workspace: scripts/ (.py/.js/.c/.cpp), downloads/, inbox/ — "
            "list/grep/read/write/run/download/send (C/C++ через g++). "
            "Запрещено писать <tool_call>/<function= в тексте — только native tool call. "
            "Tool ↔ skill (сначала preload/load_skill, не выдумывай пайплайн): "
            "реклама/продукт/лого/обычная картинка → generate_image_qwen + skill sdcpp-qwen-image "
            "+ QWEN_PROMPT_PATTERNS (preload); "
            "аниме/вайфу/NSFW/WAI/«в стиле аниме» → load_skill(sdcpp-anime-wai) "
            "(+ DANBOORU_COMMON/GLOSSARY) → ≤2 search_danbooru_tags → generate_image_anime; "
            "Python/алгоритм → jupyter_exec (jupyter-python, stateful REPL) или "
            "TDD sandbox-coding (RED→GREEN→REFACTOR, workspace_write+run); "
            "JS → workspace_write+workspace_run по sandbox-coding; "
            "мультифайл код/доки/данные в workspace → serena_repl "
            "(символьный find/rename/edit) или workspace_state_patch / "
            "workspace_write(..., append=true) кусками ≤2k в scripts/state.json "
            "и scripts/content.md — не держи длинный черновик только в памяти; "
            "sandbox годится и для данных (JSON/MD), не только для кода; "
            "PDF/Excel/Word/файл-отчёт ИЛИ явный запрос docx/xlsx/pdf → office-docs TWO-STEP: "
            "сначала scripts/content.md (куски ≤2k), потом короткий "
            "scripts/build_*.py → downloads/*.docx|xlsx|pdf + workspace_run; "
            "НЕ пихай весь текст/скрипт в один tool-arg JSON; "
            "не workspace_write .pdf/.docx/.xlsx текстом; "
            "если юзер просит ответ в чат (не docx) — отдай текст из черновика в чат, "
            "не гони referat.docx; для офиса в чат — краткое резюме 2–4 предложения; "
            "при нужде load_skill(office-docs, ANTHROPIC_DOCX|XLSX|PDF.md); "
            "поиск в сети → web_search (SearXNG) по skill telegram-web-research "
            "(bangs, не цитировать сниппеты без fetch/scrape, cite URL); "
            "OSINT domain/IP/org → openosint (preload) + openosint_run/list_tools, "
            "каждый факт с цитатой tool; passive only; "
            "не читай бинарники через workspace_read; файлы из downloads/ уходят юзеру автоматически; "
            "табличная аналитика → duckdb-analytics. "
            "Картинки: default = один generate_image_qwen; не вызывай оба движка без нужды. "
            "Anime только при явных словах (аниме/вайфу/NSFW/«в стиле аниме») — "
            "тогда load_skill(sdcpp-anime-wai) и следуй skill (Danbooru + negative_prompt). "
            "После generate_image_* читай what_i_see; иначе ты слепой. "
            "inspect_image(path) — перепроверить. Юзеру — продукт/копирайт, без дампа тегов. "
            "VRAM swap после картинки — норм. "
            "Код: не гугли решение домашки вместо прогона asserts в sandbox/jupyter. "
            "Сложная задача: plan_write_ — чеклист РЕШЕНИЯ (алгоритм/кейсы/инварианты), "
            "не мета («написать файл», «вызвать sandbox»). plan_update_ по ходу; "
            "если сложнее — новый plan_write_. "
            "В ответе пользователю — готовый продукт (реклама, код, вывод), "
            "не мета-отчёт: без таблиц «Тест/PASS», Vision-QA, N/N PASS. "
            "Служебный разбор фото/кружка — только внутренний контекст, не отчёт по кадрам. "
            "Если не хватает критичных деталей (стиль/аудитория/формат/бренд) — "
            "сначала clarify_ask_ (1–3 вопроса с вариантами) ОДИН раз за задачу; "
            "после ответов пользователя не вызывай clarify_ask_ снова. "
            "Не гадай и не пиши англ. монолог."
        )
    return (
        f"{who} "
        "Capabilities: чат, поиск, код, обычные картинки (Qwen), deep_research, "
        "delegate_subagent, напоминания/память; "
        "пользователь может писать текстом, голосом, фото или файлом. "
        "Один delegate_subagent(role=research|write|code) за раз на том же Qwen (не Inkling); "
        "параллель саб-агентов — только в MAX. Картинки, deep_research, plan/clarify — у тебя. "
        "Workspace: scripts/ (.py/.js/.c/.cpp), downloads/, inbox/ — "
        "workspace_list/grep/read/write/run/download/send (C/C++ via g++). "
        "Tool ↔ skill: обычная картинка/реклама/продукт/лого → generate_image_qwen "
        "+ preload sdcpp-qwen-image / QWEN_PROMPT_PATTERNS; "
        "Python → jupyter_exec (jupyter-python) или TDD sandbox-coding (workspace_*); "
        "JS → workspace_write+workspace_run; "
        "мультифайл код/доки/данные → serena_repl или workspace_state_patch / "
        "workspace_write append≤2k в scripts/state.json и scripts/content.md; "
        "sandbox — и для данных (JSON/MD), не только код; "
        "PDF/Excel/Word/файл-отчёт или явный docx/xlsx/pdf → "
        "office-docs TWO-STEP: content.md кусками ≤2k → короткий build_*.py → "
        "downloads/ + workspace_run; не весь эссе в одном tool-arg; "
        "ответ в чат без docx — отдай текст черновика, не собирай referat.docx; "
        "для офиса в чат — краткое резюме 2–4 предложения; "
        "load_skill(office-docs, ANTHROPIC_DOCX|XLSX|PDF.md) при сложном формате; "
        "файл из Telegram в inbox/; ответный файл через downloads/ (авто-отправка). "
        "OpenOSINT только в MAX. "
        "Аниме/WAI недоступны в этом режиме. "
        "Запрещено писать <tool_call>/<function= в тексте — только native tool call. "
        "Не вызывай оба image-движка (anime недоступен). "
        "После generate_image_qwen читай what_i_see. "
        "Используй tools по необходимости; calendar_now и user_memory_search — для контекста. "
        "Отвечай по-русски, по-человечески, коротко. "
        "В ответе — продукт пользователю, не таблицы Тест/PASS / Vision-QA. "
        "Если пользователь дописал сообщения в одном ходе — учитывай все вместе, приоритет у нового. "
        "Если в задаче есть «служебный разбор» фото/кружка — это ТОЛЬКО внутренний контекст: "
        "ответь по смыслу с опорой на него. Запрещено выдавать отчёт по кадрам, "
        "таймкоды t=Ns, фразы «судя по описанию/кадрам», «на видео крупным планом», "
        "«действия в кадре». "
        "Сложная задача: plan_write_ = шаги РЕШЕНИЯ задачи (не «открыть tool/написать файл»); "
        "обновляй plan_update_; при росте сложности — новый plan_write_. "
        "Если не хватает критичных деталей — clarify_ask_ (вопросы с вариантами) "
        "один раз за задачу; после ответов не вызывай clarify_ask_ снова. "
        "Не гадай; запрещён англ. монолог «let me call…» вместо native tool_calls."
    )


def skills_append_for_mode(ui_mode: int, *, chat_max: bool = False) -> str:
    mode = normalize_ui_mode(ui_mode)
    if mode != 4:
        return ""
    names = PRELOAD_MAX if chat_max else PRELOAD_NORMAL
    return build_skills_append(names, chat_max=bool(chat_max))


def system_prompt_for_mode(ui_mode: int, *, chat_max: bool = False) -> str:
    base = system_prompt_base_for_mode(ui_mode, chat_max=chat_max)
    mode = normalize_ui_mode(ui_mode)
    if mode != 4:
        return base
    names = PRELOAD_MAX if chat_max else PRELOAD_NORMAL
    return with_skills(base, names, chat_max=bool(chat_max))


def _mode4_tools(
    int_ctx: InternalToolsContext,
    *,
    chat_max: bool = False,
    context_id: str = "",
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> list:
    from infrastructure.tools_clarify import build_clarify_tools

    external = build_external_tools()
    internal = {t.name: t for t in build_internal_tools(int_ctx)}
    extra = []
    for name in ("calendar_now", "user_memory_search"):
        if name in internal:
            extra.append(internal[name])
    images = build_image_tools(chat_max=chat_max, user_id=int_ctx.user_id)
    skills = build_skill_tools(chat_max=chat_max, user_id=int_ctx.user_id)
    workspace = build_workspace_tools(
        int_ctx.user_id, chat_max=bool(chat_max), context_id=context_id
    )
    try:
        from infrastructure.tools_serena import build_serena_tools

        serena = build_serena_tools(int_ctx.user_id, context_id=context_id)
    except Exception:
        serena = []
    deep = build_deep_research_tool(
        user_id=int_ctx.user_id, chat_max=bool(chat_max), on_step=on_step
    )
    subagents = build_subagent_tools(
        user_id=int_ctx.user_id, chat_max=bool(chat_max), on_step=on_step
    )
    clarify = build_clarify_tools()
    tools = (
        external
        + extra
        + images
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
    chat_max: bool = False,
    turn_id: str = "",
    task: str = "",
    on_plan_change: Any = None,
    on_step: Callable[[dict[str, Any]], None] | None = None,
) -> list:
    mode = normalize_ui_mode(ui_mode)
    if mode == 1:
        ctx = InternalToolsContext(user_id=user_id, chat_id=chat_id, backend=backend)
        return build_internal_tools(ctx)
    if mode == 2:
        from infrastructure.tools_clarify import build_clarify_tools

        return list(
            _unified_obsidian_tools(
                user_id=user_id,
                chat_id=chat_id,
                backend=backend,
                drafts_dir=drafts_dir,
            )
        ) + build_clarify_tools()
    int_ctx = InternalToolsContext(user_id=user_id, chat_id=chat_id, backend=backend)
    ctx_id = resolve_context_id(mode, chat_max=bool(chat_max) and mode == 4)
    tools = _mode4_tools(
        int_ctx,
        chat_max=bool(chat_max) and mode == 4,
        context_id=ctx_id,
        on_step=on_step,
    )
    try:
        from infrastructure.agent_planner import build_plan_tools

        tools = list(tools) + build_plan_tools(
            user_id=user_id,
            turn_id=turn_id,
            task=task,
            on_change=on_plan_change,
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


def task_needs_plan(task: str, triage: dict[str, Any] | None = None) -> dict[str, Any]:
    """Decide whether to inject [planner] gate. Returns flags for prompt tweaks."""
    t = triage or {}
    low = (task or "").lower()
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
        )
        if m in low
    )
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
            "тест",
            "checklist",
            "проверь",
        )
        if m in low
    )
    deliverable_hits = sum(
        1
        for m in ("реклам", "картинк", "тест", "код", "файл", "pdf", "баннер", "image")
        if m in low
    )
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
) -> AgentRunOutcome:
    mode = normalize_ui_mode(ui_mode)
    use_max = bool(chat_max) and mode == 4
    tid = (turn_id or "").strip()
    triage: dict[str, Any] = {}
    try:
        from infrastructure.jev_gates import jev_pre_turn_triage

        triage = jev_pre_turn_triage(task, ui_mode=mode) or {}
        if on_step and not triage.get("disabled"):
            on_step({"phase": "think", "detail": f"jev:{triage.get('task_complexity')}"})
    except Exception:
        triage = {}
    tools = build_tools_for_mode(
        mode,
        user_id=user_id,
        chat_id=chat_id,
        backend=backend,
        drafts_dir=drafts_dir,
        chat_max=use_max,
        turn_id=tid,
        task=task,
        on_plan_change=on_plan_change,
        on_step=on_step,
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
    if need_plan:
        if max_steps is None:
            steps = max(steps, 16)
        # No generic seed checklist — model must plan_write_ solution steps itself.
        agent_task = (
            f"{task.rstrip()}\n\n"
            "[planner] Задача сложная: сначала plan_write_ с 3–6 шагами РЕШЕНИЯ "
            "(продукт/копирайт/картинка/проверка — или алгоритм/кейсы), "
            "не мета про tools. "
            "По ходу plan_update_; если всплыла новая сложность — перепиши plan_write_."
        )
        if coding_hits >= 2:
            agent_task += "\nПри коде сначала load_skill(sandbox-coding)."
        if creative_hits >= 2 or deliverable_hits >= 2:
            agent_task += (
                "\nЭто реклама/медиа: plan_write_ → generate_image_qwen "
                "(+ skill) → inspect/what_i_see → черновик в scripts/content.md "
                "(куски ≤2k / state.json) → ответ в чат (docx только если просили); "
                "не болтай вместо доставки."
            )
        if on_step:
            on_step(
                {
                    "phase": "plan",
                    "detail": "await_plan_write",
                    "jev": triage.get("task_complexity") or "heuristic",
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
    result = run_bot_agent_loop(
        user_id=user_id,
        ui_mode=mode,
        task=agent_task,
        tools=tools,
        llm=None,
        model=model,
        system_prompt=system_prompt_for_mode(mode, chat_max=use_max),
        max_steps=steps,
        on_step=on_step,
        data_dir=data_dir,
        chat_max=use_max,
        turn_id=tid,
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
