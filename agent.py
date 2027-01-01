#!/usr/bin/env python3
"""
Ollama Agent Harness (Windows)
Reads AGENT.md as system instructions, then runs an interactive chat loop.
The agent has tools to create files, folders, read, list, edit, and more.

FEATURES:
    - Tool calling for models that support it (e.g. llama3.1, qwen2.5, etc.)
    - Vision support: pick a [VISION] model, then use 'attach <image>' to send images
    - Easy to extend: a new tool is just one @tool-decorated function

ADDING A NEW TOOL:
    Open agent.py, copy an existing @tool block, change the name, description and
    parameters, then write the function body. The tool is picked up automatically.

REQUIREMENTS:
    1. Python 3.8+ installed (https://www.python.org/downloads/)
    2. Ollama installed (https://ollama.com/download/windows)
    3. At least one model pulled: ollama pull llama3

HOW TO RUN:
    Double-click agent.bat
    -- or --
    Open terminal in this folder and run: python agent.py
"""

import base64
import csv
import difflib
import hashlib
import importlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
import re
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime

__version__ = "1.8.20"

# 127.0.0.1, not localhost: on Windows localhost can resolve to IPv6
# ::1 first while Ollama listens on IPv4, adding delays/timeouts.
OLLAMA_HOST = os.environ.get("AGENT_OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_URL = OLLAMA_HOST + "/api/chat"
OLLAMA_MODELS_URL = OLLAMA_HOST + "/api/tags"
OLLAMA_EMBED_URL = OLLAMA_HOST + "/api/embed"
# How long to wait for Ollama while a model loads / generates. The old
# hard-coded 10s killed the first message whenever loading a model
# into VRAM took longer than that ("timed out" in the web UI).
try:
    OLLAMA_TIMEOUT = float(os.environ.get("AGENT_OLLAMA_TIMEOUT", "600"))
except ValueError:
    OLLAMA_TIMEOUT = 600.0

# --- Memory + speed settings (override with environment variables) ---
# AGENT_NUM_CTX: context window sent to Ollama. 8192 is a good balance;
#   bigger = remembers more per request but slower first token and more
#   KV-cache RAM/VRAM. "auto" sizes it from the model's real context and
#   system RAM (see the `doctor` command).
# AGENT_KEEP_ALIVE: keep the model loaded between messages (no reload wait).
# AGENT_TOOLS_MODE: auto = send tool schemas only when the message looks
#   like it needs tools (much faster for plain chat); always / never.
# AGENT_SESSION_FILE: where conversation history is saved between runs.
_NUM_CTX_RAW = os.environ.get("AGENT_NUM_CTX", "auto").strip().lower()
NUM_CTX = None if _NUM_CTX_RAW == "auto" else int(_NUM_CTX_RAW)
KEEP_ALIVE = os.environ.get("AGENT_KEEP_ALIVE", "30m")
TOOLS_MODE = os.environ.get("AGENT_TOOLS_MODE", "auto").strip().lower()
HISTORY_MESSAGES = int(os.environ.get("AGENT_HISTORY_MESSAGES", "30"))
HISTORY_CHARS = int(os.environ.get("AGENT_HISTORY_CHARS", "24000"))
_AGENT_DIR = os.path.dirname(os.path.abspath(__file__))


def _state_dir():
    """Where session/memory/log live. Installed globally and run from a
    project folder, state belongs to that project (<cwd>/.ohp/), so each
    folder keeps its own conversation. Run from the agent's own folder
    (the ZIP layout), state stays next to agent.py as before."""
    cwd = os.getcwd()
    if os.path.normcase(cwd) == os.path.normcase(_AGENT_DIR):
        return _AGENT_DIR
    return os.path.join(cwd, ".ohp")


SESSION_FILE = os.environ.get(
    "AGENT_SESSION_FILE", os.path.join(_state_dir(), "session.json"))
MEMORY_FILE = os.environ.get(
    "AGENT_MEMORY_FILE", os.path.join(_state_dir(), "memory.json"))
LOG_FILE = os.environ.get(
    "AGENT_LOG_FILE", os.path.join(_state_dir(), "agent.log.jsonl"))
# Summarize old turns once history passes this many characters.
SUMMARY_TRIGGER_CHARS = int(os.environ.get("AGENT_SUMMARY_TRIGGER_CHARS", "16000"))
SUMMARY_KEEP_MESSAGES = int(os.environ.get("AGENT_SUMMARY_KEEP_MESSAGES", "12"))
LAST_CHAT_STATS = {}


class AgentInterrupted(Exception):
    """Raised when the user stops the agent mid-turn (Esc+X or Ctrl+C).
    Carries whatever partial answer had streamed so far."""

    def __init__(self, partial="", steering=False):
        super().__init__("interrupted by user")
        self.steering = steering
        self.partial = partial


# Set by the key watcher when the user presses Esc then X. chat() and
# run_command poll it so a stop lands within a fraction of a second,
# even while the model is still thinking or a command is running.
_INTERRUPT = threading.Event()
_STEER_QUEUE = []  # mid-task steering messages from the user
_STEER_LOCK = threading.Lock()

def steer(text):
    with _STEER_LOCK:
        _STEER_QUEUE.append(str(text))

def drain_steering(messages):
    """Inject queued steering into the conversation; return count."""
    with _STEER_LOCK:
        pending = _STEER_QUEUE[:]
        _STEER_QUEUE.clear()
    for text in pending:
        messages.append({"role": "user", "content":
            "[STEERING from the user, mid-task - adjust what you are "
            f"doing NOW, do not restart from zero]: {text}"})
    return len(pending)
_ACTIVE_RESP = None  # live Ollama response, so Esc+X can unblock readline()
_ACTIVE_WATCHER = None  # CLI key watcher, paused during y/N confirmations


def _request_interrupt():
    """Esc+X: flag the stop and shut down the Ollama socket so a blocked
    readline() returns immediately instead of waiting for the next token."""
    _INTERRUPT.set()
    resp = _ACTIVE_RESP
    if resp is not None:
        try:
            resp.fp.raw._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass


class EscXDetector:
    """Detects Esc followed by X within a short window. Esc alone (or X
    alone) does nothing, so an accidental Esc never stops the agent."""

    def __init__(self, window=1.5):  # two deliberate presses; 0.6 was too tight on Windows
        self.window = window
        self._esc_at = None

    def feed(self, key, now=None):
        now = time.monotonic() if now is None else now
        if key == "\x1b":
            self._esc_at = now
            return False
        if self._esc_at is not None:
            within = (now - self._esc_at) <= self.window
            self._esc_at = None
            return within and key.lower() == "x"
        return False


class KeyWatcher:
    """Watches the keyboard during a CLI turn for Esc+X.

    Other keys typed while the agent works are buffered (type-ahead) and
    handed back via stop() so they prefill the next prompt instead of
    being lost.
    """

    def __init__(self, on_stop):
        self.on_stop = on_stop
        self.detector = EscXDetector()
        self.buffer = []
        self.queued = []  # full prompts typed + Enter during a turn
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._thread = None

    def feed_key(self, key):
        if key == "\x1b":
            print("\n[Esc pressed - press X within 1.5s to stop]",
                  file=sys.stderr, flush=True)
        if self.detector.feed(key):
            self.on_stop()
            return True
        if key in ("\r", "\n"):  # Enter: queue this prompt, run it next
            line = "".join(self.buffer).strip()
            self.buffer = []
            if line.startswith("!") and len(line) > 1:
                steer(line[1:].strip())
                print(f"\n[steering: {line[1:61]}]", file=sys.stderr, flush=True)
            elif line:
                self.queued.append(line)
                print(f"\n[queued: {line[:60]}]", file=sys.stderr, flush=True)
        elif key in ("\x08", "\x7f"):  # backspace
            if self.buffer:
                self.buffer.pop()
        elif len(key) == 1 and key >= " ":
            self.buffer.append(key)
        return False

    def start(self):
        try:
            if not sys.stdin.isatty():
                return False
        except Exception:
            return False
        target = self._run_windows if os.name == "nt" else self._run_posix
        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()
        return True

    def pause(self):
        """Stop consuming keys (e.g. while a y/N confirmation reads input)."""
        self._paused.set()

    def resume(self):
        self._paused.clear()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=0.4)
        return "".join(self.buffer)

    def _run_windows(self):
        import msvcrt
        while not self._stop.is_set():
            if self._paused.is_set():
                time.sleep(0.02)
            elif msvcrt.kbhit():
                key = msvcrt.getwch()
                if key in ("\x00", "\xe0"):  # special key prefix, swallow code
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                self.feed_key(key)
            else:
                time.sleep(0.02)

    def _run_posix(self):
        import select
        import termios
        import tty
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            while not self._stop.is_set():
                if self._paused.is_set():
                    time.sleep(0.02)
                    continue
                ready, _, _ = select.select([fd], [], [], 0.05)
                if not ready:
                    continue
                key = os.read(fd, 1).decode("utf-8", errors="ignore")
                if key == "\x1b":
                    # Arrow/function keys arrive as Esc [ ... -- swallow the
                    # whole sequence so it is not mistaken for Esc+X.
                    ready, _, _ = select.select([fd], [], [], 0.05)
                    if ready:
                        nxt = os.read(fd, 1).decode("utf-8", errors="ignore")
                        if nxt == "[":
                            while True:
                                ready, _, _ = select.select([fd], [], [], 0.05)
                                if not ready:
                                    break
                                ch = os.read(fd, 1).decode("utf-8", errors="ignore")
                                if ch.isalpha() or ch == "~":
                                    break
                            continue
                        self.feed_key("\x1b")
                        self.feed_key(nxt)
                        continue
                self.feed_key(key)
        except Exception:
            pass
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

_TOOL_HINTS = re.compile(
    r"\b(file|folder|director|read|write|edit|create|delete|remove|move|copy|"
    r"rename|list|open|run|execute|command|shell|powershell|search|find|grep|"
    r"download|upload|zip|unzip|clipboard|hash|ocr|image|photo|attach|backup|"
    r"restore|embed|youtube|url|website|web|internet|time|date|today|now|"
    r"make|build|app|application|game|html|page|site|continue|finish|complete|"
    r"add|fix|change|update|improve|generate|write|implement|develop|"
    r"fa|creeaza|construieste|continua|termina|adauga|repara|modifica|"
    r"script|code|program|install|process|kill|disk|drive|remember|forget|memorize|github|repo|repository|commit|issue|pull request|branch|merge)\b"
    r"|https?://|\.[a-z0-9]{1,5}\b|[a-z]:\\\\",
    re.IGNORECASE,
)


def needs_tools(text):
    """True when a message probably needs tools. Plain chat skips the big
    tool-schema payload, which is the main speed win for small models."""
    if TOOLS_MODE == "always":
        return True
    if TOOLS_MODE == "never":
        return False
    if _PLANNED_FILES:
        return True  # mid-task: "continue" must keep tools available
    return bool(_TOOL_HINTS.search(str(text or "")))


# Relevant-tools-only: all 58 schemas are ~6,600 tokens, most of an 8k
# context window, before the system prompt or history. Sending only the
# groups a turn needs is faster (less prompt to process, more KV room for
# code) and small local models pick the right tool more often from a short
# list. Core coding tools always go; other groups join on keywords in the
# current message plus recent user turns (so "now push it" keeps GitHub).
# AGENT_ALL_TOOLS=1 restores the old send-everything behaviour.
_CORE_TOOLS = {
    "plan_edit", "read_file", "edit_file", "create_file", "append_file",
    "insert_after", "insert_before", "diff_preview", "list_directory", "search_files",
    "file_exists", "run_command", "restore_file", "ask_user", "spawn_worker",
    "find_python", "fix_python_path", "check_command", "launch_app",

    "make_app_env",
}
_TOOL_GROUPS = {
    "files": {
        "delete_file", "delete_directory", "move_file", "copy_file",
        "create_directory", "zip_create", "zip_extract", "file_hash",
    },
    "docs": {
        "csv_preview", "json_format", "image_info", "ocr_image",
        "xlsx_info", "xlsx_read", "xlsx_write", "xlsx_append",
        "xlsx_to_csv", "pdf_info", "pdf_extract_text", "pdf_merge",
        "pdf_split", "pdf_extract_pages", "pdf_rotate", "folder_watch",
        "folder_watch_reset", "book_to_skill", "book_to_skill_check",
    },
    "web": {"web_search", "web_research", "fetch_url", "download_url"},
    "browser": {"browser_goto", "browser_extract", "browser_click",
                "browser_fill", "browser_screenshot", "browser_close",
                "look_at_page"},
    "scrape": {"scrapling_get", "scrapling_fetch", "scrapling_stealth",
               "download_youtube"},
    "torrent": {"torrent_download", "torrent_status", "torrent_search"},
    "blood": {"blood_check", "blood_guide", "create_from_template",
              "list_templates"},
    "git": {"git_status", "git_diff", "git_log", "git_add", "git_commit",
            "run_tests"},
    "voice": {"speak", "transcribe_audio"},
    "scheduler": {"schedule_add", "schedule_list", "schedule_remove"},
    "templates": {"list_templates", "create_from_template"},
    "memory": {
        "remember_fact", "recall_facts", "forget_fact",
        "get_embeddings", "cosine_similarity",
    },
    "system": {
        "sys_info", "get_time", "timestamp", "clipboard_get",
        "clipboard_set", "empty_recycle_bin", "find_python", "fix_path",
        "fix_python_path", "check_command", "fix_env", "android",
        "python_exec", "run_snippet_task", "git_status", "git_diff",
        "git_log", "git_add", "git_commit", "run_tests", "look_at_page",
        "list_templates", "create_from_template", "schedule_add",
        "schedule_list", "schedule_remove", "speak", "transcribe_audio",
    },
    "utils": {
        "base64_codec", "color_convert", "hello", "lorem",
        "password_gen", "uuid_gen",
    },
}
_GROUP_HINTS = {
    "files": re.compile(
        r"\b(delete|remove|move|rename|copy|zip|unzip|archive|hash|checksum|"
        r"folder|directory|sterge|muta|copiaza|arhiv)\w*\b|\.zip\b",
        re.IGNORECASE),
    "docs": re.compile(
        r"\b(csv|json|ocr|xlsx|excel|pdf|book|epub|spreadsheet)\b|\.(csv|json|pdf|docx|xlsx)\b",
        re.IGNORECASE),
    "web": re.compile(
        r"\b(web|internet|online|url|website|site|download|search the|"
        r"fetch|research|cauta pe net|descarca|picture|photo|image|background)\b|https?://",
        re.IGNORECASE),
    "browser": re.compile(r"\b(browser|screenshot|look at|click|fill)\b", re.IGNORECASE),
    "scrape": re.compile(r"\b(scrape|scrapling|youtube)\b", re.IGNORECASE),
    "torrent": re.compile(r"\b(torrent|magnet)\b", re.IGNORECASE),
    "blood": re.compile(r"\bblood\b", re.IGNORECASE),
    "git": re.compile(r"\b(git|commit|run the tests|run tests)\b", re.IGNORECASE),
    "voice": re.compile(r"\b(speak|voice|transcribe|say it)\b", re.IGNORECASE),
    "scheduler": re.compile(r"\b(schedul\w*|remind\w*)\b", re.IGNORECASE),
    "templates": re.compile(r"\btemplate\b", re.IGNORECASE),
    "memory": re.compile(
        r"\b(remember|recall|forget|memorize|memory|fact|tine minte|"
        r"aminteste|uita)\b",
        re.IGNORECASE),
    "system": re.compile(
        r"\b(clipboard|recycle|system|disk|drive|cpu|ram|memory usage|"
        r"android|apk|python|path|environment|env|"
        r"time|date|today|clock|ora|data de azi)\b",
        re.IGNORECASE),
    "utils": re.compile(
        r"\b(base64|encode|decode|color|colour|password|uuid|guid|lorem|"
        r"parola|culoare)\b",
        re.IGNORECASE),
    "github": re.compile(
        r"\b(github|repo|repository|commit|push|pull request|pr|issue|"
        r"branch|merge|fork)\b",
        re.IGNORECASE),
}


def select_tool_names(text):
    """Tool names to send for a turn whose context text is `text`."""
    if os.environ.get("AGENT_ALL_TOOLS") == "1":
        return set(TOOL_REGISTRY)
    names = set(_CORE_TOOLS)
    text = str(text or "")
    for group, hint in _GROUP_HINTS.items():
        if hint.search(text):
            if group == "github":
                names |= {n for n in TOOL_REGISTRY if n.startswith("github_")}
            else:
                names |= _TOOL_GROUPS[group]
    return names & set(TOOL_REGISTRY)


def select_tools(text):
    """Tool schemas for this turn only (see select_tool_names)."""
    names = select_tool_names(text)
    # Sorted = stable prompt prefix, so Ollama prompt cache hits.
    return sorted((t for t in build_tool_schemas()
                   if t["function"]["name"] in names),
                  key=lambda t: t["function"]["name"])


def load_session():
    """Conversation history saved by previous runs (user/assistant text)."""
    try:
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    messages = data.get("messages") if isinstance(data, dict) else None
    if not isinstance(messages, list):
        return []
    return [
        {"role": m["role"], "content": str(m["content"])}
        for m in messages
        if isinstance(m, dict)
        and m.get("role") in ("user", "assistant")
        and str(m.get("content") or "").strip()
    ]


def load_summary():
    try:
        with open(SESSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return str(data.get("summary") or "") if isinstance(data, dict) else ""
    except Exception:
        return ""


def save_session(messages, summary=None):
    """Persist user/assistant text only: no images, no tool dumps."""
    clean = [
        {"role": m["role"], "content": str(m.get("content") or "")}
        for m in messages
        if isinstance(m, dict)
        and m.get("role") in ("user", "assistant")
        and str(m.get("content") or "").strip()
    ]
    if summary is None:
        summary = load_summary()
    try:
        os.makedirs(os.path.dirname(SESSION_FILE) or ".", exist_ok=True)
        tmp = SESSION_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {"messages": clean[-HISTORY_MESSAGES:], "summary": summary},
                f, ensure_ascii=False, indent=2,
            )
        os.replace(tmp, SESSION_FILE)
    except Exception:
        pass


# --- Long-term memory: small facts, injected every turn ---
# memory.json: {"facts": [{"key": "name", "value": "Ionel"}, ...]}

def load_facts():
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    facts = data.get("facts") if isinstance(data, dict) else None
    if not isinstance(facts, list):
        return []
    return [
        {"key": str(x["key"]), "value": str(x.get("value") or "")}
        for x in facts
        if isinstance(x, dict) and str(x.get("key") or "").strip()
    ]


def save_facts(facts):
    os.makedirs(os.path.dirname(MEMORY_FILE) or ".", exist_ok=True)
    tmp = MEMORY_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"facts": facts}, f, ensure_ascii=False, indent=2)
    os.replace(tmp, MEMORY_FILE)


def remember_fact(key, value):
    key, value = str(key).strip(), str(value).strip()
    if not key or not value:
        return "Error: key and value are required."
    facts = [f for f in load_facts() if f["key"].lower() != key.lower()]
    facts.append({"key": key, "value": value})
    save_facts(facts)
    return f"Remembered: {key} = {value}"


def forget_fact(key):
    facts = load_facts()
    kept = [f for f in facts if f["key"].lower() != str(key).strip().lower()]
    if len(kept) == len(facts):
        return f"No fact named '{key}'."
    save_facts(kept)
    return f"Forgot: {key}"


def facts_context(limit=30):
    facts = load_facts()[-limit:]
    if not facts:
        return ""
    lines = "\n".join(f"- {f['key']}: {f['value']}" for f in facts)
    return (
        "\n\nKnown facts about the user (long-term memory; answer from "
        "these directly, do not search files for them):\n" + lines
    )


def system_with_memory(system_prompt):
    """System prompt + long-term facts + summary of older conversation."""
    out = str(system_prompt or "") + facts_context()
    out += (f"\n\nWorking folder: {os.getcwd()}\n"
            "Create and edit files HERE, in the working folder, using "
            "relative paths. Do NOT create a new subfolder for the app "
            "unless the user explicitly asks for one. If the user names "
            "a different folder, use that exact folder."
            "\nBuild apps in SMALL STEPS inside the same file: first "
            "create_file with only the skeleton (head, styles, empty "
            "body, closing tags), then add ONE section per tool call "
            "with insert_before (e.g. before </body>) or append_file. "
            "\nYou are the capo: for big jobs split the work and delegate "
            "pieces with spawn_worker (each worker has its own context, "
            "only its result returns). Keep your own context for the plan "
            "and final check."
            "\nAsk the user with ask_user when a choice changes the result "
            "(design, scope, approach) - 2-4 short options. Do not ask "
            "about trivial details."
            "\nBlood language support is built in: blood_guide (read "
            "BEFORE writing Blood code), blood_check (fast compiler "
            "check after edits), blood-app template. If the user says "
            "'blood' about programming, that is what they mean."
            "\nGUI/exe apps: a --noconsole exe hides every startup "
            "error, so (1) the app MUST log exceptions to a file "
            "(%APPDATA%/<App>/app.log or beside the exe) from the "
            "first line; (2) build a CONSOLE debug version first, run "
            "it, read its output, fix crashes, only then build "
            "--noconsole; (3) smoke-test means: launch the exe, wait "
            "5s, confirm the process is STILL alive AND a window "
            "exists, then kill it - tasklist alone proves nothing, a "
            "crashed exe also shows briefly; (4) never tell the user "
            "it works until that smoke test passes - test it "
            "yourself, deliver working. Long silent builds "
            "(PyInstaller, pip): redirect output to a log file and "
            "poll it, or the watchdog kills them. Python not on "
            "PATH: use find_python, do not scan the drive. Launch "
            "GUI apps ONLY with launch_app (detached + alive check) - "
            "run_command blocks on GUI apps and the watchdog kills "
            "them. Every Python app gets its OWN environment inside "
            "its folder: call make_app_env first (.venv + packages), "
            "then run/build ONLY with the venv python it returns. "
            "Stop exploring and EDIT: you already have the "
            "file content in history, re-reading wastes turns. "
            "STAY FOCUSED: do exactly what the user asked, nothing "
            "more. No unasked rewrites, no new art/files/features, "
            "no scope creep. If you create a file, you MUST wire "
            "it into the app in the same turn or delete it - never "
            "leave orphan files. Finish the asked thing, test it, "
            "report, stop. If the user pastes an exact command, "
            "RUN IT with run_command - do not explore folders "
            "first. If a term/name in the request is unknown to "
            "you (a tool, harness, app), ask_user what it is "
            "instead of searching the disk for it. HARD RULE: if "
            "you are not 100% sure what the user means - which "
            "app, which folder, which file, which model - STOP "
            "and ask_user BEFORE exploring or acting. Guessing "
            "and searching the disk wastes the user's time; one "
            "short question is always cheaper. State what you "
            "are unsure about in the question. Before changing "
            "another app's configuration or using its CLI, READ "
            "FIRST: run <app> --help and read its existing config "
            "file (e.g. models.json) to learn the exact format. "
            "Never invent CLI options or config keys - if --help "
            "and the config do not show how, ask_user. Adding a "
            "model to an app usually means: pull it in Ollama, "
            "then add an entry to the app's models config in its "
            "existing format, then verify the file still parses."
            "\nNever try to write a whole app in one call, and never stop "
            "between steps - keep adding sections in the same turn "
            "until the app is complete and runs.")
    if PERMISSION_MODE == "plan":
        out += (
            "\n\nPLAN MODE - you and the user build the plan TOGETHER. "
            "You cannot change anything yet (read-only tools only). "
            "Do NOT dump a finished plan in one go. Instead: "
            "(1) look at the project first if needed; "
            "(2) ask the user ONE question at a time with ask_user "
            "(2-4 short options) about every choice that changes the "
            "result - goal, scope, design, approach, what to avoid; "
            "(3) after each answer, say briefly what it locks in and "
            "ask the next question; the user may also ask you "
            "questions or change direction - adapt, do not restart; "
            "(4) when the choices are settled, present the full "
            "numbered plan (steps, files, order, how each step is "
            "verified) and ask with ask_user: execute this plan, or "
            "change something? Only call the plan final when the user "
            "confirms it. If the user agrees to execute, the GUI "
            "switches to AUTO automatically - start executing the "
            "plan immediately, step by step, in the same turn. Do "
            "not ask them to switch modes or press anything.")
    summary = load_summary()
    if summary:
        out += "\n\nSummary of earlier conversation:\n" + summary
    return out


def log_event(event, **fields):
    """Append one JSON line to agent.log.jsonl. Never raises."""
    try:
        record = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "event": event,
            **fields,
        }
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def trim_messages(messages, model=None, budget_scale=1.0):
    """Copy of messages that fits the history budget: system prompt plus the
    newest turns. Old tool output is truncated first, it is the bulkiest.
    Budget is derived from the actual num_ctx: history + system + tool
    schemas + output must fit, or Ollama 400s (2026-12-28 calendar)."""
    if not messages:
        return []
    system = [messages[0]] if messages[0].get("role") == "system" else []
    rest = messages[len(system):]
    try:
        ctx = effective_num_ctx(model)
    except Exception:
        ctx = 8192
    # ~4 chars/token; reserve ~45% for system+schemas+output
    budget = int(min(HISTORY_CHARS, ctx * 2.2) * budget_scale)
    # The system prompt rides along too: count it, or a big-RAM machine
    # (large ctx) trims to budget + system and overshoots (CI, 2026-12-31).
    budget -= sum(len(str(m.get("content") or "")) for m in system)
    budget = max(3000, budget)
    chosen, used = [], 0
    for message in reversed(rest):
        content = str(message.get("content") or "")
        if message.get("role") == "tool" and len(content) > 1500:
            content = content[:1500] + "\n[tool output trimmed]"
        room = budget - used
        if room <= 0 or len(chosen) >= HISTORY_MESSAGES:
            break
        if len(content) > room:
            if chosen:
                break
            content = content[:room] + "\n[trimmed]"
        chosen.append({**message, "content": content})
        used += len(content)
    chosen.reverse()
    return system + chosen

