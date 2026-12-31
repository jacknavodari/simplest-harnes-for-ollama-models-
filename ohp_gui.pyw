#!/usr/bin/env pythonw
"""
OHP GUI - the same OHP agent, in a native window, with NO console.

Double-click this file (or ohp-gui.bat) and only the window opens:
no CLI/black window hanging in the background, and commands the
agent runs do not flash console windows either (CREATE_NO_WINDOW).

It reuses agent.py as the core - same tools, memory, session,
permission modes and verify/completion guards as CLI and web.
Stdlib only (tkinter). Windows-first, runs anywhere tkinter does.
"""
import json
import os
import queue
import subprocess
import sys
import threading

# --- no console windows from child processes (Windows) ---
if sys.platform == "win32":
    _CREATE_NO_WINDOW = 0x08000000
    _orig_popen = subprocess.Popen

    class _NoWindowPopen(_orig_popen):
        def __init__(self, *args, **kwargs):
            kwargs["creationflags"] = (
                kwargs.get("creationflags", 0) | _CREATE_NO_WINDOW)
            super().__init__(*args, **kwargs)

    subprocess.Popen = _NoWindowPopen

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# pythonw has no stdout/stderr; agent.py prints progress. Send it to a
# log file next to the session instead of crashing on print().
if sys.stdout is None or sys.stderr is None:
    try:
        _logdir = os.path.join(os.getcwd(), ".ohp")
        os.makedirs(_logdir, exist_ok=True)
        _log = open(os.path.join(_logdir, "gui.log"), "a",
                    encoding="utf-8", buffering=1)
    except OSError:
        _log = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log

import agent  # noqa: E402


def init_core(confirm_handler=None, ask_handler=None):
    """Load plugins/tools and wire GUI dialogs into the core."""
    agent.load_plugins()
    agent.TOOLS = agent.build_tool_schemas()
    if confirm_handler is not None:
        agent._CONFIRM_HANDLER = confirm_handler
        agent.confirm_destructive = confirm_handler
    if ask_handler is not None:
        agent._ASK_HANDLER = ask_handler
    return len(agent.TOOL_REGISTRY)


def default_model():
    models = agent.list_all_models()
    # Ionel's pick: qwen4:latest first when present (2026-12-31),
    # then any tools-capable model, then whatever exists.
    for want in ("qwen4:latest", "qwen4"):
        hit = next((m for m in models if m.get("full") == want), None)
        if hit:
            return hit["full"]
    chosen = next((m for m in models
                   if m.get("tools") and not m.get("embedding")),
                  models[0] if models else None)
    return chosen["full"] if chosen else ""


