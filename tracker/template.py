"""Builds the Excel template the team fills in. Column names match what the importer reads."""
from __future__ import annotations

from datetime import datetime, timedelta

# (header, level, example, why)   level: R = required, B = needed for best results, O = optional
COLUMNS = [
    ("Country / POD", "R", "ABIDJAN, IVORY COAST", "Destination port and country. Leave blank to repeat the row above."),
    ("Booking No", "R", "280532708", "One row per booking. Must be unique."),
    ("No of CNTR", "R", 10, "Number of containers on this booking."),
    ("Liner", "R", "MAERSK", "Shipping line name as you write it today."),
    ("Status", "O", "Mid Sea", "At plant / By Rail / At POL / Mid Sea / Transshipment / At POD / Delivered. The system updates it automatically once tracking works."),
    ("B/L No", "B", "MAEU123456789", "Bill of Lading number including the line's prefix. The single most important column for live tracking."),
    ("Container Nos", "B", "MSKU1234567, MSKU7654321", "Separate with commas. Fill when known (usually after gate-in at port)."),
    ("GATE IN FACTORY", "R", "01/11/2026", "Date as DD/MM/YYYY."),
    ("DISPATCH FROM PLANT", "R", "03/11/2026", "Date as DD/MM/YYYY."),
    ("Days in Plant", "O", "=formula", "Calculated for you. Do not type."),
    ("POL", "O", "Kolkata", "Port of loading. Blank means Kolkata."),
    ("ETD POL", "R", "18/11/2026", "Planned sailing date from the port of loading."),
    ("Diff Plant to Sailing", "O", "=formula", "Calculated for you. Do not type."),
    ("ETA POD", "R", "23/12/2026", "Planned arrival date at the destination port."),
    ("Transit Time (Days)", "O", 35, "Planned days at sea."),
    ("Buyer", "B", "Buyer name", "Shown on alerts."),
    ("Latest Delivery Date", "B", "30/12/2026", "Contract deadline. Needed for penalty alerts."),
    ("Penalty Per Day", "B", 200, "Penalty amount per day of delay (same currency for all rows)."),
    ("Free Days", "B", 7, "Free days at the destination port before charges start."),
    ("1st REMARKS", "O", "Departed Colombo on 27 Nov", "Your own notes. The system adds its own alerts separately."),
    ("2nd REMARKS", "O", "", "More notes."),
]
STATUSES = ["At plant", "By Rail", "At POL", "Mid Sea", "Transshipment", "At POD", "Delivered"]


