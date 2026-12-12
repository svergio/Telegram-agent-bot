from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from config import (
    api_base,
    api_key,
    chat_model,
    image_model_anime,
    image_model_qwen,
    image_timeout_sec,
    omlx_request_headers,
)
from infrastructure.local_llm import prepare_swap_for_model
from infrastructure.tools_external import _save_b64_image
from domain.access import get_access_policy
from infrastructure.vlm_client import describe_image

_DEFAULT_INSPECT_PROMPT = (
    "Describe this generated image for QA. Short bullets: "
    "subject count/gender, adult vs young look, pose/act, props (phone/leash/etc), "
    "setting, rating feel, any signature/watermark/text/logo on the image, "
    "obvious anatomy issues. Max 8 bullets. Russian OK."
)

try:
    from langchain_core.tools import tool
except ImportError:

    def tool(func):  # type: ignore[misc]
        func.name = func.__name__
        func.description = (func.__doc__ or "").strip()

        def invoke(args: dict | None = None, config=None):
            args = args or {}
            return func(**args)

        func.invoke = invoke
        return func

log = logging.getLogger(__name__)

_UNDERAGE_RE = re.compile(
    r"(?i)\b("
    r"loli|shota|lolicon|shotacon|underage|under.?age|child|children|kid|kids|"
    r"toddler|infant|baby|pedophil|paedophil|"
    r"age[_\s-]?(?:1[0-7]|[1-9])\b|"
    r"(?:1[0-7]|[1-9])\s*(?:yo|years?\s*old)"
    r")\b"
)


def anime_prompt_blocked(prompt: str) -> str | None:
    text = (prompt or "").strip()
    if not text:
        return "empty prompt"
    if _UNDERAGE_RE.search(text):
        return "refused: underage / minor tags are not allowed"
    return None


def _images_url() -> str:
    base = api_base().rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/images/generations"
    return f"{base}/v1/images/generations"


_DEFAULT_ANIME_NEGATIVE = (
    "bad quality, worst quality, worst detail, sketch, censor, "
    "loli, shota, child, underage, bad anatomy, bad hands, extra digits, "
    "signature, watermark, text, artist name, username, twitter username, "
    "logo, patreon, web address, english text, russian text, speech bubble, "
    "comic, 4koma, faux traditional media"
)

_PROMPT_STRIP_RE = re.compile(
    r"(?i)\b("
    r"signature|watermark|artist\s*name|username|twitter\s*username|"
    r"patreon|logo|web\s*address|copyright|commissioner\s*name"
    r")\b"
)


def sanitize_anime_prompt(prompt: str) -> str:
    """Drop signature/watermark-ish tags from the positive prompt."""
    parts = [p.strip() for p in (prompt or "").split(",")]
    kept: list[str] = []
    for part in parts:
        if not part:
            continue
        if _PROMPT_STRIP_RE.search(part) and "." not in part:
            continue
        # keep scene sentences (contain spaces + period) even if they mention text
        kept.append(part)
    return ", ".join(kept).strip()


def _prompt_for_agent(prompt: str) -> str:
    return re.sub(
        r"<sd_cpp_extra_args\b[^>]*>.*?</sd_cpp_extra_args\s*>",
        "",
        prompt or "",
        flags=re.DOTALL | re.IGNORECASE,
    ).strip()


