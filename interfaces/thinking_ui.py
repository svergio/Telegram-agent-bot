from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Any

from telegram.constants import ChatAction, ParseMode
from telegram.error import RetryAfter

from interfaces.tg_rate_limit import RateLimitSkip, get_tg_write_gate

logger = logging.getLogger("bot.thinking")

# Keep status edits sparse — Telegram floods if we animate every ~1s.
_STATUS_MIN_EDIT_S = 2.8
_DOTS_INTERVAL_S = 3.5
_CHAT_ACTION_INTERVAL_S = 5.0

_OVERTIME_NOTICE_TEXT = (
    "Задача объёмная, нужно чуть больше шагов — продолжаю работу и маякну, как закончу…"
)

_TOOL_LABELS = {
    "web_search": "Поиск",
    "fetch_url": "Читаю страницу",
    "scrape_site": "Собираю материал",
    "image_search": "Ищу картинки",
    "browser_navigate": "Открываю страницу",
    "browser_snapshot": "Смотрю страницу",
    "browser_click": "Кликнул на странице",
    "browser_screenshot": "Снимок страницы",
    "jupyter_exec": "Считаю в коде",
    "duckdb_query": "Считаю данные",
    "duckdb_schema": "Смотрю структуру данных",
    "workspace_list": "Смотрю файлы",
    "workspace_grep": "Ищу по файлам",
    "workspace_read": "Читаю файл",
    "workspace_write": "Пишу файл",
    "workspace_run": "Запускаю код",
    "workspace_bash": "Запускаю команду",
    "workspace_install": "Ставлю нужные пакеты",
    "workspace_edit": "Правилю файл",
    "workspace_download": "Скачиваю файл",
    "workspace_send": "Готовлю файл к отправке",
    "serena_repl": "Правилю код через Serena",
    "list_skills": "Смотрю навыки",
    "load_skill": "Подключаю навык",
    "write_skill": "Сохраняю навык",
    "generate_image_qwen": "Рисую картинку",
    "generate_image_anime": "Рисую аниме-арт",
    "search_danbooru_tags": "Подбираю теги для арта",
    "inspect_image": "Смотрю картинку",
    "deep_research": "Глубокое исследование",
    "create_reminder": "Напоминание",
    "create_timer": "Таймер",
    "list_reminders": "Список напоминаний",
    "cancel_reminder": "Отмена напоминания",
    "reschedule_reminder": "Перенос напоминания",
    "calendar_now": "Календарь",
    "user_memory_search": "Память",
    "vault_rag_search": "Ищу в заметках",
    "vault_grep": "Ищу в заметках",
    "obsidian_search": "Ищу в заметках",
    "obsidian_get": "Читаю заметку",
    "obsidian_list": "Листаю заметки",
    "prepare_note_draft": "Черновик заметки",
    "openosint_run": "Ищу по открытым источникам",
    "openosint_list_tools": "Смотрю доступные проверки",
}

_THINK_PHRASES = (
    "Вникаю в задачу",
    "Прикидываю план действий",
    "Связываю факты воедино",
    "Выстраиваю логику ответа",
)

_JEV_PHRASES = (
    "Фильтрую шум и проверяю факты",
    "Сверяю надёжность источников",
    "Отсекаю воду, оставляю суть",
    "Проверяю полноту картины",
)

_WEB_PHRASES = (
    "Шерстю сеть по ключевым зацепкам",
    "Собираю свежие источники",
    "Ищу первоисточники и цифры",
    "Сканирую материалы по теме",
)

_READ_PHRASES = (
    "Выжимаю главное из статей",
    "Сверяю детали по источникам",
    "Читаю материалы между строк",
    "Достаю фактуру со страниц",
)

_SANDBOX_PHRASES = (
    "Проверяю решение на практике",
    "Запускаю код и смотрю результат",
    "Гоняю тесты, чтобы убедиться",
    "Считаю и сверяю ответ по факту",
)

_RESEARCH_PHRASES = (
    "Глубоко исследую тему",
    "Собираю картину по кусочкам",
    "Сшиваю находки в цельную сводку",
    "Ищу пробелы и закрываю их",
)

_DOTS_FRAMES = (".", ". .", ". . .")


