# Ollama Agent (Windows)


> **Working on this repo? Read [HANDOVER.md](HANDOVER.md) first** — mandate, current state, roadmap — and update it after every change.
A feature-rich harness that reads AGENT.md as instructions and runs an Ollama chat loop.
Supports **tool calling** (109 tools), **vision models**, **embeddings**, **web search**, **YouTube downloads**, and a **web UI**.

## Setup

1. Install Python 3.8+: https://www.python.org/downloads/
   - Check "Add Python to PATH" during install
2. Install Ollama: https://ollama.com/download/windows
3. Pull a model: open CMD and run `ollama pull llama3`
   - For vision: `ollama pull llava` (or another model tagged `[VISION]`)
4. Optional: install yt-dlp for YouTube downloads: `pip install yt-dlp`

## Usage

Double-click `agent.bat` or run in terminal:

```sh
python agent.py
```

Or the native GUI window (no console window hanging behind it):

```sh
ohp-gui.bat          (or double-click ohp_gui.pyw)
```

The GitHub release also ships `OHP-GUI.exe` - same window, no Python
needed (Ollama still required). Same tools, memory and session as
CLI/web; model picker, folder picker, plan/ask/auto mode, Stop and
mid-task steering (Send becomes Steer while it works).

Or start the web UI:

```sh
python agent.py --web
```

Then pick a model from the list and start chatting.

### CLI Options

- `--web` — start web UI on port 8123
- `--color` — force ANSI colors
- `--no-color` — disable colors
- `--model <name>` — skip model picker, use specified model

### Commands

- `quit` — exits
- `reload` — re-reads AGENT.md without restarting
- `ollamalist` — lists all models with size, TOOLS, VISION and EMBED columns
- `embedlist` — lists embedding-capable models and verifies they return vectors
- `backups` — show the automatic backup store (`_agent_backups/`)
- `attach <path>` — attach an image to your next message
- `attach` — list pending attachments
- `clearattach` — clear pending attachments
- `colorcheck` — test ANSI color support
- `help` — show this command list

## Vision

To have the model look at an image, use the `attach` command, then send your message:

```
You: attach C:/pictures/photo.jpg
Attached: C:/pictures/photo.jpg (will be sent with your next message)

You: describe what's in this photo
  [sending 1 attached image(s)]
```

Supported formats: `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`, `.bmp`.

Notes:
- `attach` with no path lists pending images; `clearattach` clears them.
- You can attach multiple images before one message.
- Only models tagged `[VISION]` will actually understand images (a warning is shown otherwise).

## Tools (42 total)

### File Operations

| Tool | Purpose |
|---|---|
| `create_file` | create or overwrite a file |
| `edit_file` | targeted find-and-replace in a file |
| `read_file` | read file contents (text, CSV, JSON, PDF, DOCX, XLSX, images) |
| `delete_file` | delete a file (with confirmation) |
| `file_exists` | check if a file exists |
| `move_file` | move/rename a file |
| `copy_file` | copy a file |
| `file_hash` | MD5 / SHA-256 checksums |

### Directory Operations

| Tool | Purpose |
|---|---|
| `list_directory` | list folder contents |
| `create_directory` | create a folder |
| `delete_directory` | delete a folder (with confirmation) |

### Command Execution

| Tool | Purpose |
|---|---|
| `run_command` | run any Windows shell command |
| `empty_recycle_bin` | empty the Recycle Bin |

### Planning & Diff

| Tool | Purpose |
|---|---|
| `plan_edit` | **required before editing** — declare which files you'll modify |
| `diff_preview` | show unified diff before writing (green = added, red = removed) |

### Backup & Restore

| Tool | Purpose |
|---|---|
| `restore_file` | list & restore backed-up versions (index 0 = newest) |

### OCR & Vision

| Tool | Purpose |
|---|---|
| `ocr_image` | extract text from image (Ollama → Windows OCR → Tesseract → vision) |

### Embeddings

| Tool | Purpose |
|---|---|
| `get_embeddings` | get vector embeddings for text(s) |
| `cosine_similarity` | compare text meaning via cosine similarity |

### Search

| Tool | Purpose |
|---|---|
| `search_files` | grep-like text search (supports `\|` for OR queries) |

### Web & Downloads

| Tool | Purpose |
|---|---|
| `download_url` | download a URL to a file |
| `web_search` | search the web (DuckDuckGo API → HTML → known URLs) |
| `fetch_url` | fetch and return webpage content |
| `download_youtube` | download YouTube audio as MP3 + optional subtitles |

