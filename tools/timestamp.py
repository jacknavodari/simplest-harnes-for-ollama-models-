@tool(
    name="timestamp",
    description="Get current timestamp in various formats.",
    params={
        "format": {"type": "string", "description": "Format: 'iso', 'unix', 'file', 'full', 'time' (default 'full')"}
    },
    required=[]
)
def tool_timestamp(args):
    from datetime import datetime
    fmt = args.get("format", "full").lower()
    now = datetime.now()
    formats = {
        "iso": now.isoformat(),
        "unix": str(int(now.timestamp())),
        "file": now.strftime("%Y%m%d_%H%M%S"),
        "full": now.strftime("%Y-%m-%d %H:%M:%S"),
        "time": now.strftime("%H:%M:%S"),
        "date": now.strftime("%Y-%m-%d"),
    }
    if fmt in formats:
        return formats[fmt]
    lines = [f"ISO:   {formats['iso']}", f"Unix:  {formats['unix']}", f"File:  {formats['file']}", f"Full:  {formats['full']}", f"Date:  {formats['date']}", f"Time:  {formats['time']}"]
    return "\n".join(lines)
