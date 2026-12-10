"""MainW vision via decision Qwen (multimodal): JPEG resize + chat/completions."""

from __future__ import annotations

import base64
import io
import json
import logging
import mimetypes
import ssl
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from config import (
    VLM_JPEG_QUALITY,
    VLM_MAX_EDGE,
    decision_model,
    vision_api_base,
    vision_api_key,
    vision_model,
)
from infrastructure.local_llm import prepare_decision_swap, prepare_vlm_swap


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def resize_jpeg_bytes(
    data: bytes,
    *,
    max_edge: int = VLM_MAX_EDGE,
    quality: int = VLM_JPEG_QUALITY,
    source_name: str = "image",
) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGB")
            w, h = im.size
            edge = max(w, h)
            if edge > max_edge:
                scale = max_edge / float(edge)
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=quality, optimize=True)
            return buf.getvalue()
    except Exception:
        pass
    path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".img", delete=False) as tmp:
            tmp.write(data)
            path = Path(tmp.name)
        with tempfile.TemporaryDirectory(prefix="vlm-resize-") as td:
            out = Path(td) / "out.jpg"
            cmd = [
                "sips",
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                str(max(30, min(quality, 90))),
                "--resampleHeightWidthMax",
                str(max_edge),
                str(path),
                "--out",
                str(out),
            ]
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
            out_data = out.read_bytes()
            if out_data:
                return out_data
    except Exception as exc:
        logging.warning("vlm resize fallback failed %s: %s", source_name, exc)
    finally:
        if path and path.exists():
            try:
                path.unlink()
            except OSError:
                pass
    if len(data) > 900_000:
        raise RuntimeError(f"image too large without Pillow resize: {len(data)} bytes")
    return data


def image_to_data_url(
    data: bytes,
    *,
    max_edge: int = VLM_MAX_EDGE,
    quality: int = VLM_JPEG_QUALITY,
    source_name: str = "image",
) -> str:
    raw = resize_jpeg_bytes(data, max_edge=max_edge, quality=quality, source_name=source_name)
    mime = "image/jpeg" if raw[:3] == b"\xff\xd8\xff" else (mimetypes.guess_type(source_name)[0] or "image/jpeg")
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


def build_vision_chat_payload(
    prompt: str,
    image_data: bytes,
    *,
    model: str | None = None,
    max_tokens: int = 600,
    thinking: bool = False,
    source_name: str = "image",
) -> dict[str, Any]:
    chosen = (model or vision_model() or decision_model()).strip()
    payload: dict[str, Any] = {
        "model": chosen,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "system",
                "content": "Отвечай точно по содержимому изображения. Без воды.",
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": image_to_data_url(image_data, source_name=source_name)},
                    },
                ],
            },
        ],
    }
    if not thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    return payload


def vision_request_headers() -> dict[str, str]:
    base = vision_api_base()
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {vision_api_key()}",
    }
    if "ngrok" in base.lower():
        headers["ngrok-skip-browser-warning"] = "true"
    return headers


def _parse_vision_content(data: dict[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"vlm empty choices: {data!r}"[:500])
    msg = choices[0].get("message") or {}
    content = msg.get("content")
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
            elif isinstance(block, str):
                parts.append(block)
        text = "".join(parts).strip()
        if text:
            return text
    text = str(content or "").strip()
    if text:
        return text
    return str(msg.get("reasoning_content") or msg.get("reasoning") or "").strip()


def _post_vision(payload: dict[str, Any], *, timeout: float = 180) -> str:
    url = f"{vision_api_base().rstrip('/')}/chat/completions"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=vision_request_headers(), method="POST")
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    return _parse_vision_content(data)


def describe_image(
    image_data: bytes,
    prompt: str,
    *,
    model: str | None = None,
    max_tokens: int = 600,
    manage_swap: bool = False,
    source_name: str = "photo.jpg",
) -> str:
    # Qwen4 already sees images — no rotate to a separate VL model.
    if manage_swap:
        prepare_vlm_swap()
    payload = build_vision_chat_payload(
        prompt,
        image_data,
        model=model or decision_model(),
        max_tokens=max_tokens,
        thinking=False,
        source_name=source_name,
    )
    return _post_vision(payload, timeout=180)


def describe_video_frames(
    frames: list[bytes] | list[tuple[float, bytes]],
    prompt: str,
    *,
    model: str | None = None,
    max_tokens: int = 1200,
    manage_swap: bool = True,
) -> str:
    if not frames:
        return ""
    timed: list[tuple[float, bytes]] = []
    for item in frames[:12]:
        if isinstance(item, tuple) and len(item) == 2:
            timed.append((float(item[0]), item[1]))
        else:
            timed.append((float(len(timed)), item))  # type: ignore[arg-type]
    chosen = (model or vision_model() or "qwen25-vl-7b").strip()
    if manage_swap:
        prepare_vlm_swap()
    stamps = ", ".join(f"t={int(t) if t == int(t) else t}s" for t, _ in timed)
    content: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": (
                f"{prompt}\n\n"
                f"Кадры сняты примерно 1 раз в секунду: {stamps}.\n"
                "Ответь СТРОГО списком строк вида:\n"
                "t=0s: ...\n"
                "t=1s: ...\n"
                "На каждую секунду — что видно, жесты рук/лица, движение камеры, "
                "дословный текст с экрана. Не схлопывай в одно общее описание. "
                "Не выдумывай речь."
            ),
        }
    ]
    for t, frame in timed:
        label = f"t={int(t) if t == int(t) else t}s"
        content.append({"type": "text", "text": f"Кадр {label}:"})
        content.append(
            {
                "type": "image_url",
                "image_url": {
                    "url": image_to_data_url(frame, source_name=f"frame_{label}.jpg"),
                },
            }
        )
    payload: dict[str, Any] = {
        "model": chosen,
        "temperature": 0.1,
        "max_tokens": max_tokens,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Ты разбираешь короткое видео по посекундным кадрам. "
                    "Формат ответа только: строки t=Ns: описание. "
                    "Фиксируй жесты, объекты, OCR. Речь не выдумывай."
                ),
            },
            {"role": "user", "content": content},
        ],
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        return _post_vision(payload, timeout=240)
    finally:
        if manage_swap:
            try:
                prepare_decision_swap()
            except Exception:
                logging.warning("prepare_decision_swap after video frames failed", exc_info=True)