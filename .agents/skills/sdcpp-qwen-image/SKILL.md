---
name: sdcpp-qwen-image
description: Default images via generate_image_qwen (local llama-swap). NL prompts; Qwen-style craft (no Danbooru). Patterns from QwenLM / qwen-image-2.1-prompter adapted for local turbo.
---

# Qwen-Image (local llama-swap)

Prompt craft adapted from [QwenLM image-generate](https://github.com/QwenLM/qwen-code-examples) and [qwen-image-2.1-prompter](https://github.com/iamyoki/qwen-image-2.1-skill) — **execution** is local `generate_image_qwen`, not DashScope.

## Finish the job

1. Build an English NL prompt (see below + `QWEN_PROMPT_PATTERNS.md` / `QWEN_PROMPT_CRAFT.md`).
2. Call **`generate_image_qwen(prompt, size=…)`** once (native tool). No `<tool_call>` XML in chat.
3. Do **not** also call `generate_image_anime` unless user asked anime/WAI/NSFW explicitly.
4. Read `what_i_see`. Bad QA → one tighter regenerate or `inspect_image`.
5. User reply = product copy (ad/caption), never Тест/PASS/Vision-QA tables.

## Tool

`generate_image_qwen(prompt, size="1024x1024")` — media-jobs `style=general` (direct fallback `comfy-qwen-image`). Chat reloads cold after.

Sizes: `1024x1024`, `1280x720`, `720x1280` (prefer these for local turbo).

## Prompt golden rules (from Qwen prompter, tightened for turbo)

1. **English descriptive prose** regardless of user language. Text that must appear *in* the image stays in quotes `""` in the original script.
2. **Observer voice** — describe the finished scene; no "please generate" / commands to the model.
3. **No empty boosters** — never `8K`, `masterpiece`, `award-winning`, `ultra detailed`, `trending on artstation`.
4. **Name medium** — photograph / poster / product packshot / logo mark / illustration / portrait.
5. **One clear subject + lighting + materials** — concrete nouns and light (softbox, golden hour, rim light). See craft sheet for vocabulary.
6. Prefer **one dense paragraph** (not a 500-word DashScope essay — local turbo works better shorter and sharper).
7. No long readable UI paragraphs / watermarks in the prompt unless the user asked for on-image text.

## Backend: media-jobs

- `generate_image_qwen` runs on the **media-jobs** queue (`style=general`): server rewrites the prompt (`rewrite=true`) and runs a content guard; ~40 s.
- `blocked=true` → one neutral line to the user («запрос отклонён»), no details, no retry of the same idea.
- MAX only: `generate_video(prompt, style="general", duration=2)` (1–6 s, ~2 min, optional `voice_text`) and `generate_gif(prompt, style="general")`. Warn the user before calling.

## When NOT this skill

- Anime / вайфу / WAI / NSFW tags → `load_skill(sdcpp-anime-wai)` + `generate_image_anime`.
- Code → `sandbox-coding` / `jupyter-python`.
