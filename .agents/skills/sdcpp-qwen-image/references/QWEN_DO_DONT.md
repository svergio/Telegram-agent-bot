# Qwen do / don't

## Do

- One `generate_image_qwen` call for ads, product, logo, realistic scenes.
- NL prompt from `QWEN_PROMPT_PATTERNS.md`.
- Read `what_i_see`; fix once if needed.
- User-facing answer = useful copy (ad, caption), not a test report.

## Don't

- Danbooru / Illustrious tag dumps in Qwen prompts.
- Call both `generate_image_qwen` and `generate_image_anime` for the same request.
- Ask for watermarks, signatures, or long readable paragraphs on the image.
- End with `| Тест |` / `N/N PASS` / Vision-QA tables in the chat answer.
