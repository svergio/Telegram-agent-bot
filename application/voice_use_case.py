from domain.voice import build_prompt_text


def get_prompt_for_transcription(voice_prompt_repo) -> str:
    data = voice_prompt_repo.load()
    verified = data.get("verified", [])
    corrections = data.get("corrections", [])
    return build_prompt_text(verified, corrections)


def save_verified_phrase(voice_prompt_repo, text: str) -> None:
    data = voice_prompt_repo.load()
    data.setdefault("verified", []).append(text)
    voice_prompt_repo.save(data)


def save_correction(voice_prompt_repo, transcription: str, correction: str) -> None:
    data = voice_prompt_repo.load()
    data.setdefault("corrections", []).append([transcription, correction])
    voice_prompt_repo.save(data)
