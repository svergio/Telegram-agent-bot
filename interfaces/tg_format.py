from __future__ import annotations

import asyncio
import html
import logging
import re
from typing import Any

from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut

from interfaces.tg_rate_limit import get_tg_write_gate

logger = logging.getLogger("bot.tg_format")

_SEND_ATTEMPTS = 4
_RETRY_AFTER_CAP_S = 120.0

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_CODE_FENCE_RE = re.compile(r"```(?:\w+)?\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_ITALIC_RE = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
_TABLE_BLOCK_RE = re.compile(
    r"(?:^|\n)((?:\|.+\|(?:\n|$))+)",
    re.MULTILINE,
)

_REPLY_MISSING_MARKERS = (
    "message to be replied not found",
    "replied message not found",
    "message to reply",
    "reply message not found",
)


def is_reply_not_found(exc: BaseException) -> bool:
    msg = (getattr(exc, "message", None) or str(exc) or "").lower()
    return any(marker in msg for marker in _REPLY_MISSING_MARKERS)


def _extract_pipe_tables(text: str) -> tuple[str, list[str]]:
    tables: list[str] = []

    def _store(m: re.Match[str]) -> str:
        block = m.group(1).strip("\n")
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            return m.group(0)
        if not all("|" in ln for ln in lines):
            return m.group(0)
        tables.append(block)
        return f"\n\x00TABLE{len(tables) - 1}\x00\n"

    return _TABLE_BLOCK_RE.sub(_store, text), tables


def markdown_to_tg_html(text: str) -> str:
    raw = text or ""
    if not raw.strip():
        return ""

    fences: list[str] = []

    def _store_fence(m: re.Match[str]) -> str:
        fences.append(m.group(1).rstrip("\n"))
        return f"\x00FENCE{len(fences) - 1}\x00"

    work = _CODE_FENCE_RE.sub(_store_fence, raw)
    work, tables = _extract_pipe_tables(work)

    inlines: list[str] = []

    def _store_inline(m: re.Match[str]) -> str:
        inlines.append(m.group(1))
        return f"\x00INLINE{len(inlines) - 1}\x00"

    work = _INLINE_CODE_RE.sub(_store_inline, work)

    links: list[tuple[str, str]] = []

    def _store_link(m: re.Match[str]) -> str:
        links.append((m.group(1), m.group(2)))
        return f"\x00LINK{len(links) - 1}\x00"

    work = _MD_LINK_RE.sub(_store_link, work)

    def _heading(m: re.Match[str]) -> str:
        return f"**{m.group(2).strip()}**"

    work = _HEADING_RE.sub(_heading, work)
    work = html.escape(work)
    work = _BOLD_RE.sub(r"<b>\1</b>", work)
    work = _ITALIC_RE.sub(r"<i>\1</i>", work)

    for i, (label, url) in enumerate(links):
        safe_url = html.escape(url, quote=True)
        safe_label = html.escape(label)
        work = work.replace(f"\x00LINK{i}\x00", f'<a href="{safe_url}">{safe_label}</a>')

    for i, code in enumerate(inlines):
        work = work.replace(f"\x00INLINE{i}\x00", f"<code>{html.escape(code)}</code>")

    for i, block in enumerate(fences):
        work = work.replace(f"\x00FENCE{i}\x00", f"<pre>{html.escape(block)}</pre>")

    for i, table in enumerate(tables):
        work = work.replace(f"\x00TABLE{i}\x00", f"<pre>{html.escape(table)}</pre>")

    return work


def split_answer_chunks(text: str, max_len: int = 1800) -> list[str]:
    body = (text or "").strip()
    if not body:
        return []
    if len(body) <= max_len:
        return [body]

    parts = re.split(r"\n{2,}", body)
    chunks: list[str] = []
    buf = ""
    for part in parts:
        piece = part.strip()
        if not piece:
            continue
        candidate = piece if not buf else f"{buf}\n\n{piece}"
        if len(candidate) <= max_len:
            buf = candidate
            continue
        if buf:
            chunks.append(buf)
        if len(piece) <= max_len:
            buf = piece
            continue
        start = 0
        while start < len(piece):
            end = min(start + max_len, len(piece))
            if end < len(piece):
                cut = piece.rfind("\n", start, end)
                if cut <= start:
                    cut = piece.rfind(" ", start, end)
                if cut > start:
                    end = cut
            chunks.append(piece[start:end].strip())
            start = end
        buf = ""
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c]


