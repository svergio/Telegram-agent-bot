# OpenOSINT workflows (bot tools)

Use `openosint_run(tool_name, target)`. Official CLI names (`dns`, `whois`) map to `search_dns`, `search_whois`, etc.

## Domain

1. `search_dns` — A/AAAA/NS/MX/TXT.
2. `search_rdap` then `search_whois` — registry/registrar; if they disagree, report both.
3. `generate_dorks` — search URLs only (not findings).
4. Optional: `search_footprint`, `search_gdelt_geo` (org name), keyed `search_virustotal` / `search_shodan` / `search_censys`.

## IP

`search_ip` → geo/ASN (approximate; often ISP). Then `search_dns` on hostname if any. With keys: AbuseIPDB / VT / Shodan.

## Organization

Confirm primary domain (ask if unknown). Domain chain + `search_gdelt_geo`. News hits are unverified leads.

## Citations

Good: `No SPF TXT found [openosint_run tool_name=search_dns target=example.com]`  
Bad: `Their email security is weak.` (no source)
