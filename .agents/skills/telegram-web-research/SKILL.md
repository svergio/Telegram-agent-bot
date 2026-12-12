---
name: telegram-web-research
description: Web research via local SearXNG (web_search/image_search) then Scrapling fetch/scrape; Playwright only for SPA/login. Cite URLs; never quote facts from snippets alone. Adapted from jean/searxng-search + project Scrapling rules.
---

# Telegram web research (SearXNG)

Patterns from [jeanfbrito/agent-skills searxng-search](https://github.com/jeanfbrito/agent-skills/blob/main/searxng-search/SKILL.md) and workspace Scrapling rules — mapped to bot tools (no curl to SearXNG).

## Tools

1. `web_search(query, max_results=5)` — local SearXNG (+ DDG fallback). Start here.
2. `image_search(query)` — SearXNG images category.
3. `fetch_url(url)` — light text when the page is simple.
4. `scrape_site(url, css_selector=..., mode=...)` — Scrapling; prefer tight `css_selector` + markdown/text.
5. `browser_*` — Playwright only for JS/SPA/login clicks.

## SearXNG procedure

1. **Short specific query** — words that likely appear on the target page. RU or EN OK.
2. **Bangs** work inside `query` (instance-dependent): `!wp …`, `!gh …`, `!so …`, `!reddit …`.
3. Read titles/URLs/snippets. Weak set → **change** query (synonyms, year, site:) — do **not** repeat the same query.
4. Open 1–3 promising URLs with `fetch_url` / `scrape_site`. **A snippet is not the page** — do not state a fact from a snippet alone.
5. In the user answer, cite supporting URLs (plain links OK in Telegram).
6. Unresponsive engines in the tool text are normal; only report them if results are empty/thin.

## Scrape / browser

1. Prefer `css_selector` for article / price / table — not whole `body`.
2. Modes: simple HTTP → default; JS/protection → Scrapling stealth/`fetch` mode if exposed.
3. Browser navigate/snapshot/click only when scrape fails or UI needs interaction.
4. Screenshots: rare proof only — never one per step.

## Anti-patterns

- Browser just to read static marketing HTML.
- Quoting prices/dates from search snippets without opening the page.
- Firecrawl / full-HTML dumps when one block is enough.
- Same `web_search` query twice in a row with no change.
- Deep Research for a single fact you can get with one search + fetch.
