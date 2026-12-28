import os
import csv
import io
import json

_IMPORT_ERROR = None
try:
    import openpyxl
except Exception as _e:
    _IMPORT_ERROR = f"{_e}"
    openpyxl = None


def _cap(text, max_chars=12000):
    text = str(text)
    if len(text) > max_chars:
        return text[:max_chars] + f"\n...(truncated at {max_chars:,} chars, full was {len(text):,} chars)"
    return text


def _need_openpyxl():
    if _IMPORT_ERROR:
        return f"Error: openpyxl not available: {_IMPORT_ERROR}"
    return None


def _cells_from_input(rows, csv_text, delimiter):
    if rows:
        if isinstance(rows, str):
            try:
                rows = json.loads(rows)
            except Exception:
                return None, "Error: 'rows' must be a JSON array of arrays."
        if not isinstance(rows, list):
            return None, "Error: 'rows' must be a JSON array of arrays."
        return rows, None
    if csv_text:
        try:
            return [r for r in csv.reader(io.StringIO(csv_text), delimiter=delimiter)], None
        except Exception as e:
            return None, f"Error parsing csv_text: {e}"
    return None, "Error: provide either 'rows' (array of arrays) or 'csv_text'."


def _safe_row(row):
    """Cells starting with = + - @ become formulas in Excel; a model
    writing untrusted text must not smuggle executable formulas."""
    vals = list(row) if isinstance(row, (list, tuple)) else [row]
    return [("'" + v) if isinstance(v, str) and v[:1] in "=+-@" else v
            for v in vals]


def _pick_sheet(wb, name):
    if not name:
        return wb[wb.sheetnames[0]], None
    if name in wb.sheetnames:
        return wb[name], None
    return None, f"Error: sheet '{name}' not found (sheets: {wb.sheetnames})."


def _int_arg(args, key, default, lo, hi):
    try:
        v = int(args.get(key) if args.get(key) is not None else default)
    except (TypeError, ValueError):
        v = default
    return max(lo, min(v, hi))


@tool(
    name="xlsx_info",
    description="List the sheets of an .xlsx workbook, their dimensions, and first-row headers.",
    params={
        "path": {"type": "string", "description": "Path to the .xlsx file."},
    },
    required=["path"],
)
def tool_xlsx_info(args):
    err = _need_openpyxl()
    if err:
        return err
    path = args.get("path") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        lines = [f"File: {path}", f"Sheets ({len(wb.sheetnames)}):"]
        for name in wb.sheetnames:
            ws = wb[name]
            header = [str(c.value) if c.value is not None else "" for c in ws[1]][:12] if ws.max_row >= 1 else []
            lines.append(f"  '{name}': {ws.max_row} rows x {ws.max_column} cols | header: {header}")
        return "\n".join(lines)
    except Exception as e:
        return f"Error reading xlsx: {e}"


@tool(
    name="xlsx_read",
    description="Read an .xlsx sheet as a text grid (pipe-separated cells). Use cell_range like 'A1:D20' or leave empty for the whole used range.",
    params={
        "path": {"type": "string", "description": "Path to the .xlsx file."},
        "sheet": {"type": "string", "description": "Sheet name (default: first sheet)."},
        "cell_range": {"type": "string", "description": "Optional range, e.g. 'A1:D20'."},
        "max_rows": {"type": "integer", "description": "Cap rows read (default 200)."},
        "max_cols": {"type": "integer", "description": "Cap columns read (default 50)."},
    },
    required=["path"],
)
def tool_xlsx_read(args):
    err = _need_openpyxl()
    if err:
        return err
    path = args.get("path") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    max_rows = _int_arg(args, "max_rows", 200, 1, 5000)
    max_cols = _int_arg(args, "max_cols", 50, 1, 200)
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws, e = _pick_sheet(wb, (args.get("sheet") or "").strip())
        if e:
            return e
        from openpyxl.utils import range_boundaries

        cell_range = (args.get("cell_range") or "").strip()
        if cell_range:
            min_col, min_row, max_col, max_row = range_boundaries(cell_range)
            rows_iter = ws.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col)
        else:
            rows_iter = ws.iter_rows(min_row=1, min_col=1, max_row=max_rows, max_col=max_cols)
        lines = []
        for i, row in enumerate(rows_iter, 1):
            vals = ["" if c.value is None else str(c.value) for c in row][:max_cols]
            while vals and vals[-1] == "":
                vals.pop()
            if not vals:
                vals = [""]
            lines.append(f"{i}: " + " | ".join(vals))
            if i >= max_rows:
                break
        if not lines:
            return "(empty sheet)"
        return _cap("\n".join(lines), 12000)
    except Exception as e:
        return f"Error reading xlsx: {e}"