def run_turn(message, model, emit):
    """One full agent turn, same loop as the web UI.

    emit(event_dict) receives: token / tool / verify / done / error /
    stopped events. Runs in a worker thread; emit must be thread-safe.
    """
    try:
        system_prompt = agent.load_instructions(agent.instructions_file)
    except FileNotFoundError:
        system_prompt = "You are a helpful assistant."
    msgs = [{"role": "system",
             "content": agent.system_with_memory(system_prompt)}]
    msgs.extend(agent.load_session())
    msgs.append({"role": "user", "content": message})
    agent._INTERRUPT.clear()

    def ask(msgs_, use_tools=True, tools=None):
        return agent.chat(
            model, msgs_, use_tools=use_tools, tools=tools,
            stream_to_stdout=False,
            on_token=lambda d: emit({"type": "token", "content": d}))

    try:
        msgs = agent.maybe_compact(msgs, model)
        recent_user = " ".join(
            str(m.get("content") or "")
            for m in msgs[-6:] if m.get("role") == "user")
        turn_tools = agent.select_tools(recent_user)
        agent.drain_steering(msgs)
        msg = ask(msgs, use_tools=agent.needs_tools(message),
                  tools=turn_tools)
        content = msg.get("content", "")
        tool_calls = msg.get("tool_calls", [])
        edits_made, edited_paths = 0, []
        verify_done, nudges, iters = False, 0, 0

        while iters < 80 and (tool_calls or (edits_made and not verify_done)
                              or (nudges < 8 and agent.unfinished_work(
                                  content, edits_made, edited_paths))):
            iters += 1
            if tool_calls:
                msgs.append({"role": "assistant", "content": content,
                             "tool_calls": tool_calls})
                for tc in tool_calls:
                    fn = tc["function"]
                    tname, targs = fn["name"], fn["arguments"]
                    if isinstance(targs, str):
                        try:
                            targs = json.loads(targs)
                        except (json.JSONDecodeError, TypeError):
                            targs = {}
                    if agent._INTERRUPT.is_set():
                        raise agent.AgentInterrupted(content)
                    emit({"type": "tool_start", "name": tname})
                    tresult = str(agent.exec_tool(tname, targs))
                    if tname in agent._EDIT_TOOLS \
                            and not tresult.startswith("Error"):
                        edits_made += 1
                        edited_paths.append(
                            (targs or {}).get("path")
                            or (targs or {}).get("destination"))
                    emit({"type": "tool", "name": tname,
                          "result": tresult[:1000]})
                    if len(tresult) > 8000:
                        tresult = tresult[:8000] + \
                            "\n...(truncated at 8,000 chars)"
                    msgs.append({"role": "tool", "content": tresult})
                agent.drain_steering(msgs)
                msg = ask(msgs, tools=turn_tools)
                content = msg.get("content", "")
                tool_calls = msg.get("tool_calls", [])
                continue
            if edits_made and not verify_done:
                verify_done = True
                result = agent.run_verify(
                    agent.verify_cwd_for(edited_paths))
                if result is not None:
                    ok, report = result
                    emit({"type": "verify",
                          "content": report.splitlines()[0]})
                    if not ok:
                        msgs.append({"role": "assistant",
                                     "content": content})
                        msgs.append({"role": "user", "content":
                                     report + "\nFix the failure, "
                                              "then finish."})
                        agent.drain_steering(msgs)
                        msg = ask(msgs, tools=turn_tools)
                        content = msg.get("content", "")
                        tool_calls = msg.get("tool_calls", [])
                        continue
            reason = agent.unfinished_work(content, edits_made,
                                           edited_paths)
            if not reason or nudges >= 8:
                break
            nudges += 1
            emit({"type": "verify",
                  "content": f"Not finished: {reason} - "
                             f"continuing ({nudges}/8)"})
            msgs.append({"role": "assistant", "content": content})
            msgs.append({"role": "user",
                         "content": agent._continue_nudge(reason)})
            agent.drain_steering(msgs)
            msg = ask(msgs, tools=turn_tools)
            content = msg.get("content", "")
            tool_calls = msg.get("tool_calls", [])

        msgs.append({"role": "assistant", "content": content})
        agent.save_session(msgs)
        emit({"type": "done", "content": content})
    except agent.AgentInterrupted as exc:
        if exc.partial:
            msgs.append({"role": "assistant",
                         "content": exc.partial + "\n[stopped by user]"})
        agent.save_session(msgs)
        emit({"type": "stopped", "content": exc.partial})
    except Exception as e:  # Ollama down, model missing, ...
        emit({"type": "error", "error": str(e)})


