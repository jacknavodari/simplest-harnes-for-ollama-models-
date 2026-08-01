@tool(
    name="color_convert",
    description="Convert colors between HEX, RGB, and HSL formats.",
    params={
        "color": {"type": "string", "description": "Color value: '#ff0000', 'rgb(255,0,0)', or 'hsl(0,100%,50%)'"}
    },
    required=["color"]
)
def tool_color_convert(args):
    import colorsys
    raw = args["color"].strip().lower()

    def parse_hex(s):
        s = s.lstrip("#")
        if len(s) == 3:
            s = "".join(c * 2 for c in s)
        return tuple(int(s[i:i+2], 16) for i in (0, 2, 4))

    def parse_rgb(s):
        s = s.replace("rgb(", "").replace(")", "")
        return tuple(int(x.strip()) for x in s.split(","))

    def parse_hsl(s):
        s = s.replace("hsl(", "").replace(")", "")
        parts = [x.strip().replace("%", "") for x in s.split(",")]
        h, sl, l = float(parts[0]), float(parts[1]), float(parts[2])
        r, g, b = colorsys.hls_to_rgb(h / 360, l / 100, sl / 100)
        return (int(r * 255), int(g * 255), int(b * 255))

    try:
        if raw.startswith("#"):
            r, g, b = parse_hex(raw)
        elif raw.startswith("rgb"):
            r, g, b = parse_rgb(raw)
        elif raw.startswith("hsl"):
            r, g, b = parse_hsl(raw)
        else:
            r, g, b = parse_hex(raw)
    except Exception:
        return f"Error: cannot parse color '{args['color']}'"

    h, l, s = colorsys.rgb_to_hls(r / 255, g / 255, b / 255)
    hsl = (int(h * 360), int(s * 100), int(l * 100))

    lines = [
        f"HEX: #{r:02x}{g:02x}{b:02x}",
        f"RGB: rgb({r}, {g}, {b})",
        f"HSL: hsl({hsl[0]}, {hsl[1]}%, {hsl[2]}%)",
    ]
    return "\n".join(lines)