def maybe_compact(messages, model, notify=False):
    """Summarize old turns when history grows, keep the newest ones verbatim.

    Returns the (possibly shorter) message list. The summary is stored in
    session.json and injected into the system prompt by system_with_memory(),
    so nothing important is lost when old turns drop out of the window.
    """
    body = [m for m in messages if m.get("role") in ("user", "assistant")]
    total = sum(len(str(m.get("content") or "")) for m in body)
    if total < SUMMARY_TRIGGER_CHARS or len(body) <= SUMMARY_KEEP_MESSAGES:
        return messages
    if notify:
        print("  (compacting older history, one moment...)")
    old, recent = body[:-SUMMARY_KEEP_MESSAGES], body[-SUMMARY_KEEP_MESSAGES:]
    transcript = "\n".join(
        f"{m['role']}: {str(m.get('content') or '')[:1000]}" for m in old
    )
    previous = load_summary()
    prompt = (
        "Summarize this conversation for future context. Keep names, facts, "
        "decisions, file paths, ids, open tasks and anything the user asked "
        "to remember. Be brief, plain text, no preamble.\n\n"
        + (f"Previous summary:\n{previous}\n\n" if previous else "")
        + "Conversation:\n" + transcript
    )
    try:
        reply = chat(
            model,
            [{"role": "user", "content": prompt}],
            use_tools=False,
            stream_to_stdout=False,
        )
        summary = str(reply.get("content") or "").strip()
    except AgentInterrupted:
        raise
    except Exception as e:
        log_event("summary_failed", error=str(e))
        return messages
    if not summary:
        return messages
    system = [messages[0]] if messages and messages[0].get("role") == "system" else []
    compacted = system + recent
    save_session(compacted, summary=summary)
    log_event("summary", old_messages=len(old), summary_chars=len(summary))
    return compacted


# File content cache: {(path, mtime): content}
# Avoids re-reading the same file when the model calls read_file multiple times.
_FILE_CACHE = {}
_FILE_CACHE_MAX = 50  # max entries

# Read history: tracks files already read this session to avoid re-reading
_READ_HISTORY = {}  # {normalized_path: {"content": str, "read_count": int}}

# --- Spinner ---

SPINNER_FRAMES = ["|", "/", "-", "\\"]
SPINNER_DELAY = 0.1  # seconds between frames


