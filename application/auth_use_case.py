from domain import auth


def handle_start() -> str:
    return "Bot started. Use /aunt to enable message logging."


def handle_aunt_request(user_id: int) -> str:
    auth.request_password(user_id)
    return "Send password:"


def handle_check_password(user_id: int, password_attempt: str, expected_password: str) -> tuple[bool, str]:
    return auth.check_password(user_id, password_attempt, expected_password)


def should_log_message(user_id: int) -> bool:
    return auth.logging_enabled and not auth.consume_skip_next_log(user_id)


def is_logging_enabled() -> bool:
    return auth.logging_enabled
