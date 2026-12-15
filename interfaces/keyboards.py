from __future__ import annotations

from typing import Any
from urllib.parse import quote

from telegram import (
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from telegram.constants import KeyboardButtonStyle

from config import product_name

CB_UI_MODE = "ui_mode:"
CB_REM_ACCEPT = "rem_accept:"
CB_REM_CANCEL = "rem_cancel:"
CB_REM_LIST_CANCEL = "rem_list_cancel:"
CB_REM_LIST_REFRESH = "rem_list_refresh"
CB_NOTE_CONFIRM = "note_confirm:"
CB_NOTE_CANCEL = "note_cancel:"
CB_DIALOG_STOP = "dialog_stop"
CB_DIALOG_CLEAR = "dialog_clear"
CB_VOICE_OK = "ok"
CB_VOICE_REWRITE = "rewrite"
CB_CLARIFY_OPT = "cl:"
CB_CLARIFY_CUSTOM = "clx:"
CB_CLARIFY_GO = "clgo"
CB_CLARIFY_SKIP = "clskip"
CB_COT_CONTINUE = "cotgo"
CB_COT_ABORT = "cotabort"
CB_PROFILE_KEY = "profile:key"
CB_PROFILE_DEBUG = "profile:debug"
CB_PROFILE_REMS = "profile:rems"
CB_PROFILE_RESET = "profile:reset:"
CB_PROFILE_REFRESH = "profile:refresh"
CB_PROFILE_PAY = "profile:pay"
CB_PROFILE_REF = "profile:ref"
CB_PROFILE_REF_GEN = "profile:ref_gen"
CB_PROFILE_CTX = "profile:ctx"
CB_PROFILE_BACK = "profile:back"
CB_PROFILE_TERMS = "profile:terms"
CB_PROFILE_BALANCE = "profile:balance"
CB_PROFILE_SHOP = "profile:shop"
CB_PROFILE_GIFT = "profile:gift"
CB_PROFILE_RESET5H = "profile:reset5h"
CB_SHOP_BUY = "shop:buy:"
CB_TOPUP = "shop:topup:"
CB_TOPUP_START = "shop:topup_start"
CB_TOPUP_PAY = "shop:topup_pay:"
CB_TOPUP_CANCEL = "shop:topup_cancel"
CB_LIMITS = "ui:limits"
CB_RESET5H_FREE = "shop:reset5h:free"
CB_RESET5H_PAID = "shop:reset5h:paid"
CB_PARTNER_WITHDRAW = "partner:withdraw"
CB_PARTNER_WITHDRAW_BAL = "partner:withdraw_bal"
CB_PARTNER_REQ = "partner:requisites"
CB_PARTNER_QR = "partner:qr"
CB_PARTNER_ACCRUALS = "partner:accruals"
CB_PARTNER_PAYOUTS = "partner:payouts"
CB_UPSELL_SNOOZE = "upsell:snooze"
CB_TOS_ACCEPT = "tos:accept"
CB_TOS_READ = "tos:read"

BTN_MODE_1 = "1. Напоминания"
BTN_MODE_2 = "2. Obsidian"
BTN_MODE_2_LEGACY = "2. Заметка"
BTN_MODE_3_LEGACY = "3. Obsidian"
BTN_MODE_3 = BTN_MODE_3_LEGACY
BTN_OBS_LOCKED = "Obsidian [PRO]"
BTN_MODE_4 = "4. Умный чат"
BTN_PROFILE = "Профиль"
BTN_DIALOG_STOP = "Меню"
BTN_DIALOG_CLEAR = "Сбросить"
BTN_DIALOG_STATS = "Память"
BTN_LIMITS = "Лимиты"
BTN_REM_LIST = "Мои напоминания"
BTN_CHAT_MAX = "MAX"
BTN_CHAT_NORMAL = "Обычный чат"
BTN_DEEP_RESEARCH = "Глубокий поиск"
BTN_DEEP_RESEARCH_ON = "Глубокий поиск · ON"

_MODE_BUTTONS = {
    BTN_MODE_1: 1,
    BTN_MODE_2: 2,
    BTN_MODE_2_LEGACY: 2,
    BTN_MODE_3_LEGACY: 2,
    BTN_OBS_LOCKED: 2,
    "Obsidian AI": 2,
    "2. Obsidian AI": 2,
    BTN_MODE_4: 4,
}


def _clip_btn(text: str, limit: int = 64) -> str:
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    return t[: limit - 1] + "…"


def _with_badge(label: str, badge: str) -> str:
    badge = (badge or "").strip()
    if not badge:
        return label
    return _clip_btn(f"{label} · {badge}")


def parse_mode_button(text: str) -> int | None:
    raw = (text or "").strip()
    if raw in _MODE_BUTTONS:
        return _MODE_BUTTONS[raw]
    for label, mode in _MODE_BUTTONS.items():
        if raw.startswith(label):
            return mode
    if raw.startswith("1. Напоминания"):
        return 1
    if raw.startswith("2. Obsidian") or raw.startswith("Obsidian"):
        return 2
    if raw.startswith("4. Умный чат") or raw.startswith("Умный чат"):
        return 4
    return None


def is_profile_button(text: str) -> bool:
    raw = (text or "").strip()
    return raw == BTN_PROFILE or raw.startswith(f"{BTN_PROFILE} ") or raw.startswith("Профиль ·")


def _is_badged_button(text: str, label: str) -> bool:
    raw = (text or "").strip()
    if raw == label:
        return True
    if raw.startswith(f"{label} ·"):
        return True
    # Badge after clip: "Label · …" still uses middle-dot separator from _with_badge
    if raw.startswith(f"{label} "):
        return raw[len(label) + 1 :].startswith("·")
    return False


def is_dialog_stop_button(text: str) -> bool:
    return _is_badged_button(text, BTN_DIALOG_STOP)


def is_dialog_clear_button(text: str) -> bool:
    return _is_badged_button(text, BTN_DIALOG_CLEAR)


def is_dialog_stats_button(text: str) -> bool:
    raw = (text or "").strip()
    return (
        raw == BTN_DIALOG_STATS
        or raw.startswith("Память")
        or raw.startswith("Контекст")
        or raw.startswith("📊")
    )


def is_rem_list_button(text: str) -> bool:
    raw = (text or "").strip()
    return raw == BTN_REM_LIST or raw.startswith(f"{BTN_REM_LIST} ")


def is_chat_max_button(text: str) -> bool:
    raw = (text or "").strip()
    return (
        raw == BTN_CHAT_MAX
        or raw.startswith(f"{BTN_CHAT_MAX} ")
        or raw.startswith("MAX [")
        or raw.startswith("MAX ·")
    )


def is_chat_normal_button(text: str) -> bool:
    raw = (text or "").strip()
    return raw == BTN_CHAT_NORMAL or raw.startswith(f"{BTN_CHAT_NORMAL} ") or raw.startswith("Обычный чат [")


def is_deep_research_button(text: str) -> bool:
    raw = (text or "").strip()
    return (
        raw == BTN_DEEP_RESEARCH
        or raw == BTN_DEEP_RESEARCH_ON
        or raw.startswith("Глубокий поиск")
        or raw.startswith("Deep Research")
        or raw.startswith("🔬 Deep Research")
        or raw.startswith("🔬 Глубокий поиск")
    )


def mode_menu_keyboard(
    *,
    badges: dict[int, str] | None = None,
    quota_badges: dict[str, str] | None = None,
    tariff_short: str = "FREE",
    obsidian_unlocked: bool = False,
) -> ReplyKeyboardMarkup:
    b = badges or {}
    q = quota_badges or {}
    rem_q = q.get("reminders", "")
    smart_q = q.get("smart_chat", "")
    max_q = q.get("max_chat", "")
    rem_label = _with_badge("1. Напоминания", rem_q or b.get(1, ""))
    if obsidian_unlocked:
        obs = KeyboardButton(_with_badge("2. Obsidian AI", b.get(2, "")), style=KeyboardButtonStyle.PRIMARY)
    else:
        obs = KeyboardButton(BTN_OBS_LOCKED)
    chat_parts = []
    if smart_q:
        chat_parts.append(f"чат {smart_q}")
    if max_q:
        chat_parts.append(f"MAX {max_q}")
    chat_badge = " · ".join(chat_parts) if chat_parts else b.get(4, "")
    chat_label = _with_badge("4. Умный чат", chat_badge)
    profile_label = _clip_btn(f"Профиль · {tariff_short}")
    profile_style = (
        KeyboardButtonStyle.SUCCESS
        if tariff_short in {"VIP", "OPEN", "ADMIN", "MAX"}
        else KeyboardButtonStyle.PRIMARY
    )
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(rem_label), obs],
            [
                KeyboardButton(chat_label, style=KeyboardButtonStyle.PRIMARY),
                KeyboardButton(profile_label, style=profile_style),
            ],
            [KeyboardButton(BTN_LIMITS)],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=f"Выберите режим {product_name()}…",
    )