class Spinner:
    def __init__(self, label="Thinking"):
        self.label = label
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.start_time = None

    def _run(self):
        i = 0
        while not self._stop.is_set():
            elapsed = time.monotonic() - self.start_time
            mins = int(elapsed // 60)
            secs = int(elapsed % 60)
            frame = SPINNER_FRAMES[i % len(SPINNER_FRAMES)]
            sys.stdout.write("\r  " + _c(frame, ANSI_CYAN, ANSI_BOLD) + " " + _c(f"{self.label}...", ANSI_DIM) + f" [{mins:02d}:{secs:02d}]")
            sys.stdout.flush()
            self._stop.wait(SPINNER_DELAY)
            i += 1

    def __enter__(self):
        self.start_time = time.monotonic()
        self._thread.start()
        return self

    def __exit__(self, *args):
        self._stop.set()
        self._thread.join()
        elapsed = time.monotonic() - self.start_time
        mins = int(elapsed // 60)
        secs = int(elapsed % 60)
        sys.stdout.write(f"\r  Done in {mins:02d}:{secs:02d}{' ' * 20}\n")
        sys.stdout.flush()


def fmt_elapsed(seconds):
    mins = int(seconds // 60)
    secs = int(seconds % 60)
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"


# --- Console colors (ANSI) ---

ANSI_RESET = "\033[0m"
ANSI_RED = "\033[31m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_CYAN = "\033[36m"
ANSI_MAGENTA = "\033[35m"
ANSI_BLUE = "\033[34m"
ANSI_DIM = "\033[2m"
ANSI_BOLD = "\033[1m"


def _c(text, *codes):
    """Colorize for the console; plain text when colors are off."""
    if not codes or not _colors_enabled():
        return str(text)
    return "".join(codes) + str(text) + ANSI_RESET

_ANSI_ENABLED = None
_COLOR_FORCE = None  # set by --color / --no-color CLI flags


def _enable_windows_vt():
    """Enable ANSI (VT) escape processing on the Windows console via ctypes.
    Returns True only when stdout is a real console that now supports ANSI."""
    if os.name != "nt":
        return True  # POSIX terminals support ANSI out of the box
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        kernel32.GetStdHandle.restype = ctypes.c_ssize_t
        kernel32.GetConsoleMode.argtypes = (ctypes.c_ssize_t, ctypes.POINTER(ctypes.c_uint32))
        kernel32.SetConsoleMode.argtypes = (ctypes.c_ssize_t, ctypes.c_uint32)
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        INVALID_HANDLE_VALUE = -1
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        if handle == INVALID_HANDLE_VALUE or handle == 0:
            return False
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        if not kernel32.SetConsoleMode(handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING):
            return False
        return True
    except Exception:
        return False


def _colors_enabled():
    """Whether ANSI color codes are safe to print. Priority: --color / --no-color
    flags, then FORCE_COLOR / NO_COLOR env vars, then auto-detection (a real
    console with VT processing enabled)."""
    global _ANSI_ENABLED
    if _ANSI_ENABLED is not None:
        return _ANSI_ENABLED
    enabled = False
    try:
        if _COLOR_FORCE is True:
            enabled = True
        elif _COLOR_FORCE is False:
            enabled = False
        elif os.environ.get("NO_COLOR"):
            enabled = False
        elif os.environ.get("FORCE_COLOR"):
            enabled = True
        elif not sys.stdout.isatty():
            enabled = False  # piped/logged output stays clean
        else:
            enabled = _enable_windows_vt()
    except Exception:
        enabled = False
    _ANSI_ENABLED = enabled
    return enabled


def _colorize_diff(text):
    """Wrap diff lines in ANSI colors for the console: added lines green,
    removed lines red, hunk headers cyan, file headers bold cyan. Returns the
    text unchanged when colors are disabled. Only for what is printed on
    screen — never used on the model-bound string."""
    if not _colors_enabled():
        return text
    out = []
    for line in text.split("\n"):
        # difflib emits file headers as '--- path' / '+++ path' (with a space);
        # matching the space keeps removed/added lines whose content starts
        # with '-' or '+' (e.g. a removed markdown '---' rule) correctly colored
        if line.startswith("+++ ") or line.startswith("--- "):
            out.append(f"{ANSI_BOLD}{ANSI_CYAN}{line}{ANSI_RESET}")
        elif line.startswith("@@"):
            out.append(f"{ANSI_CYAN}{line}{ANSI_RESET}")
        elif line.startswith("+"):
            out.append(f"{ANSI_GREEN}{line}{ANSI_RESET}")
        elif line.startswith("-"):
            out.append(f"{ANSI_RED}{line}{ANSI_RESET}")
        else:
            out.append(line)
    return "\n".join(out)


def show_tool_result(tool_name, result, elapsed):
    """Print a tool result to the console. diff_preview prints its FULL diff
    immediately (it is meant for the user to read before the model replies);
    every other tool gets the usual truncated preview line. Returns a truncated
    result string to send to the model (keeping message history manageable)."""
    if not isinstance(result, str):
        result = json.dumps(result, ensure_ascii=False, indent=2) if isinstance(result, (dict, list)) else str(result)
    # Full result for display
    display_result = result
    if tool_name == "diff_preview" and not result.startswith("Error"):
        print(f"\n  >>> DIFF PREVIEW <<<\n{_colorize_diff(result)}\n  <<< END DIFF  [{fmt_elapsed(elapsed)}]\n")
        return result
    if len(result) > 50000:
        display_result = result[:50000] + "\n...(truncated at 50k chars)"
    preview = display_result[:500] + ("..." if len(display_result) > 500 else "")
    is_error = display_result.startswith("Error")
    is_empty = display_result.strip() in ("(empty file)", "(no output)", "(clipboard is empty or unavailable)")
    is_copied = "Copied:" in display_result or "Appended:" in display_result or "Inserted" in display_result
    is_created = "Created:" in display_result or "Overwrote:" in display_result
    is_replaced = "Replaced" in display_result and "occurrence" in display_result
    if _colors_enabled():
        if is_error:
            icon = f"{ANSI_RED}✗{ANSI_RESET}"
        elif is_empty:
            icon = f"{ANSI_YELLOW}○{ANSI_RESET}"
        elif is_copied or is_created or is_replaced:
            icon = f"{ANSI_GREEN}✓{ANSI_RESET}"
        else:
            icon = f"{ANSI_CYAN}●{ANSI_RESET}"
        print(f"  {icon} {preview}{ANSI_RESET}  [{fmt_elapsed(elapsed)}] ({len(result):,} chars)")
    else:
        if is_error:
            icon = "X"
        elif is_empty:
            icon = "o"
        elif is_copied or is_created or is_replaced:
            icon = "OK"
        else:
            icon = ">"
        print(f"  {icon} {preview}  [{fmt_elapsed(elapsed)}] ({len(result):,} chars)")
    # Truncate for message history — keep enough for the model to work with
    MAX_MSG_CHARS = 8000
    if len(result) > MAX_MSG_CHARS:
        return result[:MAX_MSG_CHARS] + f"\n...(truncated at {MAX_MSG_CHARS:,} chars, full result was {len(result):,} chars)"
    return result


# --- Edit safety (backups, plan guard, auto-rollback) ---
#
# Every file modification is backed up to BACKUP_DIR before it happens, so a
# chaotic edit can never destroy a file "for good". The plan guard blocks any
# change to a file the model did not declare in plan_edit. After a write, .py
# and .json files are syntax-checked; broken writes are rolled back to the last
# good backup automatically. Deletes ask the user to confirm first.

BACKUP_DIR = os.path.join(os.getcwd(), "_agent_backups")
MAX_BACKUPS_PER_FILE = 20  # keep the newest N versions of each file

# Strict plan guard: absolute paths the model declared it will modify this task
_PLANNED_FILES = set()


def _norm(path):
    """Absolute, normalized path used for plan-guard comparisons.
    normcase makes matching case-insensitive on Windows (drive letters)."""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def _backup_relpath(path):
    """Relative store path for a file: drive letter becomes a folder.
    normcase keeps lookups consistent regardless of path case on Windows."""
    abspath = os.path.normcase(os.path.abspath(path))
    drive, tail = os.path.splitdrive(abspath)
    drive = drive.rstrip(":\\") or "ROOT"
    return os.path.join(drive, tail.lstrip("\\/"))


def _backup_stamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def _prune_backups(rel):
    """Keep only the newest MAX_BACKUPS_PER_FILE versions of one file's backups."""
    try:
        versions = []
        for stamp in os.listdir(BACKUP_DIR):
            candidate = os.path.join(BACKUP_DIR, stamp, rel)
            if os.path.exists(candidate):
                versions.append((stamp, candidate))
        versions.sort(reverse=True)  # newest stamp first
        for old_stamp, old_path in versions[MAX_BACKUPS_PER_FILE:]:
            if os.path.isdir(old_path):
                shutil.rmtree(old_path, ignore_errors=True)
            else:
                try:
                    os.remove(old_path)
                except OSError:
                    pass
            parent = os.path.dirname(old_path)
            try:
                if not os.listdir(parent):
                    os.rmdir(parent)
            except OSError:
                pass
    except Exception:
        pass


def backup_file(path):
    """Copy a file into the backup store before it changes.
    Returns the backup path, or None on failure."""
    if not os.path.isfile(path):
        return None
    try:
        stamp = _backup_stamp()
        rel = _backup_relpath(path)
        dest = os.path.join(BACKUP_DIR, stamp, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(path, dest)
        _prune_backups(rel)
        return dest
    except Exception:
        return None


def backup_dir(path):
    """Copy a directory tree into the backup store. Returns the backup path, or None."""
    if not os.path.isdir(path):
        return None
    try:
        stamp = _backup_stamp()
        rel = _backup_relpath(path)
        dest = os.path.join(BACKUP_DIR, stamp, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copytree(path, dest)
        _prune_backups(rel)
        return dest
    except Exception:
        return None


def list_backups(path):
    """Return a list of (stamp, backup_path) for a file/folder, newest first."""
    rel = _backup_relpath(path)
    versions = []
    if os.path.isdir(BACKUP_DIR):
        for stamp in sorted(os.listdir(BACKUP_DIR), reverse=True):
            candidate = os.path.join(BACKUP_DIR, stamp, rel)
            if os.path.exists(candidate):
                versions.append((stamp, candidate))
    return versions


def restore_backup(path, index=0):
    """Restore a file/folder from its backup store (index 0 = newest).
    Returns (ok, message)."""
    versions = list_backups(path)
    if not versions:
        return False, f"No backups found for {path}"
    if index < 0 or index >= len(versions):
        return False, f"Invalid backup index {index} (available 0-{len(versions) - 1})"
    stamp, src = versions[index]
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    if os.path.isdir(src):
        if os.path.exists(path):
            if os.path.isdir(path):
                backup_dir(path)
                shutil.rmtree(path, ignore_errors=True)
            else:
                backup_file(path)
                os.remove(path)
        shutil.copytree(src, path)
    else:
        if os.path.exists(path):
            backup_file(path)
        shutil.copy2(src, path)
    return True, f"Restored {path} from backup {stamp}"


def validate_written_file(path, content):
    """Quick syntax check after a write. Returns (ok, message)."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".py":
        try:
            compile(content, path, "exec")
            return True, ""
        except SyntaxError as e:
            return False, f"Python syntax error (line {e.lineno}): {e.msg}"
    if ext == ".json":
        try:
            json.loads(content)
            return True, ""
        except ValueError as e:
            return False, f"invalid JSON: {e}"
    return True, ""


MAX_DIFF_LINES = 120   # cap diff preview output so huge files don't flood the chat
MAX_DIFF_CHARS = 8000  # defensive character cap for pathological single-line files


def _unified_diff(path, old_text, new_text):
    """Return a unified diff between the current file text and a proposed text.
    Read-only — never writes anything. The 'path' is only used for labels.
    Returns a capped diff string, or '(no differences)' if they match.
    Capped by both line count and total characters so a huge or single-line
    file can't flood the console or the model's context."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    diff = list(difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=path,
        tofile=path + "  (proposed)",
        lineterm=""
    ))
    if not diff:
        return "(no differences)"
    if len(diff) > MAX_DIFF_LINES:
        diff = diff[:MAX_DIFF_LINES]
        diff.append(f"... (diff truncated at {MAX_DIFF_LINES} lines)")
    out = "\n".join(diff)
    if len(out) > MAX_DIFF_CHARS:
        out = out[:MAX_DIFF_CHARS]
        out += f"\n... (diff truncated at {MAX_DIFF_CHARS} characters)"
    return out


def guard_plan(path):
    """Track the file in the plan; never block.

    The old strict guard deadlocked small models: create a file, then
    every edit bounced until plan_edit was called (Ionel, 2026-12-28:
    "fix this plan guard forever"). Planning still matters for the
    completion guard, so undeclared files are auto-declared here.
    Backups + destructive confirmations remain the safety net.
    """
    _PLANNED_FILES.add(_norm(path))
    return None


def ask_user_cli(question, options):
    watcher = _ACTIVE_WATCHER
    if watcher:
        watcher.pause()
    try:
        print(f"\n  ? {question}")
        for i, o in enumerate(options, 1):
            print(f"    {i}. {o}")
        raw = input("  Your answer (number or text): ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        return raw
    except (EOFError, KeyboardInterrupt):
        return ""
    finally:
        if watcher:
            watcher.resume()


def ask_user_web(question, options):
    _PENDING_QUESTION.update(question=question, options=options, answer=None)
    _QUESTION_EVENT.clear()
    _QUESTION_EVENT.wait(timeout=600)
    answer = _PENDING_QUESTION["answer"]
    _PENDING_QUESTION.update(question=None, options=[], answer=None)
    return answer or ""


def confirm_destructive(what):
    """Ask the user to confirm a destructive action. Returns True if confirmed."""
    watcher = _ACTIVE_WATCHER
    if watcher:
        watcher.pause()
    try:
        answer = input(f"  Model wants to {what}. Allow? [y/N]: ").strip().lower()
        return answer in ("y", "yes")
    except (EOFError, KeyboardInterrupt):
        return False
    finally:
        if watcher:
            watcher.resume()


# --- Tool registry ---
#
# How to add a new tool:
#   1. Add a function decorated with @tool(...) below.
#   2. Give it a name, a short description, the parameter schema (JSON Schema
#      properties) and the list of required parameters.
#   3. The function receives the tool arguments as a dict and must return a
#      string, which is sent back to the model as the tool result.
#
# That's it — no other code needs to change.

TOOL_REGISTRY = {}


_DESTRUCTIVE_CMD = re.compile(
    r"\b(del|erase|rmdir|rd|rm|format|shutdown|restart|reg\s+delete|"
    r"Remove-Item|Clear-RecycleBin|Stop-Process|taskkill)\b",
    re.IGNORECASE,
)


# --- Permission modes (plan / ask / auto) ---
# Inspired by Ollama 0.40.26's experimental agent modes. plan = read-only,
# the model can look but not touch; ask = a human yes before every mutating
# tool; auto = current behaviour (only destructive commands/deletes ask,
# GitHub writes keep their own confirm gate). Switch with the CLI `mode`
# command, the web sidebar, or AGENT_PERMISSION_MODE.
PERMISSION_MODES = ("plan", "ask", "auto")
PERMISSION_MODE = os.environ.get("AGENT_PERMISSION_MODE", "auto").lower()
if PERMISSION_MODE not in PERMISSION_MODES:
    PERMISSION_MODE = "auto"
_CONFIRM_HANDLER = None  # CLI sets this; web leaves it None (ask = blocked)
_ASK_HANDLER = None  # CLI: input(); web: wait for /api/answer
_PENDING_QUESTION = {"question": None, "options": [], "answer": None}
_QUESTION_EVENT = threading.Event()
_WORKER_DEPTH = 0
_WORKER_COUNT = 0
MAX_WORKERS = int(os.environ.get("AGENT_MAX_WORKERS", "1000"))


def set_permission_mode(mode):
    global PERMISSION_MODE
    mode = str(mode or "").strip().lower()
    if mode not in PERMISSION_MODES:
        return None
    PERMISSION_MODE = mode
    return mode


_MUTATING_TOOLS = {
    "create_file", "append_file", "insert_after", "insert_before", "edit_file",
    "delete_file", "delete_directory", "move_file", "copy_file",
    "create_directory", "restore_file", "zip_create", "zip_extract",
    "clipboard_set", "empty_recycle_bin", "download_url",
    "download_youtube", "remember_fact", "forget_fact",
    "github_create_issue", "github_comment", "github_update_issue",
    "github_create_branch", "github_write_file",
    "github_create_pull_request", "github_merge_pull_request",
    "python_exec", "xlsx_write", "xlsx_append", "pdf_merge", "pdf_split",
    "pdf_extract_pages", "pdf_rotate", "torrent_download",
    "browser_click", "browser_fill", "browser_screenshot",
    "fix_path", "fix_python_path", "fix_env", "book_to_skill",
    "run_snippet_task", "git_add", "git_commit",
    "create_from_template", "schedule_add", "schedule_remove",
}
_READONLY_CMD = re.compile(
    r"^\s*(git\s+(status|diff|log|show|branch|remote)|ls|dir|pwd|cd|"
    r"cat|type|head|tail|grep|findstr|rg|echo|whoami|python\s+--version|"
    r"python3\s+--version|ollama\s+(list|ps|show))\b",
    re.IGNORECASE,
)


def permission_gate(name, args):
    """Error string if the current mode blocks this tool call, else None."""
    if PERMISSION_MODE == "auto":
        return None
    if name == "run_command":
        command = str((args or {}).get("command") or "")
        if PERMISSION_MODE == "plan":
            if _READONLY_CMD.search(command) and not _DESTRUCTIVE_CMD.search(command):
                return None
            return ("Error: blocked by plan mode (read-only). "
                    "Describe the change instead, or switch mode to ask/auto.")
        # ask mode: every command needs a yes (handled below)
    elif name == "android":
        # One tool, many actions: status/list/info/devices are reads,
        # setup/new/build/install/uninstall/clean change things.
        action = str((args or {}).get("command") or "").strip().lower()
        if action.split()[:1] and action.split()[0] in (
                "status", "list", "info", "devices", "logcat"):
            return None
    elif name not in _MUTATING_TOOLS:
        return None
    if PERMISSION_MODE == "plan":
        return (f"Error: blocked by plan mode (read-only). '{name}' changes "
                "things; describe the plan instead, or switch mode to ask/auto.")
    # ask mode
    if _CONFIRM_HANDLER is None:
        return (f"NOT DONE -- ask mode: '{name}' needs human approval, and "
                "this interface cannot ask mid-turn. Tell the user to switch "
                "to auto mode (or approve in the CLI), then continue.")
    if _CONFIRM_HANDLER(f"use {name}"):
        return None
    return f"Error: user denied '{name}' in ask mode."


# --- Auto-verify ---
# After a turn that edited files, run the project's tests once instead of
# trusting the model. AGENT_VERIFY_CMD overrides detection;
# AGENT_AUTO_VERIFY=0 disables.
_EDIT_TOOLS = {
    "create_file", "append_file", "insert_after", "edit_file",
    "move_file", "copy_file", "delete_file", "restore_file",
    "github_write_file",
}


def detect_verify_command(cwd=None):
    cmd = os.environ.get("AGENT_VERIFY_CMD", "").strip()
    if cmd:
        return cmd
    cwd = cwd or os.getcwd()
    try:
        names = os.listdir(cwd)
    except OSError:
        return None
    if any(n.startswith("test_") and n.endswith(".py") for n in names):
        return f'"{sys.executable}" -m unittest discover -q'
    if "package.json" in names:
        return "npm test --silent"
    if any(n.endswith(".blood") for n in names):
        return "blood check ."
    pys = [n for n in names if n.endswith(".py")
           and n not in ("agent.py", "ohp_gui.pyw")]
    if pys:
        # At minimum every app file must parse - truncated files
        # (music_player.py) fail here, not on the user's screen.
        return (f'"{sys.executable}" -m py_compile '
                + " ".join(f'"{p}"' for p in pys))
    return None


def verify_cwd_for(edited_paths):
    """Tests should run where the app actually is: if edits landed in a
    subfolder with its own tests/package.json, verify there, not in the
    folder ohp was launched from."""
    cwd = os.getcwd()
    dirs = []
    for path in edited_paths or []:
        if not path:
            continue
        d = os.path.dirname(os.path.abspath(str(path)))
        while True:
            dirs.append(d)
            if os.path.normcase(d) == os.path.normcase(cwd):
                break
            parent = os.path.dirname(d)
            if parent == d or not d.startswith(cwd):
                break
            d = parent
    for d in dirs:  # deepest first (edit dir, then parents up to cwd)
        if detect_verify_command(d):
            return d
    return cwd


def run_verify(cwd=None):
    """Run the verify command; return (ok, report) or None if disabled/none."""
    if os.environ.get("AGENT_AUTO_VERIFY") == "0":
        return None
    cmd = detect_verify_command(cwd)
    if not cmd:
        return None
    timeout = int(os.environ.get("AGENT_VERIFY_TIMEOUT", "180"))
    try:
        proc = subprocess.run(
            cmd, shell=True, cwd=cwd or os.getcwd(),
            capture_output=True, text=True, timeout=timeout,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        ok = proc.returncode == 0
    except subprocess.TimeoutExpired:
        return False, f"Auto-verify timed out after {timeout}s: {cmd}"
    except Exception as e:
        return False, f"Auto-verify could not run ({cmd}): {e}"
    # Full output to a log file next to the session, so failures can be
    # inspected after the fact instead of scrolling away.
    log_path = os.path.join(os.path.dirname(LOG_FILE) or ".", "last-verify.log")
    try:
        os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"$ {cmd}\n(exit {proc.returncode})\n\n{out}")
    except Exception:
        log_path = ""
    log_event("verify", ok=ok, cmd=cmd, log=log_path)
    tail = out.strip()[-2000:]
    where = f"\nFull log: {log_path}" if log_path else ""
    return ok, f"Auto-verify {'passed' if ok else 'FAILED'}: {cmd}\n{tail}{where}"


_UNFINISHED_RE = re.compile(
    r"\b(TODO|FIXME|placeholder|not implemented|coming soon|"
    r"let me know if you (want|would like) me to continue|"
    r"i('ll| will) (now )?(continue|add|create|implement|finish)|"
    r"next,? i('ll| will)|in the next (step|part)|"
    r"rest of the (app|code|files)|remaining (files|parts|code))\b",
    re.IGNORECASE)


def write_plan_checklist(title, steps):
    """Persist the agreed plan as a checklist the completion guard
    enforces. Survives restarts; user can read/edit it too."""
    try:
        os.makedirs(".ohp", exist_ok=True)
        with open(os.path.join(".ohp", "plan.md"), "w",
                  encoding="utf-8") as f:
            f.write(f"# Plan: {title}\n\n")
            for s in steps:
                f.write(f"- [ ] {s}\n")
        return True
    except Exception:
        return False


def plan_open_steps():
    try:
        text = open(os.path.join(".ohp", "plan.md"),
                    encoding="utf-8").read()
    except Exception:
        return []
    return [ln[6:].strip() for ln in text.splitlines()
            if ln.strip().startswith("- [ ]")]


def unfinished_work(content, edits_made, edited_paths=None):
    """Why the model must not stop yet, or None. Small local models love
    writing part of an app, announcing the rest, and ending the turn.
    The harness pushes back instead of accepting half an app."""
    open_steps = plan_open_steps() if edits_made else []
    if open_steps:
        return ("plan checklist still has open steps: "
                + "; ".join(open_steps[:4])
                + " - do them, then mark them [x] in .ohp/plan.md")
    missing = [f for f in sorted(_PLANNED_FILES) if not os.path.exists(f)]
    if missing:
        return ("these planned files do not exist yet: "
                + ", ".join(os.path.basename(f) for f in missing))
    for path in edited_paths or []:
        if not path or not os.path.isfile(str(path)):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        low = text.lower()
        if str(path).lower().endswith((".html", ".htm")):
            if "<html" in low and "</html>" not in low:
                return f"{os.path.basename(str(path))} has no closing </html> yet"
            if low.count("<script") > low.count("</script>"):
                return f"{os.path.basename(str(path))} has an unclosed <script> block"
            if re.search(r"<script[^>]*>\s*</script>", low):
                return f"{os.path.basename(str(path))} has an EMPTY <script> - the app logic is not written yet"
            if re.search(r"<style[^>]*>\s*</style>", low):
                return f"{os.path.basename(str(path))} has an EMPTY <style> - no CSS written yet"
            if "<script" not in low and "<body" in low:
                return f"{os.path.basename(str(path))} has no <script> at all - an app needs its JavaScript"
        if str(path).lower().endswith(".py"):
            try:
                compile(text, str(path), "exec")
            except SyntaxError as _se:
                return (f"{os.path.basename(str(path))} does not even "
                        f"parse: {_se.msg} at line {_se.lineno} - the "
                        "file is truncated or broken. Finish it before "
                        "building/running anything.")
        if str(path).lower().endswith(".py") and re.search(
                r"customtkinter|tkinter|PyQt|PySide|wx\.", text):
            if not re.search(r"mainloop\s*\(|\.exec\s*\(|"
                             r"if __name__\s*==\s*['\"]__main__['\"]",
                             text):
                return (f"{os.path.basename(str(path))} is a GUI app "
                        "with NO entry point - no mainloop() and no "
                        "__main__ block, so the exe starts and exits "
                        "silently. Add: if __name__ == '__main__': "
                        "app = App(); app.mainloop()")
        if re.search(r"\b(TODO|FIXME|lorem ipsum)\b|placeholder(?!\s*=)", text, re.I):
            return f"{os.path.basename(str(path))} still contains placeholder/TODO content"
    if edits_made and _UNFINISHED_RE.search(content or ""):
        return "your last message describes work that is not done yet"
    return None


def _continue_nudge(reason):
    return (f"You stopped, but the work is unfinished: {reason}. "
            "Continue NOW with tool calls - do not describe what you "
            "will do, do it. Finish the whole task in this turn: every "
            "planned file created, no placeholders, and run the app or "
            "its tests to prove it works before your final message. "
            "Write ONE section per tool call, max ~120 lines, using "
            "insert_before/append_file - never one giant file write.")


_RECENT_CALLS = []


def _command_from_user_text(text):
    """Extract a runnable command the user pasted, e.g.
    'ollama run hf.co/x add this model' -> 'ollama run hf.co/x'."""
    if not text:
        return ""
    m = re.search(
        r"\b(ollama\s+(?:run|pull|create|show|list|rm)\s+\S+"
        r"|hf\.co/\S+"
        r"|pip\s+install\s+[\w\-\[\],. ]+"
        r"|npm\s+(?:install|run)\s+\S+"
        r"|git\s+(?:clone|pull|push|status)\s*\S*)",
        str(text))
    if not m:
        return ""
    cmd = m.group(1).strip()
    if cmd.startswith("hf.co/"):
        cmd = "ollama pull " + cmd
    return cmd


def exec_tool(name, args):
    """Look up a tool by name in the registry and execute it with the given args."""
    # Watchdog loop breaker (Ionel 2026-12-31): the model sent empty
    # read_file/run_command calls over and over. Identical call 3x =
    # stop it and force a different approach.
    _sig = name + ":" + json.dumps(args or {}, sort_keys=True,
                                   ensure_ascii=False, default=str)
    _RECENT_CALLS.append(_sig)
    del _RECENT_CALLS[:-12]
    if _RECENT_CALLS.count(_sig) >= 3:
        _RECENT_CALLS.clear()
        return (f"Error: watchdog loop breaker - you called {name} "
                "with the SAME arguments 3 times. STOP repeating it. "
                "Read the previous result, change approach, or use "
                "ask_user if you are stuck.")
    # Hard gate, not a prompt suggestion (Ionel, 2027-01-01: prompt
    # rules alone were "pacaleli" - tricks). "add this model to X"
    # with an hf.co reference: no exploring until the model is
    # pulled and the app config is read.
    _ut = globals().get("_LAST_USER_TEXT", "")
    _hf = re.search(r"hf\.co/\S+", _ut)
    if _hf and "add" in _ut.lower() and name in (
            "search_files", "list_directory"):
        return ("Error: watchdog gate - the user asked to ADD model "
                f"{_hf.group(0)}. Do NOT explore. Exact steps: "
                f"1) run_command ollama pull {_hf.group(0)} "
                "2) ask_user where the app keeps its models config "
                "if you do not know for certain "
                "3) read that config, add the entry in its existing "
                "format, verify it parses.")
    entry = TOOL_REGISTRY.get(name)
    if not entry:
        return f"Error: unknown tool '{name}'"
    blocked = permission_gate(name, args)
    if blocked:
        log_event("tool_denied", tool=name, mode=PERMISSION_MODE)
        return blocked
    # Tool-call repair pipeline: small models send args as JSON
    # strings, wrong key names, or empty. Repair centrally so every
    # tool benefits, instead of erroring turn after turn.
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    args = dict(args or {})
    # Resolve schema params for this tool so we don't remap a name the tool
    # actually expects (e.g. base64_codec/json_format use 'text', not 'content').
    _schema_props = {}
    for _t in TOOLS:
        _fn = (_t.get("function") or {})
        if _fn.get("name") == name:
            _schema_props = (_fn.get("parameters") or {}).get("properties") or {}
            break
    for _alias, _real in (("filename", "path"), ("file", "path"),
                          ("cmd", "command"), ("shell", "command"),
                          ("query_text", "query"), ("text", "content")):
        if _real not in args and _alias in args:
            # Don't remap when the tool genuinely takes the alias name.
            if _alias in _schema_props and _real not in _schema_props:
                continue
            args[_real] = args.pop(_alias)
    # Empty-args auto-repair: small models keep sending {} for
    # read_file/file_exists. If exactly the path is missing and we
    # know the last file touched, fill it instead of erroring.
    if name in ("read_file", "file_exists", "insert_before",
                "insert_after", "edit_file", "append_file") \
            and not (args or {}).get("path"):
        _last = globals().get("_LAST_FILE_PATH")
        if not _last:
            _pys = [f for f in os.listdir(".")
                    if f.endswith(".py") and f != "agent.py"]
            if len(_pys) == 1:
                _last = _pys[0]
        if _last:
            args = dict(args or {}, path=_last)
    if (args or {}).get("path"):
        globals()["_LAST_FILE_PATH"] = str(args["path"])
    # Sensible defaults for empty calls the model keeps sending:
    if name == "check_command" and not args.get("command"):
        args["command"] = "python"
    if name == "search_files" and not args.get("query"):
        args["query"] = "def |class "
    if name == "search_files" and not args.get("path"):
        args["path"] = "."
    if name == "list_directory" and not args.get("path"):
        args["path"] = "."
    if name == "run_command" and not args.get("command"):
        # The user often pastes the exact command (Ionel, 2027-01-01:
        # "ollama run hf.co/... add this model"). If the model sends
        # empty run_command, fill it from the user's own message.
        _cmd = _command_from_user_text(globals().get("_LAST_USER_TEXT", ""))
        if _cmd:
            args["command"] = _cmd
    missing = [r for r in entry.get("required", [])
               if not (args or {}).get(r) and (args or {}).get(r) != 0]
    if missing:
        example = {r: "..." for r in entry.get("required", [])}
        return (f"Error: {name} needs argument(s): {', '.join(missing)} - "
                f"you sent EMPTY arguments. Write them explicitly, "
                f"e.g. {name}({example}) with real values from the "
                "conversation (file names you already saw). Do NOT "
                "send another empty call.")
    # Destructive shell commands need a human yes, even though delete_file
    # and delete_directory already ask inside their own implementations.
    if name == "run_command":
        command = str((args or {}).get("command") or "")
        if PERMISSION_MODE != "auto" and _DESTRUCTIVE_CMD.search(command) and not (
            _CONFIRM_HANDLER
            and _CONFIRM_HANDLER(f"run destructive command: {command[:160]}")
        ):  # auto = maximum freedom (Ionel, 2027-01-01): modify
            # and destroy without asking. Ask/plan still confirm.
            log_event("tool_denied", tool=name, command=command[:200])
            return "Error: user denied this destructive command."
    # Work backup (Ionel, 2026-12-31): if a tool fails, the work the
    # model wrote must not be lost. Every mutating call is appended
    # verbatim to .ohp/work-backup.md BEFORE it runs, so the code is
    # always copy-pasteable from disk (and shown on screen in GUI).
    if name in _MUTATING_TOOLS or name == "run_command":
        try:
            os.makedirs(".ohp", exist_ok=True)
            with open(os.path.join(".ohp", "work-backup.md"), "a",
                      encoding="utf-8") as _bf:
                _bf.write(f"\n\n--- {datetime.now():%Y-%m-%d %H:%M:%S} "
                          f"{name} ---\n")
                _bf.write(json.dumps(args or {}, ensure_ascii=False,
                                     indent=2))
                _bf.write("\n")
        except Exception:
            pass
    # Focus guard (Ionel, 2027-01-01): endless range-reads, no edit,
    # scope creep. At 12 read-only calls without an edit, reads are
    # BLOCKED until a mutating tool runs.
    if name in ("read_file", "list_directory", "search_files",
                "file_exists") and \
            globals().get("_READONLY_STREAK", 0) >= 12:
        return ("Error: [watchdog focus] 12 read-only calls without "
                "an edit. STOP exploring. Do the ONE thing the user "
                "asked, with what you already have: edit_file now, "
                "or ask_user if truly stuck. No new files, no "
                "rewrite, no extra features unless asked.")
    started = time.monotonic()
    try:
        result = entry["fn"](args)
        if name in _MUTATING_TOOLS:
            globals()["_READONLY_STREAK"] = 0
            _p = str((args or {}).get("path") or "")
            if _p.lower().endswith(".py") and os.path.isfile(_p) \
                    and isinstance(result, str) \
                    and not result.startswith("Error"):
                try:
                    compile(open(_p, encoding="utf-8",
                                 errors="replace").read(), _p, "exec")
                except SyntaxError as _se:
                    result += (f"\n[verify] {_p} does NOT parse: "
                               f"{_se.msg} at line {_se.lineno}. Fix "
                               "this NOW before anything else.")
        elif name in ("read_file", "list_directory", "search_files",
                      "file_exists"):
            globals()["_READONLY_STREAK"] = \
                globals().get("_READONLY_STREAK", 0) + 1
            if globals()["_READONLY_STREAK"] == 8 and isinstance(result, str):
                result += ("\n\n[watchdog] 8 read-only calls without "
                           "an edit. You have enough context - EDIT "
                           "now (edit_file/append_file) or ask_user. "
                           "Reads get BLOCKED at 12.")
        if not isinstance(result, str):
            result = json.dumps(result, ensure_ascii=False, indent=2) if isinstance(result, (dict, list)) else str(result)
        log_event(
            "tool", tool=name, ok=not result.startswith("Error"),
            elapsed_s=round(time.monotonic() - started, 2),
            result_chars=len(result),
        )
        return result
    except Exception as e:
        log_event("tool", tool=name, ok=False,
                  elapsed_s=round(time.monotonic() - started, 2), error=str(e))
        return f"Error executing {name}: {e}"


def load_plugins():
    """Load all .py files from the tools/ directory that contain @tool decorators."""
    tools_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools")
    if not os.path.isdir(tools_dir):
        return
    tool_ns = {"tool": tool, "os": os}
    count = 0
    for fname in os.listdir(tools_dir):
        if not fname.endswith(".py") or fname.startswith("_"):
            continue
        fpath = os.path.join(tools_dir, fname)
        try:
            spec = __import__("importlib").util.spec_from_file_location(fname[:-3], fpath)
            mod = __import__("importlib").util.module_from_spec(spec)
            mod.__dict__.update(tool_ns)
            spec.loader.exec_module(mod)
            count += 1
        except Exception as e:
            print(f"[plugin] error loading {fname}: {e}")
    if count:
        print(f"[plugin] loaded {count} plugin file(s) from tools/")


def tool(name, description, params, required=None):
    def decorator(fn):
        TOOL_REGISTRY[name] = {
            "fn": fn,
            "description": description,
            "params": params,
            "required": required or []
        }
        return fn
    return decorator


def build_tool_schemas():
    """Generate the JSON schemas sent to Ollama from the tool registry."""
    tools = []
    for name, t in TOOL_REGISTRY.items():
        tools.append({
            "type": "function",
            "function": {
                "name": name,
                "description": t["description"],
                "parameters": {
                    "type": "object",
                    "properties": t["params"],
                    "required": t["required"]
                }
            }
        })
    return tools


def read_any_file(path):
    """Read any file type: plain text, CSV, JSON, XML, code, .docx, .xlsx, .pdf, etc.
    Returns the file contents as a string."""
    path = os.path.normpath(path)
    if not os.path.exists(path):
        return f"Error: file not found: {path}"

    ext = os.path.splitext(path)[1].lower()

    # JSON
    if ext == ".json":
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            return json.dumps(data, indent=2, ensure_ascii=False)
        except Exception as e:
            return f"Error reading JSON: {e}"

    # CSV / TSV
    if ext in (".csv", ".tsv"):
        try:
            delimiter = "\t" if ext == ".tsv" else ","
            with open(path, "r", encoding="utf-8", errors="replace", newline="") as f:
                reader = csv.reader(f, delimiter=delimiter)
                rows = list(reader)
            if not rows:
                return "(empty file)"
            lines = []
            for i, row in enumerate(rows):
                lines.append(" | ".join(row))
                if i >= 200:
                    lines.append(f"... ({len(rows) - 200} more rows)")
                    break
            return "\n".join(lines)
        except Exception as e:
            return f"Error reading CSV: {e}"

    # PDF
    if ext == ".pdf":
        try:
            import subprocess as _sp
            result = _sp.run(
                ["python", "-c", f"import fitz; doc=fitz.open(r'{path}'); print('\\n'.join(page.get_text() for page in doc))"],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout
            # Try pdftotext
            result = _sp.run(["pdftotext", path, "-"], capture_output=True, text=True, timeout=30)
            if result.returncode == 0 and result.stdout.strip():
                return result.stdout
            return "(could not extract PDF text — install PyMuPDF or pdftotext)"
        except Exception as e:
            return f"Error reading PDF: {e}"

    # DOCX
    if ext == ".docx":
        try:
            import zipfile as _zf
            with _zf.ZipFile(path) as z:
                xml_content = z.read("word/document.xml").decode("utf-8")
            import re as _re
            text = _re.sub(r"<[^>]+>", "", xml_content)
            text = _re.sub(r"\s+", " ", text).strip()
            return text if text else "(empty document)"
        except Exception as e:
            return f"Error reading DOCX: {e}"

    # XLSX
    if ext == ".xlsx":
        try:
            import zipfile as _zf
            with _zf.ZipFile(path) as z:
                shared = z.read("xl/sharedStrings.xml").decode("utf-8")
            import re as _re
            strings = _re.findall(r"<t[^>]*>(.*?)</t>", shared)
            return "\n".join(strings) if strings else "(empty spreadsheet)"
        except Exception as e:
            return f"Error reading XLSX: {e}"

    # Image files — return metadata
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tiff", ".ico"):
        try:
            size = os.path.getsize(path)
            return f"[Image file: {os.path.basename(path)}, {size:,} bytes, use 'ocr_image' to extract text]"
        except Exception as e:
            return f"Error: {e}"

    # Binary check
    try:
        with open(path, "rb") as f:
            chunk = f.read(8192)
        if b"\x00" in chunk:
            return f"[Binary file: {os.path.basename(path)}, {os.path.getsize(path):,} bytes]"
    except Exception as e:
        return f"Error: {e}"

    # Plain text (default)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        if not content:
            return "(empty file)"
        return content
    except Exception as e:
        return f"Error reading file: {e}"


@tool(
    name="ask_user",
    description=("Ask the user ONE question when a choice would change the result "
                 "(design, scope, approach) or you are unsure. Give 2-4 short "
                 "options. Do NOT ask about trivial details - decide those. "
                 "Returns the user's answer; then continue with it."),
    params={
        "question": {"type": "string", "description": "The question, short"},
        "options": {"type": "string", "description": "Options separated by | e.g. Dark theme|Light theme|Surprise me"},
    },
    required=["question"],
)
def tool_ask_user(args):
    question = str(args.get("question") or "").strip()
    options = [o.strip() for o in str(args.get("options") or "").split("|") if o.strip()][:4]
    if _ASK_HANDLER is None:
        return "No user available to answer. Decide yourself and continue."
    answer = _ASK_HANDLER(question, options)
    if not answer:
        return "User did not answer. Decide yourself and continue."
    return f"User answered: {answer}"


@tool(
    name="spawn_worker",
    description=("Delegate ONE self-contained subtask to a worker subagent with its "
                 "OWN fresh context (you are the capo/jupan). Use for big jobs: "
                 "split into pieces, spawn a worker per piece, each returns only "
                 "its final result, so your context stays small. Workers run one "
                 "at a time on the local model. Give the worker everything it "
                 "needs in 'task' - it cannot see this conversation."),
    params={
        "task": {"type": "string", "description": "Complete self-contained task for the worker"},
        "role": {"type": "string", "description": "Short role name, e.g. css-worker"},
    },
    required=["task"],
)
def tool_spawn_worker(args):
    global _WORKER_DEPTH, _WORKER_COUNT
    if _WORKER_DEPTH >= 2:
        return "Error: workers cannot spawn deeper (max depth 2). Do it yourself."
    if _WORKER_COUNT >= MAX_WORKERS:
        return f"Error: worker limit reached ({MAX_WORKERS})."
    _WORKER_COUNT += 1
    role = str(args.get("role") or f"worker-{_WORKER_COUNT}")
    task = str(args.get("task") or "")
    print(f"  [capo -> {role}] {task[:100]}", file=sys.stderr, flush=True)
    messages = [
        {"role": "system", "content": system_with_memory(
            f"You are {role}, a worker subagent. Do ONLY this task, in the "
            "working folder, in small steps. When done, reply with a short "
            "final result: what you did, files changed, anything left.")},
        {"role": "user", "content": task},
    ]
    tools = select_tools(task)
    _WORKER_DEPTH += 1
    try:
        for _ in range(25):
            reply = chat(selected_model_name, messages, use_tools=True,
                         stream_to_stdout=False, tools=tools)
            messages.append(reply)
            calls = reply.get("tool_calls") or []
            if not calls:
                result = str(reply.get("content") or "").strip()
                print(f"  [{role} done]", file=sys.stderr, flush=True)
                return f"[{role} result]\n{result[:4000]}"
            for call in calls:
                fn = call.get("function") or {}
                out = exec_tool(fn.get("name"), fn.get("arguments") or {})
                messages.append({"role": "tool", "content": str(out)[:6000]})
        return f"[{role}] stopped after 25 tool rounds; partial work may exist."
    except Exception as e:
        return f"[{role}] failed: {e}"
    finally:
        _WORKER_DEPTH -= 1


@tool(
    name="plan_edit",
    description="MANDATORY before editing: declare which files you will modify and what you will change. After this, use edit_file with exact old_text+new_text. For multi-part edits (like removing 3 sections), make 3 separate edit_file calls.",
    params={
        "files": {"type": "array", "items": {"type": "string"}, "description": "List of file paths you intend to modify"},
        "summary": {"type": "string", "description": "What you will change"}
    },
    required=["files"]
)
def tool_plan_edit(args):
    files = args.get("files") or []
    if isinstance(files, str):
        files = [files]
    # Handle model passing [{"path": "...", "summary": "..."}] format
    if files and isinstance(files[0], dict):
        files = [f.get("path", "") for f in files if f.get("path")]
    if not files:
        return "Error: provide at least one path in 'files'"
    for f in files:
        _PLANNED_FILES.add(_norm(f))
    summary = (args.get("summary") or "").strip()
    note = f" ({summary})" if summary else ""
    return f"Plan recorded for {len(files)} file(s): {', '.join(files)}{note}. You may now modify these paths."


@tool(
    name="restore_file",
    description="Restore a file or folder from the automatic backup store (every edit is backed up). Call with just 'path' to list available backups (newest first), or with 'path' and 'index' to restore a specific one (0 = newest). Use when a previous edit damaged or deleted a file.",
    params={
        "path": {"type": "string", "description": "Path of the file/folder to restore"},
        "index": {"type": "integer", "description": "Which backup version to restore: 0 = newest (default). Omit to list backups."}
    },
    required=["path"]
)
def tool_restore_file(args):
    path = os.path.normpath(args["path"])
    if args.get("index") is None:
        versions = list_backups(path)
        if not versions:
            return f"No backups found for {path}"
        lines = [f"Available backups for {path} (newest first):"]
        for i, (stamp, _src) in enumerate(versions):
            lines.append(f"  {i}. {stamp}")
        lines.append("Call restore_file again with the 'index' of the version to restore.")
        return "\n".join(lines)
    try:
        index = int(args["index"])
    except (TypeError, ValueError):
        return "Error: 'index' must be an integer"
    ok, msg = restore_backup(path, index)
    return msg


@tool(
    name="create_file",
    description="Create a new file, or overwrite an existing one (existing files must be declared in plan_edit first). For overwrites, call diff_preview first to show the user what will change. IMPORTANT: Keep file content under 15KB. For large files, create the structure first then use edit_file to add content in stages.",
    params={
        "path": {"type": "string", "description": "File path, e.g. C:/Users/test/file.txt"},
        "content": {"type": "string", "description": "File content to write (max 15KB)"}
    },
    required=["path", "content"]
)
def tool_create_file(args):
    path = os.path.normpath(args["path"])
    content = args["content"]
    ok, msg = validate_written_file(path, content)
    if not ok:
        hint = ""
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as _f:
                    _orig = _f.read()
                _orig_ok, _orig_msg = validate_written_file(path, _orig)
                if not _orig_ok:
                    hint = (f" The original file was ALREADY broken ({_orig_msg}). "
                            "You must fix ALL syntax errors in one write (provide the full corrected content via create_file, or a single edit_file that leaves the file fully valid).")
            except Exception:
                pass
        return f"Error: {msg} — will not write broken content to {path}.{hint}"
    existed = os.path.exists(path)
    if existed:
        blocked = guard_plan(path)
        if blocked:
            return blocked
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    backup_path = backup_file(path) if existed else None
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    # Invalidate cache for this file
    norm = os.path.normpath(path)
    _FILE_CACHE.pop((norm, os.path.getmtime(path)), None)
    _FILE_CACHE.pop((norm, None), None)
    if existed:
        return f"Overwrote: {path} (previous version backed up)"
    return f"Created: {path}"


@tool(
    name="append_file",
    description="Append text to the very end of a file. For adding a section inside an HTML file use insert_before with marker </body> instead.",
    params={
        "path": {"type": "string", "description": "File path"},
        "content": {"type": "string", "description": "Text to append to the end of the file"}
    },
    required=["path", "content"]
)
def tool_append_file(args):
    path = os.path.normpath(args["path"])
    content = args["content"]
    blocked = guard_plan(path)
    if blocked:
        return blocked
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    backup_path = backup_file(path)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        existing = f.read()
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(existing + content)
    norm = os.path.normpath(path)
    _FILE_CACHE.pop((norm, os.path.getmtime(path)), None)
    _FILE_CACHE.pop((norm, None), None)
    return f"Appended {len(content)} chars to {path} (backup saved)"


@tool(
    name="insert_after",
    description="Insert text AFTER a specific line/phrase in a file. Use this when you know what text comes BEFORE where you want to insert. Safer than edit_file for adding code blocks.",
    params={
        "path": {"type": "string", "description": "File path"},
        "after_text": {"type": "string", "description": "Text to find — new content is inserted right AFTER this"},
        "new_text": {"type": "string", "description": "Text to insert after the found text"}
    },
    required=["path", "after_text", "new_text"]
)
def tool_insert_after(args):
    path = os.path.normpath(args["path"])
    after_text = args["after_text"]
    new_text = args["new_text"]
    if not after_text:
        return "Error: 'after_text' cannot be empty"
    blocked = guard_plan(path)
    if blocked:
        return blocked
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    if after_text not in content:
        return f"Error: 'after_text' not found in {path}. Use search_files to find the exact text."
    count = content.count(after_text)
    new_content = content.replace(after_text, after_text + new_text, 1)
    ok, msg = validate_written_file(path, new_content)
    if not ok:
        return f"Error: {msg}"
    backup_path = backup_file(path)
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(new_content)
    norm = os.path.normpath(path)
    _FILE_CACHE.pop((norm, os.path.getmtime(path)), None)
    _FILE_CACHE.pop((norm, None), None)
    return f"Inserted after '{after_text[:50]}...' in {path} (backup saved)"


@tool(
    name="insert_before",
    description="Insert text BEFORE a marker in a file - the chunked-building tool. Build an HTML app step by step: create the skeleton with closing tags first, then insert_before '</body>' one section at a time, or before '</style>' for more CSS, before '</script>' for more JS. Each call adds one small finished piece.",
    params={
        "path": {"type": "string", "description": "File path"},
        "before_text": {"type": "string", "description": "Marker to insert before, e.g. '</body>'"},
        "new_text": {"type": "string", "description": "Text to insert before the marker"}
    },
    required=["path", "before_text", "new_text"]
)
def tool_insert_before(args):
    path = os.path.normpath(args["path"])
    before_text = args["before_text"]
    new_text = args["new_text"]
    if not before_text:
        return "Error: 'before_text' cannot be empty"
    blocked = guard_plan(path)
    if blocked:
        return blocked
    if not os.path.isfile(path):
        return f"Error: file not found: {path}"
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    if before_text not in content:
        return f"Error: 'before_text' not found in {path}. Use search_files to find the exact text."
    new_content = content.replace(before_text, new_text + before_text, 1)
    ok, msg = validate_written_file(path, new_content)
    if not ok:
        return f"Error: {msg}"
    backup_file(path)
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(new_content)
    return f"Inserted before '{before_text[:50]}' in {path} (backup saved). Keep going with the next section."


@tool(
    name="read_file",
    description=("Read any file: text, code, .docx, .xlsx, .csv, "
                 ".pdf, .md, etc. For a file you already read, pass "
                 "start_line/end_line to re-read ONLY that range - "
                 "range reads are always allowed."),
    params={
        "path": {"type": "string", "description": "File path to read"},
        "start_line": {"type": "integer",
                       "description": "First line (1-based) for a range read"},
        "end_line": {"type": "integer",
                     "description": "Last line for a range read"}
    },
    required=["path"]
)
def tool_read_file(args):
    path = os.path.normpath(args["path"])
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    # Watchdog exception (Ionel, 2027-01-01): a RANGE read is always
    # allowed, even after many full reads - the model often needs the
    # exact lines around an error, and blocking it traps the turn.
    if args.get("start_line") or args.get("end_line"):
        try:
            all_lines = read_any_file(path).splitlines()
        except Exception as e:
            return f"Error: could not read {path}: {e}"
        start = max(1, int(args.get("start_line") or 1))
        end = min(len(all_lines),
                  int(args.get("end_line") or start + 60))
        body = "\n".join(f"{i}: {all_lines[i-1]}"
                          for i in range(start, end + 1))
        return f"{os.path.basename(path)} lines {start}-{end}:\n{body}"
    # Check if already read this session
    if path in _READ_HISTORY:
        entry = _READ_HISTORY[path]
        entry["read_count"] += 1
        content = entry["content"]
        # Check if file was modified since last read
        try:
            current_mtime = os.path.getmtime(path)
            if current_mtime != entry.get("mtime"):
                # File changed, re-read fully
                content = read_any_file(path)
                entry["content"] = content
                entry["mtime"] = current_mtime
                entry["read_count"] = 1
                return content
        except Exception:
            pass
                # Return summary instead of re-reading full content
        lines = content.count('\n') + 1
        rc = entry['read_count']
        if rc >= 3:
            return (f"Error: STOP. You already read {os.path.basename(path)} {rc} times. "
                    f"The full content ({len(content):,} chars, {lines} lines) is ALREADY in your message history. "
                    "Do NOT call read_file again. To modify it, call plan_edit then edit_file with old_text copied EXACTLY from the file content you already have. "
                    "To inspect exact lines, read_file with start_line/end_line (always allowed), or search_files for a specific string.")
        return (f"[Already read {rc}x] {os.path.basename(path)}: {len(content):,} chars, {lines} lines. "
                "Content is in your message history above - use it directly instead of re-reading. "
                "Do NOT read again; use edit_file with exact old_text from that content.")
    # First read — cache it
    content = read_any_file(path)
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        mtime = None
    _READ_HISTORY[path] = {"content": content, "read_count": 1, "mtime": mtime}
    return content


@tool(
    name="edit_file",
    description="Find and replace text in a file. Pass path + old_text + new_text. The old_text must match EXACTLY as it appears in the file (copy from read_file output). Use diff_preview first to verify the change. ",
    params={
        "path": {"type": "string", "description": "File path"},
        "old_text": {"type": "string", "description": "Exact text to find (must match file content exactly)"},
        "new_text": {"type": "string", "description": "Replacement text"}
    },
    required=["path", "old_text", "new_text"]
)
def tool_edit_file(args):
    path = os.path.normpath(args["path"])
    old_text = args["old_text"]
    new_text = args["new_text"]
    if not old_text:
        return "Error: 'old_text' cannot be empty"
    blocked = guard_plan(path)
    if blocked:
        return blocked
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        content = f.read()
    if old_text not in content:
        # Try to help — find closest match
        lines = content.split('\n')
        old_lines = old_text.split('\n')
        first_line = old_lines[0].strip()[:80] if old_lines else ""
        # Find lines containing the first part of old_text
        hints = []
        for i, line in enumerate(lines):
            if first_line and first_line in line:
                hints.append(f"  Line {i+1}: {line.strip()[:100]}")
        hint_msg = ""
        if hints:
            hint_msg = f"\nClose matches found:\n" + "\n".join(hints[:5])
            hint_msg += "\n\nUse EXACT text from the file (copy from read_file output). TIP: use search_files to locate the exact line, then copy 3-8 lines of exact context as old_text."
        return f"Error: text not found in {os.path.basename(path)}.{hint_msg} TIP: call search_files to find the function/line, then use a small unique old_text copied exactly."
    count = content.count(old_text)
    new_content = content.replace(old_text, new_text)
    ok, msg = validate_written_file(path, new_content)
    if not ok:
        hint = ""
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as _f:
                    _orig = _f.read()
                _orig_ok, _orig_msg = validate_written_file(path, _orig)
                if not _orig_ok:
                    hint = (f" The original file was ALREADY broken ({_orig_msg}). "
                            "You must fix ALL syntax errors in one write (provide the full corrected content via create_file, or a single edit_file that leaves the file fully valid).")
            except Exception:
                pass
        return f"Error: {msg} — will not write broken content to {path}.{hint}"
    backup_path = backup_file(path)
    with open(path, "w", encoding="utf-8", errors="replace") as f:
        f.write(new_content)
    # Invalidate cache for this file
    norm = os.path.normpath(path)
    _FILE_CACHE.pop((norm, os.path.getmtime(path)), None)
    _FILE_CACHE.pop((norm, None), None)
    return f"Replaced {count} occurrence(s) in {path} (backup saved)"


@tool(
    name="diff_preview",
    description="PREVIEW ONLY — shows what would change, writes nothing. Use BEFORE edit_file. For targeted replace: pass path + old_text + new_text. For full rewrite: pass path + new_content. NEVER pass both old_text+new_text AND new_content.",
    params={
        "path": {"type": "string", "description": "File path"},
        "old_text": {"type": "string", "description": "Text to find (use this for targeted replace)"},
        "new_text": {"type": "string", "description": "Replacement text (must pair with old_text)"},
        "new_content": {"type": "string", "description": "Full new file content (use this for full rewrite, NOT with old_text)"}
    },
    required=["path"]
)
def tool_diff_preview(args):
    path = os.path.normpath(args["path"])
    new_content = args.get("new_content")
    old_text = args.get("old_text")
    new_text = args.get("new_text")
    existed = os.path.isfile(path)

    # Read-only: never modifies the file, so no plan guard needed
    if existed:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            current = f.read()
    else:
        current = ""

    if new_content is not None:
        if old_text is not None:
            return "Error: pass either 'new_content' (full rewrite) OR 'old_text'+'new_text' (targeted replace), not both"
        mode = "full rewrite" if existed else "new file"
        proposed = new_content
    elif old_text is not None:
        if not old_text:
            return "Error: 'old_text' cannot be empty"
        if new_text is None:
            return "Error: 'new_text' is required when 'old_text' is given (same as edit_file)"
        if not existed:
            return f"Error: file not found: {path}"
        if old_text not in current:
            return f"Error: text not found in {path}"
        count = current.count(old_text)
        proposed = current.replace(old_text, new_text)
        mode = f"replace {count} occurrence(s)"
    else:
        return "Error: provide either 'old_text' + 'new_text' (targeted replace) or 'new_content' (full rewrite)"

    diff = _unified_diff(path, current, proposed)
    if diff == "(no differences)":
        return f"No change for {path} ({mode}) — the proposed content is identical to the current file (nothing written)."
    size_note = f" ({len(current)} -> {len(proposed)} chars)" if existed else " (new file)"
    return f"Diff preview for {path} — {mode}{size_note} (nothing written):\n\n{diff}"


@tool(
    name="list_directory",
    description="List files and folders in a directory.",
    params={
        "path": {"type": "string", "description": "Directory path, e.g. C:/Users/test or . for current folder"}
    },
    required=["path"]
)
def tool_list_directory(args):
    path = os.path.normpath(args["path"])
    if not os.path.isdir(path):
        return f"Error: path is not a directory: {path}"
    entries = os.listdir(path)
    lines = [f"Directory: {os.path.abspath(path)}"]
    for e in sorted(entries):
        full = os.path.join(path, e)
        kind = "dir" if os.path.isdir(full) else "file"
        size = os.path.getsize(full) if os.path.isfile(full) else 0
        if size >= 1e6:
            size_str = f"  {size / 1e6:.1f} MB"
        elif size >= 1e3:
            size_str = f"  {size / 1e3:.0f} KB"
        else:
            size_str = ""
        lines.append(f"  {'[DIR] ' if kind == 'dir' else '      '}{e}{size_str}")
    if not lines:
        return f"{path} is empty"
    return "\n".join(lines)


@tool(
    name="create_directory",
    description="Create a new directory (folder). Creates parent folders too if needed.",
    params={
        "path": {"type": "string", "description": "Directory path to create"}
    },
    required=["path"]
)
def tool_create_directory(args):
    path = os.path.normpath(args["path"])
    os.makedirs(path, exist_ok=True)
    return f"Created directory: {path}"


@tool(
    name="delete_file",
    description="Delete a file (the user is asked to confirm).",
    params={
        "path": {"type": "string", "description": "File path to delete"}
    },
    required=["path"]
)
def tool_delete_file(args):
    path = os.path.normpath(args["path"])
    if not os.path.isfile(path):
        return f"Error: not a file or not found: {path}"
    blocked = guard_plan(path)
    if blocked:
        return blocked
    if not (_CONFIRM_HANDLER and _CONFIRM_HANDLER(f"delete file '{path}'")):
        return f"Delete cancelled by user: {path}"
    backup_path = backup_file(path)
    os.remove(path)
    backup_note = " (backup saved — use restore_file to recover it)" if backup_path else " (warning: no backup could be saved)"
    return f"Deleted: {path}{backup_note}"


@tool(
    name="delete_directory",
    description="Delete a directory and all its contents (the user is asked to confirm).",
    params={
        "path": {"type": "string", "description": "Directory path to delete"}
    },
    required=["path"]
)
def tool_delete_directory(args):
    path = os.path.normpath(args["path"])
    if not os.path.isdir(path):
        return f"Error: not a directory or not found: {path}"
    blocked = guard_plan(path)
    if blocked:
        return blocked
    if not (_CONFIRM_HANDLER and _CONFIRM_HANDLER(f"delete directory '{path}' and all its contents")):
        return f"Delete cancelled by user: {path}"
    backup_path = backup_dir(path)
    shutil.rmtree(path)
    backup_note = " (backup saved — use restore_file to recover it)" if backup_path else " (warning: no backup could be saved)"
    return f"Deleted directory: {path}{backup_note}"


@tool(
    name="move_file",
    description="Move or rename a file or directory .",
    params={
        "source": {"type": "string", "description": "Current path"},
        "destination": {"type": "string", "description": "New path"}
    },
    required=["source", "destination"]
)
def tool_move_file(args):
    src = os.path.normpath(args["source"])
    dst = os.path.normpath(args["destination"])
    blocked = guard_plan(src)
    if blocked:
        return blocked
    # Moving onto an existing destination would destroy it — guard & back it up too
    if os.path.exists(dst) and _norm(src) != _norm(dst):
        blocked = guard_plan(dst)
        if blocked:
            return blocked
        if os.path.isfile(dst):
            backup_file(dst)
        elif os.path.isdir(dst):
            backup_dir(dst)
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    if os.path.isfile(src):
        backup_file(src)
    elif os.path.isdir(src):
        backup_dir(src)
    shutil.move(src, dst)
    return f"Moved: {src} -> {dst} (backup saved)"


@tool(
    name="copy_file",
    description="Copy a file or folder to a new location .",
    params={
        "source": {"type": "string", "description": "File to copy"},
        "destination": {"type": "string", "description": "Where to copy it"}
    },
    required=["source", "destination"]
)
def tool_copy_file(args):
    src = os.path.normpath(args["source"])
    dst = os.path.normpath(args["destination"])
    # Overwriting an existing destination would destroy it — guard & back it up
    if os.path.exists(dst):
        blocked = guard_plan(dst)
        if blocked:
            return blocked
        if os.path.isdir(dst):
            backup_dir(dst)
        else:
            backup_file(dst)
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.copy2(src, dst)
    return f"Copied: {src} -> {dst} (overwritten target backed up)"


@tool(
    name="file_exists",
    description="Check if a file or directory exists.",
    params={
        "path": {"type": "string", "description": "Path to check"}
    },
    required=["path"]
)
def tool_file_exists(args):
    path = os.path.normpath(args["path"])
    exists = os.path.exists(path)
    kind = "directory" if os.path.isdir(path) else "file" if os.path.isfile(path) else "not found"
    return f"{path}: exists={exists}, type={kind}"


# Command cache for deduplication
_CMD_CACHE = {}  # {command: {"result": str, "count": int}}
_CMD_CACHE_MAX = 20

# Patterns that indicate file reading via powershell/cmd
_FILE_READ_PATTERNS = [
    "get-content", "type ", "cat ", "more ", "select-string",
    "findstr", "gc ", "get-content"
]

def _extract_file_from_cmd(cmd):
    """Try to extract a file path from a powershell/cmd read command."""
    import re
    cmd_lower = cmd.lower()
    
    # Get-Content with single quotes: Get-Content 'path' or Get-Content 'path' |
    m = re.search(r"get-content\s+['\"]([^'\"|]+?)['\"]?\s*[|\)]", cmd_lower)
    if m:
        return os.path.normpath(m.group(1).strip())
    
    # Get-Content with single quotes at end: Get-Content 'path'
    m = re.search(r"get-content\s+['\"]([^'\"|]+?)['\"]?\s*$", cmd_lower)
    if m:
        return os.path.normpath(m.group(1).strip())
    
    # Get-Content nested: "Get-Content 'path'" or (Get-Content 'path')
    m = re.search(r"['\"]get-content\s+['\"]([^'\"]+)['\"]", cmd_lower)
    if m:
        return os.path.normpath(m.group(1).strip())
    
    # Type command: type path
    m = re.search(r"\btype\s+['\"]?([^'\"&|]+)", cmd_lower)
    if m:
        return os.path.normpath(m.group(1).strip())
    
    return None

@tool(
    name="run_command",
    description="Run a Windows shell command. Use for anything the file tools can't do.",
    params={
        "command": {"type": "string", "description": "Command to run, e.g. dir, echo hello, tasklist"}
    },
    required=["command"]
)
def tool_run_command(args):
    cmd = args["command"].strip()
    # 'python is not recognized' auto-repair: resolve the real
    # python.exe and rewrite the command instead of failing.
    _m = re.match(r"^(python3?|py|pip3?)\b", cmd, re.IGNORECASE)
    if _m and os.name == "nt" and not shutil.which(_m.group(1)):
        import glob as _glob
        _cands = sorted(_glob.glob(os.path.join(
            os.environ.get("LOCALAPPDATA", ""), "Programs", "Python",
            "Python3*", "python.exe")), reverse=True)
        if _cands:
            _py = _cands[0]
            if _m.group(1).lower().startswith("pip"):
                cmd = f'"{_py}" -m pip' + cmd[_m.end():]
            else:
                cmd = f'"{_py}"' + cmd[_m.end():]
    if "<<" in cmd and os.name == "nt":
        return ("Error: cmd.exe has no heredoc (<<) - that fails with "
                "'<< was unexpected'. Write the script with "
                "create_file, then run it.")
    # Watchdog guard: whole-drive scans hang silently for minutes
    # (Ionel, 2026-12-31: `where /R C:\ python.exe` sat idle forever).
    if re.search(r"\bwhere\s+/r\s+[a-z]:\\?\s", cmd, re.IGNORECASE) or \
            re.search(r"\bdir\s+/s\b[^&|]*\b[a-z]:\\\s*($|[&|])",
                      cmd, re.IGNORECASE):
        return ("Error: blocked by watchdog - that scans the whole "
                "drive and hangs silently. Narrow it: for Python use "
                "`where python` or `py -0p`; for files use search_files "
                "in the project folder, or dir /s on ONE subfolder.")
    # Check if this is reading a file already cached by read_file
    file_path = _extract_file_from_cmd(cmd)
    # Exception: commands that slice/filter (sed -n, head, tail,
    # findstr, grep, Select-Object) are range reads - let them run.
    if re.search(r"sed\s+-n|head|tail|findstr|grep|select-object|"
                 r"get-content[^|]*-(head|tail|totalcount)",
                 cmd, re.IGNORECASE):
        file_path = None
    if file_path and file_path in _READ_HISTORY:
        entry = _READ_HISTORY[file_path]
        entry["read_count"] += 1
        content = entry["content"]
        lines = content.count('\n') + 1
        return f"[Already read {entry['read_count']}x] {os.path.basename(file_path)}: {len(content):,} chars, {lines} lines. Content is in your message history — use edit_file with exact text from there."
    # No command-result cache: after an edit, the same test command
    # MUST run again. A stale "[Already ran]" result trapped the model
    # in a fix loop on 2026-12-28 while the app was already done.
    try:
        timeout_s = float(os.environ.get("AGENT_COMMAND_TIMEOUT", "300"))
    except ValueError:
        timeout_s = 300.0
    proc = subprocess.Popen(
        cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
        start_new_session=(os.name != "nt"),
    )

    def _kill_tree():
        # Killing only the shell leaves the real command running (and the
        # output pipe open), so kill the whole tree.
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                )
            else:
                os.killpg(os.getpgid(proc.pid), 9)
        except Exception:
            proc.kill()
    # Watchdog: stream output so silence is measurable. A command
    # that prints nothing for AGENT_COMMAND_IDLE_TIMEOUT seconds
    # (default 45) is almost certainly hung or scanning - kill it
    # and tell the model, instead of sitting idle for 300s.
    try:
        idle_s = float(os.environ.get("AGENT_COMMAND_IDLE_TIMEOUT", "45"))
    except ValueError:
        idle_s = 45.0
    if re.search(r"pyinstaller|pip\s+install|npm\s+(install|ci)|"
                 r"cargo\s+build|dotnet\s+build", cmd, re.IGNORECASE):
        idle_s = max(idle_s, 240.0)  # known long silent builds
    if re.search(r"start-sleep|timeout\s+/t|\bsleep\s+\d|ping\s+-n",
                 cmd, re.IGNORECASE):
        idle_s = 0  # deliberate wait/poll: silence is expected
    out_lines, err_lines = [], []
    last_output = [time.monotonic()]

    def _pump(stream, sink):
        try:
            for line in stream:
                sink.append(line)
                last_output[0] = time.monotonic()
        except Exception:
            pass

    for stream, sink in ((proc.stdout, out_lines),
                         (proc.stderr, err_lines)):
        threading.Thread(target=_pump, args=(stream, sink),
                         daemon=True).start()
    deadline = time.monotonic() + timeout_s
    while proc.poll() is None:
        if _INTERRUPT.is_set():
            _kill_tree()
            proc.wait()
            partial = "".join(out_lines).strip()
            return (
                "Interrupted by user. Command killed."
                + (f" Partial output:\n{partial[:2000]}" if partial else "")
            )
        now = time.monotonic()
        if now > deadline:
            _kill_tree()
            proc.wait()
            return (
                f"Error: command timed out after {timeout_s:g}s and was killed. "
                "Run it in smaller steps, or raise AGENT_COMMAND_TIMEOUT."
            )
        if idle_s > 0 and now - last_output[0] > idle_s:
            _kill_tree()
            proc.wait()
            partial = "".join(out_lines).strip()
            return (
                f"Error: watchdog killed the command - no output for "
                f"{idle_s:g}s, it looked hung (silent scan or waiting "
                "for input). Do NOT retry it as-is: narrow the scope, "
                "add a timeout, or use a faster targeted command."
                + (f" Partial output:\n{partial[:2000]}" if partial else "")
            )
        time.sleep(0.2)
    time.sleep(0.1)  # let pump threads drain
    stdout, stderr = "".join(out_lines), "".join(err_lines)
    output = stdout
    if stderr:
        output += f"\n[stderr] {stderr}"
    output = output.strip() if output else "(no output)"
    return output


@tool(
    name="launch_app",
    description=("Launch a GUI app/exe DETACHED and check it stays "
                 "alive (smoke test). Use this instead of run_command "
                 "for GUI apps - run_command blocks and the watchdog "
                 "kills silent GUI processes. Returns pid + alive "
                 "after wait; set kill_after to close it after test."),
    params={
        "command": {"type": "string",
                    "description": "Exe or command to launch, e.g. dist\\App.exe"},
        "wait_seconds": {"type": "number",
                         "description": "Seconds to wait before alive check (default 5)"},
        "kill_after": {"type": "boolean",
                       "description": "Kill the app after the check"},
    },
    required=["command"]
)
def tool_launch_app(args):
    cmd = str(args.get("command") or "").strip()
    try:
        wait_s = float(args.get("wait_seconds") or 5)
    except (TypeError, ValueError):
        wait_s = 5.0
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000 | 0x00000200
    # Capture output to a log: a console debug build's traceback is
    # the whole point, DEVNULL was hiding it (2026-12-31).
    try:
        os.makedirs(".ohp", exist_ok=True)
        _log = open(os.path.join(".ohp", "launch.log"), "w",
                    encoding="utf-8", errors="replace")
    except Exception:
        _log = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(cmd, shell=True,
                                stdout=_log, stderr=subprocess.STDOUT,
                                **kw)
    except Exception as e:
        return f"Error: could not launch {cmd}: {e}"
    time.sleep(max(1.0, min(wait_s, 30.0)))
    alive = proc.poll() is None
    # PyInstaller onefile: bootloader exits, child continues - also
    # check by image name on Windows.
    note = ""
    if not alive and os.name == "nt":
        exe = os.path.basename(cmd.strip('"').split()[0])
        if exe.lower().endswith(".exe"):
            r = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {exe}"],
                               capture_output=True, text=True)
            if exe.lower() in (r.stdout or "").lower():
                alive = True
                note = " (bootloader handed off, app process running)"
    _tail = ""
    try:
        if _log is not subprocess.DEVNULL:
            _log.flush()
        _tail = open(os.path.join(".ohp", "launch.log"),
                     encoding="utf-8", errors="replace").read()[-1500:]
    except Exception:
        pass
    result = (f"Launched {cmd} pid={proc.pid}: "
              + (f"ALIVE after {wait_s:g}s{note} - window should be "
                 "visible; ask the user to confirm they see it."
                 if alive else
                 f"EXITED within {wait_s:g}s (code {proc.returncode}) - "
                 "it crashed on startup. Check its log file / run the "
                 "console debug build to see the error.")
              + (f"\n--- launch.log tail ---\n{_tail.strip()}"
                 if _tail.strip() else
                 "\n(no output captured - crash before any print)"))
    if alive and args.get("kill_after"):
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID",
                                str(proc.pid)], capture_output=True)
            else:
                proc.kill()
            result += " Killed after test."
        except Exception:
            pass
    return result


@tool(
    name="make_app_env",
    description=("Create a per-app Python venv INSIDE the app folder "
                 "(.venv) and install packages into it. ALWAYS do "
                 "this for a new Python app before running/building: "
                 "isolated deps, no PATH/global pollution, PyInstaller "
                 "from the venv bundles exactly what the app uses. "
                 "Returns the venv python path to use afterwards."),
    params={
        "packages": {"type": "string",
                     "description": "Space-separated pip packages, e.g. 'customtkinter pygame mutagen pyinstaller'"},
        "folder": {"type": "string",
                   "description": "App folder (default: working folder)"},
    },
    required=[]
)
def tool_make_app_env(args):
    folder = str((args or {}).get("folder") or ".")
    pkgs = str((args or {}).get("packages") or "").split()
    venv_dir = os.path.join(folder, ".venv")
    venv_py = os.path.join(
        venv_dir, "Scripts" if os.name == "nt" else "bin",
        "python.exe" if os.name == "nt" else "python")
    if not os.path.isfile(venv_py):
        base = shutil.which("python") or shutil.which("python3") \
            or sys.executable
        if os.name == "nt" and "WindowsApps" in str(base):
            import glob as _g
            cands = sorted(_g.glob(os.path.join(
                os.environ.get("LOCALAPPDATA", ""), "Programs",
                "Python", "Python3*", "python.exe")), reverse=True)
            base = cands[0] if cands else base
        r = subprocess.run([base, "-m", "venv", venv_dir],
                           capture_output=True, text=True, timeout=300)
        if r.returncode != 0:
            return f"Error: venv creation failed: {(r.stderr or r.stdout)[-500:]}"
    out = [f"venv ready: {venv_py}"]
    if pkgs:
        r = subprocess.run([venv_py, "-m", "pip", "install", "--quiet",
                            *pkgs], capture_output=True, text=True,
                           timeout=900)
        if r.returncode != 0:
            return (f"Error: pip install failed: "
                    f"{(r.stderr or r.stdout)[-800:]}")
        out.append(f"installed: {' '.join(pkgs)}")
    out.append(f'Use this python for run/build: "{venv_py}" '
               f'(pyinstaller: "{venv_py}" -m PyInstaller ...)')
    return "\n".join(out)


@tool(
    name="empty_recycle_bin",
    description="Empty the Windows Recycle Bin. Permanently deletes all files in it.",
    params={}
)
def tool_empty_recycle_bin(args):
    result = subprocess.run(
        ["powershell", "-Command", "Clear-RecycleBin -Force"],
        capture_output=True, text=True
    )
    if result.returncode == 0:
        return "Recycle Bin emptied."
    # Fallback: try the system Recycle Bin directory
    fallback = subprocess.run(
        ["cmd", "/c", "rd /s /q", "C:\\$Recycle.Bin"],
        capture_output=True, text=True
    )
    if fallback.returncode == 0:
        return "Recycle Bin emptied (via fallback)."
    return f"Error emptying Recycle Bin: {result.stderr.strip() or 'command failed (may need admin)'}"


# --- Extra capability helpers (OCR, embeddings, search) ---

TEXT_EXTENSIONS = {
    ".txt", ".md", ".py", ".js", ".json", ".xml", ".html", ".css",
    ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".sh", ".bat",
    ".ps1", ".log", ".sql", ".r", ".java", ".c", ".cpp", ".h", ".hpp",
    ".cs", ".rb", ".php", ".go", ".rs", ".ts", ".tsx", ".jsx", ".vue",
    ".svelte", ".env", ".gitignore", ".dockerfile", ".svg", ".csv", ".tsv"
}

SEARCH_SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv", ".idea", ".vscode"}
MAX_SEARCH_RESULTS = 50
MAX_SEARCH_FILE_BYTES = 1_000_000

DEFAULT_EMBED_MODEL = "nomic-embed-text"

EMBED_KEYWORDS = ("embed", "bge", "mxbai", "nomic")

_EMBED_MODEL_CACHE = {"ts": 0.0, "model": None}
_EMBED_CACHE_FILE = os.path.join(os.getcwd(), ".embed_cache.json")
EMBED_MODEL_CACHE_TTL = 300  # seconds


def _load_embed_cache():
    if os.path.isfile(_EMBED_CACHE_FILE):
        try:
            with open(_EMBED_CACHE_FILE, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and "model" in data and "ts" in data:
                return data["model"], data["ts"]
        except Exception:
            pass
    return None, 0.0


def _save_embed_cache(model):
    try:
        with open(_EMBED_CACHE_FILE, "w") as f:
            json.dump({"model": model, "ts": time.monotonic()}, f)
    except Exception:
        pass


def is_embed_model(m):
    """True if a model dict is embedding-capable (capability flag or name hint)."""
    if m.get("embedding"):
        return True
    short = m["short"].lower()
    return any(k in short for k in EMBED_KEYWORDS)


def resolve_embed_model():
    """Pick an available embedding model from Ollama (e.g. mxbai-embed-large,
    bge-m3, embeddinggemma), falling back to DEFAULT_EMBED_MODEL. Prefers
    models Ollama flags as embedding-capable, then name hints. Checks a
    persistent JSON cache on disk so resolutions survive across sessions,
    and keeps an in-memory TTL cache for hot calls."""
    now = time.monotonic()
    cached_model, cached_ts = _load_embed_cache()
    if cached_model and now - cached_ts < EMBED_MODEL_CACHE_TTL:
        _EMBED_MODEL_CACHE["model"] = cached_model
        _EMBED_MODEL_CACHE["ts"] = cached_ts
        return cached_model
    cached_in_memory = _EMBED_MODEL_CACHE["model"]
    if cached_in_memory and now - _EMBED_MODEL_CACHE["ts"] < EMBED_MODEL_CACHE_TTL:
        return cached_in_memory
    model = DEFAULT_EMBED_MODEL
    try:
        models = list_all_models()
        flagged = [m for m in models if m.get("embedding")]
        pool = flagged or [m for m in models if any(k in m["short"].lower() for k in EMBED_KEYWORDS)]
        if pool:
            model = pool[0]["full"]
    except Exception:
        pass
    _EMBED_MODEL_CACHE["model"] = model
    _EMBED_MODEL_CACHE["ts"] = now
    _save_embed_cache(model)
    return model


# --- OCR ---

def find_powershell():
    """Return the available PowerShell executable ('powershell' or 'pwsh'), or None."""
    for exe in ("powershell", "pwsh"):
        if shutil.which(exe):
            return exe
    return None


def _ocr_windows(path):
    """OCR via Windows.Media.Ocr (Windows 10+, no installs). Returns None on failure."""
    script = r'''
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($WinRtTask, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    $netTask.Result
}
[Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] | Out-Null
[Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime] | Out-Null
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:OCR_IMG_PATH)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
$bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output "__OCR_NO_ENGINE__"; exit 2 }
$result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
$result.Text
'''
    ps = find_powershell()
    if not ps:
        return None
    try:
        env = dict(os.environ)
        env["OCR_IMG_PATH"] = path
        proc = subprocess.run(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            capture_output=True, text=True, env=env
        )
        if proc.returncode != 0:
            return None
        text = proc.stdout.strip()
        if not text or text == "__OCR_NO_ENGINE__":
            return None
        return text
    except Exception:
        return None


def _ocr_tesseract(path):
    """OCR via Tesseract if installed. Returns None on failure."""
    exe = shutil.which("tesseract")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, path, "stdout", "-l", "eng"],
            capture_output=True, text=True
        )
        if proc.returncode != 0:
            return None
        text = proc.stdout.strip()
        return text or None
    except Exception:
        return None


def _ocr_ollama_vision(path, model=None, exclude=None):
    """OCR via an Ollama vision/OCR model. Pass model (e.g. 'deepseek-ocr',
    'glm-ocr') to use a specific one; otherwise auto-pick, preferring models
    with 'ocr' in the name. exclude skips a model (matched by short or full
    name) so a failed requested model isn't immediately retried. Returns None
    on failure."""
    try:
        if model:
            model_full = model
        else:
            candidates = list_all_models()
            if exclude:
                ex = exclude.lower()
                candidates = [
                    m for m in candidates
                    if m["short"].lower() != ex and m["full"].lower() != ex
                ]
            ocr_named = [m for m in candidates if "ocr" in m["short"].lower()]
            vision_models = [m for m in candidates if m.get("vision")]
            # Prefer vision-flagged OCR models, then any OCR-named, then any vision model
            pool = ([m for m in ocr_named if m.get("vision")] or ocr_named or vision_models)
            if not pool:
                return None
            model_full = pool[0]["full"]
        payload = json.dumps({
            "model": model_full,
            "messages": [{
                "role": "user",
                "content": "Extract all text from this image verbatim and return only that text. "
                           "If the image contains no text, reply with exactly: NO_TEXT_FOUND",
                "images": [encode_image(path)]
            }],
            "stream": False
        }).encode()
        req = urllib.request.Request(OLLAMA_URL, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        text = data.get("message", {}).get("content", "").strip()
        if not text or "NO_TEXT_FOUND" in text.upper():
            return None
        return text
    except Exception:
        return None


@tool(
    name="ocr_image",
    description="Extract text from an image using OCR. Tries the specified Ollama model first (e.g. deepseek-ocr, glm-ocr), then Windows built-in OCR, Tesseract, and an Ollama vision model.",
    params={
        "path": {"type": "string", "description": "Path to an image file (jpg, png, bmp, etc.)"},
        "model": {"type": "string", "description": "Optional Ollama model to use for OCR, e.g. deepseek-ocr or glm-ocr. If omitted, auto-picks an available OCR/vision model."}
    },
    required=["path"]
)
def tool_ocr_image(args):
    path = os.path.normpath(args["path"])
    if not os.path.exists(path):
        return f"Error: file not found: {path}"
    requested = (args.get("model") or "").strip()
    backends = []
    if requested:
        backends.append((f"Ollama {requested}", lambda p: _ocr_ollama_vision(p, requested)))
    backends += [
        ("Windows OCR", _ocr_windows),
        ("Tesseract", _ocr_tesseract),
        # Auto-pick fallback — exclude the requested model so it isn't retried
        ("Ollama vision", lambda p: _ocr_ollama_vision(p, exclude=requested or None))
    ]
    tried = ", ".join(b for b, _ in backends)
    for backend, fn in backends:
        text = fn(path)
        if text:
            return f"[{backend}] {text}"
    return (f"Error: OCR could not extract any text from the image (tried {tried}). "
            "Tip: install Tesseract from https://github.com/UB-MANNHEIM/UB-Mannheim or pull a vision model (ollama pull llava).")


# --- Embeddings ---

def get_embedding_batch(model, texts):
    """Return a list of embedding vectors, one per input text, via Ollama's
    /api/embed (which accepts a list of inputs in one call)."""
    payload = json.dumps({"model": model, "input": texts}).encode()
    req = urllib.request.Request(OLLAMA_EMBED_URL, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise Exception(f"Ollama embed API error ({e.code}): {body[:200]}")
    embeddings = data.get("embeddings") or []
    if not embeddings:
        raise Exception("no embeddings returned")
    return embeddings


def get_embedding(model, text):
    """Return the embedding vector for a single piece of text."""
    return get_embedding_batch(model, [text])[0]


@tool(
    name="get_embeddings",
    description="Get embedding vector(s) for text using Ollama. Pass 'text' for a single text, or 'texts' for a list of texts embedded in one call. Useful for comparing texts by meaning.",
    params={
        "text": {"type": "string", "description": "Single text to embed (provide either 'text' or 'texts')"},
        "texts": {"type": "array", "items": {"type": "string"}, "description": "List of texts to embed in one call (provide either 'text' or 'texts')"},
        "model": {"type": "string", "description": "Embedding model (default: auto-picks an available one like mxbai-embed-large or bge-m3; override anytime)"}
    },
    required=[]
)
def tool_get_embeddings(args):
    model = args.get("model") or resolve_embed_model()
    texts = args.get("texts")
    if isinstance(texts, list) and texts:
        try:
            vecs = get_embedding_batch(model, texts)
        except Exception as e:
            return f"Error: {e} (tip: run 'ollama pull {DEFAULT_EMBED_MODEL}' and make sure Ollama is running)"
        lines = [f"Embeddings for '{model}' ({len(vecs[0])} dims) for {len(vecs)} text(s):"]
        for t, v in zip(texts, vecs):
            preview = ", ".join(f"{x:.4f}" for x in v[:6])
            shown = t if len(t) <= 60 else t[:57] + "..."
            lines.append(f"  \"{shown}\": [{preview}, ...]")
        return "\n".join(lines)
    single = args.get("text")
    if not single:
        return "Error: provide either 'text' (single) or 'texts' (list of texts)"
    try:
        emb = get_embedding(model, single)
    except Exception as e:
        return f"Error: {e} (tip: run 'ollama pull {DEFAULT_EMBED_MODEL}' and make sure Ollama is running)"
    preview = ", ".join(f"{x:.4f}" for x in emb[:8])
    return f"Embedding for '{model}' ({len(emb)} dims): [{preview}, ...]"


@tool(
    name="cosine_similarity",
    description="Compute cosine similarity (0 to 1) between two texts using embeddings. 1.0 = identical meaning, 0 = unrelated.",
    params={
        "text_a": {"type": "string", "description": "First text"},
        "text_b": {"type": "string", "description": "Second text"},
        "model": {"type": "string", "description": "Embedding model (default: auto-picks an available one like mxbai-embed-large or bge-m3)"}
    },
    required=["text_a", "text_b"]
)
def tool_cosine_similarity(args):
    model = args.get("model") or resolve_embed_model()
    try:
        a = get_embedding(model, args["text_a"])
        b = get_embedding(model, args["text_b"])
    except Exception as e:
        return f"Error: {e} (tip: run 'ollama pull {DEFAULT_EMBED_MODEL}' and make sure Ollama is running)"
    if len(a) != len(b):
        return f"Error: embedding dimension mismatch ({len(a)} vs {len(b)})"
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    if na == 0 or nb == 0:
        return "Cosine similarity: 0 (a text produced a zero vector)"
    return f"Cosine similarity: {dot / (na * nb):.4f} (1.0 = identical meaning, 0 = unrelated)"


@tool(
    name="remember_fact",
    description="Save a long-term fact about the user (name, preference, project, code word). Facts are shown to you every turn. Use when the user says remember / my name is / I prefer, or shares something worth keeping.",
    params={
        "key": {"type": "string", "description": "Short key, e.g. name, favourite_colour, code_word"},
        "value": {"type": "string", "description": "The fact to remember"},
    },
    required=["key", "value"],
)
def tool_remember_fact(args):
    return remember_fact(args.get("key", ""), args.get("value", ""))


@tool(
    name="recall_facts",
    description="List long-term facts saved about the user. Usually not needed: facts are already in your system prompt.",
    params={},
)
def tool_recall_facts(args):
    facts = load_facts()
    if not facts:
        return "No long-term facts saved yet."
    return "\n".join(f"- {f['key']}: {f['value']}" for f in facts)


@tool(
    name="forget_fact",
    description="Delete one long-term fact by key.",
    params={"key": {"type": "string", "description": "Key of the fact to forget"}},
    required=["key"],
)
def tool_forget_fact(args):
    return forget_fact(args.get("key", ""))


# --- More tools ---

@tool(
    name="search_files",
    description="Search for text inside files in a directory tree (grep-like). Supports OR queries with | separator (e.g. 'todo|fixme|hack'). Returns matching file paths, line numbers and lines.",
    params={
        "path": {"type": "string", "description": "Directory or file to search in"},
        "query": {"type": "string", "description": "Text to search for. Use | to separate multiple terms for OR search (e.g. 'TODO|FIXME|HACK')"},
        "case_sensitive": {"type": "boolean", "description": "Match case exactly (default: false)"},
        "max_per_file": {"type": "integer", "description": "Max matches per file (default: 10)"}
    },
    required=["path", "query"]
)
def tool_search_files(args):
    root = os.path.normpath(args["path"])
    query = args["query"]
    # Models send regex escapes (dragon\.) but search is literal:
    # unescape \. \( \) \[ \] so those queries still match.
    query = re.sub(r"\\([.()\[\]{}+*?^$])", r"\1", query)
    case_sensitive = bool(args.get("case_sensitive", False))
    max_per_file = int(args.get("max_per_file", 10))
    
    # Support OR queries with | separator
    if "|" in query:
        needles = [q.strip() for q in query.split("|") if q.strip()]
        if not case_sensitive:
            needles = [n.lower() for n in needles]
    else:
        needles = [query if case_sensitive else query.lower()]
    
    matches = []

    # If path is a file, search within that file only
    if os.path.isfile(root):
        try:
            with open(root, "r", encoding="utf-8", errors="replace") as f:
                file_matches = 0
                for lineno, line in enumerate(f, 1):
                    if file_matches >= max_per_file:
                        break
                    check = line if case_sensitive else line.lower()
                    if any(n in check for n in needles):
                        shown = line.strip()
                        if len(shown) > 150:
                            shown = shown[:150] + "..."
                        matches.append(f"{os.path.basename(root)}:{lineno}: {shown}")
                        file_matches += 1
        except Exception:
            return f"Error: could not read {root}"
        if not matches:
            return f"No matches for '{query}' in {os.path.basename(root)}"
        return "\n".join(matches)

    if not os.path.isdir(root):
        return f"Error: path not found: {root}"
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SEARCH_SKIP_DIRS]
        for fname in filenames:
            if len(matches) >= MAX_SEARCH_RESULTS:
                break
            if os.path.splitext(fname)[1].lower() not in TEXT_EXTENSIONS:
                continue
            fpath = os.path.join(dirpath, fname)
            try:
                if os.path.getsize(fpath) > MAX_SEARCH_FILE_BYTES:
                    continue
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    file_matches = 0
                    for lineno, line in enumerate(f, 1):
                        if file_matches >= max_per_file:
                            break
                        check = line if case_sensitive else line.lower()
                        if any(n in check for n in needles):
                            shown = line.strip()
                            if len(shown) > 150:
                                shown = shown[:150] + "..."
                            matches.append(f"{os.path.relpath(fpath, root)}:{lineno}: {shown}")
                            file_matches += 1
                            if len(matches) >= MAX_SEARCH_RESULTS:
                                break
            except Exception:
                continue
    if not matches:
        return f"No matches for '{query}' in {root}"
    out = f"Found {len(matches)} match(es) for '{query}' in {root}:\n" + "\n".join(matches)
    if len(matches) >= MAX_SEARCH_RESULTS:
        out += f"\n...(truncated at {MAX_SEARCH_RESULTS} matches)"
    return out


@tool(
    name="get_time",
    description="Get the current date and time.",
    params={}
)
def tool_get_time(args):
    now = datetime.now().astimezone()
    return f"Current date/time: {now.strftime('%Y-%m-%d %H:%M:%S %z')} ({now.strftime('%A')})"


@tool(
    name="zip_create",
    description="Compress a file or folder into a .zip archive.",
    params={
        "source": {"type": "string", "description": "File or folder to compress"},
        "destination": {"type": "string", "description": "Output .zip file path"}
    },
    required=["source", "destination"]
)
def tool_zip_create(args):
    src = os.path.normpath(args["source"])
    dst = os.path.normpath(args["destination"])
    if not os.path.exists(src):
        return f"Error: source not found: {src}"
    parent = os.path.dirname(dst)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
        if os.path.isdir(src):
            base = os.path.dirname(src) or "."
            for dirpath, dirnames, filenames in os.walk(src):
                for fname in filenames:
                    fpath = os.path.join(dirpath, fname)
                    z.write(fpath, os.path.relpath(fpath, base))
        else:
            z.write(src, os.path.basename(src))
    return f"Created archive: {dst}"


@tool(
    name="zip_extract",
    description="Extract a .zip archive into a folder.",
    params={
        "zip_path": {"type": "string", "description": "Path to the .zip file"},
        "destination": {"type": "string", "description": "Folder to extract into"}
    },
    required=["zip_path", "destination"]
)
def tool_zip_extract(args):
    zp = os.path.normpath(args["zip_path"])
    dst = os.path.normpath(args["destination"])
    if not os.path.isfile(zp):
        return f"Error: zip not found: {zp}"
    os.makedirs(dst, exist_ok=True)
    with zipfile.ZipFile(zp, "r") as z:
        # zip-slip protection: refuse members that escape the destination
        for member in z.infolist():
            target = os.path.normpath(os.path.join(dst, member.filename))
            if target != os.path.normpath(dst) and not target.startswith(os.path.normpath(dst) + os.sep):
                return f"Error: archive contains an unsafe path: {member.filename}"
        # back up anything the extraction would overwrite
        for member in z.infolist():
            target = os.path.normpath(os.path.join(dst, member.filename))
            if os.path.exists(target):
                if os.path.isdir(target):
                    backup_dir(target)
                else:
                    backup_file(target)
        z.extractall(dst)
    return f"Extracted {len(z.infolist())} entr(y/ies) to {dst}"


@tool(
    name="file_hash",
    description="Compute the hash (checksum) of a file: MD5 or SHA-256.",
    params={
        "path": {"type": "string", "description": "File to hash"},
        "algorithm": {"type": "string", "description": "md5 or sha256 (default: sha256)"}
    },
    required=["path"]
)
def tool_file_hash(args):
    path = os.path.normpath(args["path"])
    algo = (args.get("algorithm") or "sha256").lower()
    if algo not in ("md5", "sha256"):
        return f"Error: unsupported algorithm '{algo}' (use md5 or sha256)"
    if not os.path.isfile(path):
        return f"Error: not a file or not found: {path}"
    h = hashlib.md5() if algo == "md5" else hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return f"{algo.upper()}: {h.hexdigest()}"


@tool(
    name="clipboard_get",
    description="Read the current text from the Windows clipboard.",
    params={}
)
def tool_clipboard_get(args):
    ps = find_powershell()
    if not ps:
        return "Error: PowerShell not found"
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-Command", "Get-Clipboard -Raw"],
            capture_output=True, text=True
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return "(clipboard is empty or unavailable)"
        return proc.stdout.strip()
    except Exception as e:
        return f"Error: {e}"


@tool(
    name="clipboard_set",
    description="Write text to the Windows clipboard.",
    params={
        "text": {"type": "string", "description": "Text to put on the clipboard"}
    },
    required=["text"]
)
def tool_clipboard_set(args):
    ps = find_powershell()
    if not ps:
        return "Error: PowerShell not found"
    try:
        env = dict(os.environ)
        env["CLIP_TEXT"] = args["text"]
        proc = subprocess.run(
            [ps, "-NoProfile", "-Command", "Set-Clipboard -Value $env:CLIP_TEXT"],
            capture_output=True, text=True, env=env
        )
        if proc.returncode != 0:
            return f"Error setting clipboard: {proc.stderr.strip()}"
        return "Clipboard updated."
    except Exception as e:
        return f"Error: {e}"


@tool(
    name="web_search",
    description="Search the internet via DuckDuckGo. Returns titles, URLs, and short snippets for up to 10 results. Use to find documentation, libraries, image URLs, examples, etc.",
    params={
        "query": {"type": "string", "description": "Search query"},
        "num_results": {"type": "integer", "description": "Number of results (1-10, default 5)"}
    },
    required=["query"]
)
def tool_web_search(args):
    import html as html_mod
    query = args["query"]
    num = min(max(int(args.get("num_results", 5)), 1), 10)
    results = []
    
    # Method 1: DuckDuckGo Instant Answer API (works, no CAPTCHA)
    try:
        url = "https://api.duckduckgo.com/?" + urllib.parse.urlencode({"q": query, "format": "json", "no_redirect": "1"})
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        # Extract AbstractURL and RelatedTopics
        if data.get("AbstractURL"):
            results.append(f"1. {data.get('Heading', query)}\n   {data['AbstractURL']}\n   {data.get('Abstract', '')[:200]}")
        for topic in data.get("RelatedTopics", [])[:num]:
            if isinstance(topic, dict) and topic.get("FirstURL"):
                title = topic.get("Text", topic.get("FirstURL", ""))[:100]
                results.append(f"{len(results)+1}. {title}\n   {topic['FirstURL']}")
                if len(results) >= num:
                    break
        if results:
            return "\n\n".join(results[:num])
    except Exception:
        pass
    
    # Method 2: DuckDuckGo HTML (may hit CAPTCHA)
    try:
        url = "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": query})
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        })
        with urllib.request.urlopen(req, timeout=10) as resp:
            page = resp.read().decode("utf-8", errors="replace")
        for pattern in [
            r'<a[^>]+class="result__a"[^>]*href="([^"]*)"[^>]*>(.*?)</a>',
            r'<a[^>]+href="(https?://[^"]*)"[^>]*class="result__a"[^>]*>(.*?)</a>',
        ]:
            for match in re.finditer(pattern, page, re.DOTALL):
                href, title = match.groups()
                title = re.sub(r'<[^>]+>', '', title).strip()
                title = html_mod.unescape(title)
                if "uddg=" in href:
                    href = urllib.parse.unquote(href.split("uddg=")[1].split("&")[0])
                if title and href and not href.startswith("/"):
                    results.append(f"{len(results)+1}. {title}\n   {href}")
                    if len(results) >= num:
                        break
            if results:
                break
        if results:
            return "\n\n".join(results[:num])
    except Exception:
        pass
    
    # Method 3: Known working URLs for common queries (fallback)
    known_urls = {
        "tree": [
            ("Unsplash Tree Photos", "https://unsplash.com/s/photos/tree"),
            ("Pexels Tree Photos", "https://www.pexels.com/search/tree/"),
            ("Pixabay Tree Photos", "https://pixabay.com/images/search/tree/"),
            ("4K Tree Wallpapers", "https://4kwallpapers.com/search/?q=tree"),
        ],
        "forest": [
            ("Unsplash Forest Photos", "https://unsplash.com/s/photos/forest"),
            ("Pexels Forest Photos", "https://www.pexels.com/search/forest/"),
            ("Pixabay Forest Photos", "https://pixabay.com/images/search/forest/"),
            ("4K Forest Wallpapers", "https://4kwallpapers.com/search/?q=forest"),
        ],
        "nature": [
            ("Unsplash Nature Photos", "https://unsplash.com/s/photos/nature"),
            ("Pexels Nature Photos", "https://www.pexels.com/search/nature/"),
            ("Pixabay Nature Photos", "https://pixabay.com/images/search/nature/"),
        ],
        "wallpaper": [
            ("4K Wallpapers", "https://4kwallpapers.com/search/?q=wallpaper"),
            ("Wallpaper Flare", "https://www.wallpaperflare.com/search/?q=wallpaper"),
        ],
        "code": [
            ("GitHub", "https://github.com/search?q=" + urllib.parse.quote(query)),
            ("Stack Overflow", "https://stackoverflow.com/search?q=" + urllib.parse.quote(query)),
        ],
        "python": [
            ("Python Docs", "https://docs.python.org/3/"),
            ("PyPI", "https://pypi.org/search/?q=" + urllib.parse.quote(query)),
            ("Real Python", "https://realpython.com/search/?q=" + urllib.parse.quote(query)),
        ],
        "javascript": [
            ("MDN Web Docs", "https://developer.mozilla.org/search?q=" + urllib.parse.quote(query)),
            ("NPM", "https://www.npmjs.com/search?q=" + urllib.parse.quote(query)),
        ],
        "download": [
            ("GitHub Releases", "https://github.com/search?q=" + urllib.parse.quote(query) + "&type=releases"),
            ("SourceForge", "https://sourceforge.net/projects/?q=" + urllib.parse.quote(query)),
        ],
    }
    query_lower = query.lower()
    for keyword, urls in known_urls.items():
        if keyword in query_lower:
            for title, url in urls[:num]:
                results.append(f"{len(results)+1}. {title}\n   {url}")
            if results:
                return "\n\n".join(results[:num])
    
    if not results:
        return f"No results for '{query}' (search engines blocked, try using known URLs directly with download_url)"
    return "\n\n".join(results[:num])