def _tool_label(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        return "Шаг"
    if raw in _TOOL_LABELS:
        return _TOOL_LABELS[raw]
    low = raw.lower()
    if low.startswith("workspace_"):
        return "Работаю с файлами"
    if low.startswith("duckdb_") or low == "jupyter_exec":
        return "Считаю данные"
    if low.startswith("browser_"):
        return "Смотрю страницу"
    if low.startswith("vault_") or low.startswith("obsidian_"):
        return "Ищу в заметках"
    if low.startswith("openosint_"):
        return "Ищу по открытым источникам"
    if "image" in low or "qwen" in low or "anime" in low:
        return "Рисую картинку"
    return "Делаю следующий шаг"


def _short(text: str, limit: int = 120) -> str:
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    return t[: limit - 1] + "…"


def _pick(pool: tuple[str, ...], n: int) -> str:
    if not pool:
        return _THINK_PHRASES[0]
    return pool[max(0, n - 1) % len(pool)]


def _args_preview(args: Any) -> str:
    if args is None:
        return ""
    if isinstance(args, dict):
        if not args:
            return ""
        for key in ("query", "url", "q", "code", "path", "rel_path", "message", "title", "topic"):
            if key in args and args[key]:
                return _short(str(args[key]), 90)
        try:
            import json

            return _short(json.dumps(args, ensure_ascii=False), 90)
        except Exception:
            return _short(str(args), 90)
    return _short(str(args), 90)


def _format_tool_call(name: str, args: Any) -> str:
    preview = _args_preview(args)
    if preview:
        return f"{name}({preview})"
    return name


def grok_phrase_for_step(step: dict) -> str:
    phase = str(step.get("phase") or "")
    tool = str(step.get("tool") or "").strip()
    n = int(step.get("step") or 0)

    if phase == "over_budget":
        return f"Задача оказалась объёмнее — беру дополнительные шаги ({n})"

    if phase == "deliverable_gate":
        return "Перечитываю ответ и файлы перед отправкой"

    if phase == "hydrate":
        return "Подтягиваю файлы из прошлого контекста"

    if phase == "tool_json_repair":
        return "Чиню сборку документа"

    if phase == "jev_research":
        return _pick(_JEV_PHRASES, n or int(step.get("round") or 1))

    if phase == "research_round":
        r = int(step.get("round") or 0)
        mx = int(step.get("max_rounds") or 0)
        k = int(step.get("sources_count") or 0)
        base = _pick(_RESEARCH_PHRASES, r or n)
        if mx:
            return f"{base} · этап {r} из {mx}" + (f", нашёл {k}" if k else "")
        return base

    if phase in {"media"}:
        return str(step.get("text") or step.get("detail") or "Смотрю вложение")

    if tool:
        t = tool.lower()
        if t == "web_search":
            return _pick(_WEB_PHRASES, n)
        if t in {"fetch_url", "scrape_site"} or phase in {"tool_done", "tool_result"} and t in {
            "fetch_url",
            "scrape_site",
        }:
            return _pick(_READ_PHRASES, n)
        if t == "image_search":
            return "Подбираю подходящие картинки"
        if t.startswith("browser_"):
            return "Открываю страницу и смотрю содержимое"
        if t == "serena_repl":
            return "Правилю код через Serena"
        if t.startswith("workspace_") or t in {"jupyter_exec"} or t.startswith("duckdb_"):
            if t.startswith("duckdb"):
                return "Считаю цифры"
            return _pick(_SANDBOX_PHRASES, n)
        if t in {"generate_image_qwen", "generate_image_anime", "search_danbooru_tags"}:
            return "Собираю сцену и рисую картинку"
        if t == "inspect_image":
            return "Проверяю готовую картинку"
        if t.startswith("vault_") or t.startswith("obsidian_"):
            return "Листаю твои заметки"
        if t.startswith("openosint_"):
            return "Ищу по открытым источникам"
        if t == "prepare_note_draft":
            return "Оформляю черновик заметки"
        if t == "deep_research":
            return _pick(_RESEARCH_PHRASES, n)

    if phase in {"llm", "think"}:
        return _pick(_THINK_PHRASES, n)

    # Never leak raw internal phase names (jev_research, xml_tool_recover, …).
    return _pick(_THINK_PHRASES, n)


class ThinkingAnimator:
    """One Telegram status message, edited in place while the agent runs."""

    def __init__(self, bot, chat_id: int, *, debug_tools: bool = False) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.debug_tools = bool(debug_tools)
        self._status_message_id: int | None = None
        self._plan_message_id: int | None = None
        self._overtime_notice_id: int | None = None
        self._action_task: asyncio.Task | None = None
        self._dots_task: asyncio.Task | None = None
        self._stopped = False
        self._lock = asyncio.Lock()
        self._last_edit_at = 0.0
        self._pending_html: str | None = None
        self._flush_task: asyncio.Task | None = None
        self._headline = "Вникаю в задачу"
        self._grok_phrase = "Вникаю в задачу"
        self._dots_frame = 0
        self._progress = ""
        self._mode = "start"  # start|media|think|answer|over_budget
        self._tools: list[str] = []
        self._debug_stack: list[str] = []
        self._current_tool = ""
        self._current_debug_line = ""
        self._last_tool_key = ""
        self._answer_shown = False
        self._last_recovery = ""
        self._plan_steps: list[dict] = []
        self._plan_done = False

    async def _chat_action_loop(self) -> None:
        gate = get_tg_write_gate()
        while not self._stopped:
            try:
                if not gate.in_cooldown():
                    await gate.call(
                        lambda: self.bot.send_chat_action(
                            chat_id=self.chat_id, action=ChatAction.TYPING
                        ),
                        kind="action",
                    )
            except RateLimitSkip:
                pass
            except Exception:
                pass
            await asyncio.sleep(_CHAT_ACTION_INTERVAL_S)

    async def _dots_loop(self) -> None:
        gate = get_tg_write_gate()
        while not self._stopped:
            await asyncio.sleep(_DOTS_INTERVAL_S)
            if self._stopped or self._mode == "answer":
                continue
            if gate.in_cooldown():
                continue
            async with self._lock:
                self._dots_frame = (self._dots_frame + 1) % len(_DOTS_FRAMES)
                await self._publish()

    def _dots_suffix(self) -> str:
        if self._mode == "answer":
            return ""
        return f" {_DOTS_FRAMES[self._dots_frame]}"

    def _render_grok(self) -> str:
        if self._mode == "answer":
            return f"✍️ <b>Собираю ответ…</b>{self._dots_suffix()}"
        if self._mode == "media":
            text = self._grok_phrase or self._headline or "Разбираю медиа"
            return f"🖼 <b>{html.escape(_short(text, 220))}</b>{self._dots_suffix()}"
        phrase = self._grok_phrase or _THINK_PHRASES[0]
        head = f"💭 <b>{html.escape(phrase)}</b>"
        if self._progress:
            head += f" <i>({html.escape(self._progress)})</i>"
        return head + self._dots_suffix()

    def _render_debug(self) -> str:
        if self._mode == "answer":
            return "✍️ <b>Собираю ответ…</b>"
        if self._mode == "media":
            return f"🖼 <b>Медиа</b>\n{html.escape(_short(self._headline, 220))}"

        phrase = self._grok_phrase or _THINK_PHRASES[0]
        head = f"💭 <b>{html.escape(phrase)}</b>"
        if self._progress:
            head += f" ({html.escape(self._progress)})"
        lines = [head]
        if self._current_debug_line:
            lines.append(f"сейчас: <code>{html.escape(self._current_debug_line)}</code>")
        elif self._current_tool:
            lines.append(f"сейчас: <code>{html.escape(self._current_tool)}</code>")
        shown = self._debug_stack[-5:]
        if shown:
            lines.append("тулы: " + " → ".join(f"<code>{html.escape(x)}</code>" for x in shown))
        if self._last_recovery:
            lines.append(f"<i>{html.escape(self._last_recovery)}</i>")
        return "\n".join(lines)

    def _plan_all_done(self) -> bool:
        if not self._plan_steps:
            return False
        for step in self._plan_steps:
            if str(step.get("status") or "pending").lower() != "done":
                return False
        return True

    def _render_plan(self, *, done: bool = False) -> str:
        lines = ["<b>План</b>"]
        for step in self._plan_steps:
            status = str(step.get("status") or "pending")
            title = html.escape(_short(str(step.get("title") or ""), 120))
            if status == "done":
                mark = "☑"
            elif status == "failed":
                mark = "✗"
            elif status == "in_progress":
                mark = "…"
            else:
                mark = "☐"
            lines.append(f"{mark} {title}")
        # Only claim «Готово» when every checklist step is actually done.
        if done and self._plan_all_done():
            lines.append("")
            lines.append("<i>Готово</i>")
        return "\n".join(lines)

    def _render(self) -> str:
        # Status bubble never owns the plan — plan is a separate chat message.
        if self.debug_tools:
            return self._render_debug()
        return self._render_grok()

    async def _publish_plan(self) -> None:
        if not self._plan_steps:
            return
        gate = get_tg_write_gate()
        body = self._render_plan(done=self._plan_done)
        if self._plan_message_id is None:
            try:
                msg = await gate.call(
                    lambda: self.bot.send_message(
                        chat_id=self.chat_id,
                        text=body,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    ),
                    kind="status",
                )
                self._plan_message_id = msg.message_id
            except (RateLimitSkip, RetryAfter):
                return
            except Exception:
                logger.debug("plan message send failed", exc_info=True)
            return
        try:
            plan_id = self._plan_message_id
            chat_id = self.chat_id
            bot = self.bot

            async def _do_plan_edit():
                return await bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=plan_id,
                    text=body,
                    parse_mode=ParseMode.HTML,
                    disable_web_page_preview=True,
                )

            await gate.submit_status(chat_id, _do_plan_edit)
        except RateLimitSkip:
            return
        except RetryAfter:
            return
        except Exception as exc:
            err = str(exc).lower()
            if "not modified" in err:
                return
            if "message to edit not found" in err or "message can't be edited" in err:
                self._plan_message_id = None
                await self._publish_plan()
                return
            logger.debug("plan message edit failed", exc_info=True)

    async def set_plan_checklist(self, steps: list[dict] | list[str]) -> None:
        cleaned: list[dict] = []
        for i, raw in enumerate(steps or []):
            if isinstance(raw, dict):
                cleaned.append(
                    {
                        "id": int(raw.get("id", i)),
                        "title": str(raw.get("title") or raw.get("text") or f"step {i}")[:200],
                        "status": str(raw.get("status") or "pending"),
                    }
                )
            else:
                cleaned.append({"id": i, "title": str(raw)[:200], "status": "pending"})
        async with self._lock:
            self._plan_steps = cleaned
            self._plan_done = False
            await self._publish_plan()

    async def mark_plan_step(self, step_id: int, status: str) -> None:
        st = str(status or "pending").strip().lower()
        if st not in {"pending", "in_progress", "done", "failed"}:
            st = "pending"
        async with self._lock:
            if not self._plan_steps:
                return
            sid = int(step_id)
            if st == "in_progress":
                for step in self._plan_steps:
                    if step.get("status") == "in_progress":
                        step["status"] = "pending"
            for step in self._plan_steps:
                if int(step.get("id", -1)) == sid:
                    step["status"] = st
                    break
            await self._publish_plan()

    async def apply_plan_snapshot(self, plan: dict | None) -> None:
        if not plan:
            return
        steps = plan.get("steps") if isinstance(plan, dict) else None
        if isinstance(steps, list) and steps:
            await self.set_plan_checklist(steps)

    async def _edit_now(self, body: str) -> None:
        if self._stopped or not body.strip():
            return
        gate = get_tg_write_gate()
        if gate.in_cooldown() and self._status_message_id is not None:
            return
        if self._status_message_id is None:
            try:
                msg = await gate.call(
                    lambda: self.bot.send_message(
                        chat_id=self.chat_id,
                        text=body,
                        parse_mode=ParseMode.HTML,
                        disable_web_page_preview=True,
                    ),
                    kind="status",
                    chat_id=self.chat_id,
                )
                self._status_message_id = msg.message_id
                self._last_edit_at = time.monotonic()
            except (RateLimitSkip, RetryAfter):
                return
            except Exception:
                logger.debug("thinking status send failed", exc_info=True)
            return
        # Coalesce: many tool ticks → one latest edit; fair vs other chats.
        msg_id = self._status_message_id
        chat_id = self.chat_id
        bot = self.bot

        async def _do_edit():
            return await bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=body,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )

        try:
            result = await gate.submit_status(chat_id, _do_edit)
            if result is not None:
                self._last_edit_at = time.monotonic()
        except Exception as exc:
            err = str(exc).lower()
            if "not modified" in err:
                return
            if "message to edit not found" in err or "message can't be edited" in err:
                self._status_message_id = None
                await self._edit_now(body)
                return
            logger.debug("thinking status edit failed", exc_info=True)

    async def _publish(self, *, force: bool = False) -> None:
        if get_tg_write_gate().in_cooldown() and self._status_message_id is not None and not force:
            return
        body = self._render()
        # Local debounce removed — gate coalesce+fair queue is the single throttle.
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
            self._flush_task = None
        self._pending_html = None
        await self._edit_now(body)

    async def send_overtime_notice(self) -> None:
        if self._stopped or self._overtime_notice_id is not None:
            return
        try:
            msg = await get_tg_write_gate().call(
                lambda: self.bot.send_message(
                    chat_id=self.chat_id,
                    text=_OVERTIME_NOTICE_TEXT,
                ),
                kind="status",
            )
            self._overtime_notice_id = msg.message_id
        except (RateLimitSkip, RetryAfter):
            return
        except Exception:
            logger.debug("overtime notice send failed", exc_info=True)

    async def delete_overtime_notice(self) -> None:
        mid = self._overtime_notice_id
        self._overtime_notice_id = None
        if mid is None:
            return
        try:
            await self.bot.delete_message(chat_id=self.chat_id, message_id=mid)
        except Exception:
            logger.debug("overtime notice delete failed", exc_info=True)

    async def start(self, *, initial_text: str = "Вникаю в задачу") -> int | None:
        self._stopped = False
        self._headline = initial_text
        self._grok_phrase = initial_text if initial_text else _THINK_PHRASES[0]
        self._progress = ""
        self._mode = "start"
        self._tools = []
        self._debug_stack = []
        self._current_tool = ""
        self._current_debug_line = ""
        self._last_tool_key = ""
        self._last_recovery = ""
        self._answer_shown = False
        self._dots_frame = 0
        self._plan_steps = []
        self._plan_done = False
        self._status_message_id = None
        self._plan_message_id = None
        self._overtime_notice_id = None
        self._action_task = asyncio.create_task(self._chat_action_loop())
        self._dots_task = asyncio.create_task(self._dots_loop())
        async with self._lock:
            await self._publish(force=True)
        return self._status_message_id

    async def announce(self, text: str) -> None:
        if self._stopped:
            return
        async with self._lock:
            note = _short(text, 220)
            low = note.lower()
            if any(x in low for x in ("скачиваю", "смотрю", "расшифр", "медиа", "кружок", "фото")):
                self._mode = "media"
            elif self._mode == "answer":
                pass
            else:
                self._mode = "think" if self._tools or self._progress else "start"
            self._headline = note
            self._grok_phrase = note
            await self._publish(force=True)

    async def on_step(self, step: dict) -> None:
        if self._stopped:
            return
        async with self._lock:
            await self._on_step_locked(step)

    async def _on_step_locked(self, step: dict) -> None:
        phase = str(step.get("phase") or "")
        tool = str(step.get("tool") or "").strip()
        detail = str(step.get("detail") or step.get("args") or "").strip()
        raw_args = step.get("args")
        result = str(step.get("result") or "").strip()
        n = int(step.get("step") or 0)
        mx = int(step.get("max_steps") or 0)
        if mx and n > mx:
            self._progress = f"доп. шаг {n}"
        elif mx:
            self._progress = f"{n}/{mx}"
        elif n:
            self._progress = str(n)

        if phase == "over_budget":
            self._mode = "over_budget"
            self._grok_phrase = grok_phrase_for_step(step)
            await self._publish(force=True)
            await self.send_overtime_notice()
            return

        if phase in {"xml_tool_recover"}:
            self._last_recovery = _short(str(step.get("detail") or "recovery"), 120)
            if self.debug_tools:
                await self._publish()
            return

        if phase == "jev_research":
            self._mode = "think"
            self._grok_phrase = grok_phrase_for_step(step)
            await self._publish(force=True)
            return

        if phase in {"media"}:
            self._mode = "media"
            self._headline = str(step.get("text") or detail or "Разбираю медиа…")
            self._grok_phrase = grok_phrase_for_step(step)
            await self._publish(force=True)
            return

        if phase == "research_round":
            self._mode = "think"
            self._grok_phrase = grok_phrase_for_step(step)
            await self._publish(force=True)
            return

        if phase == "plan" or step.get("plan"):
            plan = step.get("plan")
            if isinstance(plan, dict) and plan.get("steps"):
                self._plan_steps = [
                    {
                        "id": int(s.get("id", i)),
                        "title": str(s.get("title") or "")[:200],
                        "status": str(s.get("status") or "pending"),
                    }
                    for i, s in enumerate(plan.get("steps") or [])
                    if isinstance(s, dict)
                ]
                self._plan_done = False
                await self._publish_plan()
            return

        if phase in {"llm", "think"}:
            if self._mode != "answer":
                self._mode = "think"
                if not tool:
                    self._grok_phrase = grok_phrase_for_step(step)
            await self._publish()
            return

        if phase in {"tool", "tool_start"} and tool:
            args = raw_args if raw_args is not None else detail
            key = f"start:{self._progress}:{tool}"
            if key == self._last_tool_key:
                return
            self._last_tool_key = key
            self._mode = "think"
            self._grok_phrase = grok_phrase_for_step({**step, "phase": "tool_start", "tool": tool})
            call_line = _format_tool_call(tool, args)
            self._current_debug_line = call_line
            label = _tool_label(tool)
            preview = _args_preview(detail) if detail else _args_preview(args)
            if self.debug_tools:
                self._current_tool = call_line
                if call_line not in self._debug_stack:
                    self._debug_stack.append(call_line)
            else:
                self._current_tool = label + (f" · {_short(preview, 40)}" if preview else "")
            if label not in self._tools:
                self._tools.append(label)
            await self._publish()
            return

        if phase in {"tool_done", "tool_result"} and tool:
            key = f"done:{self._progress}:{tool}"
            if key == self._last_tool_key:
                return
            self._last_tool_key = key
            self._mode = "think"
            self._grok_phrase = grok_phrase_for_step({**step, "phase": "tool_done", "tool": tool})
            ok = "ок" if result and not result.lower().startswith("tool_error") else "готово"
            label = _tool_label(tool)
            call_line = _format_tool_call(tool, raw_args)
            done_line = f"{call_line} → {ok}"
            self._current_debug_line = done_line
            if self.debug_tools:
                self._current_tool = done_line
                if done_line not in self._debug_stack:
                    self._debug_stack.append(done_line)
            else:
                self._current_tool = f"{label} → {ok}"
            if label not in self._tools:
                self._tools.append(label)
            await self._publish()
            return

        if phase == "answer":
            if self._answer_shown:
                return
            self._answer_shown = True
            self._mode = "answer"
            self._current_tool = ""
            self._current_debug_line = ""
            await self._publish(force=True)
            return

        note = str(step.get("text") or "").strip()
        if note:
            self._headline = note
            self._grok_phrase = note
            if self._mode not in {"answer", "media"}:
                self._mode = "think"
            await self._publish()
            return
        # Unknown technical phase: marketing phrase only, never raw phase id.
        self._mode = "think"
        self._grok_phrase = grok_phrase_for_step(step)
        await self._publish()

    async def stop(self, *, delete_status: bool = True, keep_log: bool = False) -> None:
        await self.stop_and_delete(delete_status=delete_status, keep_log=keep_log)

    async def stop_and_delete(self, *, delete_status: bool = True, keep_log: bool = False) -> None:
        self._stopped = True
        if self._action_task:
            self._action_task.cancel()
            self._action_task = None
        if self._dots_task:
            self._dots_task.cancel()
            self._dots_task = None
        if self._flush_task and not self._flush_task.done():
            self._flush_task.cancel()
            self._flush_task = None
        await self.delete_overtime_notice()
        # Keep plan message in chat; footer «Готово» only if all steps are done.
        if self._plan_steps and self._plan_message_id is not None:
            self._plan_done = self._plan_all_done()
            try:
                await self._publish_plan()
            except Exception:
                logger.debug("plan finalize failed", exc_info=True)
        if delete_status and self._status_message_id:
            try:
                await self.bot.delete_message(
                    chat_id=self.chat_id, message_id=self._status_message_id
                )
            except Exception:
                if keep_log:
                    try:
                        await self.bot.edit_message_text(
                            chat_id=self.chat_id,
                            message_id=self._status_message_id,
                            text="✓ Готово",
                        )
                    except Exception:
                        pass
            self._status_message_id = None
            return
        if keep_log and self._status_message_id:
            try:
                await self.bot.edit_message_text(
                    chat_id=self.chat_id,
                    message_id=self._status_message_id,
                    text="✓ Готово",
                )
            except Exception:
                pass

    def schedule_on_step(self, loop: asyncio.AbstractEventLoop, step: dict) -> None:
        def _submit() -> None:
            asyncio.create_task(self.on_step(step))

        loop.call_soon_threadsafe(_submit)