def dialog_reply_keyboard(
    *,
    clear_badge: str = "",
    stats_badge: str = "",
    chat_max: bool = False,
    show_max_toggle: bool = False,
    deep_research: bool = False,
    show_deep_research: bool = False,
    smart_quota: str = "",
    max_quota: str = "",
    tariff_short: str = "",
) -> ReplyKeyboardMarkup:
    clear_label = _with_badge(BTN_DIALOG_CLEAR, clear_badge)
    stats_label = _with_badge(BTN_DIALOG_STATS, stats_badge) if stats_badge else BTN_DIALOG_STATS
    rows: list[list[KeyboardButton]] = [
        [
            KeyboardButton(BTN_DIALOG_STOP),
            KeyboardButton(clear_label, style=KeyboardButtonStyle.DANGER),
        ],
        [KeyboardButton(stats_label)],
    ]
    if show_max_toggle:
        if chat_max:
            rows[1].append(
                KeyboardButton(
                    _with_badge("Обычный чат", smart_quota) if smart_quota else BTN_CHAT_NORMAL,
                )
            )
            rows.append(
                [
                    KeyboardButton(
                        _with_badge("MAX · ON", max_quota) if max_quota else "MAX · ON",
                        style=KeyboardButtonStyle.PRIMARY,
                    )
                ]
            )
        else:
            rows[1].append(
                KeyboardButton(
                    _with_badge("MAX", max_quota) if max_quota else BTN_CHAT_MAX,
                    style=KeyboardButtonStyle.PRIMARY,
                )
            )
    if show_deep_research:
        if deep_research:
            rows.append(
                [
                    KeyboardButton(
                        BTN_DEEP_RESEARCH_ON,
                        style=KeyboardButtonStyle.PRIMARY,
                    )
                ]
            )
        else:
            rows.append([KeyboardButton(BTN_DEEP_RESEARCH)])
    if tariff_short:
        rows.append(
            [
                KeyboardButton(BTN_LIMITS),
                KeyboardButton(
                    _clip_btn(f"Профиль · {tariff_short}"),
                    style=(
                        KeyboardButtonStyle.SUCCESS
                        if tariff_short in {"VIP", "OPEN", "ADMIN", "MAX"}
                        else KeyboardButtonStyle.PRIMARY
                    ),
                ),
            ]
        )
    else:
        rows.append([KeyboardButton(BTN_LIMITS)])
    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder=f"Сообщение {product_name()}…",
    )


