"""run_snippet_task - build a small module by tested increments.

The old snippet runner needed a whole sibling engine. This one is
self-contained: it asks the local Ollama model for ONE small Python
module plus its tests as JSON, runs the tests in a throwaway folder,
feeds failures back for a repair round, and only writes the file into
the workspace once the tests pass. Nothing untested lands in the
project. Stdlib only, local model only.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

_OLLAMA = os.environ.get("AGENT_OLLAMA_HOST", "http://127.0.0.1:11434")


def _model():
    m = os.environ.get("AGENT_MODEL") or os.environ.get("OHP_MODEL")
    if m:
        return m
    for path, key in (("/api/ps", "models"), ("/api/tags", "models")):
        try:
            with urllib.request.urlopen(_OLLAMA + path, timeout=5) as r:
                models = json.loads(r.read()).get(key) or []
            for entry in models:
                name = entry.get("name") or entry.get("model") or ""
                if name and "embed" not in name:
                    return name
        except Exception:
            continue
    return None


def _ask(model, prompt):
    body = json.dumps({
        "model": model,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
        "messages": [
            {"role": "system", "content":
             "You write small, correct Python. Reply with ONLY a JSON "
             "object: {\"code\": \"<module code>\", \"tests\": \"<unittest "
             "code importing the module>\"}. No markdown fences."},
            {"role": "user", "content": prompt},
        ],
    }).encode()
    req = urllib.request.Request(
        _OLLAMA + "/api/chat", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = json.loads(r.read())
    return (data.get("message") or {}).get("content") or ""


def _extract_json(text):
    text = re.sub(r"```(?:json)?", "", text).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("model did not return JSON")
    obj = json.loads(text[start:end + 1])
    code, tests = obj.get("code") or "", obj.get("tests") or ""
    if not code.strip() or not tests.strip():
        raise ValueError("JSON missing 'code' or 'tests'")
    return code, tests


def _run_tests(module_name, code, tests, timeout=60):
    with tempfile.TemporaryDirectory(prefix="ohp_snippet_") as td:
        with open(os.path.join(td, module_name + ".py"), "w",
                  encoding="utf-8") as f:
            f.write(code)
        with open(os.path.join(td, "test_" + module_name + ".py"), "w",
                  encoding="utf-8") as f:
            f.write(tests)
        try:
            proc = subprocess.run(
                [(sys.executable if not getattr(sys, "frozen", False) else (__import__("shutil").which("python") or sys.executable)), "-m", "unittest", "-q"],
                cwd=td, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return False, f"tests timed out after {timeout}s"
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode == 0, out[-3000:]


@tool(
    name="run_snippet_task",
    description=(
        "Build a small Python module by tested increments: a local model "
        "writes the module plus unit tests, the tests run in a throwaway "
        "folder, failures are fed back for repair, and the file is only "
        "written into the workspace once tests pass. Use for self-contained "
        "functions/utilities with clear behaviour. For edits to existing "
        "code use edit_file instead."
    ),
    params={
        "task": {"type": "string",
                 "description": "What the module must do, precisely."},
        "module_name": {"type": "string",
                        "description": "File name without .py, e.g. 'price_calc'."},
        "output_dir": {"type": "string",
                       "description": "Folder to write into (default: current folder)."},
        "max_attempts": {"type": "integer",
                         "description": "Generate/repair rounds (default 4, max 8)."},
    },
    required=["task", "module_name"],
)
def tool_run_snippet_task(args):
    task = (args.get("task") or "").strip()
    name = re.sub(r"[^A-Za-z0-9_]", "_",
                  (args.get("module_name") or "").strip().removesuffix(".py"))
    if not task or not name or name[0].isdigit():
        return "Error: provide 'task' and a valid 'module_name'."
    try:
        attempts = max(1, min(int(args.get("max_attempts") or 4), 8))
    except (TypeError, ValueError):
        attempts = 4
    model = _model()
    if not model:
        return "Error: no local Ollama model found (is Ollama running?)."

    prompt = (f"Write a Python module named {name}.py.\nTask: {task}\n"
              f"Tests must import it as `import {name}` and cover the "
              "main behaviour plus edge cases.")
    feedback = ""
    last_out = ""
    for attempt in range(1, attempts + 1):
        try:
            code, tests = _extract_json(_ask(model, prompt + feedback))
        except Exception as e:
            feedback = f"\n\nPrevious reply was unusable: {e}. Reply with the JSON object only."
            last_out = str(e)
            continue
        ok, out = _run_tests(name, code, tests)
        last_out = out
        if ok:
            out_dir = (args.get("output_dir") or os.getcwd()).strip()
            os.makedirs(out_dir, exist_ok=True)
            dest = os.path.join(out_dir, name + ".py")
            test_dest = os.path.join(out_dir, "test_" + name + ".py")
            with open(dest, "w", encoding="utf-8") as f:
                f.write(code if code.endswith("\n") else code + "\n")
            with open(test_dest, "w", encoding="utf-8") as f:
                f.write(tests if tests.endswith("\n") else tests + "\n")
            return (f"Done in {attempt} attempt(s) with {model}. Tests pass.\n"
                    f"Wrote {dest} and {test_dest}.\n{out}")
        feedback = (f"\n\nPrevious attempt failed its tests:\n{out}\n"
                    "Fix the code (or the tests if they are wrong) and "
                    "reply with the full corrected JSON object.")
    return (f"Error: no passing version after {attempts} attempt(s); "
            f"nothing was written. Last failure:\n{last_out}")