### Archive

| Tool | Purpose |
|---|---|
| `zip_create` | create a .zip archive |
| `zip_extract` | extract a .zip archive |

### Clipboard & Time

| Tool | Purpose |
|---|---|
| `clipboard_get` | read the Windows clipboard |
| `clipboard_set` | write to the Windows clipboard |
| `get_time` | current date & time |

## Safety: Files Can't Be Destroyed

Every file change is protected by four layers, all automatic:

1. **Automatic backups** — before any destructive operation, the previous version is copied to `_agent_backups/<timestamp>/`. The newest 20 versions of each file are kept. Run the `backups` command to see the store.

2. **Plan guard** — the model must call `plan_edit` (listing the paths and a summary) before modifying any existing file. The harness *blocks* edits to files not declared in the plan. The plan resets on every new user message.

3. **Diff preview before writing** — the model can call `diff_preview` to see a unified diff *before* any file is touched. Added lines green, removed lines red (ANSI). Use `colorcheck` to test; `--color` to force.

4. **Syntax check + auto-rollback** — after writing a `.py` or `.json` file, the harness validates it. Broken writes are automatically reverted to the last good backup.

Deletes additionally ask **you** to confirm (`[y/N]`) before anything is removed.

If the model ever damages a file, use `restore_file` to list backups and restore a previous version — index `0` is the newest.

## Performance Optimizations

- **Streaming responses** — token-by-token output with live thinking animation
- **Embedding cache** — cached in `.embed_cache.json`
- **File content cache** — repeat reads return summary instead of re-reading
- **Command deduplication** — cached commands return cached results
- **Tool result truncation** — results capped at 8k chars for message history

## Streaming & Thinking Animation

When the model is thinking, a braille spinner with live timer shows progress:

```
⠋ Thinking... 3.2s
```

Tokens stream to the terminal as they arrive — no waiting for the full response.

On API errors, context is preserved — the error message is added to the conversation so the model can retry, instead of losing the user's message.

**Stopping the agent:** press **Esc then X** (Esc alone does nothing, so an
accidental Esc is harmless), or Ctrl+C. It stops the current answer, tool
loop or running command and returns to the prompt — the partial answer and
the conversation are saved. Keys you type while the agent works are buffered
and prefill your next prompt. Shell commands also have a timeout
(`AGENT_COMMAND_TIMEOUT` seconds, default 300) so a hung command cannot
freeze the agent forever.

## Plugin System

### Inline plugins (edit agent.py)

Tools are defined as plain functions registered with a `@tool` decorator:

```python
@tool(
    name="my_tool",
    description="What the tool does.",
    params={"foo": {"type": "string", "description": "What foo is"}},
    required=["foo"]
)
def tool_my_tool(args):
    return "result text"
```

### Plugin directory (tools/)

Place `.py` files in a `tools/` folder next to `agent.py`. All plugins are loaded automatically at startup and on `reload`.

Example `tools/my_plugin.py`:

```python
@tool(
    name="hello",
    description="Say hello to someone.",
    params={"name": {"type": "string", "description": "Name to greet"}},
    required=["name"]
)
def tool_hello(args):
    return f"Hello, {args['name']}!"
```

### Built-in plugins (tools/)

| Plugin | Purpose |
|---|---|
| `sys_info` | system information (CPU, RAM, disk, network) |
| `process_list` | list running processes |
| `env_vars` | read environment variables |
| `file_stats` | file/folder statistics |
| `git_status` | git repository status |
| `json_query` | query JSON data |
| `text_stats` | text analysis (words, lines, chars) |
| `base64_codec` | base64 encode/decode |
| `hash_text` | hash text with various algorithms |
| `uuid_gen` | generate UUIDs |
| `password_gen` | generate secure passwords |
| `github` | GitHub repos, commits, issues, PRs, code search, branches, file writes, merges (13 tools) |

### GitHub plugin setup

Read tools (`github_repos`, `github_commits`, `github_issues`,
`github_pull_requests`, `github_read_file`) work on public repositories
with no token. Write tools (`github_create_issue`, `github_comment`,
`github_update_issue`, `github_create_branch`, `github_write_file`,
`github_create_pull_request`, `github_merge_pull_request`) and code search
need a token:

1. On GitHub: Settings > Developer settings > Fine-grained tokens.
   Limit it to the repositories OHP may touch, with **Contents**,
   **Issues** and **Pull requests** set to read/write.
