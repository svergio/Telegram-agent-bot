import os
from pathlib import Path

import duckdb

db_path = os.environ.get("DUCKDB_PATH", "/home/jovyan/work/analytics.duckdb")
Path(db_path).parent.mkdir(parents=True, exist_ok=True)
conn = duckdb.connect(db_path)

try:
    get_ipython().run_line_magic("load_ext", "sql")
    get_ipython().run_line_magic("sql", f"duckdb:///{db_path}")
except Exception:
    # IPython magics unavailable outside notebooks.
    pass

print(f"[jupyter] duckdb connected: {db_path}")
