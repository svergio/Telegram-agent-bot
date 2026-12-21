from __future__ import annotations

import json
from unittest.mock import patch

from application.mode_orchestrator import build_tools_for_mode, system_prompt_for_mode
from infrastructure import bot_skills
from infrastructure.session_repo import CONTEXT_MODE_4, CONTEXT_MODE_4_MAX, resolve_context_id
from infrastructure.tools_image import anime_prompt_blocked, generate_image_via_swap


def test_resolve_context_max():
    assert resolve_context_id(4, chat_max=False) == CONTEXT_MODE_4
    assert resolve_context_id(4, chat_max=True) == CONTEXT_MODE_4_MAX
    assert resolve_context_id(1, chat_max=True) == "mode_1"


def test_mode4_tools_gating():
    normal = {t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp", chat_max=False)}
    mx = {t.name for t in build_tools_for_mode(4, user_id=1, chat_id=1, backend="/tmp", chat_max=True)}
    assert "generate_image_qwen" in normal
    assert "inspect_image" in normal
    assert "generate_image_anime" not in normal
    assert "list_skills" in normal and "load_skill" in normal
    assert "search_danbooru_tags" not in normal
    assert "generate_image_qwen" in mx and "generate_image_anime" in mx
    assert "inspect_image" in mx
    assert "search_danbooru_tags" in mx
    assert "speak_text" in normal and "speak_text" in mx
    assert "generate_gif" in mx and "generate_video" in mx
    assert "generate_gif" not in normal and "generate_video" not in normal


def test_search_danbooru_tags_scissors_pose():
    out = bot_skills.search_danbooru_tags("ножницы", chat_max=True)
    assert "tribadism" in out
    assert "поза ножниц" in out.lower() or "ножниц" in out.lower()
    hair = bot_skills.search_danbooru_tags("haircut", chat_max=True)
    assert "getting haircut" in hair or "scissors" in hair
    denied = bot_skills.search_danbooru_tags("ножницы", chat_max=False)
    assert "TOOL_ERROR" in denied
    leash = bot_skills.search_danbooru_tags("leash", chat_max=True)
    assert "leash" in leash.lower()
    spank = bot_skills.search_danbooru_tags("spanking", chat_max=True)
    assert "spanking" in spank.lower()
    miss = bot_skills.search_danbooru_tags("pocket watch xyzzy", chat_max=True)
    assert "no glossary hit" in miss.lower()
    assert "scene sentence" in miss.lower() or "generate_image_anime" in miss


def test_embed_sd_cpp_negative():
    from infrastructure.tools_image import embed_sd_cpp_negative, sanitize_anime_prompt

    out = embed_sd_cpp_negative("1girl, mature female", "bad quality, loli")
    assert "1girl, mature female" in out
    assert "<sd_cpp_extra_args>" in out
    assert "negative_prompt" in out
    assert "bad quality" in out
    cleaned = sanitize_anime_prompt(
        "mature female, 1girl, signature, watermark, blue hair, artist name"
    )
    assert "signature" not in cleaned.lower()
    assert "watermark" not in cleaned.lower()
    assert "artist name" not in cleaned.lower()
    assert "blue hair" in cleaned


def test_anime_underage_blocked():
    assert anime_prompt_blocked("1girl, loli, nsfw") is not None
    assert anime_prompt_blocked("1girl, mature female, nsfw") is None


def test_skills_allowlist_isolation():
    names_n = {s["name"] for s in bot_skills.list_skills(chat_max=False)}
    names_m = {s["name"] for s in bot_skills.list_skills(chat_max=True)}
    assert "sdcpp-qwen-image" in names_n
    assert "frontend-design" in names_n
    assert "frontend-design" in names_m
    assert "sdcpp-anime-wai" not in names_n
    assert "sdcpp-anime-wai" in names_m
    try:
        bot_skills.load_skill("sdcpp-anime-wai", chat_max=False)
        assert False, "expected PermissionError"
    except PermissionError:
        pass
    body = bot_skills.load_skill("sdcpp-anime-wai", chat_max=True, max_chars=2000)
    assert "Danbooru" in body or "WAI" in body or "Illustrious" in body


def test_system_prompt_qwen_default_anime_on_demand():
    normal = system_prompt_for_mode(4, chat_max=False)
    mx = system_prompt_for_mode(4, chat_max=True)
    assert "generate_image_qwen" in normal
    assert (
        "generate_image_anime" not in normal
        or "недоступн" in normal.lower()
        or "max-only" in normal.lower()
        or "unavailable" in normal.lower()
    )
    assert "sdcpp-qwen-image" in normal or "QWEN_PROMPT" in normal
    assert "generate_image_qwen" in mx
    assert "generate_image_anime" in mx
    assert "search_danbooru_tags" in mx
    assert "sdcpp-anime-wai" in mx
    # Qwen + coding preloaded; Danbooru sheet is NOT auto-preloaded
    assert "QWEN_PROMPT" in mx or "product advertising" in mx.lower() or "packshot" in mx.lower()
    assert "sandbox-coding" in mx
    assert "jupyter-python" in mx or "jupyter_exec" in mx
    assert "mature female" not in mx  # anime glossary not in PRELOAD_MAX
    assert "tribadism" not in mx
    assert "явн" in mx.lower() or "аниме" in mx.lower()
    assert "<tool_call>" in mx or "native tool" in mx.lower() or "XML" in mx
    assert "Тест" in mx or "PASS" in mx or "Vision-QA" in mx


def test_preload_profiles():
    assert "sdcpp-qwen-image" in str(bot_skills.PRELOAD_NORMAL)
    assert "sdcpp-anime-wai" not in str(bot_skills.PRELOAD_MAX)
    assert "sandbox-coding" in str(bot_skills.PRELOAD_MAX)
    assert "jupyter-python" in str(bot_skills.PRELOAD_MAX)
    assert "duckdb-analytics" in str(bot_skills.PRELOAD_MAX)
    assert "office-docs" in str(bot_skills.PRELOAD_NORMAL)
    assert "office-docs" in str(bot_skills.PRELOAD_MAX)
    assert "frontend-design" in bot_skills.SKILLS_MODE4_NORMAL
    assert "dev-coding-router" in bot_skills.SKILLS_MODE4_NORMAL
    assert "modern-web-guidance" in bot_skills.SKILLS_MODE4_NORMAL
    assert "openosint" in str(bot_skills.PRELOAD_MAX)
    assert "jupyter-python" in str(bot_skills.PRELOAD_NORMAL)
    assert "sandbox-coding" in str(bot_skills.PRELOAD_NORMAL)
    # Coding pack: short sandbox skills, no office-docs; Hermes via allowlist/load_skill
    assert "office-docs" not in str(bot_skills.PRELOAD_CODING)
    assert "dev-coding-router" in str(bot_skills.PRELOAD_CODING)
    assert "duckdb-analytics" in str(bot_skills.PRELOAD_CODING)
    assert "frontend-design" in str(bot_skills.PRELOAD_CODING)
    assert "SKELETON_APPEND" in str(bot_skills.PRELOAD_CODING)
    assert "verification-before-completion" in str(bot_skills.PRELOAD_CODING)
    assert "tdd-iron" not in str(bot_skills.PRELOAD_CODING)
    assert "systematic-debugging" not in str(bot_skills.PRELOAD_CODING)
    assert "spike" not in str(bot_skills.PRELOAD_CODING)
    assert "tdd-iron" in bot_skills.SKILLS_MODE4_NORMAL
    assert "subagent-driven-development" in bot_skills.SKILLS_MODE4_NORMAL
    assert "requesting-code-review" in bot_skills.SKILLS_MODE4_NORMAL
    assert "csv-data-contract" in bot_skills.SKILLS_MODE4_NORMAL
    assert "plotly-dashboard-html" in bot_skills.SKILLS_MODE4_NORMAL
    assert "pstack-architect" in bot_skills.SKILLS_MODE4_NORMAL
    assert "pstack-tdd" in bot_skills.SKILLS_MODE4_NORMAL
    assert "pstack-principles" in bot_skills.SKILLS_MODE4_NORMAL
    assert "pstack-clean-code" in bot_skills.SKILLS_MODE4_NORMAL
    assert "sandbox-github" in bot_skills.SKILLS_MODE4_NORMAL
    assert "sandbox-github" in str(bot_skills.PRELOAD_CODING_MAX)
    assert "sandbox-github" not in str(bot_skills.PRELOAD_CODING)
    assert "pstack-architect" in str(bot_skills.PRELOAD_CODER_MAX)
    assert "pstack-tdd" in str(bot_skills.PRELOAD_CODER_MAX)
    assert "sandbox-github" in str(bot_skills.PRELOAD_CODER_MAX)
    arch = bot_skills.load_skill("pstack-architect", chat_max=True, max_chars=2000)
    assert "Architect" in arch or "shape" in arch.lower()
    tdd = bot_skills.load_skill("pstack-tdd", chat_max=False, max_chars=2000)
    assert "failing" in tdd.lower() or "RED" in tdd or "GREEN" in tdd
    qwen = bot_skills.load_skill("sdcpp-qwen-image", chat_max=False, max_chars=4000)
    assert "generate_image_qwen" in qwen
    assert "boosters" in qwen.lower() or "8K" in qwen
    patterns = bot_skills.load_skill(
        "sdcpp-qwen-image", ref="QWEN_PROMPT_PATTERNS.md", chat_max=False, max_chars=4000
    )
    assert "packshot" in patterns.lower() or "advertising" in patterns.lower()
    craft = bot_skills.load_skill(
        "sdcpp-qwen-image", ref="QWEN_PROMPT_CRAFT.md", chat_max=False, max_chars=4000
    )
    assert "softbox" in craft.lower() or "lighting" in craft.lower()
    office = bot_skills.load_skill("office-docs", chat_max=False, max_chars=4000)
    assert "openpyxl" in office and "python-docx" in office and "pypdf" in office
    ui = bot_skills.load_skill("frontend-design", chat_max=False, max_chars=4000)
    assert "typography" in ui.lower() or "palette" in ui.lower() or "hero" in ui.lower()
    jy = bot_skills.load_skill("jupyter-python", chat_max=False, max_chars=3000)
    assert "jupyter_exec" in jy and "stateful" in jy.lower()
    code = bot_skills.load_skill("sandbox-coding", chat_max=False, max_chars=4000)
    assert "RED" in code and "GREEN" in code
    assert "serena_repl" in code
    assert "s.fs" in code or "workspace_write" in code
    osint = bot_skills.load_skill("openosint", chat_max=True, max_chars=4000)
    assert "openosint_run" in osint and "cite" in osint.lower() or "цитат" in osint.lower() or "[" in osint
    mx = system_prompt_for_mode(4, chat_max=True)
    assert "office-docs" in mx and "openosint" in mx
    coding = system_prompt_for_mode(4, chat_max=True, coding=True)
    assert "CODING TURN" in coding
    assert "dev-coding-router" in coding or "Dev coding router" in coding
    assert "SKELETON" in coding or "skeleton" in coding.lower()
    assert "duckdb" in coding.lower()
    assert "verification-before-completion" in coding or "Verification before" in coding
    assert "# Skill `office-docs`" not in coding
    assert "OFFICE_RECIPES" not in coding
    assert "load_skill(office-docs)" not in coding
    assert "No content.md" in coding or "never office-docs" in coding.lower()
    assert "RED" in mx or "TDD" in mx or "jupyter-python" in mx


def test_generate_image_mock(tmp_path, monkeypatch):
    import base64

    png = base64.b64encode(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
        b"\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    ).decode("ascii")

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"data": [{"b64_json": png}]}).encode("utf-8")

    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_MEDIA_FORCE_FILE", "1")
    from infrastructure.tools_external import set_media_user_id

    set_media_user_id(0)
    with (
        patch("infrastructure.tools_image.prepare_swap_for_model", return_value={"ok": True}),
        patch("infrastructure.tools_image.urllib.request.urlopen", return_value=_Resp()),
        patch("infrastructure.tools_image.api_base", return_value="http://example.test/v1"),
        patch("infrastructure.tools_image.api_key", return_value="x"),
        patch(
            "infrastructure.tools_image._describe_saved_image",
            return_value={"ok": True, "description": "a cat on a mat", "path": "x"},
        ),
    ):
        out = generate_image_via_swap(
            model="qwen-image-turbo",
            prompt="a cat",
            size="1024x1024",
            chat_max=False,
        )
    assert out.get("ok") is True
    paths = out.get("media_attachments") or []
    assert paths and paths[0].endswith(".png")
    assert out.get("what_i_see") == "a cat on a mat"

    sent: list[dict] = []

    def _capture(req, timeout=None):
        sent.append(json.loads(req.data.decode("utf-8")))
        return _Resp()

    with (
        patch("infrastructure.tools_image.prepare_swap_for_model", return_value={"ok": True}),
        patch("infrastructure.tools_image.urllib.request.urlopen", _capture),
        patch("infrastructure.tools_image.api_base", return_value="http://example.test/v1"),
        patch("infrastructure.tools_image.api_key", return_value="x"),
        patch(
            "infrastructure.tools_image._describe_saved_image",
            return_value={"ok": True, "description": "anime girl", "path": "x"},
        ),
    ):
        out = generate_image_via_swap(
            model="comfy-sdxl-anime",
            prompt="mature female, 1girl",
            size="832x1216",
            chat_max=True,
            negative_prompt="bad hands",
        )
    assert out.get("ok") is True
    assert sent[0]["model"] == "comfy-sdxl-anime"
    assert sent[0]["negative_prompt"] == "bad hands"
    assert "sd_cpp_extra_args" not in sent[0]["prompt"]


def test_default_image_models_are_comfy(monkeypatch):
    from config import image_model_anime, image_model_qwen

    monkeypatch.delenv("BOT_IMAGE_QWEN", raising=False)
    monkeypatch.delenv("BOT_IMAGE_ANIME", raising=False)
    assert image_model_qwen() == "comfy-qwen-image"
    assert image_model_anime() == "comfy-sdxl-anime"


def test_skills_mention_media_jobs():
    anime = bot_skills.load_skill("sdcpp-anime-wai", chat_max=True, max_chars=8000)
    qwen = bot_skills.load_skill("sdcpp-qwen-image", chat_max=False, max_chars=8000)
    for body in (anime, qwen):
        assert "media-jobs" in body
        assert "generate_video" in body and "generate_gif" in body
        assert "blocked" in body
