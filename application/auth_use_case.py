from domain import auth


def handle_start() -> str:
    return (
        "Бот запущен. Режимы — в мини-меню внизу экрана.\n"
        "Напоминания и умный чат доступны сразу. Заметки — по подписке или лицензии в Профиле."
    )


def handle_aunt_request(user_id: int) -> str:
    auth.request_password(user_id)
    return "Пришлите пароль:"


def handle_check_password(user_id: int, password_attempt: str, expected_password: str) -> tuple[bool, str]:
    return auth.check_password(user_id, password_attempt, expected_password)


def handle_protected_mode_entry(user_id: int, ui_mode: int) -> tuple[bool, str | None]:
    if not auth.ui_mode_requires_auth(ui_mode):
        return True, None
    if auth.can_access_ui_mode(user_id, ui_mode):
        return True, None
    auth.request_registration(user_id)
    return False, "Этот режим открывается по коду. Пришлите его следующим сообщением:"


def handle_registration_message(user_id: int, text: str) -> tuple[bool, str]:
    if auth.is_waiting_registration(user_id):
        return auth.check_registration_code(user_id, text)
    # Opportunistic invite redeem: skip UI button labels / chat (non-ASCII or long).
    attempt = (text or "").strip()
    if not attempt or len(attempt) > 128 or any(ord(c) > 127 for c in attempt):
        return False, ""
    ok, msg = auth.try_register_with_code(user_id, text)
    if ok:
        return ok, msg
    return False, ""


def ensure_mode_access(user_id: int, ui_mode: int) -> tuple[bool, str | None]:
    if auth.can_access_ui_mode(user_id, ui_mode):
        return True, None
    if auth.ui_mode_requires_auth(ui_mode):
        return False, "Режим заметок закрыт. Откройте доступ в Профиле — подписка или лицензия."
    return False, "Неизвестный режим. Выберите пункт в меню."


def is_user_authorized(user_id: int) -> bool:
    return auth.get_authorized_store().is_authorized(user_id)


def should_log_message(user_id: int) -> bool:
    return auth.logging_enabled and not auth.consume_skip_next_log(user_id)


def is_logging_enabled() -> bool:
    return auth.logging_enabled