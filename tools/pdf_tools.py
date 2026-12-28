import os

_IMPORT_ERROR = None
try:
    from pypdf import PdfReader, PdfWriter
except Exception as _e:
    _IMPORT_ERROR = f"{_e}"
    PdfReader = PdfWriter = None


def _cap(text, max_chars=12000):
    text = str(text)
    if len(text) > max_chars:
        return text[:max_chars] + f"\n...(truncated at {max_chars:,} chars, full was {len(text):,} chars)"
    return text


def _parse_pages(spec, total):
    if not spec:
        return list(range(total))
    s = str(spec).strip().lower()
    if s in ("all", "*"):
        return list(range(total))
    out = []
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                a, b = int(a) - 1, int(b) - 1
            except ValueError:
                continue
            a, b = max(a, 0), min(b, total - 1)
            if a <= b:
                out.extend(range(a, b + 1))
        else:
            try:
                n = int(part) - 1
            except ValueError:
                continue
            if 0 <= n < total:
                out.append(n)
    return sorted(set(out))


@tool(
    name="pdf_info",
    description="Inspect a PDF file: page count, file size, metadata, and page dimensions. Use before extracting or merging.",
    params={
        "path": {"type": "string", "description": "Path to the PDF file."},
    },
    required=["path"],
)
def tool_pdf_info(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    path = args.get("path") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        reader = PdfReader(path)
        n = len(reader.pages)
        size = os.path.getsize(path)
        md = reader.metadata or {}

        def g(k):
            v = md.get(k)
            return str(v) if v not in (None, "") else "-"

        lines = [f"File: {path}", f"Size: {size:,} bytes", f"Pages: {n}", "Metadata:"]
        for k in ("title", "author", "subject", "creator", "producer", "creation_date", "modification_date"):
            lines.append(f"  {k}: {g(k)}")
        lines.append("Page sizes (first 5):")
        for i in range(min(n, 5)):
            p = reader.pages[i]
            w, h = float(p.mediabox.width), float(p.mediabox.height)
            lines.append(f"  page {i + 1}: {w:.1f} x {h:.1f} pt ({w / 72:.2f} x {h / 72:.2f} in)")
        return "\n".join(lines)
    except Exception as e:
        return f"Error reading PDF: {e}"


@tool(
    name="pdf_extract_text",
    description="Extract the text of a PDF or a page range (1-indexed, e.g. '3-7' or '1,2,5'). Scanned/image PDFs yield empty text - use ocr_image on the rendered page instead.",
    params={
        "path": {"type": "string", "description": "Path to the PDF file."},
        "pages": {"type": "string", "description": "Page selection: 'all' or ranges like '1-3,5' (1-indexed). Default 'all'."},
        "max_chars": {"type": "integer", "description": "Cap on returned text (default 12000)."},
    },
    required=["path"],
)
def tool_pdf_extract_text(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    path = args.get("path") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        reader = PdfReader(path)
        pages = _parse_pages(args.get("pages"), len(reader.pages))
        if not pages:
            return "Error: no valid pages selected."
        chunks = []
        for i in pages:
            txt = (reader.pages[i].extract_text() or "").strip()
            chunks.append(f"--- page {i + 1} ---\n{txt}" if txt else f"--- page {i + 1} --- (no text)")
        if not any("(no text)" not in c for c in chunks):
            return "No extractable text found (likely a scanned/image PDF). Use ocr_image on the rendered page instead."
        try:
            max_chars = max(500, min(int(args.get("max_chars") or 12000), 100000))
        except (TypeError, ValueError):
            max_chars = 12000
        return _cap("\n\n".join(chunks), max_chars)
    except Exception as e:
        return f"Error extracting PDF text: {e}"


@tool(
    name="pdf_merge",
    description="Merge multiple PDF files into one. 'paths' can be a JSON array of paths or a newline-separated list.",
    params={
        "paths": {"type": "array", "items": {"type": "string"}, "description": "PDF files to merge, in order."},
        "output": {"type": "string", "description": "Destination .pdf path."},
    },
    required=["paths", "output"],
)
def tool_pdf_merge(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    paths = args.get("paths") or []
    if isinstance(paths, str):
        paths = [p.strip() for p in paths.replace(",", "\n").splitlines() if p.strip()]
    if not paths:
        return "Error: no input PDFs given."
    output = (args.get("output") or "").strip()
    if not output.lower().endswith(".pdf"):
        output += ".pdf"
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        return f"Error: file(s) not found: {missing}"
    try:
        writer = PdfWriter()
        for p in paths:
            writer.append(p)
        if os.path.dirname(output):
            os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "wb") as f:
            writer.write(f)
        return f"Merged {len(paths)} PDF(s) into {output} ({len(writer.pages)} pages)."
    except Exception as e:
        return f"Error merging PDFs: {e}"


@tool(
    name="pdf_split",
    description="Split a PDF into individual single-page PDF files in a folder.",
    params={
        "path": {"type": "string", "description": "Source PDF."},
        "output_dir": {"type": "string", "description": "Folder to write the page files into (created if missing)."},
        "prefix": {"type": "string", "description": "Output file prefix (default 'page')."},
    },
    required=["path", "output_dir"],
)
def tool_pdf_split(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    path = args.get("path") or ""
    out_dir = args.get("output_dir") or ""
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        reader = PdfReader(path)
        os.makedirs(out_dir, exist_ok=True)
        prefix = (args.get("prefix") or "page").strip() or "page"
        created = []
        for i in range(len(reader.pages)):
            writer = PdfWriter()
            writer.add_page(reader.pages[i])
            out = os.path.join(out_dir, f"{prefix}_{i + 1:04d}.pdf")
            with open(out, "wb") as f:
                writer.write(f)
            created.append(out)
        head = ", ".join(created[:10])
        return f"Split {len(created)} page(s) into {out_dir}: {head}{' ...' if len(created) > 10 else ''}"
    except Exception as e:
        return f"Error splitting PDF: {e}"


@tool(
    name="pdf_extract_pages",
    description="Copy selected pages from a PDF into a new file. Page selection is 1-indexed, e.g. '2-5' or '1,3,8'.",
    params={
        "path": {"type": "string", "description": "Source PDF."},
        "pages": {"type": "string", "description": "Pages to keep, e.g. '2-5' or '1,3,8'."},
        "output": {"type": "string", "description": "Destination .pdf path."},
    },
    required=["path", "pages", "output"],
)
def tool_pdf_extract_pages(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    path = args.get("path") or ""
    output = (args.get("output") or "").strip()
    if not output.lower().endswith(".pdf"):
        output += ".pdf"
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        reader = PdfReader(path)
        sel = _parse_pages(args.get("pages"), len(reader.pages))
        if not sel:
            return "Error: no valid pages selected."
        writer = PdfWriter()
        for i in sel:
            writer.add_page(reader.pages[i])
        if os.path.dirname(output):
            os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "wb") as f:
            writer.write(f)
        return f"Wrote {len(sel)} page(s) to {output}."
    except Exception as e:
        return f"Error extracting pages: {e}"


@tool(
    name="pdf_rotate",
    description="Rotate selected pages (multiples of 90 degrees) and save to a new file.",
    params={
        "path": {"type": "string", "description": "Source PDF."},
        "pages": {"type": "string", "description": "Pages to rotate: 'all' or e.g. '2,5' (1-indexed)."},
        "degrees": {"type": "integer", "description": "Rotation in degrees, multiple of 90 (90, 180, 270, -90)."},
        "output": {"type": "string", "description": "Destination .pdf path."},
    },
    required=["path", "pages", "degrees", "output"],
)
def tool_pdf_rotate(args):
    if _IMPORT_ERROR:
        return f"Error: pypdf not available: {_IMPORT_ERROR}"
    path = args.get("path") or ""
    output = (args.get("output") or "").strip()
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    try:
        degrees = int(args.get("degrees") or 0) % 360
    except (TypeError, ValueError):
        return "Error: degrees must be an integer (multiple of 90)."
    if degrees % 90 != 0:
        return "Error: degrees must be a multiple of 90."
    if not output.lower().endswith(".pdf"):
        output += ".pdf"
    try:
        reader = PdfReader(path)
        sel = _parse_pages(args.get("pages"), len(reader.pages))
        if not sel:
            return "Error: no valid pages selected."
        writer = PdfWriter()
        for i in range(len(reader.pages)):
            page = reader.pages[i]
            if i in sel:
                page = page.rotate(degrees)
            writer.add_page(page)
        if os.path.dirname(output):
            os.makedirs(os.path.dirname(output), exist_ok=True)
        with open(output, "wb") as f:
            writer.write(f)
        return f"Rotated {len(sel)} page(s) by {degrees} degrees -> {output}."
    except Exception as e:
        return f"Error rotating PDF: {e}"