def build(path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    fills = {"R": PatternFill("solid", fgColor="1F2A44"), "B": PatternFill("solid", fgColor="1F4FD8"),
             "O": PatternFill("solid", fgColor="6B7686")}
    white = Font(bold=True, color="FFFFFF")
    thin = Side(style="thin", color="C9D1DE")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    idx = {c[0]: i + 1 for i, c in enumerate(COLUMNS)}
    L = lambda name: get_column_letter(idx[name])

    wb = Workbook()
    ws = wb.active
    ws.title = "Tracking Report"
    ws2 = wb.create_sheet("How to fill")
    ws3 = wb.create_sheet("Example")

    def header(sheet):
        for i, (h, lvl, _, _) in enumerate(COLUMNS, start=1):
            c = sheet.cell(row=1, column=i, value=h)
            c.fill, c.font, c.border = fills[lvl], white, box
            c.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
            sheet.column_dimensions[get_column_letter(i)].width = max(14, min(30, len(h) + 6))
        sheet.row_dimensions[1].height = 34
        sheet.freeze_panes = "C2"

    # main sheet: headers only, formulas for the two calculated columns
    header(ws)
    for r in range(2, 302):
        ws.cell(row=r, column=idx["Days in Plant"], value='=IF(AND(%s%d<>"",%s%d<>""),%s%d-%s%d,"")' % (
            L("GATE IN FACTORY"), r, L("DISPATCH FROM PLANT"), r, L("DISPATCH FROM PLANT"), r, L("GATE IN FACTORY"), r))
        ws.cell(row=r, column=idx["Diff Plant to Sailing"], value='=IF(AND(%s%d<>"",%s%d<>""),%s%d-%s%d,"")' % (
            L("ETD POL"), r, L("DISPATCH FROM PLANT"), r, L("ETD POL"), r, L("DISPATCH FROM PLANT"), r))
        for name in ("GATE IN FACTORY", "DISPATCH FROM PLANT", "ETD POL", "ETA POD", "Latest Delivery Date"):
            ws.cell(row=r, column=idx[name]).number_format = "DD/MM/YYYY"
        for name in ("Booking No", "B/L No"):
            ws.cell(row=r, column=idx[name]).number_format = "@"
    dv = DataValidation(type="list", formula1='"%s"' % ",".join(STATUSES), allow_blank=True, showErrorMessage=False)
    ws.add_data_validation(dv)
    dv.add("%s2:%s301" % (L("Status"), L("Status")))

    # instructions
    ws2["A1"], ws2["A2"] = "Colour of the header shows how important a column is", ""
    ws2["A1"].font = Font(bold=True, size=13)
    for row, (lvl, text) in enumerate([("R", "Dark navy: required. The system cannot work without it."),
                                       ("B", "Blue: needed for live tracking and the penalty and free-time alerts."),
                                       ("O", "Grey: optional or calculated.")], start=2):
        ws2.cell(row=row, column=1, value=text).fill = fills[lvl]
        ws2.cell(row=row, column=1).font = white
    ws2["A6"] = "Rules"
    ws2["A6"].font = Font(bold=True, size=13)
    for i, t in enumerate(["One row per booking, not per container.",
                           "Dates as DD/MM/YYYY.",
                           "Do not add Total or Grand Total rows. The system counts for you.",
                           "Do not merge cells. If the destination is the same as the row above, leave Country / POD blank.",
                           "Do not rename the headers."], start=7):
        ws2.cell(row=i, column=1, value="- " + t)
    r0 = 14
    for j, h in enumerate(["Column", "Need", "What to write", "Example"], start=1):
        c = ws2.cell(row=r0, column=j, value=h)
        c.font, c.fill = white, fills["R"]
    need = {"R": "Required", "B": "Needed", "O": "Optional"}
    for i, (h, lvl, ex, why) in enumerate(COLUMNS, start=r0 + 1):
        ws2.cell(row=i, column=1, value=h).font = Font(bold=True)
        ws2.cell(row=i, column=2, value=need[lvl])
        ws2.cell(row=i, column=3, value=why).alignment = Alignment(wrap_text=True, vertical="top")
        ws2.cell(row=i, column=4, value=str(ex) if str(ex).startswith("=") is False else "")
    for col, w in zip("ABCD", (60, 11, 70, 30)):
        ws2.column_dimensions[col].width = w

    # example sheet (separate so it is never imported by mistake)
    header(ws3)
    d = lambda n: (datetime(2026, 11, 1) + timedelta(days=n)).strftime("%d/%m/%Y")
    ws3.append(["ABIDJAN, IVORY COAST", "280532708", 10, "MAERSK", "Mid Sea", "MAEU123456789", "MSKU1234567, MSKU7654321",
                d(0), d(2), "", "Kolkata", d(17), "", d(52), 35, "Buyer A", d(60), 200, 7, "Departed Colombo", ""])
    ws3.append(["", "281394165", 5, "MAERSK", "Mid Sea", "", "", d(1), d(3), "", "Kolkata", d(18), "", d(53), 35, "Buyer A", d(60), 200, 7, "", ""])
    ws3.append(["SOUTHAMPTON, U.K.", "CCUG25311600", 8, "ONE", "At POL", "", "", d(10), "", "", "Kolkata", d(30), "", d(66), 36, "Buyer E", d(75), 300, 7,
                "Waiting for dispatch from plant", ""])
    wb.save(path)
