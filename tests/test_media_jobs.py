from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from unittest.mock import patch

import pytest

from infrastructure import media_jobs
from infrastructure.tools_image import build_image_tools

PRIMARY = "https://funnel.test/v1/jobs"
FALLBACK = "http://tailnet.test:8790/v1/jobs"


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, *_a):
        return self._body


def _http_error(url: str, code: int, body: bytes = b"{}") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(body))


class FakeServer:
    def __init__(self, *, primary_error=None, jobs=None, files=None, submit_code=202):
        self.primary_error = primary_error
        self.jobs = list(jobs or [])
        self.files = dict(files or {})
        self.submit_code = submit_code
        self.calls: list[tuple[str, str, dict | None]] = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        method = req.get_method()
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        self.calls.append((method, url, body))
        assert req.get_header("Authorization") == "Bearer sk-test"
        if url.startswith(PRIMARY):
            if isinstance(self.primary_error, int):
                raise _http_error(url, self.primary_error)
            if self.primary_error is not None:
                raise self.primary_error
        if method == "POST":
            if self.submit_code >= 400:
                raise _http_error(url, self.submit_code, b'{"detail":"bad size"}')
            return _Resp(json.dumps({"id": "job1"}).encode())
        if "/files/" in url:
            name = url.rsplit("/", 1)[-1]
            if name not in self.files:
                raise _http_error(url, 404)
            return _Resp(self.files[name])
        state = self.jobs.pop(0) if len(self.jobs) > 1 else self.jobs[0]
        return _Resp(json.dumps(state).encode())