def reminders_reply_keyboard(*, clear_badge: str = "", rem_quota: str = "") -> ReplyKeyboardMarkup:
    clear_label = _with_badge(BTN_DIALOG_CLEAR, clear_badge)
    rem_label = _with_badge(BTN_REM_LIST, rem_quota) if rem_quota else BTN_REM_LIST
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton(rem_label, style=KeyboardButtonStyle.PRIMARY)],
            [
                KeyboardButton(BTN_DIALOG_STOP),
                KeyboardButton(clear_label, style=KeyboardButtonStyle.DANGER),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Напоминание или кнопка…",
    )


def remove_reply_keyboard() -> ReplyKeyboardRemove:
    return ReplyKeyboardRemove()


def voice_confirm_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Норм", callback_data=CB_VOICE_OK, style=KeyboardButtonStyle.SUCCESS),
                InlineKeyboardButton("Перезаписать", callback_data=CB_VOICE_REWRITE, style=KeyboardButtonStyle.DANGER),
            ],
        ]
    )


def clarify_active_question(
    questions: list[dict[str, Any]],
    answers: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """First unanswered question (sequential UX — one menu at a time)."""
    answered = answers or {}
    for q in questions[:3]:
        qid = str(q.get("id") or "").strip()
        if not qid:
            continue
        if qid in answered and str(answered.get(qid) or "").strip():
            continue
        return q
    return None


def clarify_questions_keyboard(
    questions: list[dict[str, Any]],
    *,
    answers: dict[str, Any] | None = None,
) -> InlineKeyboardMarkup:
    """Buttons for the current unanswered question only (not all questions dumped)."""
    rows: list[list[InlineKeyboardButton]] = []
    active = clarify_active_question(questions, answers)
    if active:
        qid = str(active.get("id") or "").strip()[:16]
        opts = list(active.get("options") or [])[:4]
        for i, opt in enumerate(opts):
            label = _clip_btn(str(opt), 40)
            rows.append(
                [
                    InlineKeyboardButton(
                        label,
                        callback_data=f"{CB_CLARIFY_OPT}{qid}:{i}"[:64],
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    "Своё…",
                    callback_data=f"{CB_CLARIFY_CUSTOM}{qid}"[:64],
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton("Погнали", callback_data=CB_CLARIFY_GO, style=KeyboardButtonStyle.SUCCESS),
            InlineKeyboardButton("Пропустить", callback_data=CB_CLARIFY_SKIP),
        ]
    )
    return InlineKeyboardMarkup(rows)


def cot_continue_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Продолжить",
                    callback_data=CB_COT_CONTINUE,
                    style=KeyboardButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    "Сбросить",
                    callback_data=CB_COT_ABORT,
                    style=KeyboardButtonStyle.DANGER,
                ),
            ],
        ]
    )