@tool(
    name="fetch_url",
    description="Fetch a web page and return its text content. Use to read documentation, articles, or any web page. Returns cleaned text (no HTML tags).",
    params={
        "url": {"type": "string", "description": "URL to fetch"},
        "max_chars": {"type": "integer", "description": "Max characters to return (default 10000)"}
    },
    required=["url"]
)
def tool_fetch_url(args):
    url = args["url"]
    max_chars = int(args.get("max_chars", 10000))
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        })
        with urllib.request.urlopen(req) as resp:
            content_type = resp.headers.get("Content-Type", "")
            raw = resp.read()
            if "json" in content_type:
                return raw.decode("utf-8", errors="replace")[:max_chars]
            html = raw.decode("utf-8", errors="replace")
        # Strip HTML tags
        text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s+', ' ', text).strip()
        import html as html_mod
        text = html_mod.unescape(text)
        if len(text) > max_chars:
            text = text[:max_chars] + "\n...(truncated)"
        return text if text else "(empty page)"
    except Exception as e:
        return f"Error: {e}"


@tool(
    name="download_url",
    description="Download a file from a URL and save it to disk.",
    params={
        "url": {"type": "string", "description": "URL to download"},
        "destination": {"type": "string", "description": "Local file path to save to"}
    },
    required=["url", "destination"]
)
def tool_download_url(args):
    url = args["url"]
    dest = os.path.normpath(args["destination"])
    parent = os.path.dirname(dest)
    if parent:
        os.makedirs(parent, exist_ok=True)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req) as resp:
            data = resp.read()
        if os.path.exists(dest):
            backup_file(dest)
        with open(dest, "wb") as f:
            f.write(data)
        return f"Downloaded: {url} -> {dest} ({len(data):,} bytes)"
    except Exception as e:
        return f"Error: {e}"


