logging_enabled = False
waiting_for_password = set()
skip_next_log_user_id = None


def check_password(user_id: int, password_attempt: str, expected_password: str) -> tuple[bool, str]:
    if user_id not in waiting_for_password:
        return False, ""
    waiting_for_password.discard(user_id)
    if password_attempt.strip() == expected_password:
        enable_logging(user_id)
        return True, "OK. All private messages are now logged to .log"
    return False, "Wrong password."


def enable_logging(skip_next_log_user_id_: int):
    global logging_enabled, skip_next_log_user_id
    logging_enabled = True
    skip_next_log_user_id = skip_next_log_user_id_


def consume_skip_next_log(user_id: int) -> bool:
    global skip_next_log_user_id
    if skip_next_log_user_id == user_id:
        skip_next_log_user_id = None
        return True
    return False


def request_password(user_id: int):
    waiting_for_password.add(user_id)
