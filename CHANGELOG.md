# Changelog

## 1.8.20 — 2027-01-01

- Empty-path repair extended to insert_before/insert_after/edit_file/append_file: last touched file is filled in.

## 1.8.19 — 2027-01-01

- Execute plan button removed. In plan mode, when the model asks execute-or-change and the user agrees, GUI switches to AUTO and execution starts in the same turn.

## 1.8.18 — 2027-01-01

- AUTO mode = maximum freedom: destructive commands run without confirmation. Ask/plan modes unchanged.

## 1.8.17 — 2027-01-01

- Hard gate: "add hf.co/model to X" blocks search/list exploration and returns exact steps (ollama pull, ask config location if unsure, edit config, verify).

## 1.8.16 — 2027-01-01

- Before changing another app's config/CLI: read <app> --help and its existing config first; never invent options/keys; model-adding recipe (ollama pull, config entry in existing format, verify parse).

## 1.8.15 — 2027-01-01

- Hard rule: if not 100% sure what the user means (app, folder, file, model), ask_user before exploring or acting; state the uncertainty in the question.

## 1.8.14 — 2027-01-01

- Payload always contains a user message (fixes Jinja "No user query found" 500 after trimming). Bare hf.co/model reference fills empty run_command as ollama pull.

## 1.8.13 — 2027-01-01

- Empty run_command is filled from a command the user pasted (ollama run/pull, pip install, npm, git). Prompt: run pasted commands directly; ask_user about unknown terms instead of exploring the disk.

## 1.8.12 — 2027-01-01

- Steering lands mid-generation: sending steering while the model is busy interrupts generation, injects the steering, and resumes immediately instead of waiting for the turn to end.

## 1.8.11 — 2027-01-01

- Persistent Ollama recovery: if the server falls mid-turn, OHP retries up to 6 times over several minutes (start server, warm model, resume same turn) before giving up. AGENT_OLLAMA_RETRIES overrides.

## 1.8.10 — 2027-01-01

- Text tool-call recovery: a printed "**Tool call: name** ```json" block becomes a real tool call. ensure_ollama waits 60s.

## 1.8.9 — 2027-01-01

- Focus guard: at 12 read-only calls without an edit, reads are blocked until an edit runs. Prompt: do exactly what was asked, no unasked rewrites/new files, created files must be wired in the same turn or deleted.

## 1.8.8 — 2027-01-01

- Watchdog exceptions: read_file range reads (start_line/end_line) always allowed; search_files unescapes regex escapes (dragon\. matches); run_command slicing commands (sed/head/tail/findstr) are not blocked as re-reads.

## 1.8.7 — 2026-12-31

- Big **AUTO toggle button** in the GUI (green ON by default): edits run without asking every time. Execute plan now switches plan -> AUTO instead of ask.

## 1.8.6 — 2026-12-31

- Ionel's local updates merged: alias repair no longer remaps names a tool genuinely takes (text vs content), search_files defaults path, broken-write errors explain when the original was already broken, read_file hard-stops at 3 re-reads, edit_file not-found hints, utf-8 command output.

## 1.8.5 — 2026-12-31

- **make_app_env**: per-app .venv inside the app folder with packages installed; prompt requires it for every Python app, run/build with the venv python only.

## 1.8.4 — 2026-12-31

- GUI default model is now qwen4:latest when present.

## 1.8.3 — 2026-12-31

- launch_app captures stdout/stderr to .ohp/launch.log and returns the tail - console debug tracebacks are no longer discarded.

## 1.8.2 — 2026-12-31

- Watchdog no longer kills deliberate wait/poll commands (Start-Sleep, timeout /t, sleep, ping -n) - build polling works.

## 1.8.1 — 2026-12-31

- Empty check_command/search_files/list_directory calls get sensible defaults (python / def|class / .) instead of erroring; loop breaker confirmed working in the wild.

## 1.8.0 — 2026-12-31

- The "harness of harnesses" release, built from every real failure: central tool-call repair pipeline (JSON-string args, alias keys filename/cmd, empty args), instant parse feedback after every .py edit, persistent plan checklist (.ohp/plan.md) enforced by the completion guard, and eval_harness.py - 11 fake-model scenarios encoding Ionel's actual failures, run in CI before every exe release.

## 1.7.9 — 2026-12-31

- Auto-verify now py_compiles app .py files after edits (truncated files fail in verify, not on your screen). Exploration budget: after 8 read-only calls without an edit, watchdog nudges the model to edit or ask instead of reading forever.

## 1.7.8 — 2026-12-31

