PROMPT_MAX_CHARS = 896


def build_prompt_text(verified: list[str], corrections: list[tuple[str, str]], max_chars: int = PROMPT_MAX_CHARS) -> str:
    parts = []
    for s in verified[-20:]:
        if s and isinstance(s, str):
            parts.append(s.strip())
    for pair in corrections[-10:]:
        if isinstance(pair, (list, tuple)) and len(pair) >= 2:
            parts.append(str(pair[1]).strip())
    text = " ".join(parts)
    if len(text) > max_chars:
        text = text[-max_chars:]
    return text