@tool(
    name="xlsx_write",
    description="Create a new .xlsx workbook from 'rows' (JSON array of arrays) or 'csv_text' (with delimiter). Overwrites any existing file.",
    params={
        "path": {"type": "string", "description": "Destination .xlsx path."},
        "rows": {"type": "array", "description": "Grid of cell values as a JSON array of arrays (either this or csv_text)."},
        "csv_text": {"type": "string", "description": "CSV/TSV text as an alternative to rows."},
        "delimiter": {"type": "string", "description": "Delimiter for csv_text (default ',')."},
        "sheet_name": {"type": "string", "description": "Name of the sheet (default 'Sheet1')."},
    },
    required=["path"],
)
def tool_xlsx_write(args):
    err = _need_openpyxl()
    if err:
        return err
    path = (args.get("path") or "").strip()
    if not path.lower().endswith(".xlsx"):
        path += ".xlsx"
    delimiter = (args.get("delimiter") or ",")[:1] or ","
    cells, e = _cells_from_input(args.get("rows"), args.get("csv_text"), delimiter)
    if e:
        return e
    if not cells:
        return "Error: no rows to write."
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = (args.get("sheet_name") or "Sheet1")[:31]
        for row in cells:
            ws.append(_safe_row(row))
        if os.path.dirname(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
        wb.save(path)
        return f"Wrote {len(cells)} row(s) to {path}."
    except Exception as e:
        return f"Error writing xlsx: {e}"


@tool(
    name="xlsx_append",
    description="Append rows to an existing .xlsx sheet (from 'rows' array or 'csv_text'). Creates the sheet if missing.",
    params={
        "path": {"type": "string", "description": "Path to the .xlsx file."},
        "rows": {"type": "array", "description": "Grid of cell values as a JSON array of arrays (either this or csv_text)."},
        "csv_text": {"type": "string", "description": "CSV/TSV text as an alternative to rows."},
        "delimiter": {"type": "string", "description": "Delimiter for csv_text (default ',')."},
        "sheet_name": {"type": "string", "description": "Sheet to append to (default: first sheet)."},
    },
    required=["path"],
)
def tool_xlsx_append(args):
    err = _need_openpyxl()
    if err:
        return err
    path = (args.get("path") or "").strip()
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    delimiter = (args.get("delimiter") or ",")[:1] or ","
    cells, e = _cells_from_input(args.get("rows"), args.get("csv_text"), delimiter)
    if e:
        return e
    if not cells:
        return "Error: no rows to append."
    try:
        wb = openpyxl.load_workbook(path, data_only=False)
        name = (args.get("sheet_name") or "").strip() or wb.sheetnames[0]
        if name in wb.sheetnames:
            ws = wb[name]
        else:
            ws = wb.create_sheet(name)
        for row in cells:
            ws.append(_safe_row(row))
        wb.save(path)
        return f"Appended {len(cells)} row(s) to sheet '{name}' in {path}."
    except Exception as e:
        return f"Error appending to xlsx: {e}"


@tool(
    name="xlsx_to_csv",
    description="Convert an .xlsx sheet to CSV text (handy for piping into the other csv tools).",
    params={
        "path": {"type": "string", "description": "Path to the .xlsx file."},
        "sheet": {"type": "string", "description": "Sheet name (default: first sheet)."},
        "max_rows": {"type": "integer", "description": "Cap rows read (default 200)."},
    },
    required=["path"],
)
def tool_xlsx_to_csv(args):
    err = _need_openpyxl()
    if err:
        return err
    path = args.get("path") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    max_rows = _int_arg(args, "max_rows", 200, 1, 5000)
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        ws, e = _pick_sheet(wb, (args.get("sheet") or "").strip())
        if e:
            return e
        buf = io.StringIO()
        writer = csv.writer(buf)
        for i, row in enumerate(ws.iter_rows(max_row=max_rows), 1):
            writer.writerow([c.value if c.value is not None else "" for c in row])
            if i >= max_rows:
                break
        return _cap(buf.getvalue(), 12000)
    except Exception as e:
        return f"Error converting xlsx: {e}"
