import io
import json
import os

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("PASSWORD", "test-password")

from unittest.mock import MagicMock, patch

import pytest


def test_openai_client_kwargs_ngrok_header():
    from infrastructure.local_llm import openai_client_kwargs

    kw = openai_client_kwargs(
        base_url="https://foo.ngrok-free.dev/v1",
        api_key_override="mainw",
        thinking=False,
    )
    assert kw["api_key"] == "mainw"
    assert kw["default_headers"]["ngrok-skip-browser-warning"] == "true"
    assert kw["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False


def test_extract_message_text_strips_think_tags():
    from infrastructure.local_llm import extract_message_text, extract_reasoning_text

    resp = MagicMock()
    resp.content = "Hello <think>hidden</think> world"
    resp.additional_kwargs = {}
    resp.response_metadata = {}
    assert extract_message_text(resp) == "Hello  world"
    assert "hidden" in extract_reasoning_text(resp)


def test_fetch_running_models_parses_ready():
    from infrastructure import local_llm

    payload = json.dumps(
        {
            "running": [
                {"id": "qwen25-vl-7b", "state": "ready"},
                {"id": "qwen4-35b-iq2", "state": "loaded"},
            ]
        }
    ).encode()

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self):
            return payload

    with patch.object(local_llm.urllib.request, "urlopen", return_value=FakeResp()):
        snap = local_llm.fetch_running_models(base_url="https://x.ngrok.dev/v1")
    assert snap["ok"] is True
    assert "qwen25-vl-7b" in snap["ready"]
    assert "qwen4-35b-iq2" in snap["ready"]


def test_prepare_swap_unloads_other_models():
    from infrastructure import local_llm

    with patch.object(
        local_llm,
        "fetch_running_models",
        return_value={"ok": True, "ready": ["qwen4-35b-iq2"], "ids": ["qwen4-35b-iq2"]},
    ), patch.object(
        local_llm,
        "swap_unload_model",
        return_value={"ok": True},
    ) as unload:
        out = local_llm.prepare_swap_for_model(
            "qwen25-vl-7b",
            base_url="http://127.0.0.1:8000/v1",
            unload_other_ready=True,
        )
    assert out["ok"] is True
    unload.assert_called_once_with(
        "qwen4-35b-iq2",
        base_url="http://127.0.0.1:8000/v1",
        api_key_override="",
    )


def test_vlm_payload_disables_thinking_and_resizes():
    from infrastructure.vlm_client import build_vision_chat_payload, resize_jpeg_bytes

    try:
        from PIL import Image
    except ImportError:
        pytest.skip("Pillow not installed")

    buf = io.BytesIO()
    Image.new("RGB", (2000, 1000), color=(10, 20, 30)).save(buf, format="PNG")
    raw = buf.getvalue()
    jpeg = resize_jpeg_bytes(raw, max_edge=1280, quality=70)
    assert jpeg[:3] == b"\xff\xd8\xff"
    assert len(jpeg) < len(raw)

    payload = build_vision_chat_payload(
        "Что на картинке?",
        raw,
        model="qwen25-vl-7b",
        thinking=False,
    )
    assert payload["model"] == "qwen25-vl-7b"
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    user_content = payload["messages"][1]["content"]
    image_url = next(b for b in user_content if b["type"] == "image_url")["image_url"]["url"]
    assert image_url.startswith("data:image/jpeg;base64,")


def test_multipart_stt_includes_prompt_and_model():
    from infrastructure.gigaam_transcription import build_multipart_stt_body

    body, boundary = build_multipart_stt_body(
        b"abc",
        "voice.ogg",
        model="v2_rnnt",
        language="ru",
        prompt="напомни позвонить",
    )
    text = body.decode("utf-8", errors="replace")
    assert "v2_rnnt" in text
    assert "напомни позвонить" in text
    assert boundary in text
    assert "voice.ogg" in text


def test_transcribe_short_audio_returns_empty():
    from infrastructure.gigaam_transcription import transcribe

    assert transcribe(b"tiny") == ""


def test_transcribe_http_backend(monkeypatch):
    from infrastructure import gigaam_transcription

    monkeypatch.setattr(gigaam_transcription, "audio_backend", lambda: "openai")

    calls: list[str] = []

    def fake_http(path, *, model, language, prompt):
        calls.append(prompt)
        return "привет мир"

    monkeypatch.setattr(gigaam_transcription, "_stt_http_once", fake_http)

    with patch.object(gigaam_transcription.os, "unlink", MagicMock()):
        out = gigaam_transcription.transcribe(
            b"x" * 2000,
            prompt="словарь подсказок",
            model="v2_rnnt",
        )
    assert out == "привет мир"
    assert calls == ["словарь подсказок"]


def test_gigaam_model_id_maps_v4_to_v2():
    from infrastructure.gigaam_transcription import _gigaam_model_id

    assert _gigaam_model_id("v4_rnnt") == "v2_rnnt"
    assert _gigaam_model_id("gigaam-v4") == "v2_rnnt"
    assert _gigaam_model_id("v2_rnnt") == "v2_rnnt"