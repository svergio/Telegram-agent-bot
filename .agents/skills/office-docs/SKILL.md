---
name: office-docs
description: Read/create PDF, Excel (xlsx), Word (docx) in bot workspace. Large reports MUST be files in downloads/, not chat walls. openpyxl / python-docx / pypdf / reportlab via workspace_run. User uploads in inbox/.
---

# Office docs (PDF / Excel / Word)

## When the answer MUST be a file (not chat text)

Deliver a real file under `downloads/` when ANY of these is true:

- User asked for pdf / docx / xlsx / Word / Excel / «документ» / «в файл» / «пришли файлом»
- Content is long: multi-section report, table with many rows, >~800–1000 characters of structured body, checklist/plan with many items
- Content needs formatting (headings, tables, multi-page) that is painful in Telegram

Then (two-step — NEVER put a multi-KB essay inside one tool-call JSON arg):

1. `load_skill("office-docs")` (+ `ANTHROPIC_DOCX|XLSX|PDF.md` if needed)
2. Write the **body as text data** first: `workspace_write("scripts/content.md", …)` — short paragraphs; if long, several `workspace_edit` / append via second write. Keep each tool arg under ~2–3k chars.
3. Write a **short** builder `scripts/build_doc.py` that only reads `scripts/content.md` (or JSON) and saves `downloads/out.docx|xlsx|pdf`. No giant string literals in the builder.
4. `workspace_run("scripts/build_doc.py")` — `downloads/` auto-sends to Telegram
5. Chat = **2–4 sentence summary + filename**, never the full document

Do **not** dump a wall of text in chat. Do **not** embed the whole report inside `workspace_write`/`jupyter_exec` as one huge Python string — tool JSON will break. Do **not** `workspace_write("downloads/out.pdf", text)` — binary ext text-write is rejected.

## Finish the job

User sent a file or asked for a spreadsheet/doc/PDF:

1. Locate file: `workspace_list` → usually `inbox/<name>` (Telegram upload) or `downloads/`.
2. Do **not** `workspace_read` binary `.pdf` / `.xlsx` / `.docx` as text — use Python below.
3. Prefer `workspace_write` + `workspace_run` for create/edit scripts (sandbox has openpyxl, python-docx, pypdf, reportlab, fpdf2 prebaked; `network_mode: none` — no pip).
4. Short extract/summarize only → `jupyter_exec` OK; durable deliverables → `scripts/` + `workspace_run`.
5. User-facing files → save under `downloads/` — bot auto-attaches. `workspace_send` still OK for explicit resend.
6. Never overwrite the user original in `inbox/`; write a derived file.

## Libraries (bot sandbox)

| Format | Package | Typical use |
|---|---|---|
| `.xlsx` | `openpyxl` (+ pandas) | create/edit sheets |
| `.docx` | `python-docx` | create/edit Word |
| `.pdf` read | `pypdf` | extract / merge / split |
| `.pdf` create | `reportlab` or `fpdf2` | new PDF from text/tables |
| CSV / analytics | `duckdb_query` (skill `duckdb-analytics`) | after export to csv |

Deeper recipes (Anthropic Apache-2.0 document skills, adapted):

- `load_skill("office-docs", "ANTHROPIC_DOCX.md")`
- `load_skill("office-docs", "ANTHROPIC_XLSX.md")`
- `load_skill("office-docs", "ANTHROPIC_PDF.md")`
- `load_skill("office-docs", "OFFICE_RECIPES.md")` — short bot-path snippets

Map Anthropic notes to this bot: paths are workspace-relative (`inbox/`, `downloads/`, `scripts/`). Prefer **python-docx / openpyxl / reportlab** over Node `docx` / LibreOffice unless those tools exist in the sandbox. Ignore Anthropic `npm install` / `soffice` steps if the binary is missing — use the Python libs above.

## Excel create

```python
from openpyxl import Workbook
wb = Workbook()
ws = wb.active
ws.title = "Report"
ws.append(["col_a", "col_b"])
ws.append([1, 2])
wb.save("downloads/out.xlsx")
print("PASS wrote downloads/out.xlsx")
```

## Word create

```python
from docx import Document
n = Document()
n.add_heading("Title", 0)
n.add_paragraph("Body")
n.save("downloads/out.docx")
print("PASS wrote downloads/out.docx")
```

## PDF create (reportlab)

```python
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
c = canvas.Canvas("downloads/out.pdf", pagesize=A4)
c.drawString(72, 800, "Report")
c.save()
print("PASS wrote downloads/out.pdf")
```

## Anti-patterns

- Treating Office files as UTF-8 text via `workspace_read`
- Overwriting `inbox/` originals
- Dumping long reports into Telegram chat instead of `downloads/`
- Text-`workspace_write` of `.pdf` / `.docx` / `.xlsx`
- Calling anime/image tools for document tasks
- `workspace_install` inside sandbox with no network — libs are already baked in
