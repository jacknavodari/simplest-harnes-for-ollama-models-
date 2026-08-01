@tool(
    name="csv_preview",
    description="Preview first N rows of a CSV/TSV file.",
    params={
        "path": {"type": "string", "description": "Path to CSV/TSV file"},
        "rows": {"type": "integer", "description": "Number of rows to show (default 10, max 50)"}
    },
    required=["path"]
)
def tool_csv_preview(args):
    import csv
    path = args["path"]
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    rows = min(max(int(args.get("rows", 10)), 1), 50)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        sniffer = csv.Sniffer()
        sample = f.read(4096)
        try:
            dialect = sniffer.sniff(sample)
        except csv.Error:
            dialect = csv.excel
        f.seek(0)
        reader = csv.reader(f, dialect)
        lines = []
        for i, row in enumerate(reader):
            if i >= rows:
                break
            lines.append(" | ".join(row))
    if not lines:
        return "(empty CSV)"
    return "\n".join(lines)
