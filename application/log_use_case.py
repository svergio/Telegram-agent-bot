from datetime import datetime


def append_message_log(chat_id: int, user_id: int, username: str, text: str, log_path) -> None:
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
    line = f"[{ts}] user_id={user_id} username={username or ''} chat_id={chat_id} | {text}\n"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line)
