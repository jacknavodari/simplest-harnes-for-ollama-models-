@tool(
    name="base64_codec",
    description="Encode or decode Base64.",
    params={
        "text": {"type": "string", "description": "Text to encode or Base64 string to decode"},
        "mode": {"type": "string", "description": "'encode' or 'decode' (default: auto-detect)"}
    },
    required=["text"]
)
def tool_base64_codec(args):
    import base64
    text = args["text"]
    mode = args.get("mode", "").lower()
    if mode == "encode":
        return base64.b64encode(text.encode("utf-8")).decode("ascii")
    if mode == "decode":
        return base64.b64decode(text.encode("ascii")).decode("utf-8", errors="replace")
    # auto-detect: try decode first
    try:
        decoded = base64.b64decode(text.encode("ascii")).decode("utf-8")
        if all(c.isprintable() or c in "\n\r\t" for c in decoded) and len(decoded) > 0:
            return f"[decoded]: {decoded}"
    except Exception:
        pass
    return f"[encoded]: {base64.b64encode(text.encode('utf-8')).decode('ascii')}"