def reminder_confirm_keyboard(reminder_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Принять",
                    callback_data=f"{CB_REM_ACCEPT}{reminder_id}",
                    style=KeyboardButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    "Отменить",
                    callback_data=f"{CB_REM_CANCEL}{reminder_id}",
                    style=KeyboardButtonStyle.DANGER,
                ),
            ],
        ]
    )


def reminders_list_keyboard(items: list[dict[str, Any]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for item in items:
        rid = str(item.get("id") or "").strip()
        if not rid:
            continue
        label = _clip_btn(str(item.get("label") or rid), 64)
        rows.append(
            [
                InlineKeyboardButton(
                    f"Отменить: {label}",
                    callback_data=f"{CB_REM_LIST_CANCEL}{rid}",
                    style=KeyboardButtonStyle.DANGER,
                )
            ]
        )
    rows.append([InlineKeyboardButton("Обновить", callback_data=CB_REM_LIST_REFRESH)])
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def note_draft_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Подтвердить заметку",
                    callback_data=f"{CB_NOTE_CONFIRM}{draft_id}",
                    style=KeyboardButtonStyle.SUCCESS,
                ),
                InlineKeyboardButton(
                    "Отменить",
                    callback_data=f"{CB_NOTE_CANCEL}{draft_id}",
                    style=KeyboardButtonStyle.DANGER,
                ),
            ],
        ]
    )


def dialog_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Остановить диалог", callback_data=CB_DIALOG_STOP),
                InlineKeyboardButton(
                    "Сбросить контекст",
                    callback_data=CB_DIALOG_CLEAR,
                    style=KeyboardButtonStyle.DANGER,
                ),
            ],
        ]
    )


def profile_inline_keyboard(
    *,
    show_debug: bool = False,
    debug_on: bool = False,
    rem_count: int = 0,
    tariff_short: str = "FREE",
    limits_compact: str = "",
    is_vip: bool = False,
    show_paywall: bool = True,
    balance_rub: int = 0,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if show_paywall:
        pay_label = "Продлить подписку / Тарифы VIP · MAX"
        rows.append(
            [
                InlineKeyboardButton(
                    pay_label,
                    callback_data=CB_PROFILE_PAY,
                    style=KeyboardButtonStyle.SUCCESS,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    "Докупить токены и пакеты (Магазин)",
                    callback_data=CB_PROFILE_SHOP,
                    style=KeyboardButtonStyle.PRIMARY,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    "Сбросить лимит 5ч (Бесплатно / 149 ₽)",
                    callback_data=CB_PROFILE_RESET5H,
                )
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    _clip_btn(f"Баланс ({balance_rub} ₽)", 40),
                    callback_data=CB_PROFILE_BALANCE,
                ),
                InlineKeyboardButton("Подарить другу", callback_data=CB_PROFILE_GIFT),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton("Показать QR-код", callback_data=CB_PARTNER_QR),
                InlineKeyboardButton("Промокод / Лицензия", callback_data=CB_PROFILE_KEY),
            ]
        )
        rows.append(
            [
                InlineKeyboardButton(
                    _clip_btn(f"Тариф: {tariff_short} · {limits_compact or '—'}", 64),
                    callback_data=CB_PROFILE_PAY,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                f"Мои напоминания ({rem_count})",
                callback_data=CB_PROFILE_REMS,
            ),
            InlineKeyboardButton("Память диалогов", callback_data=CB_PROFILE_CTX),
        ]
    )
    if show_paywall:
        rows.append(
            [
                InlineKeyboardButton(
                    "Партнёрская программа (50%)",
                    callback_data=CB_PROFILE_REF,
                    style=KeyboardButtonStyle.PRIMARY,
                )
            ]
        )
        rows.append([InlineKeyboardButton("Условия и ПДн", callback_data=CB_PROFILE_TERMS)])
    if show_debug:
        label = f"Подробный статус: {'ВКЛ' if debug_on else 'ВЫКЛ'}"
        style = KeyboardButtonStyle.PRIMARY if debug_on else None
        rows.append([InlineKeyboardButton(label, callback_data=CB_PROFILE_DEBUG, style=style)])
    rows.append([InlineKeyboardButton("Обновить кабинет", callback_data=CB_PROFILE_REFRESH)])
    return InlineKeyboardMarkup(rows)