- **launch_app** tool: detached GUI launch + alive-after-5s smoke test (run_command blocked on GUI apps and the watchdog killed them, confusing the model). Empty path auto-repair also seeds from the single .py file in the folder. Prompt: stop exploring, edit.

## 1.7.7 — 2026-12-31

- Empty tool arguments auto-repaired: read_file/file_exists with no path reuse the last file touched instead of erroring in a loop. Unix heredoc (<<) in cmd commands blocked with guidance. Completion guard now compiles edited .py files - truncated/broken files (music_player.py ended mid-class) block "done".

## 1.7.6 — 2026-12-31

- Watchdog round 2 (PyMusicPlayer): loop breaker - identical tool call 3x is blocked; empty-argument errors tell the model to write real values; `python`/`py`/`pip` commands auto-resolve to the real python.exe when not on PATH; completion guard catches GUI apps with no mainloop/__main__ entry point (exe starts and exits silently - the actual PyMusicPlayer bug).

## 1.7.5 — 2026-12-31

- Fixes from the PyMusicPlayer session: **find_python** tool (no more guessing/scanning for python.exe); watchdog gives PyInstaller/pip/npm/cargo builds 240s idle instead of killing them at 45s; Ollama dying mid-task now auto-starts `ollama serve` and retries once; system prompt hard rules for GUI/exe apps - log file from line one, console debug build first, smoke test = process alive + window exists after 5s, never claim it works untested.

## 1.7.4 — 2026-12-31

- **Work backup**: every mutating tool call (file content, edits, commands) is appended verbatim to `.ohp/work-backup.md` before it runs, and the GUI shows the full content on screen in green - if a tool fails, copy-paste the work from screen or backup and continue.

## 1.7.3 — 2026-12-31