@pytest.fixture(autouse=True)
def media_env(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDIA_JOBS_ENABLED", "1")
    monkeypatch.setenv("MEDIA_JOBS_URL", PRIMARY)
    monkeypatch.setenv("MEDIA_JOBS_URL_FALLBACK", FALLBACK)
    monkeypatch.setenv("MEDIA_JOBS_KEY", "sk-test")
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_FORCE_FILE", "1")
    media_jobs._ACTIVE["base"] = ""
    with (
        patch("infrastructure.media_jobs.prepare_swap_for_model", return_value={"ok": True}) as warm,
        patch("infrastructure.media_jobs.time.sleep", lambda *_a: None),
    ):
        yield warm
    media_jobs._ACTIVE["base"] = ""


def _done_video_job() -> dict:
    return {
        "id": "job1",
        "status": "done",
        "result": {
            "type": "video",
            "files": {
                "image": "/mnt/d/media-jobs/job1/image.png",
                "video": "/mnt/d/media-jobs/job1/video.mp4",
            },
            "urls": {
                "video": "http://127.0.0.1:8790/v1/jobs/job1/files/video.mp4",
                "video_voice": "http://127.0.0.1:8790/v1/jobs/job1/files/video_voice.mp4",
            },
            "texts": {"image_prompt": "masterpiece, 1girl"},
            "timings": {"total": 111.5},
        },
    }


def test_submit_poll_download_rewrites_host_and_remembers_base(media_env):
    server = FakeServer(
        primary_error=404,
        jobs=[
            {"id": "job1", "status": "queued"},
            {"id": "job1", "status": "running"},
            _done_video_job(),
        ],
        files={"video_voice.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64},
    )
    with patch("infrastructure.media_jobs.urllib.request.urlopen", server):
        out = media_jobs.run_media_job(
            "video", "anime", "mature female, dancing", duration=2, voice=True
        )
    assert out["ok"] is True
    assert out["status"] == "done"
    assert out["job_id"] == "job1"
    assert out["file_kind"] == "video_voice"
    path = Path(out["media_attachments"][0])
    assert path.suffix == ".mp4" and path.read_bytes().startswith(b"\x00\x00\x00\x18ftyp")
    posts = [c for c in server.calls if c[0] == "POST"]
    assert [c[1] for c in posts] == [PRIMARY, FALLBACK]
    assert posts[-1][2] == {
        "type": "video",
        "style": "anime",
        "prompt": "mature female, dancing",
        "duration": 2,
        "voice": True,
    }
    downloads = [c[1] for c in server.calls if "/files/" in c[1]]
    assert downloads == [f"{FALLBACK}/job1/files/video_voice.mp4"]
    assert not any("127.0.0.1" in c[1] for c in server.calls)
    assert media_jobs._ACTIVE["base"] == FALLBACK
    assert media_env.called


def test_files_only_result_uses_basename(media_env):
    job = {
        "id": "job1",
        "status": "done",
        "result": {"files": {"image": "/mnt/d/media-jobs/job1/image.png"}},
    }
    server = FakeServer(jobs=[job], files={"image.png": b"\x89PNG" + b"\x00" * 200})
    with patch("infrastructure.media_jobs.urllib.request.urlopen", server):
        out = media_jobs.run_media_job("image", "general", "a cat", size="1024x1024")
    assert out["ok"] is True
    assert out["media_attachments"][0].endswith(".png")
    assert server.calls[-1][1] == f"{PRIMARY}/job1/files/image.png"


def test_blocked_is_neutral_and_never_falls_back(media_env):
    blocked = {
        "id": "job1",
        "status": "blocked",
        "stage": "guard_input",
        "error": {"code": "blocked", "stage": "input", "message": "minors score 0.97"},
    }
    server = FakeServer(jobs=[blocked])
    tools = {t.name: t for t in build_image_tools(chat_max=True, user_id=0)}
    with (
        patch("infrastructure.media_jobs.urllib.request.urlopen", server),
        patch("infrastructure.tools_image.generate_image_via_swap") as direct,
    ):
        out = json.loads(tools["generate_image_anime"].invoke({"prompt": "mature female, 1girl"}))
    assert out["ok"] is False
    assert out["blocked"] is True
    assert out["error"] == media_jobs.BLOCKED_MESSAGE
    assert "minors" not in json.dumps(out, ensure_ascii=False)
    direct.assert_not_called()


def test_network_error_falls_back_to_comfy(media_env):
    calls: list[str] = []

    def _all_down(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.URLError("refused")

    fake = {"ok": True, "media_attachments": ["/tmp/x.png"]}
    tools = {t.name: t for t in build_image_tools(chat_max=True, user_id=0)}
    with (
        patch("infrastructure.media_jobs.urllib.request.urlopen", _all_down),
        patch("infrastructure.tools_image.generate_image_via_swap", return_value=fake) as direct,
    ):
        out = json.loads(tools["generate_image_qwen"].invoke({"prompt": "a red bicycle"}))
        anime = json.loads(tools["generate_image_anime"].invoke({"prompt": "mature female, 1girl"}))
    assert out["ok"] is True and anime["ok"] is True
    models = [c.kwargs["model"] for c in direct.call_args_list]
    assert models == ["comfy-qwen-image", "comfy-sdxl-anime"]
    assert all(c.kwargs["audit"] is False for c in direct.call_args_list)
    assert direct.call_args_list[1].kwargs["negative_prompt"]
    assert calls == [PRIMARY, FALLBACK, PRIMARY, FALLBACK]


def test_disabled_falls_back_without_network(media_env, monkeypatch):
    monkeypatch.setenv("MEDIA_JOBS_ENABLED", "0")
    tools = {t.name: t for t in build_image_tools(chat_max=False, user_id=0)}

    def _boom(*_a, **_k):
        raise AssertionError("no network when disabled")

    with (
        patch("infrastructure.media_jobs.urllib.request.urlopen", _boom),
        patch(
            "infrastructure.tools_image.generate_image_via_swap",
            return_value={"ok": True, "media_attachments": ["/tmp/x.png"]},
        ) as direct,
    ):
        out = json.loads(tools["generate_image_qwen"].invoke({"prompt": "a lamp"}))
    assert out["ok"] is True
    direct.assert_called_once()


def test_client_error_does_not_fall_back(media_env):
    server = FakeServer(submit_code=422)
    tools = {t.name: t for t in build_image_tools(chat_max=False, user_id=0)}
    with (
        patch("infrastructure.media_jobs.urllib.request.urlopen", server),
        patch("infrastructure.tools_image.generate_image_via_swap") as direct,
    ):
        out = json.loads(tools["generate_image_qwen"].invoke({"prompt": "a lamp"}))
    assert out["ok"] is False
    assert "422" in out["error"]
    direct.assert_not_called()


def test_video_tool_payload_voice_and_clamp(media_env, monkeypatch):
    monkeypatch.setenv("BOT_TTS_VOICE", "Vivian")
    tools = {t.name: t for t in build_image_tools(chat_max=True, user_id=0)}
    with patch(
        "infrastructure.tools_image.run_media_job",
        return_value={"ok": True, "media_attachments": ["/tmp/v.mp4"]},
    ) as job:
        tools["generate_video"].invoke(
            {"prompt": "mature female, waving", "duration": 30, "voice_text": "Привет"}
        )
        tools["generate_gif"].invoke({"prompt": "a cat jumping", "style": "general", "duration": 0})
    video_call, gif_call = job.call_args_list
    assert video_call.args[:2] == ("video", "anime")
    assert video_call.kwargs["duration"] == 6
    assert video_call.kwargs["video_size"] == "480x704"
    assert video_call.kwargs["voice"] == {"text": "Привет", "voice": "Vivian", "model": "qwen3-tts"}
    assert gif_call.args[:2] == ("gif", "general")
    assert gif_call.kwargs["duration"] == 1


def test_motion_tools_max_only_and_underage_blocked(media_env):
    normal = {t.name for t in build_image_tools(chat_max=False, user_id=0)}
    assert "generate_gif" not in normal and "generate_video" not in normal
    tools = {t.name: t for t in build_image_tools(chat_max=True, user_id=0)}
    with patch("infrastructure.tools_image.run_media_job") as job:
        out = json.loads(tools["generate_video"].invoke({"prompt": "1girl, loli, dancing"}))
    assert out["ok"] is False
    job.assert_not_called()


def _tts_tool():
    from infrastructure.tools_tts import build_tts_tools

    return build_tts_tools(chat_max=False, user_id=0)[0]


def test_speak_text_ogg_passthrough(media_env, monkeypatch):
    monkeypatch.setenv("BOT_TTS_BASE_URL", "http://tts.test:9292/v1")
    seen: list = []

    def _fake(req, timeout=None):
        seen.append((req.full_url, json.loads(req.data.decode("utf-8"))))
        return _Resp(b"OggS" + b"\x00" * 300)

    with (
        patch("infrastructure.tools_tts.urllib.request.urlopen", _fake),
        patch("infrastructure.tools_tts.to_ogg_opus") as conv,
    ):
        out = json.loads(_tts_tool().invoke({"text": "Привет", "voice": "vivian"}))
    assert out["ok"] is True
    assert out["voice"] == "Vivian"
    assert out["media_attachments"][0].endswith(".ogg")
    url, body = seen[0]
    assert url == "http://tts.test:9292/v1/audio/speech"
    assert body == {"model": "qwen3-tts", "input": "Привет", "voice": "Vivian", "response_format": "opus"}
    conv.assert_not_called()


def test_speak_text_converts_non_ogg(media_env, monkeypatch):
    monkeypatch.setenv("BOT_TTS_BASE_URL", "http://tts.test:9292/v1")
    with (
        patch("infrastructure.tools_tts.urllib.request.urlopen", return_value=_Resp(b"ID3" + b"\x00" * 300)),
        patch("infrastructure.tools_tts.to_ogg_opus", return_value=b"OggS-converted") as conv,
    ):
        out = json.loads(_tts_tool().invoke({"text": "hello", "voice": "unknown"}))
    assert out["ok"] is True
    assert out["voice"] == "Serena"
    conv.assert_called_once()
    assert Path(out["media_attachments"][0]).read_bytes() == b"OggS-converted"


def test_speak_text_http_error(media_env, monkeypatch):
    monkeypatch.setenv("BOT_TTS_BASE_URL", "http://tts.test:9292/v1")

    def _fail(req, timeout=None):
        raise _http_error(req.full_url, 503)

    with patch("infrastructure.tools_tts.urllib.request.urlopen", _fail):
        out = json.loads(_tts_tool().invoke({"text": "hello"}))
    assert out == {"ok": False, "error": "TTS HTTP 503"}