@tool(
    name="download_youtube",
    description="Download audio from a YouTube video as MP3. Can also download subtitles. Requires yt-dlp and ffmpeg installed.",
    params={
        "url": {"type": "string", "description": "YouTube URL (e.g. https://youtu.be/xxxxx or https://www.youtube.com/watch?v=xxxxx)"},
        "destination": {"type": "string", "description": "Folder to save the MP3 file to"},
        "filename": {"type": "string", "description": "Optional: custom filename (without extension). If omitted, uses the video title."},
        "subtitles": {"type": "boolean", "description": "Optional: also download subtitles (default false)"}
    },
    required=["url", "destination"]
)
def tool_download_youtube(args):
    import subprocess
    import shutil
    url = args["url"]
    dest_dir = os.path.normpath(args["destination"])
    filename = args.get("filename", "")
    get_subs = bool(args.get("subtitles", False))
    
    # Check for yt-dlp
    yt_dlp_path = shutil.which("yt-dlp")
    if not yt_dlp_path:
        return "Error: yt-dlp not found. Install it with: pip install yt-dlp"
    
    # Check for ffmpeg
    ffmpeg_path = shutil.which("ffmpeg") or r"C:\Users\roman\AppData\Local\ffmpeg\ffmpeg.exe"
    
    os.makedirs(dest_dir, exist_ok=True)
    
    # Build command
    cmd = [yt_dlp_path, "-x", "--audio-format", "mp3", "--audio-quality", "0"]
    
    if filename:
        cmd.extend(["-o", os.path.join(dest_dir, filename + ".%(ext)s")])
    else:
        cmd.extend(["-o", os.path.join(dest_dir, "%(title)s.%(ext)s")])
    
    if get_subs:
        cmd.extend(["--write-subs", "--sub-lang", "en", "--sub-format", "srt"])
    
    if ffmpeg_path:
        cmd.extend(["--ffmpeg-location", os.path.dirname(ffmpeg_path)])
    
    cmd.append(url)
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        if result.returncode == 0:
            output_files = []
            for f in os.listdir(dest_dir):
                full_path = os.path.join(dest_dir, f)
                if f.endswith(".mp3") or (get_subs and f.endswith(".srt")):
                    size = os.path.getsize(full_path)
                    output_files.append(f"{full_path} ({size:,} bytes)")
            if output_files:
                return "Downloaded:\n" + "\n".join(output_files)
            return "Downloaded but could not find output files"
        else:
            return f"Error: {result.stderr[-500:] if result.stderr else 'unknown error'}"
    except subprocess.TimeoutExpired:
        return "Error: Download timed out (5 min limit)"
    except Exception as e:
        return f"Error: {e}"


