# SearXNG query tips (bot)

`web_search` hits the local instance. Tune the **query string**, not CLI flags (bot tool has no `-c`/`-t` yet).

## Query patterns

| Goal | Query idea |
|---|---|
| Docs / error | exact error string + product name |
| News | topic + year or `after:2025` style words |
| Code | `!gh library name` or `site:github.com …` |
| Wiki | `!wp term` |
| RU sources | query in Russian; add `site:.ru` if needed |

## After search

1. Pick 1–3 URLs by title relevance, not snippet hype.
2. `fetch_url` or `scrape_site(..., css_selector="article")`.
3. Cite the URL for each claim.

## Empty / thin results

- Drop bangs; broaden terms; try English↔Russian.
- `image_search` only for pictures, not for articles.
