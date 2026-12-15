from __future__ import annotations

from pathlib import Path

from infrastructure.code_autosave import (
    WRITE_ONESHOT_SOFT_CAP,
    code_overflow_nudge,
    extract_code_blob,
    jupyter_code_too_large,
    looks_like_code_data_blob,
    salvage_code_blob_to_script,
    workspace_write_oneshot_too_large,
)


def test_looks_like_code_data_blob_csv_etl() -> None:
    blob = (
        'import pandas as pd, io, os\n'
        'customers = """customer_id,name\n1,Ivan\n"""\n'
        'order_items = """order_id,product_id\n1,2\n"""\n'
        + ("x = 1\n" * 40)
    )
    assert looks_like_code_data_blob(blob)


def test_extract_from_parse_error_last_read() -> None:
    body = 'import pandas as pd\ncustomers = """a,b\\n1,2\\n"""\norder_items = """c\\n"""\n'
    exc = (
        "Failed to parse tool call arguments as JSON: ... "
        f"last read: '\"{body}"
    )
    got = extract_code_blob(exc)
    assert "import pandas" in got
    assert "customers" in got


def test_jupyter_soft_cap() -> None:
    assert jupyter_code_too_large("print(1)") is None
    huge = "import pandas as pd\n" + ("customers = '''x'''\n" * 200)
    assert jupyter_code_too_large(huge)


def test_oneshot_soft_cap_blocks_giant_write() -> None:
    assert workspace_write_oneshot_too_large("x" * 100) is None
    assert workspace_write_oneshot_too_large("x" * 100, append=True) is None
    assert workspace_write_oneshot_too_large("x" * (WRITE_ONESHOT_SOFT_CAP + 1), append=True) is None
    err = workspace_write_oneshot_too_large("x" * (WRITE_ONESHOT_SOFT_CAP + 50))
    assert err and "oneshot too large" in err


def test_overflow_nudge_forbids_full_rewrite() -> None:
    msg = code_overflow_nudge({"ok": True, "path": "scripts/order_analysis.py"})
    assert "append=true" in msg
    assert "workspace_edit" in msg
    assert "output/" in msg
    assert "NEVER resend" in msg


def test_salvage_writes_script(tmp_path: Path) -> None:
    code = (
        "import pandas as pd\n"
        'customers = """customer_id,name\n1,A\n"""\n'
        'order_items = """order_id\n1\n"""\n'
        "print(123)\n"
        + ("# pad\n" * 40)
    )
    info = salvage_code_blob_to_script(
        42,
        "Failed parse last read: '\"" + code,
        data_dir=tmp_path,
    )
    assert info and info.get("ok")
    dest = tmp_path / "tmp" / "workspace" / "42" / "scripts" / "etl_seed.py"
    # workspace_dir layout may vary — resolve via returned path
    from infrastructure.tools_workspace import ensure_workspace

    root = ensure_workspace(42, data_dir=tmp_path)
    assert (root / "scripts" / "etl_seed.py").is_file()
    assert "import pandas" in (root / "scripts" / "etl_seed.py").read_text()
