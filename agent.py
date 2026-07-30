#!/usr/bin/env python3
"""
Ollama Agent Harness (Windows)
Reads AGENT.md as system instructions, then runs an interactive chat loop.
The agent has tools to create files, folders, read, list, edit, and more.

REQUIREMENTS:
    1. Python 3.8+ installed (https://www.python.org/downloads/)
    2. Ollama installed (https://ollama.com/download/windows)
    3. At least one model pulled: ollama pull llama3

HOW TO RUN:
    Double-click agent.bat
    -- or --
    Open terminal in this folder and run: python agent.py
"""

import csv
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
import re

OLLAMA_URL = "http://localhost:11434/api/chat"
OLLAMA_MODELS_URL = "http://localhost:11434/api/tags"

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
            sys.stdout.write(f"\r  {frame} {self.label}... [{mins:02d}:{secs:02d}]")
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

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "create_file",
            "description": "Create a new file or overwrite an existing file with content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path, e.g. C:/Users/test/file.txt"},
                    "content": {"type": "string", "description": "File content to write"}
                },
                "required": ["path", "content"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read any file: text, code, .docx, .xlsx, .csv, .pdf, .md, etc.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to read"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Find and replace text in a file. Replaces all occurrences.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path"},
                    "old_text": {"type": "string", "description": "Text to find"},
                    "new_text": {"type": "string", "description": "Replacement text"}
                },
                "required": ["path", "old_text", "new_text"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List files and folders in a directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path, e.g. C:/Users/test or . for current folder"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "create_directory",
            "description": "Create a new directory (folder). Creates parent folders too if needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path to create"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Delete a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to delete"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "delete_directory",
            "description": "Delete a directory and all its contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path to delete"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "move_file",
            "description": "Move or rename a file or directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "Current path"},
                    "destination": {"type": "string", "description": "New path"}
                },
                "required": ["source", "destination"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "copy_file",
            "description": "Copy a file to a new location.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source": {"type": "string", "description": "File to copy"},
                    "destination": {"type": "string", "description": "Where to copy it"}
                },
                "required": ["source", "destination"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "file_exists",
            "description": "Check if a file or directory exists.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path to check"}
                },
                "required": ["path"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a Windows shell command. Use for anything the file tools can't do.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command to run, e.g. dir, echo hello, tasklist"}
                },
                "required": ["command"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "empty_recycle_bin",
            "description": "Empty the Windows Recycle Bin. Permanently deletes all files in it.",
            "parameters": {
                "type": "object",
                "properties": {}
            }
        }
    }
]


# --- Tool execution ---

def _read_docx(path):
    """Extract text from .docx (zip containing XML)."""
    text_parts = []
    with zipfile.ZipFile(path, "r") as z:
        with z.open("word/document.xml") as f:
            xml = f.read().decode("utf-8")
            # Strip XML tags, keep text
            text = re.sub(r"<[^>]+>", " ", xml)
            text = re.sub(r"\s+", " ", text).strip()
            text_parts.append(text)
    return "\n".join(text_parts) if text_parts else "(empty document)"


