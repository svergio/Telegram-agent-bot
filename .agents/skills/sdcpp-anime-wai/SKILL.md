---
name: sdcpp-anime-wai
description: MAX-only. WAI-Illustrious SDXL v17 via generate_image_anime. Hybrid Danbooru tags + short EN scene sentence; negative_prompt for excludes. Adults only. search_danbooru_tags for unknown poses.
---

# WAI-Illustrious (MAX only)

## Finish the job

When the user asks for a picture:

1. Resolve ambiguous RU words with at most **2** `search_danbooru_tags` calls (batch queries in one round if needed).
2. If a word is missing from the glossary — put it in the **English scene sentence**, do not spam search.
3. Call **`generate_image_anime`** (native tool call). Do **not** write `<tool_call>` / `<function=` XML in chat text.
4. Tool result includes `what_i_see` (auto vision of the file). Read it — you cannot see pixels otherwise.
5. If QA fails (wrong pose, signature, missing prop) — fix prompt/negative and regenerate, or call `inspect_image(path, question)`.
6. After success, one short RU reply (1–2 sentences). Do **not** dump the tag list / prompt / negative in chat.

## Tool

`generate_image_anime(prompt, size="832x1216", negative_prompt="")`

- media-jobs `style=anime`; direct fallback `comfy-sdxl-anime` via `/v1/images/generations` only when the queue is down
- Default size `832x1216`
- ~40 s per image; chat reloads cold after

## How to prompt (WAI v17 / Illustrious)

Hybrid works best:

1. **Danbooru tags** (comma-separated, English): who → looks → clothes/nude → **one** pose/act → setting → props → rating → short quality
2. **Plus one short English scene sentence** for relations the tags cannot express (who holds the leash, who is on the phone, slap direction, height difference)

Example:

```
mature female, 2girls, yuri, blue hair, long hair, large breasts, medium breasts, nude, sex, tribadism, on couch, living room, indoors, evening, cellphone, leash, explicit, masterpiece, best quality. Two adult women scissoring on a couch; the taller one talks on a phone while holding a leash and slapping the other's breast.
```

Rules:

- Adults: `mature female` / `mature male` / `aged up` near the start (WAI defaults young).
- Rating: pick one of `general` | `sensitive` | `nsfw` | `explicit`.
- Quality: at most `masterpiece, best quality` (optionally `amazing quality`). Do not pile aesthetics.
- One primary sex pose. Never stack `missionary` + `doggy style` + `tribadism` + `69`.
- «Ножницы» sex → `tribadism` (+ `yuri`), never haircut `scissors` unless they asked for a haircut.
- Prefer glossary tags; inventing random RU prose inside the tag list is wrong.

## Excluding tags (`negative_prompt`)

Pass unwanted things in `negative_prompt` (short list). Default if empty already includes quality + minors + **signature/watermark/text/artist name**.

Add scene excludes there, e.g. `scissors, haircut, 1boy, penis, censored`.

Never put `signature`, `watermark`, `text`, `artist name`, `username` in the **positive** prompt — that draws captions on the image.

Do **not** dump a long novel negative — WAI warns that hurts quality.

## Tag lookup

- Preloaded sheet: `DANBOORU_COMMON.md`
- Search: `search_danbooru_tags("spanking")` / `search_danbooru_tags("поводок")`
- Full dict: `load_skill(name="sdcpp-anime-wai", ref="DANBOORU_GLOSSARY.md")` only if search fails and you still need the sheet

## Hard refuse

Never: `loli`, `shota`, `child`, `underage`, young ages. Tool rejects these in the positive prompt.

## VRAM

Exclusive swap: chat unloads for the render, then reloads cold.

## Backend: media-jobs (image / GIF / video)

- Renders go through the **media-jobs** queue (one job at a time): server rewrites the prompt (`rewrite=true`) and runs a content guard.
- `blocked=true` in the result → reply neutrally in one line («запрос отклонён»); no guard details, do not retry the same idea.
- Video: `generate_video(prompt, style="anime", duration=2, voice_text="", voice_name="")` — 1–6 s, ~2 min; warn the user before calling. `voice_text` adds a spoken line.
- GIF: `generate_gif(prompt, style="anime", duration=2)` — same queue, ~2 min.