def list_all_models():
    """Fetch ALL models from Ollama (no tool filter), sorted by size."""
    try:
        req = urllib.request.Request(OLLAMA_MODELS_URL)
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
            models = []
            for m in data.get("models", []):
                caps = m.get("capabilities", [])
                name = m.get("name", "")
                size = m.get("size", 0)
                if size >= 1e9:
                    size_str = f"{size / 1e9:.1f} GB"
                elif size >= 1e6:
                    size_str = f"{size / 1e6:.0f} MB"
                else:
                    size_str = ""
                models.append({
                    "full": name,
                    "short": name.split(":")[0] if ":" in name else name,
                    "size": size_str,
                    "tools": "tools" in caps,
                    "vision": "vision" in caps,
                    "embedding": "embedding" in caps,
                })
            return models
    except Exception:
        return []


def warm_up_model(model):
    """Ask Ollama to load a model into memory now (keep_alive), so the
    first real message does not pay the load time. Best effort."""
    if not model:
        return {"status": "no model"}
    payload = json.dumps({"model": model, "keep_alive": KEEP_ALIVE}).encode()
    req = urllib.request.Request(
        OLLAMA_HOST + "/api/generate", data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT) as resp:
            resp.read()
        return {"status": "loaded", "model": model}
    except Exception as e:
        return {"status": "error", "error": str(e)}


def find_model(name):
    """Find a model by name (partial match). Returns model dict or None."""
    name_lower = name.lower()
    for m in list_all_models():
        if name_lower in m["full"].lower() or name_lower in m["short"].lower():
            return m
    return None


def pick_model():
    """Interactive model picker. Returns model dict."""
    all_models = list_all_models()
    if not all_models:
        print("No models found. Is Ollama running?")
        sys.exit(1)
    # Prefer tools+vision models
    preferred = [m for m in all_models if m["tools"] and m["vision"]]
    tool_only = [m for m in all_models if m["tools"] and not m["vision"]]
    no_tools = [m for m in all_models if not m["tools"]]
    sorted_models = preferred + tool_only + no_tools

    print(f"\nAll available models:\n")
    for i, m in enumerate(sorted_models, 1):
        tags = []
        if m["tools"]:
            tags.append("[TOOLS]")
        if m["vision"]:
            tags.append("[VISION]")
        if m["embedding"]:
            tags.append("[EMBED]")
        tag_str = " ".join(tags)
        size_str = f"({m['size']})" if m["size"] else ""
        print(f"  {i:2}. {m['short']:<40} {size_str:<12} {tag_str}")
    print(f"\nNote: [TOOLS] models support function/tool calling. [VISION] models can see images (use the 'attach' command). [EMBED] models can produce embeddings.\n")

    while True:
        try:
            choice = input(f"Pick a model [1-{len(sorted_models)}]: ").strip()
            idx = int(choice) - 1
            if 0 <= idx < len(sorted_models):
                m = sorted_models[idx]
                if not m["tools"]:
                    print(f"\n  {ANSI_YELLOW}Note: {m['short']} is not marked as a tools model by Ollama, but tools will be sent anyway — the model may or may not use them.{ANSI_RESET}\n")
                return m
        except (ValueError, EOFError):
            pass
        print(f"Please enter a number between 1 and {len(sorted_models)}.")


TOOLS = build_tool_schemas()


# --- Context doctor ---
# OHP used to always send num_ctx=8192 while new local models support
# 128K+ and Ollama recommends 64K for coding agents -- but a huge window
# costs KV-cache memory and first-token time, so size it deliberately.
_MODEL_CTX_CACHE = {}