async def _send_once(
    bot: Any,
    *,
    chat_id: int,
    text: str,
    parse_mode: str | None,
    reply_markup: Any,
    reply_to_message_id: int | None,
) -> Any:
    kwargs: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "reply_markup": reply_markup,
        "reply_to_message_id": reply_to_message_id,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    gate = get_tg_write_gate()
    last_exc: BaseException | None = None
    for attempt in range(1, _SEND_ATTEMPTS + 1):
        try:
            return await gate.call(lambda: bot.send_message(**kwargs), kind="deliver")
        except BadRequest:
            # BadRequest subclasses NetworkError in PTB — do not treat as transient.
            raise
        except RetryAfter as exc:
            last_exc = exc
            delay = float(getattr(exc, "retry_after", 1) or 1)
            wait = min(max(delay, 0.5), _RETRY_AFTER_CAP_S)
            logger.warning(
                "send_message RetryAfter %.0fs (wait %.0fs attempt %s)",
                delay,
                wait,
                attempt,
            )
            await asyncio.sleep(wait)
        except (TimedOut, NetworkError) as exc:
            last_exc = exc
            if attempt >= _SEND_ATTEMPTS:
                break
            await asyncio.sleep(0.6 * attempt)
    assert last_exc is not None
    raise last_exc


async def send_formatted_chunks(
    bot: Any,
    chat_id: int,
    text: str,
    *,
    reply_to_message_id: int | None = None,
    reply_markup: Any = None,
    max_len: int = 1800,
) -> list[Any]:
    chunks = split_answer_chunks(text, max_len=max_len)
    if not chunks:
        chunks = ["Готово."]
    sent: list[Any] = []
    for i, chunk in enumerate(chunks):
        is_last = i == len(chunks) - 1
        markup = reply_markup if is_last else None
        reply_id = reply_to_message_id if i == 0 else None
        html_text = markdown_to_tg_html(chunk)
        try:
            msg = await _send_once(
                bot,
                chat_id=chat_id,
                text=html_text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
                reply_to_message_id=reply_id,
            )
        except BadRequest as exc:
            if reply_id is not None and is_reply_not_found(exc):
                logger.info("reply target missing; retrying HTML without reply_to")
                try:
                    msg = await _send_once(
                        bot,
                        chat_id=chat_id,
                        text=html_text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                        reply_to_message_id=None,
                    )
                except BadRequest:
                    logger.debug("HTML parse failed after reply drop; plain text", exc_info=True)
                    msg = await _send_once(
                        bot,
                        chat_id=chat_id,
                        text=chunk[:4000],
                        parse_mode=None,
                        reply_markup=markup,
                        reply_to_message_id=None,
                    )
            else:
                logger.debug("HTML parse failed, falling back to plain text", exc_info=True)
                try:
                    msg = await _send_once(
                        bot,
                        chat_id=chat_id,
                        text=chunk[:4000],
                        parse_mode=None,
                        reply_markup=markup,
                        reply_to_message_id=reply_id,
                    )
                except BadRequest as exc2:
                    if reply_id is not None and is_reply_not_found(exc2):
                        logger.info("reply target missing on plain fallback; sending without reply_to")
                        msg = await _send_once(
                            bot,
                            chat_id=chat_id,
                            text=chunk[:4000],
                            parse_mode=None,
                            reply_markup=markup,
                            reply_to_message_id=None,
                        )
                    else:
                        raise
        except Exception:
            logger.exception("send_formatted_chunks failed")
            raise
        sent.append(msg)
    return sent