2. Set it as an environment variable (never commit it, never paste it in chat):

```bat
setx GITHUB_TOKEN your_token_here
```

3. Restart OHP. Optionally set `GITHUB_OWNER` to change the default owner
   used when you give only a repository name.

Every write is confirmation-gated: without `confirm=true` the tool only
returns a preview of what it would do, so the model must show you the
action and get your explicit approval first.

## Web UI

Start the web interface:

```sh
python agent.py --web
```

Opens at `http://127.0.0.1:8123` with:
- Model selector (actually switches models) and tool list
- Full chat interface with token-by-token streaming (tool results appear live too)
- Conversation history restored on refresh, same session as the CLI
- Stop button and **Esc then X** to stop a generation mid-answer
- Same tool registry and chat engine as CLI

The server binds to localhost only, because the UI can run tools and
commands. Set `AGENT_WEB_HOST=0.0.0.0` only if you deliberately want it
reachable from your LAN.

## Model Support

Models are tagged:
- `[TOOLS]` — supports function/tool calling (file ops, commands)
- `[VISION]` — can see images you attach
- `[EMBED]` — can produce embeddings (text-to-vector)

The harness sends tools to all models regardless of Ollama's capability reporting. Non-TOOL models show a warning but can still be used.

## Dependencies

- Python 3.8+ (stdlib only, no pip packages required)
- Ollama (running locally on port 11434)
- yt-dlp (optional, for YouTube downloads)
- ffmpeg (optional, for audio conversion — bundled in AppData)

## Files

- `AGENT.md` — your instructions (edit this)
- `agent.py` — the harness (~2800 lines)
- `agent.bat` — Windows launcher
- `tools/` — plugin directory
- `_agent_backups/` — automatic backups
- `.embed_cache.json` — embedding model cache

## Tool Count: 58

34 built-in + 24 plugin tools (12 plugin files) = 58 tools total


## Relevant tools only

Each turn sends Ollama only the tool schemas it probably needs (core coding
tools always; GitHub/web/memory/system/utils groups join on keywords), not
all 58. That cuts schema overhead from ~6,600 tokens to ~1,500 on a typical
coding turn — faster prompt processing and more context left for code,
which matters most on small local models. Set `AGENT_ALL_TOOLS=1` to send
every tool every turn.


## Permission modes and auto-verify

Three modes, switchable with the CLI `mode plan|ask|auto` command, the web
sidebar, or `AGENT_PERMISSION_MODE`:

- **plan** — read-only: the model can read, search and run read-only
  commands (`git status`, `ls`, ...), but every mutating tool is blocked.
- **ask** — a human yes before every mutating tool (in the web UI, mutating
  tools are blocked with an explanation, since the browser cannot answer
  mid-turn yet).
- **auto** — default: only destructive commands/deletes ask, GitHub writes
  keep their own confirmation gate.

After a turn that edited files, OHP runs the project's tests once
(auto-detected `test_*.py` → unittest, `package.json` → npm test;
`AGENT_VERIFY_CMD` overrides, `AGENT_AUTO_VERIFY=0` disables). On failure the
model gets the output and one repair round instead of being trusted.


## Context doctor

`doctor` in the CLI (or the Context Doctor button in the web sidebar)
reports the model's real context length (from Ollama `/api/show`), system
RAM, the effective `num_ctx`, a suggested size for your machine, and how
many tokens the tool schemas cost. Set `AGENT_NUM_CTX=auto` to size the
window automatically (8K under 16 GB RAM, 16K at 16 GB, 32K at 32 GB, 64K
at 64 GB+, always capped by the model's own context), or a number to pin it.


## Install globally (run `ohp` in any folder)

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/jacknavodari/simplest-harnes-for-ollama-models-/main/install.ps1 | iex
```

Linux/macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/jacknavodari/simplest-harnes-for-ollama-models-/main/install.sh | bash
```

Then open a new terminal in any project folder: `ohp` for the CLI,
`ohp --web` for the web UI. Files are read/written in that folder, each
folder keeps its own conversation/memory in `.ohp/`, and a project
`AGENT.md` overrides the bundled instructions. Re-run the installer to
update.

## Releases

Current version: **1.3.0** (see `CHANGELOG.md`). To cut a release, bump
`VERSION`, add a changelog section, and push to `main` — the Release
workflow creates the tag and GitHub release automatically.
