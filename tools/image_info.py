@tool(
    name="image_info",
    description="Get image file info: dimensions, format, size — without opening a viewer.",
    params={
        "path": {"type": "string", "description": "Path to image file"}
    },
    required=["path"]
)
def tool_image_info(args):
    import struct
    path = args["path"]
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        header = f.read(32)
    fmt = "unknown"
    w = h = 0
    if header[:8] == b"\x89PNG\r\n\x1a\n":
        fmt = "PNG"
        w, h = struct.unpack(">II", header[16:24])
    elif header[:3] == b"JF" or header[:2] == b"\xff\xd8":
        fmt = "JPEG"
        f = open(path, "rb")
        f.read(2)
        while True:
            marker = f.read(2)
            if len(marker) < 2:
                break
            if marker[0] != 0xFF:
                break
            if marker[1] in (0xC0, 0xC1, 0xC2):
                f.read(3)
                h, w = struct.unpack(">HH", f.read(4))
                break
            length = struct.unpack(">H", f.read(2))[0]
            f.read(length - 2)
        f.close()
    elif header[:4] == b"GIF8":
        fmt = "GIF"
        w, h = struct.unpack("<HH", header[6:10])
    elif header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        fmt = "WEBP"
        if header[12:16] == b"VP8 ":
            w, h = struct.unpack("<HH", header[26:30]) & 0x3FFF, struct.unpack("<HH", header[28:32])[0] & 0x3FFF
    elif header[:2] == b"BM":
        fmt = "BMP"
        w, h = struct.unpack("<ii", header[18:26])
    if size > 1_000_000:
        size_str = f"{size / 1_000_000:.1f} MB"
    elif size > 1_000:
        size_str = f"{size / 1_000:.1f} KB"
    else:
        size_str = f"{size} bytes"
    lines = [f"Format: {fmt}", f"Size: {size_str}"]
    if w and h:
        lines.append(f"Dimensions: {w} x {h}")
    return "\n".join(lines)