def tos_consent_keyboard(
    *,
    terms_url: str = "",
    privacy_url: str = "",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                "Принимаю условия оферты и политики ПДн",
                callback_data=CB_TOS_ACCEPT,
                style=KeyboardButtonStyle.SUCCESS,
            )
        ],
    ]
    link_row: list[InlineKeyboardButton] = []
    if terms_url:
        link_row.append(InlineKeyboardButton("Оферта (ссылка)", url=terms_url))
    if privacy_url:
        link_row.append(InlineKeyboardButton("ПДн (ссылка)", url=privacy_url))
    if link_row:
        rows.append(link_row)
    rows.append([InlineKeyboardButton("Читать кратко в боте", callback_data=CB_TOS_READ)])
    return InlineKeyboardMarkup(rows)


def paywall_inline_keyboard(*, payment_url: str = "") -> InlineKeyboardMarkup:
    from domain.shop_catalog import price_for

    vip_p = price_for("sub_vip_30")
    max_p = price_for("sub_max_30")
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                f"VIP ×5 · 30 дней ({vip_p} ₽)",
                callback_data=f"{CB_SHOP_BUY}sub_vip_30",
                style=KeyboardButtonStyle.SUCCESS,
            )
        ],
        [
            InlineKeyboardButton(
                f"MAX ×20 · 30 дней ({max_p} ₽)",
                callback_data=f"{CB_SHOP_BUY}sub_max_30",
                style=KeyboardButtonStyle.PRIMARY,
            )
        ],
        [
            InlineKeyboardButton(
                "Активировать промокод / лицензию",
                callback_data=CB_PROFILE_KEY,
            )
        ],
        [InlineKeyboardButton("Пополнить баланс", callback_data=CB_TOPUP_START)],
        [InlineKeyboardButton("В Магазин", callback_data=CB_PROFILE_SHOP)],
        [InlineKeyboardButton("Партнёрка (50%)", callback_data=CB_PROFILE_REF)],
        [InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)],
    ]
    if payment_url:
        rows.insert(
            0,
            [InlineKeyboardButton("Внешняя оплата (ссылка)", url=payment_url)],
        )
    return InlineKeyboardMarkup(rows)