# ---------------------------------------------------------------- GUI
def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    events = queue.Queue()
    state = {"busy": False, "streaming": False,
             "tool": None, "tool_since": 0.0, "busy_since": 0.0}

    def confirm_handler(what):
        """Called from the worker thread; dialog runs on the UI thread."""
        done = threading.Event()
        box = {}
        events.put({"type": "confirm", "what": what,
                    "done": done, "box": box})
        done.wait(timeout=600)
        return bool(box.get("answer"))

    def ask_handler(question, options):
        done = threading.Event()
        box = {}
        events.put({"type": "ask", "question": question,
                    "options": options, "done": done, "box": box})
        done.wait(timeout=600)
        return box.get("answer") or ""

    tools_count = init_core(confirm_handler, ask_handler)

    root = tk.Tk()
    root.title(f"OHP GUI v{agent.__version__}")
    root.geometry("980x720")
    root.minsize(640, 480)
    bg, panel, fg, dim = "#1e1e2e", "#282840", "#e6e6f0", "#9a9ab0"
    root.configure(bg=bg)
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TCombobox", fieldbackground=panel, background=panel,
                    foreground=fg)
    style.configure("TButton", background=panel, foreground=fg,
                    borderwidth=0, padding=6)
    style.map("TButton", background=[("active", "#3a3a5c")])

    top = tk.Frame(root, bg=bg)
    top.pack(fill="x", padx=10, pady=(10, 4))
    tk.Label(top, text="OHP", bg=bg, fg="#cba6f7",
             font=("Segoe UI", 16, "bold")).pack(side="left")
    tk.Label(top, text=f" v{agent.__version__} · {tools_count} tools",
             bg=bg, fg=dim, font=("Segoe UI", 10)).pack(side="left")

    model_var = tk.StringVar(value=default_model())
    model_box = ttk.Combobox(top, textvariable=model_var, width=34)
    model_box.pack(side="right", padx=(6, 0))
    tk.Label(top, text="Model", bg=bg, fg=dim).pack(side="right")

    mode_var = tk.StringVar(value=agent.PERMISSION_MODE)
    mode_box = ttk.Combobox(top, textvariable=mode_var, width=8,
                            values=list(agent.PERMISSION_MODES),
                            state="readonly")
    mode_box.pack(side="right", padx=(6, 14))
    tk.Label(top, text="Mode", bg=bg, fg=dim).pack(side="right")
    # Big AUTO toggle: ON = agent edits/runs without asking every
    # time (Ionel, 2026-12-31). Default ON.
    auto_btn = tk.Button(top, text="", relief="flat", bd=0,
                         font=("Segoe UI", 10, "bold"),
                         padx=12, pady=2, cursor="hand2")
    auto_btn.pack(side="right", padx=(6, 14))

    def refresh_auto():
        on = mode_var.get() == "auto"
        auto_btn.config(
            text="● AUTO" if on else "○ AUTO",
            bg="#1f7a3d" if on else "#3a3f4a",
            fg="white" if on else "#9aa3b2",
            activebackground="#24914a" if on else "#454b58",
            activeforeground="white")

    def toggle_auto():
        mode_var.set("ask" if mode_var.get() == "auto" else "auto")
        agent.set_permission_mode(mode_var.get())
        refresh_auto()
        status("AUTO on - edits run without asking."
               if mode_var.get() == "auto"
               else "AUTO off - agent asks before edits.")

    auto_btn.config(command=toggle_auto)
    mode_box.bind("<<ComboboxSelected>>",
                  lambda _e: (agent.set_permission_mode(mode_var.get()),
                              refresh_auto()))
    refresh_auto()

    folder_var = tk.StringVar(value=os.getcwd())
    row2 = tk.Frame(root, bg=bg)
    row2.pack(fill="x", padx=10, pady=(0, 6))
    tk.Label(row2, textvariable=folder_var, bg=bg, fg=dim,
             font=("Segoe UI", 9), anchor="w").pack(side="left",
                                                    fill="x", expand=True)

    def pick_folder():
        if state["busy"]:
            messagebox.showinfo("OHP", "Agent is busy - stop it first.")
            return
        dest = filedialog.askdirectory(initialdir=os.getcwd())
        if dest and agent._apply_workdir(dest):
            folder_var.set(os.getcwd())
            show_history()
            status(f"Folder: {os.getcwd()}")

    ttk.Button(row2, text="▶ Execute plan",
               command=lambda: execute_plan()).pack(side="right", padx=(6, 0))
    ttk.Button(row2, text="Folder…", command=pick_folder).pack(side="right")
    ttk.Button(row2, text="Clear chat",
               command=lambda: clear_chat()).pack(side="right", padx=6)

    chat_text = tk.Text(root, bg=panel, fg=fg, wrap="word",
                        font=("Segoe UI", 11), state="disabled",
                        padx=12, pady=10, relief="flat")
    chat_text.pack(fill="both", expand=True, padx=10)
    chat_text.tag_configure("you", foreground="#89b4fa",
                            font=("Segoe UI", 11, "bold"))
    chat_text.tag_configure("ohp", foreground="#a6e3a1",
                            font=("Segoe UI", 11, "bold"))
    chat_text.tag_configure("tool", foreground=dim,
                            font=("Consolas", 9))
    chat_text.tag_configure("err", foreground="#f38ba8")
    chat_text.tag_configure("code", foreground="#a6e3a1",
                            font=("Consolas", 9))

    status_var = tk.StringVar(value="Ready.")
    tk.Label(root, textvariable=status_var, bg=bg, fg=dim, anchor="w",
             font=("Segoe UI", 9)).pack(fill="x", padx=10, pady=(4, 0))

    bottom = tk.Frame(root, bg=bg)
    bottom.pack(fill="x", padx=10, pady=10)
    input_text = tk.Text(bottom, height=3, bg=panel, fg=fg, wrap="word",
                         font=("Segoe UI", 11), relief="flat",
                         insertbackground=fg, padx=10, pady=8)
    input_text.pack(side="left", fill="x", expand=True)
    send_btn = ttk.Button(bottom, text="Send", command=lambda: send())
    send_btn.pack(side="right", padx=(8, 0), fill="y")
    stop_btn = ttk.Button(bottom, text="Stop", command=lambda: stop())
    stop_btn.pack(side="right", padx=(8, 0), fill="y")
    stop_btn.state(["disabled"])

    def status(text):
        status_var.set(text)

    def append(text, tag=None):
        chat_text.configure(state="normal")
        chat_text.insert("end", text, tag)
        chat_text.see("end")
        chat_text.configure(state="disabled")

    def show_history():
        chat_text.configure(state="normal")
        chat_text.delete("1.0", "end")
        chat_text.configure(state="disabled")
        for m in agent.load_session():
            role, content = m.get("role"), str(m.get("content") or "")
            if role == "user" and content:
                append(f"\nYou: {content}\n", "you")
            elif role == "assistant" and content:
                append(f"\nOHP: {content}\n", "ohp")
        if not model_var.get():
            append("\nNo Ollama models found - start Ollama, then "
                   "restart OHP GUI.\n", "err")

    def execute_plan():
        """One click from plan mode to doing: switch to AUTO (no
        per-edit questions) and tell the agent to execute the plan
        from the conversation. Already in ask/auto: just send it."""
        if state["busy"]:
            messagebox.showinfo("OHP", "Agent is busy - stop it first.")
            return
        if mode_var.get() == "plan":
            mode_var.set("auto")
            agent.set_permission_mode("auto")
            refresh_auto()
            status("Mode: AUTO - executing the plan without asking.")
        input_text.delete("1.0", "end")
        input_text.insert("1.0",
            "Execute the plan above now, step by step. "
            "Do not re-plan; start with step 1.")
        send()

    def clear_chat():
        if state["busy"]:
            messagebox.showinfo("OHP", "Agent is busy - stop it first.")
            return
        agent.save_session([], summary="")
        show_history()
        status("Chat cleared.")

    def set_busy(busy):
        state["busy"] = busy
        send_btn.configure(text="Steer" if busy else "Send")
        stop_btn.state(["!disabled"] if busy else ["disabled"])

    def send():
        text = input_text.get("1.0", "end").strip()
        if not text:
            return
        input_text.delete("1.0", "end")
        if state["busy"]:
            agent.steer(text)
            append(f"\n[steering] {text}\n", "tool")
            return
        if not model_var.get():
            append("\nPick a model first (is Ollama running?).\n", "err")
            refresh_models()
            return
        append(f"\nYou: {text}\n", "you")
        append("\nOHP: ", "ohp")
        state["streaming"] = False
        set_busy(True)
        import time as _t
        state["busy_since"] = _t.monotonic()
        state["tool"] = None
        status(f"Thinking with {model_var.get()}…")
        threading.Thread(
            target=run_turn,
            args=(text, model_var.get(), events.put),
            daemon=True).start()

    def stop():
        if state["busy"]:
            agent._request_interrupt()
            status("Stopping…")

    def refresh_models():
        def load():
            models = [m["full"] for m in agent.list_all_models()
                      if not m.get("embedding")]
            events.put({"type": "models", "models": models})
        threading.Thread(target=load, daemon=True).start()

    def handle(ev):
        kind = ev["type"]
        if kind == "token":
            state["streaming"] = True
            append(ev["content"])
        elif kind == "tool_start":
            import time as _t
            state["tool"] = ev["name"]
            state["tool_since"] = _t.monotonic()
            append(f"\n  [{ev['name']}] running…", "tool")
        elif kind == "tool":
            state["tool"] = None
            first = ev["result"].splitlines()[0] if ev["result"] else ""
            append(f"\n  [{ev['name']}] {first[:160]}\n", "tool")
            status(f"Tool: {ev['name']}")
        elif kind == "verify":
            append(f"\n  [verify] {ev['content']}\n", "tool")
        elif kind == "done":
            if not state["streaming"] and ev["content"]:
                append(ev["content"])
            append("\n")
            set_busy(False)
            status("Ready.")
        elif kind == "stopped":
            append("\n[stopped]\n", "err")
            set_busy(False)
            status("Stopped.")
        elif kind == "error":
            append(f"\nError: {ev['error']}\n", "err")
            set_busy(False)
            status("Error - see chat.")
        elif kind == "models":
            model_box["values"] = ev["models"]
            if not model_var.get() and ev["models"]:
                model_var.set(ev["models"][0])
        elif kind == "confirm":
            ev["box"]["answer"] = messagebox.askyesno(
                "OHP - allow?", f"Model wants to {ev['what']}. Allow?")
            ev["done"].set()
        elif kind == "ask":
            answer = ask_dialog(ev["question"], ev["options"])
            ev["box"]["answer"] = answer
            append(f"\n  [you answered] {answer}\n", "tool")
            ev["done"].set()

    def ask_dialog(question, options):
        win = tk.Toplevel(root)
        win.title("OHP asks")
        win.configure(bg=bg)
        win.transient(root)
        win.grab_set()
        result = {"answer": ""}
        tk.Label(win, text=question, bg=bg, fg=fg, wraplength=460,
                 font=("Segoe UI", 11), justify="left").pack(
                     padx=16, pady=14, anchor="w")
        for opt in options:
            ttk.Button(win, text=opt,
                       command=lambda o=opt: (result.update(answer=o),
                                              win.destroy())).pack(
                                                  fill="x", padx=16, pady=3)
        entry = tk.Entry(win, bg=panel, fg=fg, insertbackground=fg,
                         relief="flat")
        entry.pack(fill="x", padx=16, pady=(10, 4))
        ttk.Button(win, text="Answer with my text",
                   command=lambda: (result.update(
                       answer=entry.get().strip()), win.destroy())).pack(
                           padx=16, pady=(0, 14))
        entry.focus_set()
        root.wait_window(win)
        return result["answer"]

    def poll():
        try:
            while True:
                handle(events.get_nowait())
        except queue.Empty:
            pass
        if state["busy"]:
            import time as _t
            if state["tool"]:
                secs = int(_t.monotonic() - state["tool_since"])
                status(f"[{state['tool']}] running {secs}s - "
                       "watchdog kills silent commands at 45s; "
                       "Stop kills it now.")
            else:
                secs = int(_t.monotonic() - state["busy_since"])
                status(f"Working… {secs}s (model thinking / streaming)")
        root.after(250, poll)

    input_text.bind("<Return>", lambda e: (send(), "break")[1]
                    if not e.state & 0x1 else None)
    input_text.focus_set()
    show_history()
    refresh_models()
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()
