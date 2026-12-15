---
name: plotly-dashboard-html
description: Build dashboard.html via script fig.write_html — not a giant HTML string in tool-arg.
---

# Plotly dashboard.html

1. Put data in `output/*.csv` (or downloads/) via skeleton→append.
2. Script `scripts/build_dashboard.py` reads CSV, builds fig(s), then:
   `fig.write_html('output/dashboard.html', include_plotlyjs='cdn')`
   (or `workspace_run` that script).
3. Do **not** paste full HTML into `workspace_write` tool-arg.
4. Harvest picks `output/dashboard.html` → downloads. Verify size > 0.
5. load_skill when task asks dashboard/plotly/HTML viz.