def _read_xlsx(path):
    """Extract text from .xlsx (zip containing shared strings + sheets)."""
    strings = []
    with zipfile.ZipFile(path, "r") as z:
        # Shared strings
        if "xl/sharedStrings.xml" in z.namelist():
            with z.open("xl/sharedStrings.xml") as f:
                xml = f.read().decode("utf-8")
                strings = re.findall(r"<t[^>]*>(.*?)</t>", xml)

        # Find first sheet
        sheets = [n for n in z.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")]
        if not sheets:
            return "(no sheets found)"

        with z.open(sheets[0]) as f:
            xml = f.read().decode("utf-8")

    # Extract cell values â€” iterate over rows, then cells within each row
    rows = []
    for row_match in re.finditer(r'<row[^>]*>(.*?)</row>', xml, re.DOTALL):
        row_xml = row_match.group(1)
        current_row = []
        for cell_match in re.finditer(r'<c[^>]*>(.*?)</c>', row_xml, re.DOTALL):
            cell_xml = cell_match.group(1)
            # Check if it's a shared string reference
            t_match = re.search(r't="s"', cell_xml)
            v_match = re.search(r'<v>(.*?)</v>', cell_xml)
            if v_match:
                val = v_match.group(1)
                if t_match and val.isdigit():
                    idx = int(val)
                    current_row.append(strings[idx] if idx < len(strings) else val)
                else:
                    current_row.append(val)
            else:
                current_row.append("")
        rows.append(current_row)

    # Format as text table
    if not rows:
        return "(empty spreadsheet)"
    lines = []
    for row in rows:
        lines.append(" | ".join(str(c) for c in row))
    return "\n".join(lines)


def _read_pdf(path):
    """Extract text from basic PDF files (no dependencies)."""
    with open(path, "rb") as f:
        data = f.read()

    # Try to find text streams in PDF
    # Simple approach: find text between BT and ET markers
    texts = []
    # Also try to extract unicode text
    for match in re.finditer(rb'\(([^\)]+)\)', data):
        chunk = match.group(1)
        try:
            decoded = chunk.decode("latin-1")
            if any(c.isalpha() for c in decoded):
                texts.append(decoded)
        except Exception:
            pass

    if texts:
        return " ".join(texts)[:5000]

    return f"(PDF detected, {len(data)} bytes - binary content, text extraction limited)"


def _read_csv_file(path):
    """Read CSV as formatted text."""
    rows = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        for row in reader:
            rows.append(" | ".join(row))
    return "\n".join(rows) if rows else "(empty CSV)"


def _read_binary_info(path):
    """Report info about binary files."""
    size = os.path.getsize(path)
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        header = f.read(16)
    magic = header.hex()
    return f"Binary file: {ext}\nSize: {size:,} bytes\nHeader bytes: {magic}\n(Cannot extract text from this format)"


def read_any_file(path):
    """Read any supported file type."""
    ext = os.path.splitext(path)[1].lower()

    if ext == ".docx":
        return _read_docx(path)
    elif ext == ".xlsx" or ext == ".xlsm":
        return _read_xlsx(path)
    elif ext == ".pdf":
        return _read_pdf(path)
    elif ext == ".csv" or ext == ".tsv":
        return _read_csv_file(path)
    elif ext in (".txt", ".md", ".py", ".js", ".json", ".xml", ".html", ".css",
                 ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".sh", ".bat",
                 ".ps1", ".log", ".sql", ".r", ".java", ".c", ".cpp", ".h", ".hpp",
                 ".cs", ".rb", ".php", ".go", ".rs", ".ts", ".tsx", ".jsx", ".vue",
                 ".svelte", ".env", ".gitignore", ".dockerfile", ".svg"):
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        return content if content else "(empty file)"
    else:
        return _read_binary_info(path)


def exec_tool(name, args):
    try:
        if name == "create_file":
            path = os.path.normpath(args["path"])
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(args["content"])
            return f"Created: {path}"

        elif name == "read_file":
            path = os.path.normpath(args["path"])
            if not os.path.exists(path):
                return f"Error: file not found: {path}"
            return read_any_file(path)

        elif name == "edit_file":
            path = os.path.normpath(args["path"])
            old_text = args["old_text"]
            new_text = args["new_text"]
            if not old_text:
                return f"Error: 'old_text' cannot be empty"
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            if old_text not in content:
                return f"Error: text not found in {path}"
            count = content.count(old_text)
            new_content = content.replace(old_text, new_text)
            with open(path, "w", encoding="utf-8", errors="replace") as f:
                f.write(new_content)
            return f"Replaced {count} occurrence(s) in {path}"

        elif name == "list_directory":
            path = os.path.normpath(args["path"])
            if not os.path.isdir(path):
                return f"Error: path is not a directory: {path}"
            entries = os.listdir(path)
            lines = []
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

        elif name == "create_directory":
            path = os.path.normpath(args["path"])
            os.makedirs(path, exist_ok=True)
            return f"Created directory: {path}"

        elif name == "delete_file":
            path = os.path.normpath(args["path"])
            if not os.path.isfile(path):
                return f"Error: not a file or not found: {path}"
            os.remove(path)
            return f"Deleted: {path}"

        elif name == "delete_directory":
            path = os.path.normpath(args["path"])
            if not os.path.isdir(path):
                return f"Error: not a directory or not found: {path}"
            shutil.rmtree(path)
            return f"Deleted directory: {path}"

        elif name == "move_file":
            src = os.path.normpath(args["source"])
            dst = os.path.normpath(args["destination"])
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            shutil.move(src, dst)
            return f"Moved: {src} -> {dst}"

        elif name == "copy_file":
            src = os.path.normpath(args["source"])
            dst = os.path.normpath(args["destination"])
            if os.path.isdir(src):
                shutil.copytree(src, dst, dirs_exist_ok=True)
            else:
                parent = os.path.dirname(dst)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                shutil.copy2(src, dst)
            return f"Copied: {src} -> {dst}"

        elif name == "file_exists":
            path = os.path.normpath(args["path"])
            exists = os.path.exists(path)
            kind = "directory" if os.path.isdir(path) else "file" if os.path.isfile(path) else "not found"
            return f"{path}: exists={exists}, type={kind}"

        elif name == "run_command":
            result = subprocess.run(
                args["command"],
                shell=True,
                capture_output=True,
                text=True,
                timeout=30
            )
            output = result.stdout
            if result.stderr:
                output += f"\n[stderr] {result.stderr}"
            return output.strip() if output else "(no output)"

        elif name == "empty_recycle_bin":
            result = subprocess.run(
                ["powershell", "-Command", "Clear-RecycleBin -Force"],
                capture_output=True, text=True, timeout=30
            )
            if result.returncode == 0:
                return "Recycle Bin emptied."
            # Fallback: try the system Recycle Bin directory
            fallback = subprocess.run(
                ["cmd", "/c", "rd /s /q", "C:\$Recycle.Bin"],
                capture_output=True, text=True, timeout=30
            )
            if fallback.returncode == 0:
                return "Recycle Bin emptied (via fallback)."
            return f"Error emptying Recycle Bin: {result.stderr.strip() or 'command failed (may need admin)'}"

        else:
            return f"Unknown tool: {name}"

    except Exception as e:
        return f"Error: {e}"


# --- Ollama ---

def list_all_models():
    """Fetch ALL models from Ollama (no tool filter), sorted by size."""
    try:
        req = urllib.request.Request(OLLAMA_MODELS_URL)
        with urllib.request.urlopen(req, timeout=10) as resp:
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
                short = name.split(":")[0]
                if "/" in short:
                    short = short.split("/")[-1]
                has_tools = "tools" in caps
                models.append({
                    "full": name,
                    "short": short,
                    "size": size_str,
                    "size_bytes": size,
                    "tools": has_tools
                })
            # Sort by file size (smallest first)
            models.sort(key=lambda m: m["size_bytes"])
            return models
    except urllib.error.URLError:
        return []
    except Exception:
        return []


def pick_model():
    all_models = list_all_models()
    if not all_models:
        print("No models found. Is Ollama running? (ollama serve)")
        sys.exit(1)

    tool_models = [m for m in all_models if m["tools"]]

    max_short = max(len(m["short"]) for m in all_models)

    print(f"All available models:\n")
    for i, m in enumerate(all_models, 1):
        size_part = f"  ({m['size']})" if m["size"] else ""
        tools_tag = " [TOOLS]" if m["tools"] else ""
        print(f"  {i}. {m['short']:<{max_short}}{size_part}{tools_tag}")

    if tool_models:
        print(f"\nNote: [TOOLS] models support function/tool calling. Pick any model, but tools won't work on non-tool models.")
    else:
        print(f"\nWarning: None of your models support tool/function calling. Chat will still work.")

    while True:
        try:
            choice = input(f"\nPick a model [1-{len(all_models)}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            sys.exit(0)

        if not choice:
            continue

        try:
            idx = int(choice) - 1
            if 0 <= idx < len(all_models):
                chosen = all_models[idx]
                if not chosen["tools"]:
                    print(f"Using: {chosen['full']} (no tool support â€” text only)\n")
                else:
                    print(f"Using: {chosen['full']}\n")
                return chosen["full"]
        except ValueError:
            pass

        print("Invalid choice, try again.")


def chat(model, messages):
    payload = json.dumps({
        "model": model,
        "messages": messages,
        "tools": TOOLS,
        "stream": False
    }).encode()

    req = urllib.request.Request(
        OLLAMA_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    try:
        with urllib.request.urlopen(req, timeout=None) as resp:
            data = json.loads(resp.read())
            if not isinstance(data, dict) or "message" not in data:
                raise KeyError("Expected 'message' key in Ollama response")
            return data["message"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise Exception(f"Ollama API error ({e.code}): {body}")
    except urllib.error.URLError as e:
        raise Exception(f"Cannot reach Ollama: {e.reason}")


def load_instructions(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def main():
    if len(sys.argv) > 1:
        model = sys.argv[1]
    else:
        model = pick_model()
    instructions_file = sys.argv[2] if len(sys.argv) > 2 else "AGENT.md"

    try:
        system_prompt = load_instructions(instructions_file)
    except FileNotFoundError:
        print(f"Error: {instructions_file} not found. Create it with your instructions.")
        sys.exit(1)

    print(f"Model: {model}")
    print(f"Instructions: {instructions_file}")
    print("Tools: create/read/edit/delete files, list dirs, run commands")
    print("Commands: 'quit' to exit, 'reload' to re-read instructions, 'ollamalist' to list all models\n")

    messages = [{"role": "system", "content": system_prompt}]

    while True:
        try:
            user_input = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nBye!")
            break

        if not user_input:
            continue

        if user_input.lower() == "quit":
            break

        if user_input.lower() == "reload":
            system_prompt = load_instructions(instructions_file)
            messages = [{"role": "system", "content": system_prompt}]
            print(f"Reloaded {instructions_file}\n")
            continue

        if user_input.lower() == "ollamalist":
            all_models = list_all_models()
            if not all_models:
                print("\nNo models found. Is Ollama running?\n")
                continue
            max_short = max(len(m["short"]) for m in all_models)
            print(f"\n{'':4}{'MODEL':<{max_short + 2}}{'SIZE':<12}TOOLS")
            print(f"{'':4}{'-' * (max_short + 2)}{'':<12}{'-----'}")
            for i, m in enumerate(all_models, 1):
                size_part = m["size"] if m["size"] else "-"
                tools_tag = "YES" if m["tools"] else "no"
                print(f"  {i}. {m['short']:<{max_short + 2}}{size_part:<12}{tools_tag}")
            print()
            continue

        messages.append({"role": "user", "content": user_input})

        total_start = time.monotonic()
        tools_used = 0
        user_msg_idx = len(messages) - 1  # Track user message position
        tool_iterations = 0
        MAX_TOOL_ITERATIONS = 40

        # Tool loop: keep going until model gives a text reply
        while True:
            tool_iterations += 1
            if tool_iterations > MAX_TOOL_ITERATIONS:
                print(f"\nWarning: Reached max tool iterations ({MAX_TOOL_ITERATIONS}), stopping.\n")
                break

            with Spinner("Thinking"):
                try:
                    msg = chat(model, messages)
                except Exception as e:
                    print(f"\nError: {e}\n")
                    # Remove user message and everything after it
                    del messages[user_msg_idx:]
                    break

            # Add the assistant message
            messages.append(msg)

            # If no tool calls, we're done
            if not msg.get("tool_calls"):
                total = time.monotonic() - total_start
                print(f"\nAssistant: {msg.get('content', '')}")
                if tools_used > 0:
                    print(f"  [{tools_used} tool call(s), total {fmt_elapsed(total)}]")
                print()
                break

            # Execute each tool call
            for tc in msg["tool_calls"]:
                fn = tc["function"]
                tool_name = fn["name"]
                tool_args = fn["arguments"]
                # Some Ollama models return arguments as a JSON string instead of a dict
                if isinstance(tool_args, str):
                    try:
                        tool_args = json.loads(tool_args)
                    except json.JSONDecodeError:
                        result = f"Error: tool arguments is an invalid JSON string"
                        messages.append({"role": "tool", "content": result})
                        continue
                args_str = json.dumps(tool_args, ensure_ascii=False)
                if len(args_str) > 100:
                    args_str = args_str[:100] + "..."
                print(f"  > {tool_name}({args_str})")
                t0 = time.monotonic()
                result = exec_tool(tool_name, tool_args)
                tool_time = time.monotonic() - t0
                tools_used += 1
                # Truncate long results
                if len(result) > 2000:
                    result = result[:2000] + "\n...(truncated)"
                preview = result[:200] + ("..." if len(result) > 200 else "")
                print(f"  < {preview}  [{fmt_elapsed(tool_time)}]")
                messages.append({"role": "tool", "content": result})


if __name__ == "__main__":
    main()

