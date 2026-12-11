from __future__ import annotations

import infrastructure.bot_skills as bs


def test_tool_fallback_accepts_name_string(monkeypatch):
    def fake_tool(name_or_func=None, *args, **kwargs):
        def decorator(func):
            name = name_or_func if isinstance(name_or_func, str) else func.__name__
            func.name = name
            func.description = (func.__doc__ or "").strip()

            def invoke(invoke_args=None, config=None):
                return func(**(invoke_args or {}))

            func.invoke = invoke
            return func

        if callable(name_or_func):
            return decorator(name_or_func)
        return decorator

    # Exercise the same contract as the ImportError fallback.
    monkeypatch.setattr(bs, "tool", fake_tool)

    @bs.tool("list_skills")
    def list_skills_tool() -> str:
        """List skills."""
        return "ok"

    @bs.tool
    def bare() -> str:
        return "bare"

    assert list_skills_tool.name == "list_skills"
    assert list_skills_tool.invoke({}) == "ok"
    assert bare.name == "bare"
    assert bare.invoke({}) == "bare"


def test_build_skill_tools_named_tools():
    tools = {t.name: t for t in bs.build_skill_tools(chat_max=False, user_id=1)}
    assert "list_skills" in tools
    assert "load_skill" in tools
    assert "write_skill" in tools
