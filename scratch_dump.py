import sys
import openpyxl

SRC = r"c:\Users\wroehr\Downloads\Fuel Oil Schedule sample.xlsx"
wb = openpyxl.load_workbook(SRC, data_only=False)
wbv = openpyxl.load_workbook(SRC, data_only=True)
mode = sys.argv[1] if len(sys.argv) > 1 else "overview"


def fill(c):
    f = c.fill
    if f is None or f.fill_type is None:
        return ""
    col = f.fgColor
    if col.type == "rgb":
        return col.rgb
    if col.type == "theme":
        return f"th{col.theme}{'+' if col.tint else ''}{round(col.tint, 2) if col.tint else ''}"
    if col.type == "indexed":
        return f"ix{col.indexed}"
    return str(col.type)


if mode == "overview":
    for ws in wb.worksheets:
        print(ws.title, ws.dimensions, ws.max_row, ws.max_column)
    sys.exit()

ws = wb[sys.argv[2]] if len(sys.argv) > 2 else wb.worksheets[0]
wv = wbv[ws.title]
r0 = int(sys.argv[3]) if len(sys.argv) > 3 else 1
r1 = int(sys.argv[4]) if len(sys.argv) > 4 else 20
for r in range(r0, r1 + 1):
    parts = []
    for c in range(1, ws.max_column + 1):
        cell = ws.cell(r, c)
        v = cell.value
        fv = fill(cell)
        if v is None and not fv:
            continue
        vv = wv.cell(r, c).value
        s = f"{cell.coordinate}={v!r}"
        if isinstance(v, str) and v.startswith("="):
            s += f"->{vv!r}"
        if fv and fv != "00000000":
            s += f"[{fv}]"
        parts.append(s)
    print(r, " | ".join(parts))
