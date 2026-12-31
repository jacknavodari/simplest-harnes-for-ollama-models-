"""run_tests: discover and run tests, return parsed failures."""
import re, subprocess, sys, os

@tool(name="run_tests", description="Run the project's tests (unittest test_*.py, or npm test) and return a short parsed result: pass count or failing tests with file/line.",
      params={"folder": {"type": "string", "description": "Folder to test (default working folder)"}})
def tool_run_tests(args):
    folder = os.path.abspath(args.get("folder") or ".")
    if any(f.startswith("test_") and f.endswith(".py") for f in os.listdir(folder)):
        py = sys.executable if not getattr(sys, "frozen", False) else (__import__("shutil").which("python") or sys.executable)
        cmd = [py, "-m", "unittest", "discover", "-v"]
    elif os.path.exists(os.path.join(folder, "package.json")):
        cmd = ["npm", "test", "--silent"]
    else:
        return f"No tests found in {folder} (no test_*.py, no package.json)."
    try:
        r = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:
        return "Error: tests timed out after 300s."
    out = r.stdout + r.stderr
    m = re.search(r"Ran (\d+) tests? in ([\d.]+)s", out)
    if r.returncode == 0:
        return f"TESTS PASS: {m.group(1)} tests in {m.group(2)}s." if m else "TESTS PASS.\n" + out[-1500:]
    fails = re.findall(r"^(?:FAIL|ERROR): (\S+)", out, re.M)
    lines = [f"TESTS FAIL ({len(fails)}): " + ", ".join(fails[:10])]
    for tb in re.findall(r'File "([^"]+)", line (\d+).*?\n\s*(\w+(?:Error|Exception)[^\n]*)', out):
        lines.append(f"  {tb[0]}:{tb[1]} {tb[2]}")
    return "\n".join(lines)[:4000] + "\n--- tail ---\n" + out[-2000:]
