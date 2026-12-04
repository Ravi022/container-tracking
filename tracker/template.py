"""Builds the Excel template the team fills in. It only collects NUMBERS to track.

Everything else (status, ports, dates, vessel, container count) comes from the shipping line through the tracking vendor.
Anything typed into other columns of an old report is ignored by the importer.
"""
from __future__ import annotations

# (header, level, example, why)   level: R = required, B = helps tracking
COLUMNS = [
    ("Booking No", "R", "280532708", "One row per booking. Must be unique."),
    ("Liner", "R", "MAERSK", "Shipping line name as you write it today."),
    ("B/L No", "B", "MAEU123456789", "Bill of Lading number including the line's prefix, if you have it."),
    ("Container Nos", "B", "MSKU1234567, MSKU7654321", "Separate with commas, if you have them."),
]


def build(path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    fills = {"R": PatternFill("solid", fgColor="1F2A44"), "B": PatternFill("solid", fgColor="1F4FD8")}
    white = Font(bold=True, color="FFFFFF")
    thin = Side(style="thin", color="C9D1DE")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    wb = Workbook()
    ws = wb.active
    ws.title = "Tracking Report"
    ws2 = wb.create_sheet("How to fill")
    for i, (h, lvl, _, _) in enumerate(COLUMNS, start=1):
        c = ws.cell(row=1, column=i, value=h)
        c.fill, c.font, c.border = fills[lvl], white, box
        c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
        ws.column_dimensions[get_column_letter(i)].width = 30
        for r in range(2, 302):
            ws.cell(row=r, column=i).number_format = "@"
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"
    ws2["A1"] = "This sheet only collects the numbers to track"
    ws2["A1"].font = Font(bold=True, size=13)
    for i, t in enumerate(["Status, ports, dates, vessel and number of containers are NOT typed here: they come from the shipping line.",
                           "One row per booking, not per container.",
                           "Do not add Total rows or merge cells."], start=2):
        ws2.cell(row=i, column=1, value="- " + t)
    for j, h in enumerate(["Column", "Need", "What to write", "Example"], start=1):
        c = ws2.cell(row=6, column=j, value=h)
        c.font, c.fill = white, fills["R"]
    for i, (h, lvl, ex, why) in enumerate(COLUMNS, start=7):
        ws2.cell(row=i, column=1, value=h).font = Font(bold=True)
        ws2.cell(row=i, column=2, value="Required" if lvl == "R" else "Helps")
        ws2.cell(row=i, column=3, value=why).alignment = Alignment(wrap_text=True, vertical="top")
        ws2.cell(row=i, column=4, value=ex)
    for col, w in zip("ABCD", (60, 11, 70, 30)):
        ws2.column_dimensions[col].width = w
    wb.save(path)
