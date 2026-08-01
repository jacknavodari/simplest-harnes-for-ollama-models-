@tool(
    name="sys_info",
    description="Show CPU, RAM, and disk usage at a glance.",
    params={
        "drive": {"type": "string", "description": "Drive letter to check (default C:)"}
    },
    required=[]
)
def tool_sys_info(args):
    import psutil
    drive = args.get("drive", "C:").rstrip("\\")
    cpu = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    try:
        disk = psutil.disk_usage(f"{drive}\\")
        disk_str = f"Disk ({drive}): {disk.percent}% used, {disk.free // (1024**3)} GB free / {disk.total // (1024**3)} GB total"
    except Exception:
        disk_str = f"Disk ({drive}): unavailable"
    lines = [
        f"CPU: {cpu}%",
        f"RAM: {mem.percent}% used, {mem.available // (1024**3)} GB available / {mem.total // (1024**3)} GB total",
        disk_str,
    ]
    return "\n".join(lines)