def shop_inline_keyboard() -> InlineKeyboardMarkup:
    from domain.access import get_access_policy

    if not get_access_policy().paywall_active():
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)]]
        )
    from domain.shop_catalog import catalog_sections

    rows: list[list[InlineKeyboardButton]] = []
    sections = catalog_sections()
    for sku in sections.get("subs", []) + sections.get("packs", []) + sections.get("ones", []) + sections.get(
        "service", []
    ):
        rows.append(
            [
                InlineKeyboardButton(
                    _clip_btn(f"{sku.title} — {sku.price} ₽", 64),
                    callback_data=f"{CB_SHOP_BUY}{sku.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("Баланс / демо-пополнение", callback_data=CB_PROFILE_BALANCE)])
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def balance_inline_keyboard() -> InlineKeyboardMarkup:
    from config import demo_topup_enabled

    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                "Пополнить",
                callback_data=CB_TOPUP_START,
                style=KeyboardButtonStyle.SUCCESS,
            )
        ],
    ]
    if demo_topup_enabled():
        rows.extend(
            [
                [
                    InlineKeyboardButton("+100 ₽ (демо)", callback_data=f"{CB_TOPUP}100"),
                    InlineKeyboardButton("+2990 ₽ (демо)", callback_data=f"{CB_TOPUP}2990"),
                ],
                [InlineKeyboardButton("+14990 ₽ (демо)", callback_data=f"{CB_TOPUP}14990")],
            ]
        )
    rows.append([InlineKeyboardButton("В Магазин", callback_data=CB_PROFILE_SHOP)])
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def topup_providers_inline_keyboard() -> InlineKeyboardMarkup:
    from domain.payments import list_providers

    rows: list[list[InlineKeyboardButton]] = []
    for p in list_providers():
        rows.append(
            [InlineKeyboardButton(p.title, callback_data=f"{CB_TOPUP_PAY}{p.id}")]
        )
    rows.append([InlineKeyboardButton("Отмена", callback_data=CB_TOPUP_CANCEL)])
    return InlineKeyboardMarkup(rows)


def gift_inline_keyboard() -> InlineKeyboardMarkup:
    from domain.access import get_access_policy

    if not get_access_policy().paywall_active():
        return InlineKeyboardMarkup(
            [[InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)]]
        )
    from domain.shop_catalog import catalog_sections

    rows: list[list[InlineKeyboardButton]] = []
    for sku in catalog_sections().get("gifts", []):
        rows.append(
            [
                InlineKeyboardButton(
                    _clip_btn(f"{sku.title} — {sku.price} ₽", 64),
                    callback_data=f"{CB_SHOP_BUY}{sku.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def reset5h_inline_keyboard(*, free_available: bool = True) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if free_available:
        rows.append(
            [
                InlineKeyboardButton(
                    "Сбросить окно 5ч бесплатно (1/день)",
                    callback_data=CB_RESET5H_FREE,
                    style=KeyboardButtonStyle.SUCCESS,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                "Сбросить окно 5ч за 149 ₽",
                callback_data=CB_RESET5H_PAID,
                style=KeyboardButtonStyle.PRIMARY,
            )
        ]
    )
    rows.append([InlineKeyboardButton("В Магазин", callback_data=CB_PROFILE_SHOP)])
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def exhausted_inline_keyboard(*, free_reset: bool = False, layer: str = "day") -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if layer == "window_5h":
        if free_reset:
            rows.append(
                [
                    InlineKeyboardButton(
                        "Сбросить окно 5ч бесплатно",
                        callback_data=CB_RESET5H_FREE,
                        style=KeyboardButtonStyle.SUCCESS,
                    )
                ]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    "Сбросить окно 5ч за 149 ₽",
                    callback_data=CB_RESET5H_PAID,
                    style=KeyboardButtonStyle.PRIMARY,
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                "В Магазин (VIP ×5 / MAX ×20)",
                callback_data=CB_PROFILE_SHOP,
                style=KeyboardButtonStyle.SUCCESS,
            )
        ]
    )
    rows.append([InlineKeyboardButton("Тарифы VIP / MAX", callback_data=CB_PROFILE_PAY)])
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def upsell_inline_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Докупить токены", callback_data=CB_PROFILE_SHOP, style=KeyboardButtonStyle.SUCCESS),
                InlineKeyboardButton("Тарифы VIP/MAX", callback_data=CB_PROFILE_PAY),
            ],
            [InlineKeyboardButton("Не сейчас", callback_data=CB_UPSELL_SNOOZE)],
        ]
    )


