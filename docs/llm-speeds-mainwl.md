# mainwl LLM speeds (2026-12-21)

Server: mainwl, RTX 3080 10GB, llama-swap (one model in VRAM), text slots `-c 204800 -np 3`.
Client: Mac over tailnet `http://100.116.255.18:9292/v1`, streaming, `enable_thinking=false`, `cache_prompt=false`.
Rates are llama-server `timings` (`prompt_per_second`, `predicted_per_second`); TTFT/swap are wall clock.

| model | cold swap+load, s | warm TTFT (45 tok), s | prefill tok/s (~4.8k prompt) | decode tok/s (short / 4.8k ctx) |
|---|---|---|---|---|
| qwen4-35b-iq2 | 12.0 (from vl-7b, inkling, qwen3-tts: 12.0 / 12.0 / 11.3) | 0.29-0.44 | 1530-1540 | 110 / 83-88 |
| qwen4-35b-uncensored | 10.8-10.9 | 0.51 | 1477-1484 | 106 / 81-86 |
| qwen4-coder | 15.1 | 0.74 | 1099-1104 | 33 / 35 |
| inkling-2-mini | 8.3 | 0.42 | 1431 | 63 / 43-45 |

Long context: qwen4-35b-iq2 at 24151 prompt tokens -> prefill 1917 tok/s, decode 73.8 tok/s, TTFT 12.9 s.

## Contention (another agent running live tests at the same time)

- Swaps by other clients mid-sequence: "warm" requests saw TTFT 9-82 s and `/running` showed no ready model.
- A chat request queued behind `comfy-video` (media job) for >10 min without a response before it was abandoned.
- Cold request after `qwen3-tts`: 11.3 s.

## Endpoints (3 sequential GETs each)

| base | /v1/models, s | /running, s | chat (warm, 16 tok) |
|---|---|---|---|
| http://100.116.255.18:9292 | 0.11-0.21 | 0.10-0.16 | - |
| http://mainwl.tail709056.ts.net:9292 (MagicDNS) | 0.08-0.22 | 0.09-0.19 | 0.36 s |
| https://mainwl.tail709056.ts.net (Funnel) | 0.18-0.26 | 0.20-0.25 | 15.8 s (likely hit a swap) |
| http://10.172.184.24:9292 (bot .env primary) | down: 10 s timeout, then "Host is down" | same | - |
| https://mainwork.tail709056.ts.net (bot .env fallback) | 10 s timeout | 10 s timeout | - |

`/running` requires the Bearer key (401 without it).

## Policy defaults derived

- Baselines in `infrastructure/llm_resilience.py` `BASELINES` use the conservative end (long-context decode, lowest prefill).
- Safety x3 on prefill/overhead (3 slots can share the GPU), x1.5 on decode of `max_tokens` (already worst case).
- Warm floor 60 s, cap 600 s; cold or unknown `/running` state never below legacy `max(120, OMLX_TIMEOUT_SEC)`.
- Swap soft budget `max(30, swap_ewma*3 + 2)` (~38 s for qwen4-35b, ~47 s coder); hard cap stays the caller's `wait_ready_sec` while llama-swap reports the model loading.
- Connect timeout 10 s: dead primary detected in 10 s instead of 300 s.