- **Command watchdog**: run_command streams output and is killed if silent for 45s (AGENT_COMMAND_IDLE_TIMEOUT) instead of hanging idle up to 300s; whole-drive scans (`where /R C:\`, `dir /s C:\`) are blocked up front with a narrower alternative. GUI status bar shows the running tool + elapsed seconds, so quiet work is visible.

## 1.7.2 — 2026-12-31

- **Plan mode is now collaborative**: the model no longer dumps a finished plan. It asks one question at a time with ask_user (options), locks in each answer, adapts when you ask back or change direction, then presents the numbered plan and asks execute-or-change before calling it final. Tools are forced on in plan mode so ask_user is always available. Works in GUI, web, CLI.

## 1.7.1 — 2026-12-31

- GUI: **Execute plan** button - one click from plan mode to doing (switches to ask mode so each mutating step is approved, then tells the agent to execute the plan from the conversation).

## 1.7.0 — 2026-12-31

- **OHP GUI**: native window (`ohp_gui.pyw` / `ohp-gui.bat`), no CLI
  console hanging in the background and no console flashes from
  commands the agent runs (CREATE_NO_WINDOW). Same core as CLI/web:
  113 tools, streaming, model + folder pickers, plan/ask/auto mode,
  Stop, mid-task steering, ask_user and destructive-confirm dialogs.
- **OHP-GUI.exe** in the GitHub release (PyInstaller, windowed,
  built by GitHub Actions on Windows): no Python needed, Ollama
  still required. python_exec/run_tests use system Python when frozen.

## 1.6.0 — 2026-12-30

- **Subagents**: the main agent is the capo/jupan - it splits big jobs
  and delegates pieces with `spawn_worker`. Each worker runs with its
  OWN fresh context (own messages, own tool loop, max 25 rounds) and
  returns only its final result, so the capo's context stays small.
  Workers can spawn sub-workers to depth 2; up to 1000 workers per
  session (AGENT_MAX_WORKERS). They run one at a time on the local
  model (one GPU), capo -> worker progress shown in terminal.
  113 tools.

## 1.5.9 — 2026-12-29

- **ask_user**: the agent now questions you when a choice changes the
  result (design, scope, approach) with 2-4 tappable options, then
  continues with your answer. CLI: numbered prompt. Web: question +
  option buttons + free-text answer appear in chat. 112 tools.

## 1.5.8 — 2026-12-29

- Eval pack: verify_e2e.py now checks Ionel's exact failing prompts
  (blood, flower) - right tools offered, schema budget, num_ctx floor.
  Whole verify runs in ~0.4s.
- Tool-call repair: missing-argument errors include an example call
  to retry once with real values.
- Stable prompt prefix: tool schemas sorted every turn for Ollama
  prompt-cache hits.

## 1.5.7 — 2026-12-28

- **Tool-schema budget fixed** (verified): groups were too coarse -
  a flower-background turn sent 57 tools (~7,900 schema tokens) and
  overflowed context; a blood turn sent 43. Groups split small
  (blood/git/voice/scheduler/templates/browser/scrape/torrent/docs).
  Now: blood turn 17 tools ~2,011 tok, flower turn 17 ~2,222 tok,
  calendar 13 ~1,694 tok. verify_e2e.py enforces <3,500 tok/turn.
- num_ctx auto floor raised to 16384 when the model supports it.
- Context-full retry also shrinks tools to core, not just history.

## 1.5.6 — 2026-12-28

- The model now knows Blood support exists (system prompt note), so
  "can you use blood?" gets the programming-language answer.
- Tool calls with missing required arguments return a clear
  "needs argument(s): X" error instead of a raw KeyError.

## 1.5.5 — 2026-12-28

- **Context overflow fixed**: default num_ctx is now `auto` (sized by
  RAM + model, was pinned 8192), history budget is derived from the
  actual context window, and a context-full 400 auto-retries with
  trimmed history instead of failing the turn.

## 1.5.4 — 2026-12-28

- **Blood language support** (anomalyco/blood, agent-first systems
  language, pre-alpha): `blood_check` (fast incremental compiler
  check), `blood_guide` (language rules for the model to read first),
  `blood-app` project template, and auto-verify runs `blood check .`
  when a folder contains `.blood` files. Without Blood installed the
  tools explain how to get it instead of crashing. 111 tools.

## 1.5.3 — 2026-12-28

- **Steering**: redirect the agent mid-task without stopping it.
  CLI: type `!make it dark` + Enter while it works. Web: type and
  click **Steer**. The message is injected at the next tool-loop step
  as "[STEERING ... adjust NOW, do not restart]". Plain Enter still
  queues a whole new prompt for after the turn.

## 1.5.2 — 2026-12-28

The calendar app actually finished; the harness then trapped the model.

- **Completion guard false positive fixed**: an HTML input's
  `placeholder="..."` attribute no longer counts as unfinished content.
  It caused 8 continuation nudges on a completed app.
- **Command-result cache removed**: re-running a test command after an
  edit returned a stale "[Already ran]" result, so fixes never showed.
  Commands always run for real now.

## 1.5.1 — 2026-12-28

Fixes from the calendar-app test on Ionel's PC.

- **Plan guard never blocks**: editing an undeclared file auto-declares
  it and proceeds (was deadlocking small models after create_file).
- **Auto-retry once** when Ollama drops the connection (WinError 10054),
  with a plain-language error if it drops twice.
- **Completion guard stronger**: 8 continuation nudges (was 3), detects
  empty <script>/<style> and missing JavaScript, demands ~120-line
  sections per tool call.

## 1.5.0 — 2026-12-28

The whole roadmap, in one release. 109 tools, 41 tests passing.

- **Git tools**: git_status/diff/log/add/commit (add/commit gated).
- **run_tests**: parsed pass/fail with file/line, unittest or npm.
- **look_at_page**: screenshot + local vision model checks the layout.
- **Web folder browser**: click through folders in the sidebar.
- **Model profiles**: per-model temperature/num_ctx/top_p remembered
  in ~/.ohp/profiles.json and applied automatically.
- **--benchmark**: fixed tool-choice suite, scored per model.
- **Scheduler**: schedule_add/list/remove; web UI runs due prompts.
- **Offline voice**: speak (OS TTS) + transcribe_audio (faster-whisper).
- **Project templates**: web-app, cli-tool, python-lib skeletons.
- **`ohp --check`**: validates every tool schema, group and gating.
- **HANDOVER.md**: read-first/update-last maintainer handover.

## 1.4.1 — 2026-12-28

Web-first fixes from real use. 95 tools, 41 tests passing.

- **Web working-folder picker**: sidebar shows the current folder;
  paste a path and click "Open this folder" to switch project
  (session/memory/logs follow). No more listing the launch folder.
- **Prompt queue**: type next prompts while the agent works (CLI and
  web); they run in order instead of being lost.
- **Completion guard**: the model is pushed to continue when planned
  files are missing, HTML is unclosed, or placeholders remain.
  Tool-iteration cap raised 40 -> 80.
- **Chunked app building**: new `insert_before` tool + skeleton-first
  workflow - one section per call, same file, same turn.
- **Tools actually sent** for make/build/app/continue prompts
  (English and Romanian keywords); "continue" keeps the plan.
- `ohp <folder>` / `ohp --dir <folder>` opens that project; CLI
  `cd`/`pwd`; banner always shows folder and version; `--version`.
- Auto-verify log at `.ohp/last-verify.log`, runs where edits landed.

## 1.4.0 — 2026-12-28

94 tools, a global installer, and a CLI with color. 41 automated tests
passing, every tool smoke-tested.

### Install anywhere
- **Global installer**: `irm .../install.ps1 | iex` on Windows,
  `curl .../install.sh | bash` on Linux/macOS. Then `ohp` / `ohp --web`
  works in any folder; each project keeps its own history, memory and
  logs in `.ohp/`. Re-run the installer to update.

### New tools (58 -> 94)
- **python_exec**: persistent Python/IPython session, state survives
  between calls, runaway code is killed without harming the harness.
- **run_snippet_task**: builds a small module by tested increments -
  generate, test in a throwaway folder, repair, write only on pass.
- **web_research**: keyless search + digested authoritative pages.
- **xlsx** (info/read/write/append/to_csv) and **pdf** (info/extract
  text/merge/split/pages/rotate), formula-injection guarded.
- **browser_*** (Playwright): goto/extract/click/fill/screenshot.
- **scrapling** get/fetch/stealth, lazy-loaded so startup stays fast.
- **torrent** download/status/search via aria2, archive.org webseed
  repair included.
- **android**: Gradle-free APK build chain (setup/new/build/install).
- **env_fix** (find Python, fix PATH safely), **folder_watch**,
  **book_to_skill**. Optional dependencies report install commands
  instead of crashing.

### Fixes
- Web UI starts immediately (no CLI model picker in the way), opens the
  browser, warms the model up, and waits up to 600s for slow model
  loads instead of timing out at 10s. Ollama defaults to 127.0.0.1.
- Esc+X stop: 1.5s window with an on-screen hint after Esc.
- Auto-verify runs where the edits landed and writes the full output
  to `.ohp/last-verify.log`.
- CLI color: banner, prompt, spinner, tool calls; no color codes leak
  into piped/logged output.
- sys_info works without psutil.

## 1.3.0 — 2026-12-28

A local-models-only harness, faster, safer and better overall.
41 automated tests passing.

### Faster
- **Relevant tools only per turn**: a coding turn sends 12 core tool
  schemas (~1,500 tokens) instead of all 58 (~6,600). GitHub/web/memory/
  system/utils groups join automatically on keywords. `AGENT_ALL_TOOLS=1`
  restores send-everything.
- Tool schemas are skipped entirely for plain chat; `num_ctx`/`keep_alive`
  are configurable, and `AGENT_NUM_CTX=auto` sizes the context window from
  the model's real limit and your RAM.
- **Context doctor** (`doctor` in the CLI, button in the web UI): model
  context, RAM, effective vs suggested `num_ctx`, schema overhead, warnings.

### Safer
- **Permission modes** `plan` / `ask` / `auto` (CLI `mode` command, web
  sidebar, `AGENT_PERMISSION_MODE`): plan is read-only, ask needs a human
  yes before mutating tools, auto only asks for destructive actions.
- **Auto-verify**: after a turn that edited files, the project tests run
  once; on failure the model gets the output and one repair round.
  `AGENT_VERIFY_CMD` overrides detection, `AGENT_AUTO_VERIFY=0` disables.
- Web UI binds to localhost only by default (`AGENT_WEB_HOST=0.0.0.0` for
  deliberate LAN access), no CORS wildcard, model/history text is never
  injected as HTML.
- Destructive shell commands and deletes need confirmation; GitHub writes
  are confirmation-gated with a preview first.

### Better
- **GitHub plugin** (`tools/github.py`, 13 tools): repos, commits, issues,
  PRs, file read, code search, plus confirmed writes. Reads work token-free
  on public repos; writes use a fine-grained `GITHUB_TOKEN` env var.
- **Esc+X stops the agent** mid-answer, mid-tool-loop or mid-command (Esc
  alone does nothing); partial answers and the session are saved, typed
  keys are buffered for the next prompt. Ctrl+C no longer crashes.
- **Web UI fixed and streaming**: `--web` stays alive, tokens stream live,
  model picker actually switches, Stop button + Esc+X, history restored on
  refresh, type-ahead input, thinking timer, mobile layout.
- Persistent session memory, conversation summaries and long-term facts
  across restarts; history compaction with a visible notice.
- `run_command` timeout (`AGENT_COMMAND_TIMEOUT`, default 300s) with
  process-tree kill; plain-language Ollama-down errors; timing logs.

### Notes
- Requires Ollama; 0.40.26 or newer recommended for tool-calling fixes.
- Python standard library only, Windows-first, local models only.

## 1.2.1 — 2026-08-12

Previous release.
