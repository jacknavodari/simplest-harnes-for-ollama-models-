"""OHP harness eval: fake-model scenarios from real failures.

Run: python eval_harness.py   (exit 1 on any failure)
Each scenario is a failure Ionel actually hit, encoded forever.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402

agent.load_plugins()
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name +
          (f" - {detail}" if detail and not cond else ""))
    if not cond:
        fails.append(name)


with tempfile.TemporaryDirectory() as td:
    os.chdir(td)
    # truncated GUI file must block "done"
    open("app.py", "w").write(
        "import customtkinter as ctk\nclass App(ctk.CTk):\n"
        "    def f(self):\n")
    check("truncated file blocks done",
          "does not even parse" in
          (agent.unfinished_work("done", True, ["app.py"]) or ""))
    # GUI without entry point blocks done
    open("app.py", "w").write(
        "import customtkinter as ctk\nclass App(ctk.CTk): pass\n")
    check("no entry point blocks done",
          "NO entry point" in
          (agent.unfinished_work("done", True, ["app.py"]) or ""))
    # complete GUI passes
    open("app.py", "a").write(
        "if __name__ == '__main__':\n    App().mainloop()\n")
    check("complete GUI passes",
          agent.unfinished_work("done", True, ["app.py"]) is None)
    # empty args repaired from last file
    agent.exec_tool("file_exists", {"path": "app.py"})
    r = agent.exec_tool("read_file", {})
    check("empty read_file repaired", "customtkinter" in r)
    # alias keys repaired
    r = agent.exec_tool("file_exists", {"filename": "app.py"})
    check("alias filename->path", "Error" not in r[:10], r[:60])
    # JSON-string args repaired
    r = agent.exec_tool("file_exists", '{"path": "app.py"}')
    check("json-string args", "Error" not in r[:10], r[:60])
    # loop breaker
    for _ in range(3):
        r = agent.exec_tool("file_exists", {"path": "nope.txt"})
    check("loop breaker", "loop breaker" in r)
    # whole-drive scan blocked
    r = agent.exec_tool("run_command",
                        {"command": "where /R C:\\ python.exe"})
    check("drive scan blocked", "watchdog" in r)
    # plan checklist enforced
    agent.write_plan_checklist("test", ["step one", "step two"])
    check("open plan steps block done",
          "open steps" in
          (agent.unfinished_work("done", True, []) or ""))
    # edit feedback: breaking a .py reports instantly
    r = agent.exec_tool("create_file",
                        {"path": "broken.py", "content": "def f(:\n"})
    check("broken write refused/feedback",
          "syntax" in r.lower() or "[verify]" in r, r[:80])
    # work backup written
    check("work backup exists",
          os.path.isfile(os.path.join(".ohp", "work-backup.md")))

print("EVAL ALL PASS" if not fails else f"EVAL FAILED: {fails}")
sys.exit(1 if fails else 0)
