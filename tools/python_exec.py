# -*- coding: utf-8 -*-
"""python_exec tool — a persistent IPython session for the AI model.

Lets the model run real Python interactively: state (variables, imports)
persists between calls, IPython magics (%time, !dir, ...) work, and results
are captured and returned to the model. Execution happens in a separate
worker subprocess so a runaway script can be killed without harming the
harness. Falls back to a stdlib interpreter if IPython is not installed.
"""

import json
import os
import queue
import subprocess
import sys
import threading

if "tool" not in globals():
    def tool(name=None, description=None, params=None, required=None):
        def decorator(fn):
            return fn
        return decorator

_WORKER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "_py_exec_worker.py")
DEFAULT_TIMEOUT = 60
MAX_TIMEOUT = 600
RESULT_LIMIT = 8000

_worker = None          # Popen handle of the persistent worker
_worker_lock = threading.RLock()  # reset path re-enters via _call_worker
_q = None               # queue.Queue of lines read from the worker's stdout
_reader = None          # daemon thread pumping worker stdout into _q


def _start_worker():
    global _worker, _q, _reader
    _stop_worker()
    _q = queue.Queue()
    _worker = subprocess.Popen(
        [(sys.executable if not getattr(sys, "frozen", False)
          else (__import__("shutil").which("python") or sys.executable)),
         "-u", _WORKER_PATH],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    def _pump():
        try:
            for line in _worker.stdout:
                _q.put(line)
        except Exception:
            pass

    _reader = threading.Thread(target=_pump, daemon=True)
    _reader.start()


def _stop_worker():
    global _worker, _q, _reader
    w = _worker
    _worker = None
    if w is not None:
        try:
            w.kill()
        except Exception:
            pass


def _call_worker(code, timeout):
    """Send one code chunk to the worker and return the parsed response dict."""
    global _worker
    req = json.dumps({"code": code, "timeout": timeout})
    with _worker_lock:
        if _worker is None or _worker.poll() is not None:
            _start_worker()
        try:
            _worker.stdin.write(req + "\n")
            _worker.stdin.flush()
        except Exception:
            # Pipe died under us — restart once and retry.
            _start_worker()
            try:
                _worker.stdin.write(req + "\n")
                _worker.stdin.flush()
            except Exception as e:
                return {"ok": False, "error": "worker pipe failed: %s" % e}
        try:
            line = _q.get(timeout=timeout + 3)  # small slop for worker startup/pipe
        except queue.Empty:
            _stop_worker()
            return {"ok": False,
                    "error": ("Timed out after %ds of work and was killed to protect "
                              "the harness. Session state was LOST. Retry with faster "
                              "code, print() intermediate values, or pass a larger "
                              "'timeout' (max %d)." % (timeout, MAX_TIMEOUT))}
        try:
            return json.loads(line)
        except Exception as e:
            return {"ok": False, "error": "bad worker response: %s" % e}


@tool(
    name="python_exec",
    description=(
        "Run Python code in a persistent IPython session. State (variables, imports) "
        "persists between calls, so you can build computations step by step and read "
        "previous results. IPython magic commands work too (e.g. %time, !dir). "
        "The last expression's value is shown as Out[n]. The code must not read from "
        "stdin (no input()). If the code runs longer than "
        "'timeout' seconds it is killed and the session state is lost. Set 'reset' to "
        "true to start a fresh session. Prefer this over run_command for calculations, "
        "data processing, testing algorithms, or any Python work."
    ),
    params={
        "code": {"type": "string",
                 "description": "Python code to execute in the persistent IPython session"},
        "timeout": {"type": "number",
                    "description": "Max seconds to wait before killing the run (default 60, max 600)"},
        "reset": {"type": "boolean",
                  "description": "Start a fresh session before running this code (default false)"},
    },
    required=["code"],
)
def tool_python_exec(args):
    code = args.get("code") or ""
    if not code.strip():
        return "Error: provide Python code to run."
    try:
        timeout = int(args.get("timeout") or DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    timeout = max(1, min(timeout, MAX_TIMEOUT))
    if str(args.get("reset")).lower() in ("1", "true", "yes"):
        with _worker_lock:
            _stop_worker()
    result = _call_worker(code, timeout)
    if not result.get("ok"):
        return result.get("error", "python_exec failed")
    out = (result.get("out") or "").rstrip()
    err = (result.get("err") or "").rstrip()
    parts = []
    if out:
        parts.append(out)
    if err:
        if parts:
            parts.append("--- traceback / stderr ---")
        parts.append(err)
    text = "\n".join(parts).strip()
    if not text:
        text = "(no output)"
    if len(text) > RESULT_LIMIT:
        text = text[:RESULT_LIMIT] + "\n...[result truncated]"
    return text
