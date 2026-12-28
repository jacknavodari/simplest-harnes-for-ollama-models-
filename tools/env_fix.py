import subprocess
import os
import glob as globmod
try:
    import winreg
except ImportError:  # non-Windows: tools report instead of crashing the loader
    winreg = None


def _find_python():
    """Search for Python installations on the system."""
    candidates = []

    # Check common install locations
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    for version_dir in globmod.glob(os.path.join(local_appdata, "Programs", "Python", "Python*")):
        exe = os.path.join(version_dir, "python.exe")
        if os.path.isfile(exe):
            candidates.append(exe)

    # Check Program Files
    for prog_dir in [os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", "")]:
        for py_dir in globmod.glob(os.path.join(prog_dir, "Python*")):
            exe = os.path.join(py_dir, "python.exe")
            if os.path.isfile(exe):
                candidates.append(exe)

    # Check if python is already on PATH
    for dir_entry in os.environ.get("PATH", "").split(";"):
        exe = os.path.join(dir_entry.strip(), "python.exe")
        if os.path.isfile(exe) and exe not in candidates:
            candidates.append(exe)

    return candidates


def _find_in_path(cmd):
    """Check if a command exists on PATH."""
    for dir_entry in os.environ.get("PATH", "").split(";"):
        if os.path.isfile(os.path.join(dir_entry.strip(), cmd)):
            return True
    return False


def _get_user_path():
    """Read the user PATH from the registry."""
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment")
        value, _ = winreg.QueryValueEx(key, "Path")
        winreg.CloseKey(key)
        return value
    except OSError:
        return ""


def _set_user_path(new_path):
    """Write the user PATH to the registry."""
    key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_SET_VALUE)
    winreg.SetValueEx(key, "Path", 0, winreg.REG_EXPAND_SZ, new_path)
    winreg.CloseKey(key)
    # NOTE: no setx here - it truncates PATH at 1024 chars and can
    # destroy a long PATH. Registry write above is the real update.


@tool(
    name="find_python",
    description="Find all Python installations on the system. Returns paths to python.exe files found.",
    params={},
    required=[]
)
def tool_find_python(args):
    found = _find_python()
    if not found:
        return "No Python installations found."
    return "Python installations found:\n" + "\n".join(f"  {p}" for p in found)


@tool(
    name="fix_path",
    description="Add a directory to the user PATH environment variable without removing existing entries. Safe to call multiple times.",
    params={
        "dir_path": {"type": "string", "description": "Full directory path to add to PATH (e.g. C:\\Python313\\Scripts)"}
    },
    required=["dir_path"]
)
def tool_fix_path(args):
    dir_path = args.get("dir_path", "").strip().rstrip("\\")
    if not dir_path:
        return "Error: no path provided."
    if not os.path.isdir(dir_path):
        return f"Error: directory not found: {dir_path}"

    if winreg is None:
        return "Error: fix_path is Windows-only."
    current = _get_user_path()
    if dir_path.lower() in [e.strip().lower() for e in current.split(";")]:
        return f"Already in PATH: {dir_path}"

    new_path = current.rstrip(";") + ";" + dir_path
    _set_user_path(new_path)
    return f"Added to PATH: {dir_path}\nRestart your terminal for changes to take effect."


@tool(
    name="fix_python_path",
    description="Auto-detect Python installations and add their directory and Scripts folder to PATH if missing.",
    params={},
    required=[]
)
def tool_fix_python_path(args):
    found = _find_python()
    if not found:
        return "No Python installations found. Install Python first."

    current = _get_user_path()
    added = []

    for exe in found:
        py_dir = os.path.dirname(exe)
        scripts_dir = os.path.join(py_dir, "Scripts")

        for d in [py_dir, scripts_dir]:
            if os.path.isdir(d) and d.lower() not in current.lower():
                current = current.rstrip(";") + ";" + d
                added.append(d)

    if not added:
        return "Python directories are already in PATH."

    _set_user_path(current)
    return "Added to PATH:\n" + "\n".join(f"  {d}" for d in added) + "\nRestart your terminal for changes to take effect."


@tool(
    name="check_command",
    description="Check if a command/executable exists on the system PATH.",
    params={
        "command": {"type": "string", "description": "Command to check (e.g. 'python', 'git', 'node')"}
    },
    required=["command"]
)
def tool_check_command(args):
    cmd = args.get("command", "").strip()
    if not cmd:
        return "Error: no command provided."

    import shutil as _shutil
    found = _shutil.which(cmd)
    if found:
        return f"{cmd} is available on PATH: {found}"
    if os.name == "nt" and not cmd.endswith(".exe"):
        cmd += ".exe"
        if _find_in_path(cmd):
            return f"{cmd} is available on PATH."

    # Try where command
    try:
        result = subprocess.run(["where", cmd.replace(".exe", "")], capture_output=True, text=True)
        if result.returncode == 0:
            return f"{cmd} found:\n{result.stdout.strip()}"
    except Exception:
        pass

    return f"{cmd} not found on PATH."


@tool(
    name="fix_env",
    description="Diagnose and fix common environment issues: missing Python, missing Git, broken PATH entries. Auto-fixes what it can.",
    params={
        "issue": {"type": "string", "description": "Description of the problem (e.g. 'python not found', 'git missing', 'PATH broken')"}
    },
    required=["issue"]
)
def tool_fix_env(args):
    issue = args.get("issue", "").lower().strip()
    results = []

    if "python" in issue:
        # Find and fix Python
        found = _find_python()
        if not found:
            results.append("No Python found. Download from https://www.python.org/downloads/")
        else:
            results.append(f"Found Python: {found[0]}")
            current = _get_user_path()
            py_dir = os.path.dirname(found[0])
            scripts_dir = os.path.join(py_dir, "Scripts")
            added = []
            for d in [py_dir, scripts_dir]:
                if os.path.isdir(d) and d.lower() not in current.lower():
                    current = current.rstrip(";") + ";" + d
                    added.append(d)
            if added:
                _set_user_path(current)
                results.append("Added to PATH: " + ", ".join(added))
            else:
                results.append("Python is already on PATH.")
        return "\n".join(results)

    if "git" in issue:
        if _find_in_path("git.exe"):
            return "Git is already on PATH."
        # Try common install locations
        for prog in [os.environ.get("PROGRAMFILES", ""), os.environ.get("PROGRAMFILES(X86)", "")]:
            git_exe = os.path.join(prog, "Git", "cmd", "git.exe")
            if os.path.isfile(git_exe):
                current = _get_user_path()
                git_dir = os.path.dirname(git_exe)
                if git_dir.lower() not in current.lower():
                    _set_user_path(current.rstrip(";") + ";" + git_dir)
                    return f"Git found at {git_exe} and added to PATH."
                return f"Git found at {git_exe} but not on PATH. Restart terminal."
        return "Git not found. Download from https://git-scm.com/download/win"

    # Generic: just report what's available
    checks = ["python", "git", "node", "java"]
    for cmd in checks:
        if _find_in_path(cmd + ".exe"):
            results.append(f"  {cmd}: OK")
        else:
            results.append(f"  {cmd}: MISSING")
    return "Environment check:\n" + "\n".join(results)