def referral_inline_keyboard(
    *,
    ref_link: str = "",
    link_created: bool = False,
    payout_method: str = "",
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if not link_created:
        rows.append(
            [
                InlineKeyboardButton(
                    "Сгенерировать партнёрскую ссылку",
                    callback_data=CB_PROFILE_REF_GEN,
                    style=KeyboardButtonStyle.SUCCESS,
                )
            ]
        )
    else:
        if ref_link:
            rows.append(
                [
                    InlineKeyboardButton(
                        "Скопировать ссылку",
                        copy_text=CopyTextButton(text=ref_link),
                        style=KeyboardButtonStyle.SUCCESS,
                    )
                ]
            )
            share = (
                "https://t.me/share/url?url="
                + quote(ref_link, safe="")
                + "&text="
                + quote(
                    f"Попробуй {product_name()} — персональный ИИ, который ищет, пишет код и рисует.",
                    safe="",
                )
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        "Пригласить друзей",
                        url=share,
                        style=KeyboardButtonStyle.PRIMARY,
                    )
                ]
            )
    method_label = payout_method.strip() if payout_method.strip() else "не задан"
    rows.extend(
        [
            [
                InlineKeyboardButton(
                    "Вывести средства",
                    callback_data=CB_PARTNER_WITHDRAW,
                    style=KeyboardButtonStyle.SUCCESS,
                )
            ],
            [
                InlineKeyboardButton(
                    _clip_btn(f"Вывод: {method_label}", 40),
                    callback_data=CB_PARTNER_REQ,
                )
            ],
            [
                InlineKeyboardButton("Показать QR", callback_data=CB_PARTNER_QR),
                InlineKeyboardButton("На баланс бота", callback_data=CB_PARTNER_WITHDRAW_BAL),
            ],
            [
                InlineKeyboardButton("История выводов", callback_data=CB_PARTNER_PAYOUTS),
                InlineKeyboardButton("История начислений", callback_data=CB_PARTNER_ACCRUALS),
            ],
            [InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)],
        ]
    )
    return InlineKeyboardMarkup(rows)


def contexts_inline_keyboard(
    reset_contexts: list[tuple[str, str]] | None = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for ctx_id, title in reset_contexts or []:
        rows.append(
            [
                InlineKeyboardButton(
                    _clip_btn(f"Сбросить: {title}", 64),
                    callback_data=f"{CB_PROFILE_RESET}{ctx_id}",
                    style=KeyboardButtonStyle.DANGER,
                )
            ]
        )
    rows.append([InlineKeyboardButton("Назад в Личный кабинет", callback_data=CB_PROFILE_BACK)])
    return InlineKeyboardMarkup(rows)


def mode_banner(ui_mode: int, *, chat_max: bool = False) -> str:
    if int(ui_mode) == 4 and chat_max:
        return "Режим MAX — без фильтров, рисует картинки, пишет и проверяет код, копает глубже"
    labels = {
        1: "Режим Напоминания — таймеры и список дел",
        2: "Заметки — поиск и сборка черновиков",
        3: "Заметки — поиск и сборка черновиков",
        4: "Умный чат — отвечает, ищет, пишет код и рисует",
    }
    return labels.get(ui_mode, f"Режим {ui_mode}")


def mode_intro(ui_mode: int, *, chat_max: bool = False) -> str:
    """First message when entering dialog / toggling MAX — capabilities, no tech ids."""
    brand = product_name()
    banner = mode_banner(ui_mode, chat_max=chat_max)
    if int(ui_mode) == 4 and chat_max:
        return (
            f"{banner}\n\n"
            f"Я {brand} на полной мощности: ищу в сети, пишу и гоняю код, рисую картинки "
            "(обычные — сразу; аниме — если попросите явно), копаю глубже, без цензуры текста.\n"
            "Можно текстом, голосом, фото, файлом или кружком.\n"
            "Кнопки ниже: обычный чат / глубокий поиск."
        )
    if int(ui_mode) == 4:
        return (
            f"{banner}\n\n"
            f"Я {brand} — думаю, ищу, делаю, напоминаю: отвечаю, пишу код и рисую "
            "обычные картинки.\n"
            "Можно текстом, голосом, фото, файлом или кружком.\n"
            "Нужнее жёстче — включи MAX; для длинного разбора — глубокий поиск."
        )
    if int(ui_mode) in (2, 3):
        return (
            f"{banner}\n\n"
            f"Я {brand} в заметках: ищу по vault и собираю черновики.\n"
            "Можно текстом, голосом, фото, файлом или кружком."
        )
    if int(ui_mode) == 1:
        return (
            f"{banner}\n\n"
            f"Я {brand} на напоминаниях. Список — кнопка «Мои напоминания»."
        )
    return banner


def stats_for_ui_mode(stats_by_context: dict[str, dict[str, Any]], ui_mode: int) -> dict[str, Any] | None:
    from infrastructure.session_repo import ui_mode_to_context

    try:
        ctx = ui_mode_to_context(ui_mode)
    except ValueError:
        return None
    return stats_by_context.get(ctx)
