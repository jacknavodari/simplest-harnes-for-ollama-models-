"""Blood language support (anomalyco/blood, agent-first systems
language, pre-alpha). blood_check runs the fast compiler check;
blood_guide prints the language rules for the model."""
import shutil, subprocess

_INSTALL = ("Blood not installed. Install (pre-alpha, Windows experimental): "
            "see https://blood-lang.org - then re-run. "
            "Do not use Blood crypto/TLS in production (unaudited).")

def _blood(*args):
    exe = shutil.which("blood")
    if not exe:
        return _INSTALL
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return "Error: blood timed out after 120s."
    out = (r.stdout + r.stderr).strip()
    return (out[:8000] or "(no output)") + ("" if r.returncode == 0 else f"\n[exit {r.returncode}]")

@tool(name="blood_check", description="Fast-check Blood code with the Blood compiler (incremental, diagnostics name the fix). Run after every Blood edit.",
      params={"path": {"type": "string", "description": "File or folder to check (default .)"}})
def tool_blood_check(args):
    return _blood("check", str(args.get("path") or "."))

@tool(name="blood_guide", description="Print the Blood language guide (rules + examples). Read this BEFORE writing Blood code - models have seen little Blood in training.",
      params={})
def tool_blood_guide(args):
    return _blood("guide")
