"""People's Problem Excel report (columns follow the agreed field list)."""
from __future__ import annotations

import datetime as dt
import io
from collections import Counter

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from . import config

COLUMNS = [
    ("Sl No", 7),
    ("Newspaper", 14),
    ("Date", 12),
    ("Page", 7),
    ("Odia Headline", 42),
    ("English Headline", 42),
    ("Odia Summary", 60),
    ("English Summary", 60),
    ("Government Department", 26),
    ("Issue Category", 22),
    ("Location", 22),
    ("Nature of Criticism / Grievance", 34),
    ("Criticism Type", 11),
    ("Article PDF", 24),
]

THIN = Side(style="thin", color="000000")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEAD_FILL = PatternFill("solid", fgColor="1F3864")
WRAP_TOP = Alignment(wrap_text=True, vertical="top")


def build_excel(report_date: dt.date, rows: list[dict]) -> bytes:
    """rows: dicts with keys newspaper, pub_date, page, headline_or, headline_en, summary_or,
    summary_en, department, category, location, nature, criticism_type, pdf_name."""
    wb = Workbook()
    ws = wb.active
    ws.title = "People's Problem"
    ncol = len(COLUMNS)

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncol)
    ws.cell(1, 1, config.REPORT_TITLE).font = Font(bold=True, size=16)
    ws.cell(1, 1).alignment = Alignment(horizontal="center")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=ncol)
    papers = sorted({r["newspaper"] for r in rows}, key=_paper_order)
    ws.cell(2, 1, f"{report_date.strftime('%d %b %Y')}  |  {', '.join(papers)}").font = Font(size=11, italic=True)
    ws.cell(2, 1).alignment = Alignment(horizontal="center")

    hdr = 4
    for c, (name, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(hdr, c, name)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = HEAD_FILL
        cell.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        cell.border = BORDER
        ws.column_dimensions[get_column_letter(c)].width = width
    ws.row_dimensions[hdr].height = 30

    for i, r in enumerate(rows, start=1):
        values = [
            i, r["newspaper"], r["pub_date"].strftime("%d.%m.%Y"), r["page"], r["headline_or"], r["headline_en"],
            r["summary_or"], r["summary_en"], r["department"], r["category"], r["location"], r["nature"],
            r.get("criticism_type", ""), r.get("pdf_name", ""),
        ]
        row = hdr + i
        for c, v in enumerate(values, start=1):
            cell = ws.cell(row, c, v)
            cell.alignment = WRAP_TOP
            cell.border = BORDER
        if r.get("pdf_name"):
            link = ws.cell(row, ncol)
            link.hyperlink = f"articles/{r['pdf_name']}"
            link.font = Font(color="0563C1", underline="single")
        ws.cell(row, 1).alignment = Alignment(horizontal="center", vertical="top")

    ws.freeze_panes = ws.cell(hdr + 1, 3)
    ws.auto_filter.ref = f"A{hdr}:{get_column_letter(ncol)}{hdr + max(len(rows), 1)}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.print_title_rows = f"{hdr}:{hdr}"

    # Summary sheet for quick analysis
    ss = wb.create_sheet("Summary")
    ss.cell(1, 1, "Articles by newspaper").font = Font(bold=True)
    _counter_table(ss, 2, Counter(r["newspaper"] for r in rows), "Newspaper")
    start = 4 + len({r["newspaper"] for r in rows})
    ss.cell(start, 1, "Articles by category").font = Font(bold=True)
    _counter_table(ss, start + 1, Counter(r["category"] for r in rows), "Category")
    start2 = start + 3 + len({r["category"] for r in rows})
    ss.cell(start2, 1, "Articles by department").font = Font(bold=True)
    _counter_table(ss, start2 + 1, Counter(r["department"] for r in rows), "Department")
    ss.column_dimensions["A"].width = 40
    ss.column_dimensions["B"].width = 10

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _counter_table(ws, row: int, counter: Counter, label: str) -> None:
    ws.cell(row, 1, label).font = Font(bold=True)
    ws.cell(row, 2, "Count").font = Font(bold=True)
    for i, (k, v) in enumerate(counter.most_common(), start=1):
        ws.cell(row + i, 1, k or "(not stated)")
        ws.cell(row + i, 2, v)


def _paper_order(name: str) -> tuple[int, str]:
    low = [p.lower() for p in config.MONITORED_PAPERS]
    return (low.index(name.lower()) if name.lower() in low else len(low), name)