def _path_inside(root: Path, candidate: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _inspect_allowed_roots(user_id: int) -> list[Path]:
    roots: list[Path] = []
    try:
        from infrastructure.tools_external import _MEDIA_TEMP_DIR

        roots.append(_MEDIA_TEMP_DIR)
    except Exception:
        pass
    try:
        from config import media_dir

        roots.append(media_dir())
    except Exception:
        pass
    if user_id > 0:
        try:
            from infrastructure.tools_workspace import workspace_root

            roots.append(workspace_root(user_id))
        except Exception:
            pass
    return roots


def _describe_saved_image(
    path: str,
    *,
    chat_max: bool,
    question: str = "",
    user_id: int = 0,
) -> dict[str, Any]:
    """Chat/decision model with mmproj looks at the file; keeps chat in VRAM (no VL rotate)."""
    data: bytes | None = None
    source_name = path
    uid = int(user_id or 0)
    if (path or "").startswith("pg://media/"):
        if uid <= 0:
            return {"ok": False, "error": "pg media requires user_id"}
        try:
            from infrastructure.postgres_db import load_media_blob

            blob = load_media_blob(path, user_id=uid, is_admin=False)
            if not blob:
                return {"ok": False, "error": f"pg media not found: {path}"}
            data = blob["data"]
            source_name = str(blob.get("filename") or path)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"pg media read failed: {exc}"}
    else:
        p = Path(path)
        if p.is_symlink() or not p.is_file():
            return {"ok": False, "error": f"file not found: {path}"}
        allowed = _inspect_allowed_roots(uid)
        if not any(_path_inside(root, p) for root in allowed):
            return {"ok": False, "error": "path outside allowed media roots"}
        try:
            data = p.read_bytes()
        except OSError as exc:
            return {"ok": False, "error": f"read failed: {exc}"}
        source_name = p.name
    if not data or len(data) < 128:
        return {"ok": False, "error": "image file too small / empty"}
    q = (question or "").strip() or _DEFAULT_INSPECT_PROMPT
    model = chat_model(chat_max=bool(chat_max))
    try:
        text = describe_image(
            data,
            q,
            model=model,
            max_tokens=500,
            manage_swap=False,
            source_name=source_name,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("inspect_image failed path=%s: %s", path, exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "path": path}
    return {"ok": True, "path": path, "description": (text or "").strip(), "model": model}


def embed_sd_cpp_negative(prompt: str, negative_prompt: str | None) -> str:
    """Embed exclude/negative tags for sdcpp OpenAI images API via sd_cpp_extra_args."""
    text = (prompt or "").strip()
    neg = (negative_prompt or "").strip()
    if not neg:
        return text
    # Strip any prior extra_args block so we do not nest.
    text = re.sub(
        r"<sd_cpp_extra_args\b[^>]*>.*?</sd_cpp_extra_args\s*>",
        "",
        text,
        flags=re.DOTALL | re.IGNORECASE,
    ).strip()
    payload = json.dumps({"negative_prompt": neg}, ensure_ascii=False)
    return f"{text}<sd_cpp_extra_args>{payload}</sd_cpp_extra_args>"


def generate_image_via_swap(
    *,
    model: str,
    prompt: str,
    size: str,
    chat_max: bool = False,
    negative_prompt: str | None = None,
    user_request: str = "",
    user_id: int = 0,
) -> dict[str, Any]:
    mid = (model or "").strip()
    text = (prompt or "").strip()
    if not mid or not text:
        return {"ok": False, "error": "model and prompt required"}
    engine = "anime" if "wai" in mid.lower() or "illustrious" in mid.lower() else "qwen-image"
    jev_prompt: dict[str, Any] | None = None
    try:
        from infrastructure.jev_gates import jev_image_prompt_audit

        jev_prompt = jev_image_prompt_audit(
            user_request or text,
            text,
            engine=engine,
            negative_prompt=negative_prompt or "",
        )
        if isinstance(jev_prompt, dict) and jev_prompt.get("safety_ok") is False:
            return {"ok": False, "error": "refused: jev safety gate", "jev_prompt": jev_prompt}
        if isinstance(jev_prompt, dict) and jev_prompt.get("missing_detail") == "style_quality_tags":
            if "masterpiece" not in text.lower() and engine == "anime":
                text = f"{text}, masterpiece, best quality, absurdres"
            elif engine != "anime" and "high quality" not in text.lower():
                text = f"{text}, high quality, detailed"
    except Exception:
        jev_prompt = None
    text = embed_sd_cpp_negative(text, negative_prompt)

    t0 = time.monotonic()
    swap_in = prepare_swap_for_model(mid)
    url = _images_url()
    body = json.dumps(
        {"model": mid, "prompt": text, "size": size, "n": 1},
        ensure_ascii=False,
    ).encode("utf-8")
    headers = dict(omlx_request_headers(api_base(), api_key_override=api_key()))
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    timeout = float(image_timeout_sec())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            payload = json.loads(raw.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(2000).decode("utf-8", errors="replace")
        except Exception:
            pass
        chat_back = prepare_swap_for_model(
            chat_model(chat_max=chat_max),
            wait_ready_sec=180.0,
        )
        return {
            "ok": False,
            "error": f"HTTP {exc.code}: {err_body[:500]}",
            "swap_in": swap_in,
            "swap_out": chat_back,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:  # noqa: BLE001
        chat_back = prepare_swap_for_model(
            chat_model(chat_max=chat_max),
            wait_ready_sec=180.0,
        )
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "swap_in": swap_in,
            "swap_out": chat_back,
            "elapsed_ms": int((time.monotonic() - t0) * 1000),
        }

    data = payload.get("data") if isinstance(payload, dict) else None
    b64 = ""
    if isinstance(data, list) and data:
        first = data[0] if isinstance(data[0], dict) else {}
        b64 = str(first.get("b64_json") or first.get("b64") or "").strip()
    path = _save_b64_image(b64, prefix="img") if b64 else None
    if not path and isinstance(payload, dict):
        # some servers return url; ignore for now
        pass
    chat_back = prepare_swap_for_model(
        chat_model(chat_max=chat_max),
        wait_ready_sec=180.0,
    )
    elapsed = int((time.monotonic() - t0) * 1000)
    if not path:
        return {
            "ok": False,
            "error": "no b64_json in response",
            "swap_in": swap_in,
            "swap_out": chat_back,
            "elapsed_ms": elapsed,
            "raw_keys": list(payload.keys()) if isinstance(payload, dict) else [],
        }
    seen = _describe_saved_image(path, chat_max=chat_max, user_id=int(user_id or 0))
    out: dict[str, Any] = {
        "ok": True,
        "model": mid,
        "prompt": _prompt_for_agent(text),
        "size": size,
        "media_attachments": [path],
        "elapsed_ms": elapsed,
        "swap_in": swap_in,
        "swap_out": chat_back,
        "vision": seen,
    }
    if jev_prompt is not None:
        out["jev_prompt"] = jev_prompt
    if seen.get("ok") and seen.get("description"):
        out["what_i_see"] = seen["description"]
        try:
            from infrastructure.jev_gates import jev_image_qa

            qa = jev_image_qa(
                _prompt_for_agent(text),
                str(seen.get("description") or ""),
                return_model=chat_model(chat_max=chat_max),
            )
            out["jev_qa"] = qa
            if isinstance(qa, dict) and qa.get("action") == "retry_adjusted_prompt":
                out["jev_retry_suggested"] = True
        except Exception:
            pass
    elif seen.get("error"):
        out["vision_error"] = seen.get("error")
    return out


def build_image_tools(*, chat_max: bool = False, user_id: int = 0) -> list:
    chat_max_flag = bool(chat_max)
    uid = int(user_id or 0)

    def _quota_block() -> str | None:
        if uid <= 0:
            return None
        gate = get_access_policy().can_run(uid, "images")
        if gate.ok:
            return None
        return gate.message or "Дневной лимит на картинки исчерпан."

    @tool
    def generate_image_qwen(prompt: str, size: str = "1024x1024") -> str:
        """Generate a realistic / general image with Qwen-Image (NL prompt).
        Follow skill sdcpp-qwen-image (+ QWEN_PROMPT_PATTERNS / QWEN_PROMPT_CRAFT; preload or load_skill).
        Photos, ads, products, logos — not Danbooru tags; not anime (use generate_image_anime).
        Returns media path + what_i_see — read it. VRAM swap ~11–21s."""
        blocked = _quota_block()
        if blocked:
            return json.dumps({"ok": False, "error": blocked}, ensure_ascii=False)
        prompt_s = (prompt or "").strip()
        if not prompt_s:
            return json.dumps({"ok": False, "error": "prompt required"}, ensure_ascii=False)
        out = generate_image_via_swap(
            model=image_model_qwen(),
            prompt=prompt_s,
            size=(size or "1024x1024").strip() or "1024x1024",
            chat_max=chat_max_flag,
            user_id=uid,
        )
        if uid > 0 and isinstance(out, dict) and out.get("ok"):
            get_access_policy().consume(uid, "images")
        return json.dumps(out, ensure_ascii=False)

    @tool
    def inspect_image(path: str, question: str = "") -> str:
        """Look at a local generated image file (media path from generate_image_*).
        Use when the user asks what is wrong / to verify pose, props, signatures.
        question: optional focus; default is a short QA checklist."""
        return json.dumps(
            _describe_saved_image(
                (path or "").strip(),
                chat_max=chat_max_flag,
                question=question,
                user_id=uid,
            ),
            ensure_ascii=False,
        )

    tools = [generate_image_qwen, inspect_image]
    if not chat_max_flag:
        return tools

    @tool
    def generate_image_anime(
        prompt: str,
        size: str = "832x1216",
        negative_prompt: str = "",
    ) -> str:
        """Generate anime / NSFW with WAI-Illustrious.
        Follow skill sdcpp-anime-wai (+ DANBOORU_* refs): load_skill before first use if not loaded.
        prompt: Danbooru tags + short EN scene sentence; negative_prompt short excludes.
        ≤2 search_danbooru_tags then call this — never end on tag list alone. Read what_i_see.
        Adults only. Native tool call only (no XML). VRAM swap ~17–24s."""
        clean = sanitize_anime_prompt(prompt)
        blocked = anime_prompt_blocked(clean)
        if blocked:
            return json.dumps({"ok": False, "error": blocked}, ensure_ascii=False)
        quota_msg = _quota_block()
        if quota_msg:
            return json.dumps({"ok": False, "error": quota_msg}, ensure_ascii=False)
        neg = (negative_prompt or "").strip() or _DEFAULT_ANIME_NEGATIVE
        if "signature" not in neg.lower():
            neg = f"{neg}, signature, watermark, text, artist name, username"
        out = generate_image_via_swap(
            model=image_model_anime(),
            prompt=clean,
            size=(size or "832x1216").strip() or "832x1216",
            chat_max=chat_max_flag,
            negative_prompt=neg,
            user_id=uid,
        )
        if uid > 0 and isinstance(out, dict) and out.get("ok"):
            get_access_policy().consume(uid, "images")
        return json.dumps(out, ensure_ascii=False)

    tools.append(generate_image_anime)
    return tools
