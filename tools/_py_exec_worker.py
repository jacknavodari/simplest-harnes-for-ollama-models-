# -*- coding: utf-8 -*-
"""Worker process for the python_exec tool.

Reads JSON lines from stdin:
    {"code": "...", "quit": false}
Writes one JSON line per request to stdout:
    {"ok": true,  "out": "...", "err": "..."}
    {"ok": false, "error": "..."}

State (variables, imports) lives in this process, so it persists between
tool calls. Runs under IPython when available, otherwise falls back to the
stdlib InteractiveInterpreter. Launched with -u (unbuffered) by python_exec.py.
"""

import ast
import contextlib
import io
import json
import sys
import traceback

# The child's pipes may default to the ANSI codepage on Windows; force UTF-8
# on both ends so non-ASCII code/output survive the round trip.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")

USE_IPYTHON = True
try:
    from IPython.core.interactiveshell import InteractiveShell

    _shell = InteractiveShell.instance()
except Exception as _ipy_err:  # pragma: no cover - depends on environment
    USE_IPYTHON = False
    import code as _code

    _ns = {}
    _interp = _code.InteractiveInterpreter(locals=_ns)

OUT_LIMIT = 6000  # chars of stdout/stderr per call, to protect model context


def _fmt_exc(e):
    tb = getattr(e, "__traceback__", None)
    return "".join(traceback.format_exception(type(e), e, tb))


def run(code):
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            if USE_IPYTHON:
                # IPython already writes a formatted traceback to stderr on
                # error, which is captured above — no need to format again.
                _shell.run_cell(code, store_history=True)
            else:
                # Echo the last expression's value, IPython-style.
                tree = ast.parse(code)
                if tree.body and isinstance(tree.body[-1], ast.Expr):
                    last = tree.body.pop()
                    if tree.body:
                        _interp.runcode(compile(tree, "<cell>", "exec"))
                    val = eval(compile(ast.Expression(last.value),
                                       "<cell>", "eval"), _ns)
                    if val is not None:
                        print(repr(val))
                else:
                    _interp.runcode(code)
    except BaseException as e:  # SystemExit and friends must not kill the worker
        err.write(_fmt_exc(e))
    o, e = out.getvalue(), err.getvalue()
    if len(o) > OUT_LIMIT:
        o = o[:OUT_LIMIT] + "\n...[output truncated at %d chars]" % OUT_LIMIT
    if len(e) > OUT_LIMIT:
        e = e[:OUT_LIMIT] + "\n...[error truncated at %d chars]" % OUT_LIMIT
    return {"ok": True, "out": o, "err": e}


for _line in sys.stdin:
    _line = _line.strip()
    if not _line:
        continue
    try:
        _req = json.loads(_line)
        if _req.get("quit"):
            break
        _result = run(_req.get("code", ""))
    except BaseException as _e:
        _result = {"ok": False, "error": _fmt_exc(_e)}
    sys.stdout.write(json.dumps(_result, ensure_ascii=False) + "\n")
    sys.stdout.flush()
