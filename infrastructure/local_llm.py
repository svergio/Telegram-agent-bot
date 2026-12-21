"""Local Qwen on MainW: ChatOpenAI factory, reasoning parse, llama-swap /running rotation."""

from __future__ import annotations

import json
import logging
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

log = logging.getLogger(__name__)

from config import (
    api_base,
    api_key,
    decision_model,
    omlx_request_headers,
    normalize_api_base,
    provider_timeout_sec,
    swap_manage_vram,
    vision_model,
)


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()

THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
THINK_CAPTURE_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)


def build_prompt_cache_key(
    user_id: str | int,
    ui_mode: int,
    *,
    chat_max: bool = False,
    model: str = "",
    prefix: str = "",
) -> str:
    """Stable routing key so OpenAI-compatible hosts reuse the same prefix cache."""
    try:
        from config import prompt_cache_key_prefix

        pfx = (prefix or prompt_cache_key_prefix() or "adamat").strip() or "adamat"
    except Exception:
        pfx = (prefix or "adamat").strip() or "adamat"
    mid = (model or "").strip() or "model"
    lane = "max" if chat_max else "n"
    return f"{pfx}:{int(user_id)}:m{int(ui_mode)}:{lane}:{mid}"


def extract_prompt_cache_stats(resp: Any) -> dict[str, int]:
    """Pull cached/prompt token counts from LangChain AIMessage or raw usage."""
    out = {"cached_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0}
    if resp is None:
        return out
    um = getattr(resp, "usage_metadata", None)
    if isinstance(um, dict):
        try:
            out["prompt_tokens"] = int(um.get("input_tokens") or 0)
        except (TypeError, ValueError):
            pass
        try:
            out["completion_tokens"] = int(um.get("output_tokens") or 0)
        except (TypeError, ValueError):
            pass
        details = um.get("input_token_details") or {}
        if isinstance(details, dict):
            for key in ("cache_read", "cached_tokens"):
                if details.get(key) is not None:
                    try:
                        out["cached_tokens"] = int(details.get(key) or 0)
                        break
                    except (TypeError, ValueError):
                        pass
    rm = getattr(resp, "response_metadata", None) or {}
    if isinstance(rm, dict):
        usage = rm.get("token_usage") or rm.get("usage") or {}
        if isinstance(usage, dict):
            if not out["prompt_tokens"]:
                try:
                    out["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
                except (TypeError, ValueError):
                    pass
            if not out["completion_tokens"]:
                try:
                    out["completion_tokens"] = int(usage.get("completion_tokens") or 0)
                except (TypeError, ValueError):
                    pass
            if not out["cached_tokens"]:
                details = usage.get("prompt_tokens_details") or {}
                if isinstance(details, dict):
                    try:
                        out["cached_tokens"] = int(details.get("cached_tokens") or 0)
                    except (TypeError, ValueError):
                        pass
    return out


def openai_client_kwargs(
    *,
    base_url: str = "",
    api_key_override: str = "",
    thinking: bool = False,
    prompt_cache_key: str = "",
    enable_prompt_cache: bool | None = None,
    **extra: Any,
) -> dict[str, Any]:
    base = (base_url or api_base()).strip()
    key = (api_key_override or api_key() or "").strip()
    kw: dict[str, Any] = {
        "api_key": key,
        "base_url": base,
        "timeout": extra.pop("timeout", None) or provider_timeout_sec(),
    }
    if "ngrok" in base.lower():
        kw["default_headers"] = {"ngrok-skip-browser-warning": "true"}

    try:
        from config import prompt_cache_enabled

        cache_on = (
            bool(enable_prompt_cache)
            if enable_prompt_cache is not None
            else prompt_cache_enabled()
        )
    except Exception:
        cache_on = True if enable_prompt_cache is None else bool(enable_prompt_cache)

    body = extra.pop("extra_body", None)
    if not isinstance(body, dict):
        body = {}
    else:
        body = dict(body)
    tpl = body.get("chat_template_kwargs")
    if not isinstance(tpl, dict):
        tpl = {}
    else:
        tpl = dict(tpl)
    tpl.setdefault("enable_thinking", bool(thinking))
    body["chat_template_kwargs"] = tpl
    if cache_on:
        body.setdefault("cache_prompt", True)
    kw["extra_body"] = body

    cache_key = (prompt_cache_key or "").strip() or str(extra.pop("prompt_cache_key", "") or "").strip()
    if cache_on and cache_key:
        # LangChain moves unknown OpenAI fields into model_kwargs → request body.
        mk = extra.pop("model_kwargs", None)
        if not isinstance(mk, dict):
            mk = {}
        else:
            mk = dict(mk)
        mk["prompt_cache_key"] = cache_key
        kw["model_kwargs"] = mk

    kw.update(extra)
    return kw


def make_chat_openai(
    model: str,
    *,
    thinking: bool = False,
    prompt_cache_key: str = "",
    enable_prompt_cache: bool | None = None,
    **extra: Any,
) -> Any:
    from langchain_openai import ChatOpenAI

    # Single long attempt: cold-start prefill (~100 tok/s) must not stack 2x180s retries.
    extra.setdefault("max_retries", 0)
    if "timeout" not in extra:
        try:
            extra["timeout"] = max(120, int(provider_timeout_sec()))
        except Exception:
            extra["timeout"] = 300
    return ChatOpenAI(
        model=model.strip(),
        **openai_client_kwargs(
            thinking=thinking,
            prompt_cache_key=prompt_cache_key,
            enable_prompt_cache=enable_prompt_cache,
            **extra,
        ),
    )


def extract_reasoning_text(resp: Any) -> str:
    ak = getattr(resp, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning"):
        v = ak.get(key)
        if v and str(v).strip():
            return str(v).strip()
    rm = getattr(resp, "response_metadata", None) or {}
    body = rm.get("body") if isinstance(rm.get("body"), dict) else {}
    msg = (body.get("choices") or [{}])[0].get("message") or {}
    for key in ("reasoning_content", "reasoning"):
        v = msg.get(key)
        if v and str(v).strip():
            return str(v).strip()
    raw = (
        resp.content
        if isinstance(getattr(resp, "content", None), str)
        else str(getattr(resp, "content", "") or "")
    )
    parts = [m.group(1).strip() for m in THINK_CAPTURE_RE.finditer(raw) if m.group(1).strip()]
    if parts:
        return "\n\n".join(parts)
    return ""


def finish_reason_of(resp: Any) -> str:
    rm = getattr(resp, "response_metadata", None) or {}
    for key in ("finish_reason", "stop_reason"):
        v = rm.get(key)
        if v:
            return str(v).strip().lower()
    body = rm.get("body") if isinstance(rm.get("body"), dict) else {}
    choice = (body.get("choices") or [{}])[0]
    for key in ("finish_reason", "stop_reason"):
        v = choice.get(key)
        if v:
            return str(v).strip().lower()
    return ""


def extract_message_text(resp: Any) -> str:
    raw = (
        resp.content
        if isinstance(getattr(resp, "content", None), str)
        else str(getattr(resp, "content", "") or "")
    )
    raw = THINK_TAG_RE.sub("", raw).strip()
    if raw:
        return raw
    ak = getattr(resp, "additional_kwargs", None) or {}
    for key in ("reasoning_content", "reasoning"):
        v = ak.get(key)
        if v and str(v).strip():
            return str(v).strip()
    rm = getattr(resp, "response_metadata", None) or {}
    body = rm.get("body") if isinstance(rm.get("body"), dict) else {}
    msg = (body.get("choices") or [{}])[0].get("message") or {}
    for key in ("content", "reasoning_content", "reasoning"):
        v = msg.get(key)
        if v and str(v).strip():
            return THINK_TAG_RE.sub("", str(v)).strip()
    return raw


def _api_root(base_url: str = "") -> str:
    v1 = normalize_api_base(base_url or api_base()).rstrip("/")
    if v1.endswith("/v1"):
        return v1[:-3]
    return v1


def _get_on_root(
    path: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    root = _api_root(base_url)
    if not root:
        return {"ok": False, "error": "empty base_url"}
    url = f"{root.rstrip('/')}{path}"
    headers = omlx_request_headers(url, api_key_override=api_key_override)
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if _body_looks_like_ngrok_offline(raw):
                return {"ok": False, "error": "ngrok_offline", "body": raw[:200]}
            data = json.loads(raw) if raw.strip() else {}
            return {"ok": True, "data": data}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        if _body_looks_like_ngrok_offline(body):
            return {"ok": False, "error": "ngrok_offline", "body": body}
        return {"ok": False, "error": f"HTTP {exc.code}", "body": body}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def _body_looks_like_ngrok_offline(body: str) -> bool:
    low = (body or "").lower()
    return "err_ngrok_3200" in low or ("ngrok" in low and "offline" in low) or "ngrok-error-code" in low


def _post_on_base(
    path: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
    timeout: float = 45.0,
) -> dict[str, Any]:
    base = normalize_api_base(base_url or api_base())
    if not base:
        return {"ok": False, "error": "empty base_url"}
    url = f"{base.rstrip('/')}{path}"
    headers = dict(omlx_request_headers(base, api_key_override=api_key_override))
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {"ok": True}
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return {"ok": True, "raw": raw[:200]}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        return {"ok": False, "error": f"HTTP {exc.code}", "body": body}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def fetch_running_models(
    *,
    base_url: str = "",
    api_key_override: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    out = _get_on_root(
        "/running",
        base_url=base_url,
        api_key_override=api_key_override,
        timeout=timeout,
    )
    if not out.get("ok"):
        return {**out, "models": [], "ready": [], "ids": []}
    data = out.get("data")
    try:
        from infrastructure.llm_resilience import note_running
    except Exception:
        note_running = None
    models: list[dict[str, Any]] = []
    if isinstance(data, dict):
        if isinstance(data.get("running"), list):
            models = [m for m in data["running"] if isinstance(m, dict)]
        elif isinstance(data.get("models"), list):
            models = [m for m in data["models"] if isinstance(m, dict)]
        else:
            for k, v in data.items():
                if isinstance(v, dict) and ("state" in v or "status" in v or "model" in v):
                    models.append({"id": v.get("id") or v.get("model") or k, **v})
                elif k not in ("ok",) and isinstance(v, str):
                    models.append({"id": k, "state": v})
    elif isinstance(data, list):
        models = [m for m in data if isinstance(m, dict)]

    ids: list[str] = []
    ready: list[str] = []
    for m in models:
        mid = str(m.get("id") or m.get("model") or m.get("name") or "").strip()
        if not mid:
            continue
        ids.append(mid)
        state = str(m.get("state") or m.get("status") or m.get("State") or "").strip().lower()
        if state in ("", "ready", "running", "loaded", "active", "ok"):
            ready.append(mid)
    if note_running is not None:
        note_running(ready)
    return {"ok": True, "models": models, "ids": ids, "ready": ready, "raw": data}


def model_id_matches(candidate: str, target: str) -> bool:
    a = (candidate or "").strip().lower()
    b = (target or "").strip().lower()
    if not a or not b:
        return False
    return a == b or a in b or b in a


def model_is_ready(
    model_id: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
) -> bool:
    snap = fetch_running_models(base_url=base_url, api_key_override=api_key_override, timeout=4.0)
    if not snap.get("ok"):
        return False
    for rid in snap.get("ready") or []:
        if model_id_matches(str(rid), model_id):
            return True
    return False


def swap_unload_model(
    model_id: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
    timeout: float = 45.0,
) -> dict[str, Any]:
    mid = (model_id or "").strip()
    if not mid:
        return {"ok": False, "error": "model_id required"}
    return _post_on_base(
        f"/models/{urllib.parse.quote(mid, safe='')}/unload",
        base_url=base_url,
        api_key_override=api_key_override,
        timeout=timeout,
    )


def _warmup_chat_completion(
    model_id: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Hit chat/completions so llama-swap actually loads the target (unload alone is not enough)."""
    base = normalize_api_base(base_url or api_base()).rstrip("/")
    if not base:
        return {"ok": False, "error": "empty base_url"}
    url = f"{base}/chat/completions"
    body = json.dumps(
        {
            "model": model_id,
            "messages": [{"role": "user", "content": "."}],
            "max_tokens": 1,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    headers = dict(omlx_request_headers(base, api_key_override=api_key_override))
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            _ = resp.read(512)
        return {"ok": True, "elapsed_sec": round(time.monotonic() - t0, 2)}
    except Exception as exc:  # noqa: BLE001
        try:
            from infrastructure.llm_resilience import classify_error

            retryable = classify_error(exc) in ("transport", "retryable_status")
        except Exception:
            retryable = False
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "retryable": retryable,
            "elapsed_sec": round(time.monotonic() - t0, 2),
        }


def prepare_swap_for_model(
    target_model: str,
    *,
    base_url: str = "",
    api_key_override: str = "",
    unload_other_ready: bool | None = None,
    wait_ready_sec: float = 0.0,
) -> dict[str, Any]:
    """Ensure llama-swap VRAM favors target_model (unload other ready weights when configured)."""
    target = (target_model or "").strip()
    if not target:
        return {"ok": False, "error": "target_model required"}
    manage = swap_manage_vram() if unload_other_ready is None else bool(unload_other_ready)
    snap = fetch_running_models(base_url=base_url, api_key_override=api_key_override)
    ready = [str(x) for x in (snap.get("ready") or [])]
    if any(model_id_matches(r, target) for r in ready):
        return {"ok": True, "already_ready": target, "ready": ready}
    unloaded: list[str] = []
    errors: list[str] = []
    if manage:
        for rid in ready:
            if model_id_matches(rid, target):
                continue
            out = swap_unload_model(
                rid,
                base_url=base_url,
                api_key_override=api_key_override,
            )
            if out.get("ok") is not False and "error" not in out:
                unloaded.append(rid)
            elif out.get("error"):
                errors.append(f"{rid}:{out.get('error')}")
    result: dict[str, Any] = {
        "ok": True,
        "target": target,
        "unloaded": unloaded,
        "errors": errors,
        "ready_before": ready,
    }
    wait = float(wait_ready_sec or 0.0)
    if wait <= 0:
        return result
    from infrastructure import llm_resilience as lr

    t0 = time.monotonic()
    budget = lr.adaptive_swap_wait(target, wait)
    soft_deadline = t0 + budget
    hard_deadline = t0 + max(wait, budget)
    result["wait_budget_sec"] = budget
    policy = lr.RetryPolicy.from_env()
    attempt = 0
    # Warmup blocks until llama-swap finishes loading, so it gets the full hard deadline: never cut a cold load short.
    while True:
        warm = _warmup_chat_completion(
            target,
            base_url=base_url,
            api_key_override=api_key_override,
            timeout=max(30.0, hard_deadline - time.monotonic()),
        )
        if warm.get("ok") or not warm.get("retryable") or attempt >= policy.max_retries:
            break
        delay = policy.delay(attempt)
        attempt += 1
        if time.monotonic() + delay >= soft_deadline:
            break
        time.sleep(delay)
    result["warmup"] = warm
    while True:
        snap = fetch_running_models(base_url=base_url, api_key_override=api_key_override, timeout=4.0)
        if any(model_id_matches(str(r), target) for r in snap.get("ready") or []):
            took = time.monotonic() - t0
            lr.get_tracker().observe(target, swap_sec=took)
            result["ready_after"] = True
            result["swap_sec"] = round(took, 2)
            return result
        loading = any(model_id_matches(str(i), target) for i in snap.get("ids") or [])
        deadline = hard_deadline if loading else soft_deadline
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(0.5, deadline - now))
    result["ready_after"] = False
    result["ok"] = bool(warm.get("ok"))
    if not result["ok"]:
        result["error"] = warm.get("error") or "timeout waiting for model ready"
        log.warning("swap wait_ready failed target=%s warm=%s", target, warm)
    return result


def prepare_vlm_swap(**kwargs: Any) -> dict[str, Any]:
    return prepare_swap_for_model(vision_model(), **kwargs)


def prepare_decision_swap(**kwargs: Any) -> dict[str, Any]:
    return prepare_swap_for_model(decision_model(), **kwargs)


def prepare_jev_swap(**kwargs: Any) -> dict[str, Any]:
    try:
        from config import jev_model
    except Exception:
        return prepare_swap_for_model("openjev-2", **kwargs)
    return prepare_swap_for_model(jev_model(), **kwargs)


def _notification_prompt(
    reminder_message: str,
    trigger_at: str,
    stage: str,
    user_name: str,
    now: Any,
    *,
    kind: str = "reminder",
) -> str:
    from datetime import datetime

    now_s = now.isoformat() if isinstance(now, datetime) else str(now)
    if kind == "timer":
        return (
            f"Current time: {now_s}\n"
            f"Напиши одно короткое уведомление на русском, что таймер сработал.\n"
            f"Дело: {reminder_message}\n"
            f"Верни только текст, без кавычек и JSON."
        )
    stage_desc = {
        "5min_before": "мягко напомнить, что скоро время",
        "at_time": "строго: время пришло, пора делать",
        "5min_after": "агрессивно стыдить: уже опоздал на 5 минут, проебал",
        "10min_after": "ещё жёстче: +10 минут игнора, хватит тянуть",
    }
    tone = stage_desc.get(stage, "напомнить")
    name_part = f" Обращайся по имени: {user_name}." if user_name else ""
    return (
        f"Current time: {now_s}\n"
        "Напиши одно короткое сообщение-напоминание на русском.\n"
        f"Дело: {reminder_message}\n"
        f"Время срабатывания: {trigger_at}\n"
        f"Тон: {tone}.{name_part}\n"
        "Верни только текст сообщения, без кавычек и без JSON."
    )


def reminder_notification_message(
    client: Any,
    reminder_message: str,
    trigger_at: str,
    stage: str,
    now: Any,
    user_name: str = "",
    *,
    kind: str = "reminder",
) -> tuple[str, str]:
    """Generate stage-aware reminder text via local MainW Qwen (or injected client)."""
    if client is None:
        return "", ""
    prompt = _notification_prompt(
        reminder_message,
        trigger_at,
        stage,
        user_name or "",
        now,
        kind=kind,
    )
    text = ""
    reasoning = ""
    try:
        if hasattr(client, "invoke"):
            resp = client.invoke([{"role": "user", "content": prompt}])
            text = extract_message_text(resp)
            reasoning = extract_reasoning_text(resp)
        elif hasattr(client, "chat"):
            r = client.chat.completions.create(
                model=decision_model(),
                messages=[{"role": "user", "content": prompt}],
            )
            msg = r.choices[0].message
            text = THINK_TAG_RE.sub("", (msg.content or "").strip()).strip()
            reasoning = (getattr(msg, "reasoning", None) or "").strip()
        else:
            return "", ""
    except Exception:
        return "", ""
    return (text or "").strip(), (reasoning or "").strip()