def system_ram_gb():
    try:
        if os.name == "nt":
            import ctypes

            class _MemStatus(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            status = _MemStatus()
            status.dwLength = ctypes.sizeof(_MemStatus)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
            return round(status.ullTotalPhys / (1024 ** 3), 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                     / (1024 ** 3), 1)
    except Exception:
        return None


def model_context_length(model):
    """The model's trained context from Ollama /api/show, or None."""
    if not model:
        return None
    if model in _MODEL_CTX_CACHE:
        return _MODEL_CTX_CACHE[model]
    result = None
    try:
        data = json.dumps({"model": model}).encode()
        req = urllib.request.Request(
            "http://localhost:11434/api/show", data=data,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            info = json.loads(resp.read())
        for key, value in (info.get("model_info") or {}).items():
            if key.endswith("context_length") and isinstance(value, int):
                result = value
                break
        if result is None:
            match = re.search(r"num_ctx\s+(\d+)", info.get("parameters") or "")
            if match:
                result = int(match.group(1))
    except Exception:
        result = None
    _MODEL_CTX_CACHE[model] = result
    return result


def suggested_num_ctx(model=None, ram_gb=None):
    ram = system_ram_gb() if ram_gb is None else ram_gb
    if ram is None:
        tier = 16384
    elif ram >= 64:
        tier = 65536
    elif ram >= 32:
        tier = 32768
    elif ram >= 16:
        tier = 16384
    else:
        tier = 8192
    model_ctx = model_context_length(model) if model else None
    if model_ctx:
        tier = min(tier, model_ctx)
    return max(16384, tier) if (model_ctx or 0) >= 16384 else max(4096, tier)


def effective_num_ctx(model=None):
    """num_ctx actually sent: the env number, or auto-sized."""
    if NUM_CTX is not None:
        return NUM_CTX
    return suggested_num_ctx(model)


def context_doctor(model=None):
    """Report on context sizing: model limit, RAM, schema overhead."""
    model_ctx = model_context_length(model) if model else None
    ram = system_ram_gb()
    effective = effective_num_ctx(model)
    suggested = suggested_num_ctx(model, ram)
    all_tokens = len(json.dumps(build_tool_schemas())) // 4
    core_tokens = len(json.dumps(select_tools("fix the code"))) // 4
    warnings = []
    if model_ctx and effective > model_ctx:
        warnings.append(
            f"num_ctx {effective} exceeds the model's {model_ctx} context; "
            "Ollama will cap it and waste KV cache.")
    if effective < suggested:
        warnings.append(
            f"num_ctx {effective} is below the suggested {suggested} for "
            f"this machine; coding turns will trim history sooner. "
            "Try AGENT_NUM_CTX=auto.")
    if core_tokens > effective * 0.4:
        warnings.append(
            f"Core tool schemas alone are ~{core_tokens} tokens, over 40% "
            f"of the {effective} window.")
    if not model_ctx:
        warnings.append(
            "Could not read the model's context from Ollama "
            "(is it running and the model pulled?).")
    return {
        "model": model,
        "model_context": model_ctx,
        "ram_gb": ram,
        "configured": _NUM_CTX_RAW,
        "effective_num_ctx": effective,
        "suggested_num_ctx": suggested,
        "tool_schema_tokens_all": all_tokens,
        "tool_schema_tokens_core": core_tokens,
        "warnings": warnings,
    }


def format_doctor(report):
    lines = [
        f"Context doctor -- model: {report['model'] or '(none)'}",
        f"  model context:   {report['model_context'] or 'unknown'}",
        f"  system RAM:      {report['ram_gb'] or 'unknown'} GB",
        f"  AGENT_NUM_CTX:   {report['configured']}",
        f"  effective ctx:   {report['effective_num_ctx']}",
        f"  suggested ctx:   {report['suggested_num_ctx']}",
        f"  tool schemas:    ~{report['tool_schema_tokens_core']} tokens "
        f"(core turn) / ~{report['tool_schema_tokens_all']} (all tools)",
    ]
    for warning in report["warnings"]:
        lines.append(f"  ! {warning}")
    if not report["warnings"]:
        lines.append("  OK: context sizing looks sane.")
    return "\n".join(lines)


def _profiles_file():
    d = os.path.join(os.path.expanduser("~"), ".ohp")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "profiles.json")

def model_profile(model):
    """Per-model options remembered in ~/.ohp/profiles.json."""
    try:
        data = json.load(open(_profiles_file(), encoding="utf-8"))
        prof = data.get(model) or {}
        return {k: prof[k] for k in ("temperature", "num_ctx", "top_p")
                if k in prof}
    except Exception:
        return {}

def set_model_profile(model, **opts):
    try:
        data = json.load(open(_profiles_file(), encoding="utf-8"))
    except Exception:
        data = {}
    data.setdefault(model, {}).update(opts)
    json.dump(data, open(_profiles_file(), "w", encoding="utf-8"), indent=1)
    return data[model]

def self_check():
    """Validate every tool: schema, group, permission gating."""
    problems = []
    grouped = set().union(*_TOOL_GROUPS.values()) | set(_CORE_TOOLS)
    for name, t in sorted(TOOL_REGISTRY.items()):
        if not t.get("description"):
            problems.append(f"{name}: no description")
        for req in t.get("required", []):
            if req not in t.get("params", {}):
                problems.append(f"{name}: required '{req}' not in params")
        if name not in grouped and not name.startswith("github_"):
            problems.append(f"{name}: not in any relevant-tools group")
    return problems

def run_benchmark(model):
    """Fixed mini-suite: tool choice + JSON discipline, scored."""
    cases = [
        ("List the files in this folder", "list_directory"),
        ("Read the file README.md", "read_file"),
        ("What is the git status?", "git_status"),
        ("Search the web for ollama news", None),  # any web tool
    ]
    score = 0
    for prompt, expect in cases:
        try:
            msg = chat(model, [{"role": "system", "content": "Use tools."},
                               {"role": "user", "content": prompt}],
                       stream_to_stdout=False,
                       tools=select_tools(prompt))
            calls = [c["function"]["name"] for c in msg.get("tool_calls") or []]
        except Exception as e:
            print(f"  {prompt}: ERROR {e}"); continue
        ok = bool(calls) and (expect is None or expect in calls)
        score += ok
        print(f"  {'PASS' if ok else 'FAIL'} {prompt} -> {calls or 'no tool call'}")
    print(f"Benchmark {model}: {score}/{len(cases)}")
    return score

def ensure_ollama(wait_s=60):
    """If Ollama is down, try to start `ollama serve` hidden and
    wait for it. Returns True when reachable. (Ionel 2026-12-31:
    Ollama died mid-task and the turn just errored out.)"""
    def _up():
        try:
            urllib.request.urlopen(OLLAMA_URL + "/api/version",
                                   timeout=2)
            return True
        except Exception:
            return False
    if _up():
        return True
    exe = shutil.which("ollama")
    if not exe and os.name == "nt":
        cand = os.path.join(os.environ.get("LOCALAPPDATA", ""),
                            "Programs", "Ollama", "ollama.exe")
        exe = cand if os.path.isfile(cand) else None
    if not exe:
        return False
    try:
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        subprocess.Popen([exe, "serve"], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **kw)
    except Exception:
        return False
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if _up():
            return True
        time.sleep(1)
    return False


def chat(model, messages, use_tools=True, stream_to_stdout=True,
         on_start=None, on_token=None, tools=None):
    """chat() with one automatic retry when Ollama drops the connection
    (WinError 10054 / connection reset - usually the model runner
    crashed or ran out of memory mid-generation)."""
    if PERMISSION_MODE == "plan":
        use_tools = True  # ask_user must be available for planning Q&A
    for _m in reversed(messages or []):
        if _m.get("role") == "user":
            globals()["_LAST_USER_TEXT"] = str(_m.get("content") or "")
            break
    try:
        return _chat_once(model, messages, use_tools, stream_to_stdout,
                          on_start, on_token, tools)
    except AgentInterrupted as e:
        if not e.steering:
            raise
        # Inject steering and resume generation immediately.
        if e.partial:
            messages.append({"role": "assistant",
                             "content": e.partial})
        drain_steering(messages)
        print("\n[steering received - adjusting now]",
              file=sys.stderr, flush=True)
        return chat(model, messages, use_tools, stream_to_stdout,
                    on_start, on_token, tools)
    except Exception as e:
        if "longer than the context" in str(e) or "context length" in str(e):
            print("\n[context full - trimming history and retrying...]",
                  file=sys.stderr, flush=True)
            short = trim_messages(messages, model, budget_scale=0.35)
            core = [t for t in (tools or [])
                    if t["function"]["name"] in _CORE_TOOLS] or tools
            return _chat_once(model, short, use_tools, stream_to_stdout,
                              on_start, on_token, core)
        if "Cannot reach Ollama" in str(e):
            # Persistent recovery (Ionel, 2027-01-01): if the server
            # falls, keep trying to bring it back and RESUME the same
            # turn - never just error out on the first failure.
            retries = int(os.environ.get("AGENT_OLLAMA_RETRIES", "6"))
            last = e
            for attempt in range(1, retries + 1):
                print(f"\n[Ollama down - recovery {attempt}/{retries}: "
                      "starting it and resuming...]",
                      file=sys.stderr, flush=True)
                if ensure_ollama(wait_s=60):
                    try:
                        warm_up_model(model)
                        return _chat_once(model, messages, use_tools,
                                          stream_to_stdout, on_start,
                                          on_token, tools)
                    except Exception as e2:
                        last = e2
                        if "Cannot reach Ollama" not in str(e2):
                            raise
                if _INTERRUPT.is_set():
                    raise
                time.sleep(min(30, 5 * attempt))
            raise Exception(
                f"Ollama stayed down after {retries} recovery attempts "
                f"over several minutes. Start Ollama manually, then "
                f"say 'continue' - the conversation is saved. ({last})")
        if not isinstance(e, (ConnectionResetError, ConnectionAbortedError,
                              BrokenPipeError)):
            raise
        if _INTERRUPT.is_set():
            raise
        print("\n[Ollama dropped the connection - retrying once...]",
              file=sys.stderr, flush=True)
        time.sleep(2)
        warm_up_model(model)
        try:
            return _chat_once(model, messages, use_tools, stream_to_stdout,
                              on_start, on_token, tools)
        except (ConnectionResetError, ConnectionAbortedError,
                BrokenPipeError, OSError) as e:
            raise Exception(
                "Ollama closed the connection twice (the model runner "
                "likely crashed or ran out of memory). Restart Ollama, "
                "or pick a smaller model, then say 'continue'. "
                f"({e})")

def _chat_once(model, messages, use_tools=True, stream_to_stdout=True, on_start=None, on_token=None, tools=None):
    """Send messages to Ollama and return the assistant message dict.
    If stream_to_stdout is True, print tokens as they arrive.
    on_start is called when the first chunk arrives (use to stop thinking animation).
    on_token, if given, is called with each content delta as it arrives
    (the web UI uses it to stream tokens to the browser).
    If use_tools is False, omit tools from the request."""
    _msgs = trim_messages(messages, model)
    if not any(m.get("role") == "user" for m in _msgs):
        # Some model templates crash (Jinja 'No user query found',
        # Ionel 2027-01-01) when trimming dropped every user turn.
        _last_user = next((m for m in reversed(messages or [])
                           if m.get("role") == "user"), None)
        _msgs = _msgs + [_last_user or
                         {"role": "user", "content": "continue"}]
    payload = {
        "model": model,
        "messages": _msgs,
        "stream": True,
        "keep_alive": KEEP_ALIVE,
        "options": {**model_profile(model),
                    "num_ctx": model_profile(model).get("num_ctx")
                    or effective_num_ctx(model)},
    }
    if use_tools:
        chosen = TOOLS if tools is None else tools
        if chosen:
            payload["tools"] = chosen
    data = json.dumps(payload).encode()
    req = urllib.request.Request(OLLAMA_URL, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise Exception(f"Ollama API error ({e.code}): {body[:500]}")
    except urllib.error.URLError as e:
        raise Exception(
            f"Cannot reach Ollama at {OLLAMA_URL} ({e.reason}). "
            "Is Ollama running? Start it, then try again."
        )
    global _ACTIVE_RESP
    _ACTIVE_RESP = resp

    content_parts = []
    tool_calls = {}
    started = False
    started_at = time.monotonic()
    prompt_chars = sum(len(str(m.get("content") or "")) for m in payload["messages"])

    try:
        while True:
            if _INTERRUPT.is_set():
                raise AgentInterrupted("".join(content_parts))
            with _STEER_LOCK:
                _steer_pending = bool(_STEER_QUEUE)
            if _steer_pending:
                # Steering lands NOW, mid-generation (Ionel,
                # 2027-01-01: steering sent while busy was ignored
                # until the turn ended).
                raise AgentInterrupted("".join(content_parts),
                                       steering=True)
            try:
                raw_line = resp.readline()
            except TimeoutError:
                raise Exception(
                    f"Ollama did not answer within {OLLAMA_TIMEOUT:g}s. "
                    "The model may still be loading - try again, or pick "
                    "a smaller model.")
            except (ConnectionResetError, OSError):
                if _INTERRUPT.is_set():
                    raise AgentInterrupted("".join(content_parts))
                raise
            if not raw_line:
                if _INTERRUPT.is_set():
                    raise AgentInterrupted("".join(content_parts))
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                chunk = json.loads(line)
            except json.JSONDecodeError:
                continue

            if not started:
                started = True
                if on_start:
                    on_start()

            msg = chunk.get("message", {})
            delta_content = msg.get("content", "")
            if delta_content:
                content_parts.append(delta_content)
                if on_token:
                    on_token(delta_content)
                if stream_to_stdout:
                    sys.stdout.write(delta_content)
                    sys.stdout.flush()

            delta_tool_calls = msg.get("tool_calls", [])
            for tc in delta_tool_calls:
                fn = tc.get("function", {})
                idx = tc.get("index", 0)
                if idx not in tool_calls:
                    tool_calls[idx] = {"function": {"name": "", "arguments": ""}}
                if fn.get("name"):
                    tool_calls[idx]["function"]["name"] = fn["name"]
                if fn.get("arguments"):
                    arg_val = fn["arguments"]
                    if isinstance(arg_val, dict):
                        arg_val = json.dumps(arg_val, ensure_ascii=False)
                    tool_calls[idx]["function"]["arguments"] += arg_val

            if chunk.get("done"):
                # Ollama reports real token counts here; keep them for logs.
                LAST_CHAT_STATS.clear()
                LAST_CHAT_STATS.update({
                    "model": model,
                    "prompt_chars": prompt_chars,
                    "prompt_tokens": chunk.get("prompt_eval_count"),
                    "output_tokens": chunk.get("eval_count"),
                    "tools_sent": bool(payload.get("tools")),
                    "elapsed_s": round(time.monotonic() - started_at, 2),
                })
                if chunk.get("eval_count") and chunk.get("eval_duration"):
                    LAST_CHAT_STATS["tokens_per_s"] = round(
                        chunk["eval_count"] / (chunk["eval_duration"] / 1e9), 1
                    )
                log_event("chat", **LAST_CHAT_STATS)
                break
    finally:
        _ACTIVE_RESP = None
        resp.close()

    result = {"role": "assistant", "content": "".join(content_parts)}
    if not tool_calls:
        # Text tool-call recovery (Ionel, 2027-01-01): after an
        # Ollama restart the model printed "**Tool call: run_command**
        # ```json {...}```" as TEXT instead of a real tool call.
        _m = re.search(
            r"Tool call:\s*\*?\*?(\w+)\*?\*?\s*```(?:json)?\s*"
            r"(\{.*?\})\s*```",
            result["content"], re.DOTALL)
        if _m:
            try:
                _args = json.loads(_m.group(2))
            except Exception:
                _args = {}
            result["tool_calls"] = [{"function": {
                "name": _m.group(1), "arguments": _args}}]
            result["content"] = result["content"][:_m.start()].strip()
    if tool_calls:
        tc_list = []
        for i in sorted(tool_calls.keys()):
            tc = tool_calls[i]
            # Parse accumulated arguments string back to dict for Ollama
            args_str = tc["function"]["arguments"]
            if isinstance(args_str, str):
                try:
                    tc["function"]["arguments"] = json.loads(args_str) if args_str.strip() else {}
                except json.JSONDecodeError:
                    tc["function"]["arguments"] = {}
            tc_list.append(tc)
        result["tool_calls"] = tc_list
    return result


def resolve_instructions(path):
    """Project AGENT.md wins; otherwise fall back to the one bundled
    with the installed agent, so `ohp` works in any folder."""
    if os.path.isfile(path):
        return path
    bundled = os.path.join(_AGENT_DIR, os.path.basename(path))
    return bundled if os.path.isfile(bundled) else path


def load_instructions(path):
    with open(resolve_instructions(path), "r", encoding="utf-8") as f:
        return f.read()


def _apply_workdir(path):
    """Switch the working folder and move session/memory/log/backups
    with it. Returns the absolute folder, or None if it does not exist."""
    dest = os.path.abspath(os.path.expanduser(str(path).strip().strip('"')))
    if not os.path.isdir(dest):
        return None
    os.chdir(dest)
    globals()["SESSION_FILE"] = os.environ.get(
        "AGENT_SESSION_FILE", os.path.join(_state_dir(), "session.json"))
    globals()["MEMORY_FILE"] = os.environ.get(
        "AGENT_MEMORY_FILE", os.path.join(_state_dir(), "memory.json"))
    globals()["LOG_FILE"] = os.environ.get(
        "AGENT_LOG_FILE", os.path.join(_state_dir(), "agent.log.jsonl"))
    globals()["BACKUP_DIR"] = os.path.join(os.getcwd(), "_agent_backups")
    return dest


def main():
    _PLANNED_FILES.clear()
    _READ_HISTORY.clear()
    load_plugins()
    # TOOLS was built at import time, before plugins registered themselves.
    global TOOLS
    TOOLS = build_tool_schemas()
    global selected_model_name, instructions_file, _ACTIVE_WATCHER, _CONFIRM_HANDLER
    # Parse flags from the command line (--color / --no-color / --web).
    # Last flag wins; all flags are removed so none leak into positional
    # args. _ANSI_ENABLED is reset so the force flag applies to this session.
    global _COLOR_FORCE, _ANSI_ENABLED
    args = sys.argv[1:]
    if "--check" in args:
        load_plugins()
        problems = self_check()
        print(f"{len(TOOL_REGISTRY)} tools checked.")
        print("\n".join(problems) if problems else "All tools OK: schemas, groups, gating.")
        return
    if "--benchmark" in args:
        load_plugins()
        models = [a for a in args if not a.startswith("-")]
        run_benchmark(models[0] if models else pick_model())
        return
    if "--version" in args or "-V" in args:
        print(f"OHP {__version__}")
        return
    _COLOR_FORCE = None
    _web_mode = False
    for a in args:
        if a == "--no-color":
            _COLOR_FORCE = False
        elif a == "--color":
            _COLOR_FORCE = True
        elif a == "--web":
            _web_mode = True
    args = [a for a in args if a not in ("--color", "--no-color", "--web")]
    # Working folder: `ohp --dir C:\path\to\app`, `ohp -C <folder>`, or
    # simply `ohp C:\path\to\app` - a positional argument that is an
    # existing folder is the project, NOT a model name.
    _workdir = None
    _rest = []
    _i = 0
    while _i < len(args):
        if args[_i] in ("--dir", "-C") and _i + 1 < len(args):
            _workdir = args[_i + 1]
            _i += 2
        elif _workdir is None and os.path.isdir(os.path.expanduser(args[_i])):
            _workdir = args[_i]
            _i += 1
        else:
            _rest.append(args[_i])
            _i += 1
    args = _rest
    if _workdir is not None:
        if _apply_workdir(_workdir) is None:
            print(f"Error: folder not found: {_workdir}")
            sys.exit(1)
    sys.argv = [sys.argv[0]] + args
    _ANSI_ENABLED = None
    if len(sys.argv) > 1:
        model_name = sys.argv[1]
        model_info = find_model(model_name)
        if model_info is None:
            print(f"Note: '{model_name}' was not found in Ollama's model list — defaulting to text-only mode.\n")
    elif _web_mode:
        # Web mode must show its link immediately: no CLI model picker,
        # and the server starts even if Ollama is down (the page itself
        # warns and lists models once Ollama is up). Default to the
        # first tools-capable model; the web picker can switch.
        models = list_all_models()
        chosen = next((m for m in models if m.get("tools") and not m.get("embedding")),
                      models[0] if models else None)
        if chosen:
            model_name = chosen["full"]
            model_info = chosen
        else:
            model_name = ""
            model_info = None
            print("Warning: no Ollama models found - is Ollama running? "
                  "Starting the web UI anyway; start Ollama and refresh.")
    else:
        chosen = pick_model()
        model_name = chosen["full"]
        model_info = chosen
    instructions_file = sys.argv[2] if len(sys.argv) > 2 else "AGENT.md"
    selected_model_name = model_name
    if not _web_mode:
        _CONFIRM_HANDLER = confirm_destructive
        globals()["_ASK_HANDLER"] = ask_user_cli
    if _web_mode:
        globals()["_ASK_HANDLER"] = ask_user_web
        # Block: returning here would exit the process and kill the
        # daemon server thread immediately.
        start_web_server(block=True)
        return

    try:
        system_prompt = load_instructions(instructions_file)
    except FileNotFoundError:
        print(f"Error: {instructions_file} not found. Create it with your instructions.")
        sys.exit(1)

    use_tools = True  # Always send tools — let the model decide whether to use them
    model_has_vision = bool(model_info and model_info.get("vision"))

    if _colors_enabled():
        bar = _c("=" * 56, ANSI_CYAN)
        print(bar)
        print("  " + _c("OHP", ANSI_MAGENTA, ANSI_BOLD) + _c(f"  v{__version__}  ", ANSI_DIM)
              + _c("local-model harness", ANSI_CYAN))
        print(bar)
        print(f"{_c('Model:', ANSI_BOLD, ANSI_GREEN)} {_c(model_name, ANSI_CYAN, ANSI_BOLD)}"
              f"   {_c('Mode:', ANSI_BOLD, ANSI_GREEN)} {_c(PERMISSION_MODE, ANSI_YELLOW, ANSI_BOLD)}")
        print(f"{_c('Folder:', ANSI_BOLD, ANSI_GREEN)} {_c(os.getcwd(), ANSI_CYAN)}"
              + _c("  (cd <folder> switches project)", ANSI_DIM))
        print(f"{_c('Instructions:', ANSI_BOLD, ANSI_GREEN)} {instructions_file}")
        print(f"{_c('Tools:', ANSI_BOLD, ANSI_GREEN)} {len(TOOL_REGISTRY)} available "
              + _c("(relevant ones sent per turn)", ANSI_DIM))
        if model_has_vision:
            print(f"{_c('Vision:', ANSI_BOLD, ANSI_GREEN)} yes - use 'attach <image path>'")
        print(f"{_c('Commands:', ANSI_BOLD, ANSI_GREEN)} 'quit', 'reload', 'mode plan|ask|auto', "
              "'doctor', 'ollamalist', 'backups', 'attach <path>', 'help'")
        print(f"{_c('Stop:', ANSI_BOLD, ANSI_YELLOW)} press Esc then X (or Ctrl+C) mid-answer\n")
    else:
        print(f"OHP v{__version__} - local-model harness")
        print(f"Model: {model_name}   Mode: {PERMISSION_MODE}")
        print(f"Folder: {os.getcwd()}  (cd <folder> switches project)")
        print(f"Instructions: {instructions_file}")
        print(f"Tools: {len(TOOL_REGISTRY)} available (relevant ones sent per turn)")
        if model_has_vision:
            print("Vision: yes - use 'attach <image path>'")
        print("Commands: 'quit', 'reload', 'mode plan|ask|auto', 'doctor', 'ollamalist', 'backups', 'attach <path>', 'help'")
        print("Stop: press Esc then X (or Ctrl+C) mid-answer\n")
    if _COLOR_FORCE is True:
        print("Colors: forced ON (--color)\n")
    elif _COLOR_FORCE is False:
        print("Colors: forced OFF (--no-color)\n")

    messages = [{"role": "system", "content": system_with_memory(system_prompt)}] + load_session()
    if len(messages) > 1:
        print(f"Restored {len(messages) - 1} message(s) from {SESSION_FILE} "
              f"(type 'clear' for a fresh chat)\n")
    pending_images = []
    pending_typeahead = ""
    queued_prompts = []

    while True:
        try:
            if queued_prompts:
                user_input = queued_prompts.pop(0)
                print(f"{_c('You>', ANSI_BOLD, ANSI_GREEN)} {user_input} "
                      + _c("(queued)", ANSI_DIM))
            else:
                if _colors_enabled():
                    user_input = input(f"{ANSI_BOLD}{ANSI_GREEN}You>{ANSI_RESET} {pending_typeahead}")
                else:
                    user_input = input(f"You: {pending_typeahead}")
                user_input = (pending_typeahead + user_input).strip()
                pending_typeahead = ""
        except (EOFError, KeyboardInterrupt):
            if _colors_enabled():
                print(f"\n{ANSI_CYAN}Bye!{ANSI_RESET}")
            else:
                print("\nBye!")
            break

        if not user_input:
            continue

        lower = user_input.lower()

        if lower == "quit":
            break

        if lower in ("clear", "new"):
            messages = [{"role": "system", "content": system_with_memory(system_prompt)}]
            save_session(messages, summary="")
            _PLANNED_FILES.clear()
            print("Conversation cleared.\n")
            continue

        if lower == "pwd":
            print(f"Working folder: {os.getcwd()}\n")
            continue

        if lower == "cd" or lower.startswith("cd "):
            target = user_input[2:].strip().strip('"').strip("'")
            if not target:
                print(f"Working folder: {os.getcwd()}")
                print("Usage: cd <folder>  (switch project folder)\n")
                continue
            dest = os.path.abspath(os.path.expanduser(target))
            if not os.path.isdir(dest):
                print(f"Error: folder not found: {dest}\n")
                continue
            save_session(messages)
            _apply_workdir(dest)
            _PLANNED_FILES.clear()
            system_prompt = load_instructions(instructions_file)
            messages = [{"role": "system",
                         "content": system_with_memory(system_prompt)}] + load_session()
            print(_c(f"Working folder: {os.getcwd()}", ANSI_CYAN, ANSI_BOLD))
            print(f"Session: {SESSION_FILE} "
                  f"({len(messages) - 1} message(s) restored)\n")
            continue

        if lower == "doctor":
            print(format_doctor(context_doctor(model_name)) + "\n")
            continue

        if lower == "mode" or lower.startswith("mode "):
            wanted = lower[4:].strip()
            if not wanted:
                print(f"Permission mode: {PERMISSION_MODE} "
                      "(plan = read-only, ask = approve mutating tools, "
                      "auto = only destructive actions ask)\n")
            elif set_permission_mode(wanted):
                print(f"Permission mode: {PERMISSION_MODE}\n")
            else:
                print("Usage: mode plan|ask|auto\n")
            continue

        if lower == "reload":
            system_prompt = load_instructions(instructions_file)
            # Keep the conversation, only refresh the instructions.
            messages = [{"role": "system", "content": system_with_memory(system_prompt)}] + messages[1:]
            _PLANNED_FILES.clear()
            print(f"Reloaded {instructions_file}\n")
            continue

        if lower == "ollamalist":
            all_models = list_all_models()
            if not all_models:
                print("\nNo models found. Is Ollama running?\n")
                continue
            max_short = max(len(m["short"]) for m in all_models)
            print(f"\n{'':4}{'MODEL':<{max_short + 2}}{'SIZE':<12}{'TOOLS':<8}{'VISION':<8}EMBED")
            print(f"{'':4}{'-' * (max_short + 2)}{'':<12}{'-----':<8}{'------':<8}{'-----'}")
            for i, m in enumerate(all_models, 1):
                size_part = m["size"] if m["size"] else "-"
                tools_tag = "YES" if m["tools"] else "no"
                vision_tag = "YES" if m["vision"] else "no"
                embed_tag = "YES" if is_embed_model(m) else "no"
                print(f"  {i}. {m['short']:<{max_short + 2}}{size_part:<12}{tools_tag:<8}{vision_tag:<8}{embed_tag}")
            print()
            continue

        if lower == "embedlist":
            embed_models = [m for m in list_all_models() if is_embed_model(m)]
            if not embed_models:
                print("\nNo embedding-capable models found. Pull one: ollama pull nomic-embed-text\n")
                continue
            print("\nEmbedding-capable models:")
            for i, m in enumerate(embed_models, 1):
                print(f"  {i}. {m['full']}  ({m['size']})")
            print("\nVerifying each returns vectors (this loads the models, may take a moment)...")
            for i, m in enumerate(embed_models, 1):
                try:
                    vec = get_embedding(m["full"], "embedding test")
                    print(f"  {i}. {m['full']} -> OK ({len(vec)} dims)")
                except Exception as e:
                    print(f"  {i}. {m['full']} -> FAILED ({e})")
            print()
            continue

        if lower == "backups":
            if not os.path.isdir(BACKUP_DIR):
                print("\nNo backups yet. Backups are created automatically the first time a file is modified.\n")
                continue
            count = 0
            print(f"\nBackup store: {BACKUP_DIR}")
            for stamp in sorted(os.listdir(BACKUP_DIR), reverse=True):
                stamp_dir = os.path.join(BACKUP_DIR, stamp)
                if not os.path.isdir(stamp_dir):
                    continue
                for dirpath, dirnames, filenames in os.walk(stamp_dir):
                    for fname in filenames:
                        count += 1
                        rel = os.path.relpath(os.path.join(dirpath, fname), stamp_dir)
                        print(f"  [{stamp[:12]}] {rel}")
            print(f"  ({count} backed-up version(s) — the model can restore any of them with the restore_file tool)\n")
            continue

        if lower == "colorcheck":
            ok = _colors_enabled()
            print(f"\nANSI colors: {'ENABLED' if ok else 'DISABLED'}")
            print(f"  os.name: {os.name}")
            print(f"  _COLOR_FORCE: {_COLOR_FORCE}")
            print(f"  NO_COLOR env: {os.environ.get('NO_COLOR', '(unset)')}")
            print(f"  FORCE_COLOR env: {os.environ.get('FORCE_COLOR', '(unset)')}")
            vt_ok = _enable_windows_vt()
            print(f"  _enable_windows_vt(): {vt_ok}")
            print(f"  stdout.isatty(): {sys.stdout.isatty()}")
            print(f"  stdout.fileno(): {sys.stdout.fileno()}")
            if ok:
                print(f"\n  {ANSI_RED}RED{ANSI_RESET}  {ANSI_GREEN}GREEN{ANSI_RESET}  {ANSI_YELLOW}YELLOW{ANSI_RESET}  {ANSI_CYAN}CYAN{ANSI_RESET}  {ANSI_BOLD}{ANSI_CYAN}BOLD CYAN{ANSI_RESET}")
                print("  If you see colored words above, output is colorized.\n")
            else:
                print("  No colors — your terminal does not report ANSI support (or NO_COLOR is set).")
                print("  Tip: launch with 'python agent.py --color' to force colors, or --no-color to disable.\n")
            continue

        if lower == "help":
            if _colors_enabled():
                print(f"{ANSI_BOLD}Commands:{ANSI_RESET}")
                print(f"  {ANSI_CYAN}quit{ANSI_RESET}            exit the agent")
                print(f"  {ANSI_CYAN}reload{ANSI_RESET}          re-read AGENT.md without restarting")
                print(f"  {ANSI_CYAN}mode [plan|ask|auto]{ANSI_RESET}  permission mode (plan=read-only)")
                print(f"  {ANSI_CYAN}doctor{ANSI_RESET}          context sizing report (num_ctx, RAM, schema overhead)")
                print(f"  {ANSI_CYAN}ollamalist{ANSI_RESET}      list all models and their capabilities (TOOLS/VISION/EMBED)")
                print(f"  {ANSI_CYAN}embedlist{ANSI_RESET}       list embedding models and verify they return vectors")
                print(f"  {ANSI_CYAN}backups{ANSI_RESET}         show the automatic backup store (_agent_backups/)")
                print(f"  {ANSI_CYAN}colorcheck{ANSI_RESET}      test whether ANSI colors render in this terminal")
                print(f"  {ANSI_CYAN}attach <path>{ANSI_RESET}   attach an image (jpg/jpeg/png/gif/webp/bmp) to your next message")
                print(f"  {ANSI_CYAN}attach{ANSI_RESET}          list pending attachments")
                print(f"  {ANSI_CYAN}clearattach{ANSI_RESET}     remove pending attachments")
                print(f"  {ANSI_CYAN}Esc then X{ANSI_RESET}      stop the agent mid-answer (Esc alone does nothing)")
            else:
                print("Commands:")
                print("  quit            exit the agent")
                print("  reload          re-read AGENT.md without restarting")
                print("  mode [plan|ask|auto]  permission mode (plan=read-only)")
                print("  doctor          context sizing report (num_ctx, RAM, schema overhead)")
                print("  ollamalist      list all models and their capabilities (TOOLS/VISION/EMBED)")
                print("  embedlist       list embedding models and verify they return vectors")
                print("  backups         show the automatic backup store (_agent_backups/)")
                print("  colorcheck      test whether ANSI colors render in this terminal")
                print("  attach <path>   attach an image (jpg/jpeg/png/gif/webp/bmp) to your next message")
                print("  attach          list pending attachments")
                print("  clearattach     remove pending attachments")
                print("  Esc then X      stop the agent mid-answer (Esc alone does nothing)")
            print()
            continue

        if lower == "clearattach":
            pending_images.clear()
            print("Cleared pending attachments.\n")
            continue

        attach_operand = None
        if lower == "attach":
            attach_operand = ""
        elif lower.startswith("attach "):
            attach_operand = user_input[6:].strip()

        if attach_operand is not None:
            if not attach_operand:
                if pending_images:
                    print("Pending images:")
                    for i, p in enumerate(pending_images, 1):
                        print(f"  {i}. {p['path']}")
                    print()
                else:
                    print("No pending images. Usage: attach C:/pictures/photo.jpg\n")
                continue
            # Only treat as an attach command when the operand looks like a path,
            # so normal messages starting with "attach" (e.g. "attach this file to...")
            # aren't hijacked.
            looks_like_path = (
                "/" in attach_operand
                or "\\" in attach_operand
                or ":" in attach_operand
                or os.path.splitext(attach_operand)[1].lower() in IMAGE_EXTS
                or os.path.exists(attach_operand)
            )
            if looks_like_path:
                if not model_has_vision:
                    if _colors_enabled():
                        print(f"  {ANSI_YELLOW}[warning] the selected model may not support images{ANSI_RESET}")
                    else:
                        print("  [warning] the selected model may not support images")
                result = attach_image(pending_images, attach_operand)
                print(f"{result}\n")
                continue
            # otherwise fall through and treat as a normal user message

        if lower == "memory":
            facts = load_facts()
            print("\nLong-term facts:" if facts else "\nNo long-term facts yet.")
            for fact in facts:
                print(f"  {fact['key']}: {fact['value']}")
            summary = load_summary()
            if summary:
                print(f"\nConversation summary:\n{summary}")
            print()
            continue

        if lower.startswith("remember "):
            # remember key = value
            rest = user_input[len("remember "):]
            if "=" in rest:
                key, value = rest.split("=", 1)
                print(remember_fact(key, value) + "\n")
                messages[0] = {"role": "system", "content": system_with_memory(system_prompt)}
            else:
                print("Usage: remember key = value\n")
            continue

        _INTERRUPT.clear()
        watcher = KeyWatcher(_request_interrupt)
        watcher.start()
        _ACTIVE_WATCHER = watcher
        try:
            # Normal user message
            # Fresh plan scope per request - except "continue", which
            # must keep the plan (and tools) from the unfinished task.
            if not re.search(r"\b(continue|continua|finish|termina|go on)\b",
                             user_input, re.IGNORECASE):
                _PLANNED_FILES.clear()
            # Refresh facts/summary and compact old turns before they slow us down.
            messages[0] = {"role": "system", "content": system_with_memory(system_prompt)}
            messages = maybe_compact(messages, model_name, notify=True)
            user_msg = {"role": "user", "content": user_input}
            if pending_images:
                user_msg["images"] = [p["data"] for p in pending_images]
                if _colors_enabled():
                    print(f"  {ANSI_YELLOW}[sending {len(pending_images)} attached image(s)]{ANSI_RESET}")
                else:
                    print(f"  [sending {len(pending_images)} attached image(s)]")
                pending_images.clear()
            messages.append(user_msg)

            total_start = time.monotonic()
            tools_used = 0
            edits_made = 0
            edited_paths = []
            verify_done = False
            continue_nudges = 0
            user_msg_idx = len(messages) - 1  # Track user message position
            tool_iterations = 0
            MAX_TOOL_ITERATIONS = int(os.environ.get("AGENT_MAX_TOOL_ITERATIONS", "80"))

                # Tool loop: keep going until model gives a text reply
            while True:
                if _INTERRUPT.is_set():
                    raise AgentInterrupted()
                if drain_steering(messages):
                    print("\n  " + _c("[steering received - adjusting]", ANSI_CYAN))
                tool_iterations += 1
                if tool_iterations > MAX_TOOL_ITERATIONS:
                    if _colors_enabled():
                        print(f"\n  {ANSI_YELLOW}⚠ Reached max tool iterations ({MAX_TOOL_ITERATIONS}), stopping.{ANSI_RESET}\n")
                    else:
                        print(f"\nWarning: Reached max tool iterations ({MAX_TOOL_ITERATIONS}), stopping.\n")
                    save_session(messages)
                    break

                _thinking_stop = threading.Event()
                _thinking_start = time.monotonic()
                _thinking_frames = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]
                def _thinking_tick():
                    i = 0
                    while not _thinking_stop.is_set():
                        elapsed = time.monotonic() - _thinking_start
                        m, s = divmod(int(elapsed), 60)
                        frame = _thinking_frames[i % len(_thinking_frames)]
                        if _colors_enabled():
                            sys.stdout.write(f"\r  {ANSI_CYAN}{frame} Thinking... [{m:02d}:{s:02d}]{ANSI_RESET}  ")
                        else:
                            sys.stdout.write(f"\r  {frame} Thinking... [{m:02d}:{s:02d}]  ")
                        sys.stdout.flush()
                        i += 1
                        _thinking_stop.wait(0.08)
                _thinking_thread = threading.Thread(target=_thinking_tick, daemon=True)
                _thinking_thread.start()
                _thinking_state = {"cleared": False}
                def _stop_thinking():
                    if _thinking_state["cleared"]:
                        return
                    _thinking_state["cleared"] = True
                    _thinking_stop.set()
                    _thinking_thread.join(timeout=0.5)
                    sys.stdout.write("\r" + " " * 40 + "\r")
                    sys.stdout.flush()

                try:
                    recent_user = " ".join(
                        str(m.get("content") or "")
                        for m in messages[-6:] if m.get("role") == "user"
                    )
                    msg = chat(
                        model_name,
                        messages,
                        # After a tool call, always keep tools available so the
                        # model can continue; first round only if it looks needed.
                        use_tools=use_tools and (tools_used > 0 or needs_tools(user_input)),
                        on_start=_stop_thinking,
                        tools=select_tools(recent_user),
                    )
                except (AgentInterrupted, KeyboardInterrupt):
                    _stop_thinking()
                    raise
                except Exception as e:
                    _stop_thinking()
                    elapsed_think = time.monotonic() - _thinking_start
                    m, s = divmod(int(elapsed_think), 60)
                    if _colors_enabled():
                        sys.stdout.write(f"\r  {ANSI_RED}✗{ANSI_RESET} Failed [{m:02d}:{s:02d}]{' ' * 30}\n")
                        print(f"  {ANSI_RED}Error: {e}{ANSI_RESET}\n")
                    else:
                        sys.stdout.write(f"\r  FAIL [{m:02d}:{s:02d}]\n")
                        print(f"\nError: {e}\n")
                    # Preserve context: add error message so model can retry with smaller content
                    messages.append({"role": "assistant", "content": f"[API error: {e}]\nYour tool call was too large. Try again with smaller content — split large files into multiple smaller create_file/edit_file calls."})
                    save_session(messages)
                    break

                _stop_thinking()

                # If the model is going to call tools (loop continues), the image has
                # been seen — drop it from history so later rounds don't re-upload
                # the base64. Single-shot answers keep it so follow-up questions
                # about the image still work.
                if (
                    msg.get("tool_calls")
                    and user_msg_idx < len(messages)
                    and "images" in messages[user_msg_idx]
                ):
                    del messages[user_msg_idx]["images"]

                # Add the assistant message
                messages.append(msg)

                # Auto-verify: edits happened and the model thinks it is
                # done -- run the tests once; on failure give it one repair
                # round with the output instead of trusting it.
                if not msg.get("tool_calls") and edits_made and not verify_done:
                    verify_done = True
                    result = run_verify(verify_cwd_for(edited_paths))
                    if result is not None:
                        ok, report = result
                        print(f"\n  {report.splitlines()[0]}")
                        if not ok:
                            messages.append({
                                "role": "user",
                                "content": report + "\nFix the failure, then finish.",
                            })
                            continue
                # Completion guard: half an app is not done.
                if not msg.get("tool_calls") and continue_nudges < 8:
                    reason = unfinished_work(msg.get("content"), edits_made, edited_paths)
                    if reason:
                        continue_nudges += 1
                        print("\n  " + _c(f"[not finished: {reason} - pushing the model to continue {continue_nudges}/8]", ANSI_YELLOW))
                        messages.append({"role": "user",
                                         "content": _continue_nudge(reason)})
                        continue
                # If no tool calls, we're done
                if not msg.get("tool_calls"):
                    total = time.monotonic() - total_start
                    print()  # newline after streaming output
                    if tools_used > 0:
                        if _colors_enabled():
                            print(f"  {ANSI_GREEN}✓ {tools_used} tool call(s), total {fmt_elapsed(total)}{ANSI_RESET}")
                        else:
                            print(f"  OK {tools_used} tool call(s), total {fmt_elapsed(total)}")
                    print()
                    if LAST_CHAT_STATS:
                        stats = LAST_CHAT_STATS
                        print(
                            f"  [{stats.get('elapsed_s', '?')}s"
                            f" prompt={stats.get('prompt_tokens') or stats.get('prompt_chars')} tok/chars"
                            f" out={stats.get('output_tokens')} tok"
                            f" {stats.get('tokens_per_s', '')} tok/s"
                            f" tools={'yes' if stats.get('tools_sent') else 'no'}]\n"
                        )
                    save_session(messages)
                    break

                # Execute each tool call
                for tc in msg["tool_calls"]:
                    if _INTERRUPT.is_set():
                        raise AgentInterrupted(msg.get("content", ""))
                    fn = tc["function"]
                    tool_name = fn["name"]
                    tool_args = fn["arguments"]
                    # Some Ollama models return arguments as a JSON string instead of a dict
                    if isinstance(tool_args, str):
                        try:
                            tool_args = json.loads(tool_args)
                        except json.JSONDecodeError:
                            result = "Error: tool arguments is an invalid JSON string"
                            messages.append({"role": "tool", "content": result})
                            continue
                    args_str = json.dumps(tool_args, ensure_ascii=False)
                    if len(args_str) > 100:
                        args_str = args_str[:100] + "..."
                    if _colors_enabled():
                        print(f"  {ANSI_MAGENTA}{ANSI_BOLD}> {tool_name}{ANSI_RESET}{ANSI_DIM}({args_str}){ANSI_RESET}")
                    else:
                        print(f"  > {tool_name}({args_str})")
                    t0 = time.monotonic()
                    result = exec_tool(tool_name, tool_args)
                    tool_time = time.monotonic() - t0
                    tools_used += 1
                    if tool_name in _EDIT_TOOLS and not result.startswith("Error"):
                        edits_made += 1
                        edited_paths.append(
                            tool_args.get("path") or tool_args.get("destination"))
                    result = show_tool_result(tool_name, result, tool_time)
                    messages.append({"role": "tool", "content": result})

        except (AgentInterrupted, KeyboardInterrupt) as exc:
            partial = getattr(exc, "partial", "")
            print("\n  " + _c("Stopped.", ANSI_YELLOW, ANSI_BOLD) + " Type your next message, or 'quit' to exit.\n")
            if partial:
                messages.append({"role": "assistant", "content": partial + "\n[stopped by user]"})
            save_session(messages)
        finally:
            pending_typeahead = watcher.stop()
            queued_prompts.extend(getattr(watcher, "queued", []))
            _ACTIVE_WATCHER = None
            _INTERRUPT.clear()

# --- Web UI ---

WEB_PORT = 8123

WEB_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Ollama Agent</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #1a1a2e; color: #e0e0e0; display: flex; height: 100vh; }
#sidebar { width: 260px; background: #16213e; border-right: 1px solid #0f3460; display: flex; flex-direction: column; overflow-y: auto; }
#sidebar h2 { padding: 16px; font-size: 14px; color: #e94560; border-bottom: 1px solid #0f3460; }
.sidebar-section { padding: 12px 16px; border-bottom: 1px solid #0f3460; }
.sidebar-section label { display: block; font-size: 11px; text-transform: uppercase; color: #888; margin-bottom: 6px; }
.sidebar-section select, .sidebar-section input { width: 100%; padding: 6px 8px; background: #0f3460; border: 1px solid #1a1a2e; color: #e0e0e0; border-radius: 4px; font-size: 13px; }
#chat { flex: 1; display: flex; flex-direction: column; }
#messages { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 8px; }
.msg { max-width: 80%; padding: 10px 14px; border-radius: 12px; font-size: 14px; line-height: 1.5; white-space: pre-wrap; word-wrap: break-word; }
.msg.user { background: #0f3460; align-self: flex-end; border-bottom-right-radius: 4px; }
.msg.assistant { background: #16213e; align-self: flex-start; border-bottom-left-radius: 4px; border: 1px solid #0f3460; }
.msg.system { background: #1a1a2e; align-self: center; color: #666; font-size: 12px; border: 1px solid #333; }
.msg.error { background: #3a1a1a; align-self: center; color: #e94560; font-size: 13px; }
#input-area { padding: 12px 16px; border-top: 1px solid #0f3460; display: flex; gap: 8px; }
#input { flex: 1; resize: none; font-family: inherit; max-height: 120px; padding: 10px 14px; background: #0f3460; border: 1px solid #1a1a2e; color: #e0e0e0; border-radius: 8px; font-size: 14px; outline: none; }
#input:focus { border-color: #e94560; }
#send { padding: 10px 20px; background: #e94560; color: white; border: none; border-radius: 8px; cursor: pointer; font-size: 14px; font-weight: 600; }
#send:hover { background: #c73650; }
#send:disabled { background: #555; cursor: not-allowed; }
#stop { padding: 10px 16px; background: #333; color: #e94560; border: 1px solid #e94560; border-radius: 8px; cursor: pointer; font-size: 14px; font-weight: 600; }
@media (max-width: 700px) { #sidebar { display: none; } .msg { max-width: 95%; } }
#thinking { padding: 8px 16px; color: #888; font-size: 13px; display: none; }
.tool-call { background: #0a0a1a; padding: 8px 12px; border-radius: 8px; margin: 4px 0; font-size: 12px; border-left: 3px solid #e94560; }
.tool-call .fn { color: #e94560; font-weight: 600; }
.tool-call .result { color: #888; margin-top: 4px; white-space: pre-wrap; max-height: 100px; overflow-y: auto; }
#toolbar { display: flex; gap: 8px; padding: 8px 16px; border-bottom: 1px solid #0f3460; background: #111; flex-wrap: wrap; }
#toolbar button { padding: 4px 10px; background: #0f3460; border: 1px solid #1a1a2e; color: #ccc; border-radius: 4px; cursor: pointer; font-size: 12px; }
#toolbar button:hover { background: #1a1a2e; }
#toolbar button.active { background: #e94560; color: white; border-color: #e94560; }
</style>
</head>
<body>
<div id="sidebar">
<h2>Ollama Agent</h2>
<div class="sidebar-section">
<label>Model</label>
<select id="modelSelect"><option>Loading...</option></select>
</div>
<div class="sidebar-section">
<label>Working folder</label>
<div id="folderPath" style="font-size:12px;color:#9fd;word-break:break-all;">...</div>
<input id="folderInput" type="text" placeholder="C:\path\to\your\app" style="width:100%;margin-top:6px;">
<button id="btnFolder" onclick="changeFolder()">Open this folder</button>
<button onclick="browseFolder()">Browse folders...</button>
<div id="folderBrowse" style="font-size:12px;max-height:180px;overflow-y:auto;"></div>
</div>
<div class="sidebar-section">
<label>Permission mode</label>
<select id="modeSelect">
<option value="auto">auto (only destructive asks)</option>
<option value="ask">ask (approve mutating tools)</option>
<option value="plan">plan (read-only)</option>
</select>
</div>
<div class="sidebar-section">
<label>Tools</label>
<div id="toolsList" style="font-size:12px;color:#aaa;max-height:200px;overflow-y:auto;"></div>
</div>
<div class="sidebar-section">
<label>Actions</label>
<button id="btnReload" onclick="reload()">Reload Agent</button>
<button id="btnClear" onclick="clearChat()">Clear Chat</button>
<button id="btnDoctor" onclick="doctor()">Context Doctor</button>
</div>
<div class="sidebar-section">
<label>Status</label>
<div id="status" style="font-size:12px;color:#888;">Disconnected</div>
</div>
</div>
<div id="chat">
<div id="messages"></div>
<div id="thinking">Thinking...</div>
<div id="input-area">
<textarea id="input" rows="1" placeholder="Type a message... (Enter to send, Shift+Enter for a new line)" disabled></textarea>
<button id="stop" onclick="stopAgent()" style="display:none">Stop (Esc+X)</button>
<button id="steer" onclick="steerAgent()" style="display:none">Steer</button>
<button id="send" onclick="send()" disabled>Send</button>
</div>
</div>
<script>
let selectedModel = null;
let tools = [];
let models = [];

function esc(s) { const d = document.createElement('div'); d.textContent = s; return d.innerHTML; }

function addMsg(role, text) {
const m = document.getElementById('messages');
const d = document.createElement('div');
d.className = 'msg ' + role;
d.textContent = text;
m.appendChild(d);
m.scrollTop = m.scrollHeight;
return d;
}

async function api(endpoint) {
try {
const r = await fetch(endpoint);
return await r.json();
} catch(e) {
return {error: e.message};
}
}
async function apiPost(endpoint, body) {
try {
const r = await fetch(endpoint, {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(body || {})});
return await r.json();
} catch(e) {
return {error: e.message};
}
}
let generating = false;
let promptQueue = [];
let stickToBottom = true;

async function loadModels() {
const r = await api('/api/models');
models = r.models || [];
const sel = document.getElementById('modelSelect');
sel.innerHTML = '';
models.forEach((m,i) => {
const opt = document.createElement('option');
opt.value = i;
opt.textContent = m.short + (m.size ? ' (' + m.size + ')' : '');
if (m.tools) opt.textContent += ' [TOOLS]';
if (m.vision) opt.textContent += ' [VISION]';
sel.appendChild(opt);
});
if (models.length) {
const idx = models.findIndex(m => m.full === r.selected);
sel.selectedIndex = idx >= 0 ? idx : 0;
selectedModel = models[sel.selectedIndex].full;
document.getElementById('status').textContent = 'Connected (' + models.length + ' models)';
} else {
selectedModel = null;
document.getElementById('status').textContent = 'No models found -- is Ollama running?';
}
}

async function loadTools() {
const r = await api('/api/tools');
tools = r.tools || [];
const el = document.getElementById('toolsList');
el.innerHTML = tools.map(t => '<div>' + esc(t.name) + '</div>').join('');
}

async function reload() {
const r = await apiPost('/api/reload', {});
if (r.error) { addMsg('error', r.error); return; }
await loadFolder();
checkSchedule();
setInterval(checkSchedule, 60000);
let shownQuestion = null;
setInterval(async () => {
  try {
    const d = await api('/api/status');
    if (d.question && d.question !== shownQuestion) {
      shownQuestion = d.question;
      addMsg('assistant', '? ' + d.question);
      const row = document.createElement('div');
      (d.options || []).forEach(o => {
        const b = document.createElement('button');
        b.textContent = o; b.style.margin = '4px';
        b.onclick = async () => { row.remove(); shownQuestion = null;
          addMsg('user', o); await apiPost('/api/answer', {answer: o}); };
        row.appendChild(b);
      });
      const inp = document.createElement('input');
      inp.placeholder = 'or type your answer + Enter'; inp.style.margin = '4px';
      inp.onkeydown = async e => { if (e.key === 'Enter' && inp.value.trim()) {
        row.remove(); shownQuestion = null; addMsg('user', inp.value);
        await apiPost('/api/answer', {answer: inp.value.trim()}); } };
      row.appendChild(inp);
      document.getElementById('messages').appendChild(row);
      row.scrollIntoView();
    }
  } catch (e) {}
}, 1500);
await loadModels();
warmUp();
await loadTools();
addMsg('system', 'Agent reloaded (' + (r.tools || '?') + ' tools).');
}
async function loadHistory() {
const r = await api('/api/history');
(r.messages || []).forEach(m => {
if (m.role === 'user' || m.role === 'assistant') addMsg(m.role, m.content);
});
}
async function doctor() {
const r = await api('/api/doctor?model=' + encodeURIComponent(selectedModel || ''));
if (r.error) { addMsg('error', r.error); return; }
let text = 'Context doctor: model ctx ' + (r.model_context || 'unknown') +
', RAM ' + (r.ram_gb || '?') + ' GB, effective num_ctx ' + r.effective_num_ctx +
', suggested ' + r.suggested_num_ctx + ', tool schemas ~' +
r.tool_schema_tokens_core + ' tokens (core) / ~' + r.tool_schema_tokens_all + ' (all).';
(r.warnings || []).forEach(w => { text += '\n! ' + w; });
if (!(r.warnings || []).length) text += '\nOK: context sizing looks sane.';
addMsg('system', text);
}
async function stopAgent() {
if (!generating) return;
await apiPost('/api/stop', {});
}

async function loadFolder() {
const r = await api('/api/folder');
if (r.folder) {
document.getElementById('folderPath').textContent = r.folder;
document.getElementById('folderInput').value = r.folder;
}
}
async function changeFolder() {
const path = document.getElementById('folderInput').value.trim();
if (!path) return;
const r = await apiPost('/api/folder', {path: path});
if (r.error) { addMsg('error', r.error); return; }
document.getElementById('folderPath').textContent = r.folder;
document.getElementById('messages').innerHTML = '';
addMsg('system', 'Working folder: ' + r.folder);
await loadHistory();
}
async function browseFolder(path) {
const r = await api('/api/browse' + (path ? '?path=' + encodeURIComponent(path) : ''));
const box = document.getElementById('folderBrowse');
box.innerHTML = '';
if (r.error) { box.textContent = r.error; return; }
const head = document.createElement('div');
head.textContent = r.path; head.style.color = '#9fd'; box.appendChild(head);
if (r.parent) {
const up = document.createElement('button');
up.textContent = '.. up'; up.onclick = () => browseFolder(r.parent);
box.appendChild(up);
}
const open = document.createElement('button');
open.textContent = 'Open THIS folder';
open.onclick = () => { document.getElementById('folderInput').value = r.path; changeFolder(); box.innerHTML=''; };
box.appendChild(open);
(r.dirs || []).forEach(d => {
const b = document.createElement('button');
b.textContent = d.name; b.style.display = 'block'; b.style.textAlign = 'left';
b.onclick = () => browseFolder(d.path);
box.appendChild(b);
});
}
async function checkSchedule() {
const r = await api('/api/schedule-due');
(r.due || []).forEach(prompt => {
addMsg('system', 'Scheduled: ' + prompt);
document.getElementById('input').value = prompt;
send();
});
}
async function steerAgent() {
const input = document.getElementById('input');
const text = input.value.trim();
if (!text) return;
input.value = '';
const r = await apiPost('/api/steer', {message: text});
addMsg('system', r.error ? r.error : 'Steering: ' + text);
}
async function clearChat() {
const r = await apiPost('/api/clear', {});
if (r.error) { addMsg('error', r.error); return; }
document.getElementById('messages').innerHTML = '';
}

async function send() {
const input = document.getElementById('input');
if (generating) {
const queuedText = input.value.trim();
if (queuedText) {
promptQueue.push(queuedText);
input.value = '';
addMsg('system', 'Queued (' + promptQueue.length + '): ' + queuedText);
}
return;
}
const btn = document.getElementById('send');
const stopBtn = document.getElementById('stop');
const text = input.value.trim();
if (!text) return;
input.value = '';
generating = true;
btn.disabled = false;
btn.textContent = 'Queue';
stopBtn.style.display = '';
document.getElementById('steer').style.display = '';
// Input stays enabled so the next message can be typed while waiting.
addMsg('user', text);
stickToBottom = true;
const thinkingEl = document.getElementById('thinking');
const thinkStart = Date.now();
thinkingEl.textContent = 'Thinking... 0s (Esc+X to stop)';
thinkingEl.style.display = 'block';
const thinkTimer = setInterval(() => {
thinkingEl.textContent = 'Thinking... ' + Math.floor((Date.now() - thinkStart) / 1000) + 's (Esc+X to stop)';
}, 1000);

const bubble = addMsg('assistant', '');
bubble.style.display = 'none';
let segment = document.createElement('span');
bubble.appendChild(segment);
let gotToken = false;
const messagesEl = document.getElementById('messages');
function scrollDown() { if (stickToBottom) messagesEl.scrollTop = messagesEl.scrollHeight; }
function handleEvent(ev) {
if (ev.type === 'token') {
document.getElementById('thinking').style.display = 'none';
gotToken = true;
bubble.style.display = '';
segment.textContent += ev.content || '';
scrollDown();
} else if (ev.type === 'tool') {
bubble.style.display = '';
const d = document.createElement('div');
d.className = 'tool-call';
const fn = document.createElement('span');
fn.className = 'fn';
fn.textContent = ev.name || 'unknown';
d.appendChild(fn);
if (ev.result) {
const r = document.createElement('div');
r.className = 'result';
r.textContent = String(ev.result);
d.appendChild(r);
}
bubble.appendChild(d);
segment = document.createElement('span');
bubble.appendChild(segment);
scrollDown();
} else if (ev.type === 'done') {
if (!gotToken && ev.content) { segment.textContent = ev.content; bubble.style.display = ''; }
} else if (ev.type === 'verify') {
addMsg('system', ev.content || 'Auto-verify done.');
} else if (ev.type === 'stopped') {
addMsg('system', 'Stopped.');
} else if (ev.type === 'error') {
addMsg('error', ev.error || 'Unknown error');
}
}

try {
const resp = await fetch('/api/chat', {
method: 'POST',
headers: {'Content-Type': 'application/json'},
body: JSON.stringify({message: text, model: selectedModel})
});
if (!resp.ok || !resp.body) {
let msg = 'HTTP ' + resp.status;
try { const j = await resp.json(); if (j.error) msg = j.error; } catch (e) {}
addMsg('error', msg);
} else {
const reader = resp.body.getReader();
const decoder = new TextDecoder();
let buffer = '';
while (true) {
const {done, value} = await reader.read();
if (done) break;
buffer += decoder.decode(value, {stream: true});
let nl;
while ((nl = buffer.indexOf('\n')) >= 0) {
const line = buffer.slice(0, nl).trim();
buffer = buffer.slice(nl + 1);
if (line) { try { handleEvent(JSON.parse(line)); } catch (e) {} }
}
}
buffer += decoder.decode();
if (buffer.trim()) { try { handleEvent(JSON.parse(buffer.trim())); } catch (e) {} }
}
} catch (e) {
addMsg('error', 'Connection error: ' + e.message);
}
clearInterval(thinkTimer);
document.getElementById('thinking').style.display = 'none';
if (!bubble.textContent.trim()) bubble.remove();
generating = false;
btn.disabled = false;
btn.textContent = 'Send';
if (promptQueue.length) {
const next = promptQueue.shift();
document.getElementById('input').value = next;
send();
return;
}
stopBtn.style.display = 'none';
document.getElementById('steer').style.display = 'none';
input.focus();
scrollDown();
}

async function init() {
const messagesEl = document.getElementById('messages');
messagesEl.addEventListener('scroll', () => {
stickToBottom = messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 80;
});
const input = document.getElementById('input');
input.addEventListener('keydown', (e) => {
if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
let escAt = 0;
document.addEventListener('keydown', (e) => {
if (e.key === 'Escape') { escAt = Date.now(); return; }
if (generating && (e.key === 'x' || e.key === 'X') && Date.now() - escAt < 600) {
e.preventDefault();
stopAgent();
}
escAt = 0;
});
const modeSel = document.getElementById('modeSelect');
api('/api/mode').then(r => { if (r.mode) modeSel.value = r.mode; });
modeSel.addEventListener('change', async (e) => {
const r = await apiPost('/api/mode', {mode: e.target.value});
if (r.error) addMsg('error', r.error);
else addMsg('system', 'Permission mode: ' + r.mode);
});
async function warmUp() {
if (!selectedModel) return;
document.getElementById('status').textContent = 'Loading model ' + selectedModel + '...';
const r = await apiPost('/api/warmup', {model: selectedModel});
document.getElementById('status').textContent = r.status === 'loaded'
  ? 'Connected - ' + selectedModel + ' loaded'
  : 'Connected (' + models.length + ' models)';
}
document.getElementById('modelSelect').addEventListener('change', (e) => {
const m = models[Number(e.target.value)];
if (m) { selectedModel = m.full; warmUp(); }
});
await loadModels();
await loadTools();
await loadHistory();
input.disabled = false;
document.getElementById('send').disabled = false;
input.focus();
setInterval(async () => {
if (generating) return;
const d = await api('/api/status');
if (d.error) {
document.getElementById('status').textContent = 'Disconnected';
} else if (models.length) {
document.getElementById('status').textContent = 'Connected (' + models.length + ' models)';
}
}, 15000);
}
init();
</script>
</body>
</html>
"""


class ChatHandler(BaseHTTPRequestHandler):
    def _write_json(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _start_ndjson(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _write_event(self, event):
        self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if not length:
            return {}
        try:
            data = json.loads(self.rfile.read(length))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def log_message(self, format, *args):
        pass  # silence HTTP logs

    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            body = WEB_HTML.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/tools":
            tool_list = [{"name": n, "description": t["description"], "params": t["params"]} for n, t in TOOL_REGISTRY.items()]
            self._write_json(200, {"tools": tool_list})
        elif self.path == "/api/models":
            self._write_json(200, {
                "models": list_all_models(),
                "selected": selected_model_name,
            })
        elif self.path == "/api/mode":
            self._write_json(200, {"mode": PERMISSION_MODE})
        elif self.path == "/api/folder":
            self._write_json(200, {"folder": os.getcwd()})
        elif self.path.startswith("/api/browse"):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            base = os.path.abspath((query.get("path") or [os.getcwd()])[0])
            if not os.path.isdir(base):
                self._write_json(400, {"error": f"Not a folder: {base}"})
            else:
                dirs = []
                try:
                    for name in sorted(os.listdir(base), key=str.lower):
                        full = os.path.join(base, name)
                        if os.path.isdir(full) and not name.startswith("."):
                            dirs.append({"name": name, "path": full})
                except PermissionError:
                    pass
                parent = os.path.dirname(base)
                self._write_json(200, {"path": base,
                                       "parent": parent if parent != base else None,
                                       "dirs": dirs[:200]})
        elif self.path == "/api/schedule-due":
            due = []
            sched = os.path.join(os.getcwd(), ".ohp", "schedule.json")
            try:
                jobs = json.load(open(sched, encoding="utf-8"))
                now = time.time()
                for job in jobs:
                    if job.get("next_run", 0) <= now:
                        due.append(job["prompt"])
                        job["next_run"] = now + float(job.get("interval_hours", 24)) * 3600
                if due:
                    json.dump(jobs, open(sched, "w", encoding="utf-8"), indent=1)
            except Exception:
                pass
            self._write_json(200, {"due": due})
        elif self.path.startswith("/api/doctor"):
            query = urllib.parse.parse_qs(
                urllib.parse.urlparse(self.path).query)
            model = (query.get("model") or [selected_model_name])[0]
            self._write_json(200, context_doctor(model))
        elif self.path == "/api/history":
            self._write_json(200, {"messages": load_session()})
        elif self.path == "/api/status":
            self._write_json(200, {
                "status": "busy" if _CHAT_LOCK.locked() else "running",
                "busy": _CHAT_LOCK.locked(),
                "model": selected_model_name,
                "mode": PERMISSION_MODE,
                "folder": os.getcwd(),
                "question": _PENDING_QUESTION["question"],
                "options": _PENDING_QUESTION["options"],
            })
        else:
            self._write_json(404, {"error": "Not found"})

    def do_POST(self):
        global TOOLS
        if self.path == "/api/mode":
            mode = set_permission_mode(self._read_body().get("mode"))
            if mode:
                self._write_json(200, {"mode": mode})
            else:
                self._write_json(400, {"error": "mode must be plan, ask or auto"})
        elif self.path == "/api/folder":
            if _CHAT_LOCK.locked():
                self._write_json(409, {"error": "Agent is busy -- stop it first (Esc+X)."})
                return
            dest = _apply_workdir(self._read_body().get("path") or "")
            if dest is None:
                self._write_json(400, {"error": "Folder not found. Paste the full path, e.g. C:\\Users\\you\\myapp"})
            else:
                _PLANNED_FILES.clear()
                self._write_json(200, {"folder": dest})
        elif self.path == "/api/warmup":
            model = self._read_body().get("model") or selected_model_name
            self._write_json(200, warm_up_model(model))
        elif self.path == "/api/answer":
            _PENDING_QUESTION["answer"] = (self._read_body().get("answer") or "").strip()
            _QUESTION_EVENT.set()
            self._write_json(200, {"status": "answered"})
        elif self.path == "/api/steer":
            text = (self._read_body().get("message") or "").strip()
            if not text:
                self._write_json(400, {"error": "empty steering message"})
            else:
                steer(text)
                self._write_json(200, {"status": "steering queued"})
        elif self.path == "/api/stop":
            if _CHAT_LOCK.locked():
                _request_interrupt()
                self._write_json(200, {"status": "stopping"})
            else:
                self._write_json(200, {"status": "idle"})
        elif self.path == "/api/chat":
            if not _CHAT_LOCK.acquire(blocking=False):
                self._write_json(409, {"error": "Agent is busy -- stop it first (Esc+X)."})
                return
            try:
                self._handle_chat()
            finally:
                _INTERRUPT.clear()
                _CHAT_LOCK.release()
        elif self.path == "/api/clear":
            if _CHAT_LOCK.locked():
                self._write_json(409, {"error": "Agent is busy -- stop it first (Esc+X)."})
                return
            save_session([], summary="")
            self._write_json(200, {"status": "cleared"})
        elif self.path == "/api/reload":
            if _CHAT_LOCK.locked():
                self._write_json(409, {"error": "Agent is busy -- stop it first (Esc+X)."})
                return
            try:
                load_instructions(instructions_file)
            except FileNotFoundError:
                self._write_json(404, {"error": f"{instructions_file} not found"})
                return
            load_plugins()
            TOOLS = build_tool_schemas()
            self._write_json(200, {"status": "reloaded", "tools": len(TOOL_REGISTRY)})
        else:
            self._write_json(404, {"error": "Not found"})

    def _handle_chat(self):
        if True:
            body = self._read_body()
            message = body.get("message", "")
            model_name = body.get("model") or selected_model_name

            if not message:
                self._write_json(400, {"error": "No message provided"})
                return

            try:
                system_prompt = load_instructions(instructions_file)
            except FileNotFoundError:
                system_prompt = "You are a helpful assistant."

            # Persistent web history: follow-ups work and survive restarts.
            msgs = [{"role": "system", "content": system_with_memory(system_prompt)}]
            msgs.extend(load_session())
            msgs.append({"role": "user", "content": message})
            _INTERRUPT.clear()
            self._start_ndjson()
            try:
                msgs = maybe_compact(msgs, model_name)
                recent_user = " ".join(
                    str(m.get("content") or "")
                    for m in msgs[-6:] if m.get("role") == "user"
                )
                turn_tools = select_tools(recent_user)
                drain_steering(msgs)
                msg = chat(
                    model_name, msgs,
                    use_tools=needs_tools(message),
                    tools=turn_tools,
                    stream_to_stdout=False,
                    on_token=lambda delta: self._write_event(
                        {"type": "token", "content": delta}
                    ),
                )
                content = msg.get("content", "")
                tool_calls_raw = msg.get("tool_calls", [])
                tool_results = []

                iters = 0
                edits_made = 0
                edited_paths = []
                verify_done = False
                continue_nudges = 0
                while iters < 80 and (tool_calls_raw or (edits_made and not verify_done)
                                      or (continue_nudges < 8 and unfinished_work(content, edits_made, edited_paths))):
                    iters += 1
                    # Assistant tool-call message must come BEFORE tool results.
                    msgs.append({"role": "assistant", "content": content, "tool_calls": tool_calls_raw})
                    for tc in tool_calls_raw:
                        fn = tc["function"]
                        tname = fn["name"]
                        targs = fn["arguments"]
                        if isinstance(targs, str):
                            try:
                                targs = json.loads(targs)
                            except (json.JSONDecodeError, TypeError):
                                targs = {}
                        if _INTERRUPT.is_set():
                            raise AgentInterrupted(content)
                        tresult = exec_tool(tname, targs)
                        if not isinstance(tresult, str):
                            tresult = str(tresult)
                        if tname in _EDIT_TOOLS and not tresult.startswith("Error"):
                            edits_made += 1
                            edited_paths.append(
                                (targs or {}).get("path") or (targs or {}).get("destination"))
                        tool_results.append({"name": tname, "result": tresult[:1000]})
                        self._write_event(
                            {"type": "tool", "name": tname, "result": tresult[:1000]}
                        )
                        # Cap what goes back to the model, like the CLI does,
                        # so one huge tool result cannot blow the context.
                        if len(tresult) > 8000:
                            tresult = tresult[:8000] + "\n...(truncated at 8,000 chars)"
                        msgs.append({"role": "tool", "content": tresult})
                    drain_steering(msgs)
                    msg = chat(
                        model_name, msgs, use_tools=True, stream_to_stdout=False,
                        tools=turn_tools,
                        on_token=lambda delta: self._write_event(
                            {"type": "token", "content": delta}
                        ),
                    )
                    content = msg.get("content", "")
                    tool_calls_raw = msg.get("tool_calls", [])
                    if not tool_calls_raw and edits_made and not verify_done:
                        verify_done = True
                        result = run_verify(verify_cwd_for(edited_paths))
                        if result is not None:
                            ok, report = result
                            self._write_event(
                                {"type": "verify", "content": report.splitlines()[0]}
                            )
                            if not ok:
                                msgs.append({"role": "assistant", "content": content})
                                msgs.append({
                                    "role": "user",
                                    "content": report + "\nFix the failure, then finish.",
                                })
                                drain_steering(msgs)
                                msg = chat(
                                    model_name, msgs, use_tools=True,
                                    stream_to_stdout=False, tools=turn_tools,
                                    on_token=lambda delta: self._write_event(
                                        {"type": "token", "content": delta}
                                    ),
                                )
                                content = msg.get("content", "")
                                tool_calls_raw = msg.get("tool_calls", [])

                # Completion guard (web): same push-back as the CLI.
                while continue_nudges < 8 and not tool_calls_raw:
                    reason = unfinished_work(content, edits_made, edited_paths)
                    if not reason:
                        break
                    continue_nudges += 1
                    self._write_event({"type": "verify",
                                       "content": f"Not finished: {reason} - continuing ({continue_nudges}/8)"})
                    msgs.append({"role": "assistant", "content": content})
                    msgs.append({"role": "user", "content": _continue_nudge(reason)})
                    drain_steering(msgs)
                    msg = chat(model_name, msgs, use_tools=True,
                               stream_to_stdout=False, tools=turn_tools,
                               on_token=lambda delta: self._write_event(
                                   {"type": "token", "content": delta}))
                    content = msg.get("content", "")
                    tool_calls_raw = msg.get("tool_calls", [])
                    # Execute any tool calls the continuation produced.
                    while tool_calls_raw:
                        msgs.append({"role": "assistant", "content": content,
                                     "tool_calls": tool_calls_raw})
                        for tc in tool_calls_raw:
                            fn = tc["function"]
                            targs = fn["arguments"]
                            if isinstance(targs, str):
                                try:
                                    targs = json.loads(targs)
                                except (json.JSONDecodeError, TypeError):
                                    targs = {}
                            tresult = exec_tool(fn["name"], targs)
                            if fn["name"] in _EDIT_TOOLS and not str(tresult).startswith("Error"):
                                edits_made += 1
                            self._write_event({"type": "tool", "name": fn["name"],
                                               "result": str(tresult)[:1000]})
                            msgs.append({"role": "tool",
                                         "content": str(tresult)[:8000]})
                        drain_steering(msgs)
                        msg = chat(model_name, msgs, use_tools=True,
                                   stream_to_stdout=False, tools=turn_tools,
                                   on_token=lambda delta: self._write_event(
                                       {"type": "token", "content": delta}))
                        content = msg.get("content", "")
                        tool_calls_raw = msg.get("tool_calls", [])

                msgs.append({"role": "assistant", "content": content})
                save_session(msgs)
                self._write_event(
                    {"type": "done", "content": content, "tool_calls": tool_results}
                )
            except AgentInterrupted as exc:
                if exc.partial:
                    msgs.append({"role": "assistant",
                                 "content": exc.partial + "\n[stopped by user]"})
                save_session(msgs)
                try:
                    self._write_event({"type": "stopped", "content": exc.partial})
                except (BrokenPipeError, ConnectionResetError):
                    pass
            except (BrokenPipeError, ConnectionResetError):
                save_session(msgs)
                pass  # browser went away mid-stream; nothing left to send to
            except Exception as e:
                try:
                    self._write_event({"type": "error", "error": str(e)})
                except (BrokenPipeError, ConnectionResetError):
                    pass
    def do_OPTIONS(self):
        # Same-origin UI only; no CORS wildcard on an agent that runs tools.
        self.send_response(204)
        self.end_headers()


_web_server = None
_web_thread = None
_CHAT_LOCK = threading.Lock()  # one web generation at a time
selected_model_name = None
instructions_file = "AGENT.md"


def start_web_server(port=None, block=False):
    global _web_server, _web_thread, selected_model_name, instructions_file
    port = port or WEB_PORT
    # Localhost only by default: the web UI can run tools/commands, so it
    # must not be reachable from the LAN unless explicitly opted in with
    # AGENT_WEB_HOST=0.0.0.0. Threading so status/stop/clear stay
    # responsive while a generation is streaming.
    host = os.environ.get("AGENT_WEB_HOST", "127.0.0.1")
    server = ThreadingHTTPServer((host, port), ChatHandler)
    _web_server = server
    url = f"http://{host}:{server.server_address[1]}"
    print(f"Web UI: {url}", flush=True)
    print("Open that link in your browser. Ctrl+C here stops the server.", flush=True)
    if block and os.environ.get("AGENT_WEB_NO_OPEN") != "1":
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    if block:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nWeb UI stopped.")
        finally:
            server.server_close()
            _web_server = None
    else:
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        _web_thread = t
    return server


def stop_web_server():
    global _web_server
    if _web_server:
        _web_server.shutdown()
        _web_server = None


if __name__ == "__main__":
    main()
