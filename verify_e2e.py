"""End-to-end verification: simulate the exact user flows that broke.

Run before EVERY release:  python verify_e2e.py
Exits non-zero if any step fails. No Ollama needed - tool calls are
simulated the way a small local model makes them (no plan_edit,
empty args, early stop, placeholder attributes, steering, queue).
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(tempfile.mkdtemp(prefix="ohp-e2e-"))
import agent  # noqa: E402

agent.load_plugins()
FAIL = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" - {detail}" if detail and not cond else ""))
    if not cond:
        FAIL.append(name)


# 1. Calendar flow: create skeleton, edit WITHOUT plan_edit, insert, finish
r = agent.exec_tool("create_file", {"path": "calendar.html", "content":
    '<!DOCTYPE html><html><head><style>/* CSS */</style></head>'
    '<body><input placeholder="New event..."></body></html>'})
check("create skeleton", "Created" in r, r)
r = agent.exec_tool("edit_file", {"path": "calendar.html",
    "old_text": "/* CSS */", "new_text": "body{font-family:system-ui}"})
check("edit without plan_edit (no plan-guard block)", "Replaced" in r, r)
r = agent.exec_tool("insert_before", {"path": "calendar.html",
    "before_text": "</body>",
    "new_text": "<script>let x=1</script>"})
check("insert_before section", "Inserted" in r, r)
check("guard: finished app with placeholder attr passes",
      agent.unfinished_work("Done!", 3, ["calendar.html"]) is None)
open("half.html", "w").write("<html><body><script></script></body></html>")
check("guard: empty script caught",
      agent.unfinished_work("Done!", 1, ["half.html"]) is not None)

# 2. Empty tool args -> clear error, not KeyError
r = agent.exec_tool("run_command", {})
check("missing-arg error is clear", "needs argument" in r, r)

# 3. Steering + queue parsing
agent.steer("make it dark")
msgs = [{"role": "user", "content": "build app"}]
check("steering drains into conversation",
      agent.drain_steering(msgs) == 1 and "STEERING" in msgs[-1]["content"])
w = agent.KeyWatcher(lambda: None)
for ch in "!use blue":
    w.feed_key(ch)
w.feed_key("\r")
check("CLI ! = steer, not queue", w.queued == [] and agent.drain_steering([]) == 1)
for ch in "next prompt":
    w.feed_key(ch)
w.feed_key("\r")
check("CLI plain Enter = queue", w.queued == ["next prompt"])

# 4. Context budget: huge history trims to fit num_ctx
big = [{"role": "system", "content": "sys " * 500}] + \
      [{"role": "user", "content": "x" * 3000} for _ in range(30)]
trimmed = agent.trim_messages(big, "qwen4:latest")
chars = sum(len(m["content"]) for m in trimmed)
check("history trims inside context budget", chars < 26000, f"{chars} chars")

# 5. Blood support present and graceful without Blood installed
agent.set_permission_mode("plan")
_plan_sys = agent.system_with_memory("x")
check("plan mode: collaborative Q&A guidance",
      "PLAN MODE" in _plan_sys and "ONE question at a time" in _plan_sys
      and "ask_user" in _plan_sys)
check("plan mode: ask_user in core tools", "ask_user" in agent._CORE_TOOLS)
agent.set_permission_mode("auto")
r = agent.exec_tool("run_command", {"command": "where /R C:\\ python.exe"})
check("watchdog blocks whole-drive scan", "watchdog" in r, r[:80])
check("blood tools registered",
      "blood_check" in agent.TOOL_REGISTRY and "blood_guide" in agent.TOOL_REGISTRY)
check("model told about Blood in system prompt",
      "blood_guide" in agent.system_with_memory("x"))
r = agent.exec_tool("create_from_template", {"template": "blood-app", "name": "hello-blood"})
check("blood template creates", "Created" in r, r)
check("auto-verify detects .blood", agent.detect_verify_command("hello-blood") == "blood check .")

# 6. Command re-run is real (no stale cache)
a = agent.exec_tool("run_command", {"command": "echo verify-run"})
b = agent.exec_tool("run_command", {"command": "echo verify-run"})
check("same command runs twice for real", a.strip() == b.strip() == "verify-run")

# 7. Self-check: every tool schema/group/gating valid
check("ohp --check clean", agent.self_check() == [], str(agent.self_check()))

# 8. Tool-schema budget: a turn must fit context (2026-12-28 flower/blood)
import json as _json
for q in ("can you make some code in blood",
          "add background to that html app search web for picture with flower",
          "create calendar app"):
    tok = len(_json.dumps(agent.select_tools(q))) // 4
    check(f"schema budget: {q[:28]}", tok < 3500, f"{tok} tok")
check("blood tools sent on blood turn",
      "blood_guide" in [t["function"]["name"] for t in agent.select_tools("code in blood")])

# 9. Eval pack: Ionel's exact failing prompts (2026-12-28)
check("eval blood prompt offers blood_guide",
      "blood_guide" in [t["function"]["name"] for t in agent.select_tools("can you make some code in blood")])
check("eval flower prompt offers web_search+download_url",
      {"web_search","download_url"} <= {t["function"]["name"] for t in agent.select_tools("add background to that html app search web for picture with flower")})
check("eval num_ctx floor", agent.suggested_num_ctx("m", 8) >= 4096)

# 10. ask_user interaction (2026-12-29)
agent._ASK_HANDLER = lambda q, o: o[0]
check("ask_user returns answer",
      agent.exec_tool("ask_user", {"question": "Dark?", "options": "Dark|Light"}) == "User answered: Dark")
check("ask_user in core tools",
      "ask_user" in [t["function"]["name"] for t in agent.select_tools("create app")])

# 11. Subagent worker: own context, only result returns (2026-12-30)
agent.selected_model_name = "fake"
_seq = []
def _fake_chat(model, messages, use_tools=True, stream_to_stdout=True, tools=None, **k):
    _seq.append(1)
    if len(_seq) == 1:
        return {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "create_file",
                          "arguments": {"path": "w.txt", "content": "x"}}}]}
    return {"role": "assistant", "content": "done w.txt"}
_real_chat = agent.chat
agent.chat = _fake_chat
try:
    out = agent.exec_tool("spawn_worker", {"task": "make w.txt", "role": "w1"})
finally:
    agent.chat = _real_chat
check("worker result returns to capo", "done w.txt" in out, out)
check("worker depth restored", agent._WORKER_DEPTH == 0)

print()
if FAIL:
    print(f"E2E FAILED: {len(FAIL)} step(s): {', '.join(FAIL)}")
    sys.exit(1)
print("E2E ALL PASS - safe to release")
