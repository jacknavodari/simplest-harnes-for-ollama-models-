"""find_python: locate a real python.exe without scanning the drive.

Ionel's PC (2026-12-31): python/py not on PATH, model wasted turns
guessing install locations. Check the standard places directly.
"""
import glob
import os
import shutil
import subprocess


def find_python(args):
    found = []
    for name in ("python", "python3", "py"):
        p = shutil.which(name)
        if p and "WindowsApps" not in p:
            found.append(p)
    if os.name == "nt":
        roots = [
            os.path.join(os.environ.get("LOCALAPPDATA", ""),
                         "Programs", "Python"),
            r"C:\Program Files\Python*",
            r"C:\Python*",
        ]
        for root in roots:
            for exe in sorted(glob.glob(os.path.join(root, "Python3*",
                                                     "python.exe")) +
                              glob.glob(os.path.join(root, "python.exe")),
                              reverse=True):
                if exe not in found:
                    found.append(exe)
    if not found:
        return ("Error: no Python found in PATH or standard install "
                "folders. Ask the user where Python is, or install it "
                "from python.org (tick 'Add to PATH').")
    lines = []
    for exe in found[:5]:
        try:
            v = subprocess.run([exe, "--version"], capture_output=True,
                               text=True, timeout=10)
            ver = (v.stdout or v.stderr).strip()
        except Exception as e:
            ver = f"(version check failed: {e})"
        lines.append(f"{exe}  [{ver}]")
    return ("Python found (use the full path in commands, quote it):\n"
            + "\n".join(lines))


TOOLS = [{
    "name": "find_python",
    "description": ("Locate python.exe (PATH, py launcher, standard "
                    "install folders) with versions. Use BEFORE any "
                    "python/pip/pyinstaller command if 'python' is "
                    "not recognized. Never scan the whole drive."),
    "params": {},
    "required": [],
    "fn": find_python,
}]
