@tool(
    name="sys_info",
    description="Show CPU, RAM, and disk usage at a glance.",
    params={
        "drive": {"type": "string", "description": "Drive letter to check (default C:)"}
    },
    required=[]
)
def tool_sys_info(args):
    import os
    import shutil

    drive = (args.get("drive") or "C:").rstrip("\\")
    disk_path = f"{drive}\\" if os.name == "nt" else "/"
    lines = []
    try:
        import psutil
        lines.append(f"CPU: {psutil.cpu_percent(interval=0.5)}%")
        mem = psutil.virtual_memory()
        lines.append(
            f"RAM: {mem.percent}% used, {mem.available // (1024**3)} GB "
            f"available / {mem.total // (1024**3)} GB total")
        disk = psutil.disk_usage(disk_path)
    except ImportError:
        # Stdlib fallback: psutil is optional, the tool must not crash.
        lines.append(f"CPU: {os.cpu_count()} cores (install psutil for %)")
        try:
            if os.name == "nt":
                import ctypes
                class _Mem(ctypes.Structure):
                    _fields_ = [("dwLength", ctypes.c_ulong),
                                ("dwMemoryLoad", ctypes.c_ulong),
                                ("ullTotalPhys", ctypes.c_ulonglong),
                                ("ullAvailPhys", ctypes.c_ulonglong),
                                ("ullTotalPageFile", ctypes.c_ulonglong),
                                ("ullAvailPageFile", ctypes.c_ulonglong),
                                ("ullTotalVirtual", ctypes.c_ulonglong),
                                ("ullAvailVirtual", ctypes.c_ulonglong),
                                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
                stat = _Mem()
                stat.dwLength = ctypes.sizeof(_Mem)
                ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
                lines.append(
                    f"RAM: {stat.dwMemoryLoad}% used, "
                    f"{stat.ullAvailPhys // (1024**3)} GB available / "
                    f"{stat.ullTotalPhys // (1024**3)} GB total")
            else:
                total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
                lines.append(f"RAM: {total // (1024**3)} GB total")
        except Exception:
            lines.append("RAM: unavailable")
        disk = shutil.disk_usage(disk_path)
    pct = round(disk.used / disk.total * 100, 1) if disk.total else 0
    label = drive if os.name == "nt" else "/"
    lines.append(
        f"Disk ({label}): {pct}% used, {disk.free // (1024**3)} GB free / "
        f"{disk.total // (1024**3)} GB total")
    return "\n".join(lines)
