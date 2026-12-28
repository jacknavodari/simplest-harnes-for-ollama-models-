# Changelog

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
