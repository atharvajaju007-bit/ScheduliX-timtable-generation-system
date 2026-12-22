"""
ScheduleX - Timetable export (PDF via reportlab, XLSX via openpyxl)
"""

import io

from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import cm

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side


def _grid(rows):
    grid = {}
    for r in rows:
        grid[(r["day_index"], r["period_index"])] = r
    return grid


def build_pdf(title, rows, days, periods):
    grid = _grid(rows)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4),
                             leftMargin=1.2 * cm, rightMargin=1.2 * cm,
                             topMargin=1.2 * cm, bottomMargin=1.2 * cm)
    styles = getSampleStyleSheet()
    elements = [Paragraph(f"ScheduleX - {title}", styles["Title"]), Spacer(1, 10)]

    header = ["Day / Period"] + [p["label"] for p in periods]
    data = [header]
    for d in days:
        row = [d["name"]]
        for p in periods:
            cell = grid.get((d["day_index"], p["period_index"]))
            if p.get("is_break"):
                row.append("Break")            # nothing is ever scheduled here
            elif cell:
                row.append(f"{cell['subject_name']}\n{cell['label']}")
            else:
                row.append("")
        data.append(row)

    table = Table(data, repeatRows=1)
    style = TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#141a23")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cccccc")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BACKGROUND", (0, 1), (0, -1), colors.HexColor("#eef1f5")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
    ])
    for i, d in enumerate(days, start=1):
        for j, p in enumerate(periods, start=1):
            if p.get("is_break"):
                style.add("BACKGROUND", (j, i), (j, i), colors.HexColor("#e4e4e4"))
                style.add("TEXTCOLOR", (j, i), (j, i), colors.HexColor("#777777"))
                style.add("ALIGN", (j, i), (j, i), "CENTER")
            elif (d["day_index"], p["period_index"]) in grid:
                is_lab = grid[(d["day_index"], p["period_index"])].get("is_lab")
                colour = colors.HexColor("#fdeedd") if is_lab else colors.HexColor("#e6f9f4")
                style.add("BACKGROUND", (j, i), (j, i), colour)
    table.setStyle(style)
    elements.append(table)
    doc.build(elements)
    buf.seek(0)
    return buf


def build_xlsx(title, rows, days, periods):
    grid = _grid(rows)
    wb = Workbook()
    ws = wb.active
    ws.title = (title[:31] or "Timetable")

    header_fill = PatternFill("solid", fgColor="141A23")
    header_font = Font(color="FFFFFF", bold=True)
    lab_fill = PatternFill("solid", fgColor="FDEEDD")
    lecture_fill = PatternFill("solid", fgColor="E6F9F4")
    break_fill = PatternFill("solid", fgColor="E4E4E4")
    thin = Side(style="thin", color="CCCCCC")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.cell(row=1, column=1, value="Day / Period").font = header_font
    ws.cell(row=1, column=1).fill = header_fill
    for j, p in enumerate(periods, start=2):
        c = ws.cell(row=1, column=j, value=p["label"])
        c.font = header_font
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center")

    for i, d in enumerate(days, start=2):
        c = ws.cell(row=i, column=1, value=d["name"])
        c.font = Font(bold=True)
        for j, p in enumerate(periods, start=2):
            cell = grid.get((d["day_index"], p["period_index"]))
            target = ws.cell(row=i, column=j)
            if p.get("is_break"):
                target.value = "Break"
                target.fill = break_fill
                target.font = Font(italic=True, color="777777")
            elif cell:
                target.value = f"{cell['subject_name']}\n{cell['label']}"
                target.fill = lab_fill if cell.get("is_lab") else lecture_fill
            target.alignment = Alignment(wrap_text=True, vertical="center")
            target.border = border

    ws.column_dimensions["A"].width = 16
    for idx in range(2, len(periods) + 2):
        letter = chr(64 + idx) if idx <= 26 else "A" + chr(64 + idx - 26)
        ws.column_dimensions[letter].width = 20
    for row in range(1, len(days) + 2):
        ws.row_dimensions[row].height = 40

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
