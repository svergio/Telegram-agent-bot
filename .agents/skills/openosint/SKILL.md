---
name: openosint
description: MAX-only. Passive OSINT on domain/IP/org via openosint_run (local Docker). Cite every finding. Adapted from OpenOSINT/OpenOSINT skills/osint.
license: MIT
---

# OpenOSINT (Telegram MAX)

Source: [OpenOSINT/OpenOSINT skills/osint](https://github.com/OpenOSINT/OpenOSINT/blob/main/skills/osint/SKILL.md) — remapped to bot tools.

You orchestrate real tool output. Never invent results.

## Rules

1. **Passive only.** Use tools from `openosint_list_tools`. Never ask for active scrape/username/email brute unless the user names that tool and you confirm it is allowed.
2. **Authorization.** Only targets the user owns / is authorized to assess. Private individuals → stop and ask purpose. Not for people search.
3. **Cite every finding:** `claim [openosint_run tool_name=… target=…]`. No citation → no finding.
4. **Leads, not proof.** Say "indicates" / "suggests". Empty/error results stay visible; never fill from memory.
5. **Missing key:** name the env var (see `references/keys.md`); do not silently skip or retry.

## Bot tools (not uvx CLI)

```
openosint_list_tools()
openosint_run(tool_name="search_dns", target="example.com")
```

| Intent | tool_name | target |
|---|---|---|
| DNS | `search_dns` | domain |
| WHOIS | `search_whois` | domain |
| RDAP | `search_rdap` | domain |
| IP geo/ASN | `search_ip` | IP |
| Dork URLs | `generate_dorks` | domain/query |
| News | `search_gdelt_geo` | org/place query |
| Footprint | `search_footprint` | domain |
| GitHub | `search_github` | query |
| VT / Shodan / Censys / AbuseIPDB / breach / paste | matching `search_*` | when keyed |

First call `openosint_list_tools` if unsure the container is up.

## Chains

| Target | Chain |
|---|---|
| Domain | `search_dns` → `search_rdap` → `search_whois` → `generate_dorks` → optional `search_gdelt_geo` / `search_footprint` |
| IP | `search_ip` → `search_dns` on hostname if returned |
| Org | Resolve primary domain (ask if unknown) → Domain chain → `search_gdelt_geo` |

Details: `references/workflows.md`.

## Report format (user answer)

1. **Target and scope** — what ran, what was skipped  
2. **Findings** — bullets with citations  
3. **Not checked / needs a key**  
4. **Leads to verify**  

No PASS/Vision-QA tables.
