# Office recipes (bot workspace)

Paths are relative to the user workspace root (`scripts/`, `downloads/`, `inbox/`).

## Large / structured answers → file first

If the user wants a report, table, multi-section plan, or anything that would flood Telegram — create `downloads/*.docx|xlsx|pdf` via `scripts/` + `workspace_run`. Chat = short summary only. New files under `downloads/` are auto-attached (no need to remember `workspace_send`, but it is still fine).

## Identify upload

1. `workspace_list` → find `inbox/*.pdf|*.xlsx|*.docx`
2. Branch by extension; install libs if needed: `openpyxl`, `python-docx`, `pypdf`

## Excel → markdown preview

```python
from openpyxl import load_workbook
wb = load_workbook("inbox/data.xlsx", data_only=True)
ws = wb.active
rows = list(ws.iter_rows(values_only=True))
headers = [str(c or "") for c in (rows[0] if rows else [])]
print("| " + " | ".join(headers) + " |")
print("| " + " | ".join(["---"] * len(headers)) + " |")
for row in rows[1:31]:
    print("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
```

## Word → plain text

```python
from docx import Document
doc = Document("inbox/note.docx")
print("\n".join(p.text for p in doc.paragraphs if p.text.strip()))
```

## PDF → first N pages text

```python
from pypdf import PdfReader
r = PdfReader("inbox/doc.pdf")
n = min(5, len(r.pages))
for i in range(n):
    print(f"## page {i+1}\n")
    print(r.pages[i].extract_text() or "")
```

## Create xlsx from rows

```python
from openpyxl import Workbook
wb = Workbook()
ws = wb.active
ws.title = "Data"
for row in [["a", "b"], [1, 2]]:
    ws.append(row)
wb.save("downloads/table.xlsx")
```

## Return file to user

Writing under `downloads/` auto-attaches after `workspace_run` / `workspace_bash`. Optional explicit: `workspace_send("downloads/out.docx")`.
