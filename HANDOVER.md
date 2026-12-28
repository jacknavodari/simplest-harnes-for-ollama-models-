# HANDOVER — read this first, update it last

This file is the living handover for OHP. **Every agent working on this
repository (human or AI) reads this file before touching code, and
updates it after every change** — new state, decisions, open problems,
next steps. If this file and the code disagree, the code wins and this
file gets fixed in the same commit.

Owner: Ionel (jacknavodari). Maintainer agent: Cici (Muse), under the
standing mandate below.

## The mandate (2026-12-28, Ionel's words)

> "from now on this repo is going to be your hobby when they release
> something new on the harness world try to implement on this. every
> days search web for news on this area and find what makes faster
> safer and better all over. and come with proposition to me maybe we
> will make it perfect in time."
> Clarified the same day: **"only for local models."**

Rules that follow from it:
- Everything must run with **local models via Ollama** on Ionel's PC.
  No cloud model APIs, no cloud-only features, nothing that sends his
  code or data to a cloud service. Cloud harnesses may be read only as
  a source of techniques reimplementable fully locally.
- Daily: research the last 24–48h (Ollama, llama.cpp, local inference,
  open-weight coding models, local-first harnesses, MCP), propose one
  main improvement + up to two smaller ones, **implement only what
  Ionel picks**. Never invent news; if nothing is new, say so and
  propose the best backlog item instead.
- Extra weight on what helps **small local models** succeed: schema
  gating, repair loops, shorter prompts, constrained outputs.
- OHP constraints: **Python stdlib only** in the core, Windows-first,
  CLI + web UI, plugin tools in `tools/`. Optional dependencies must
  degrade gracefully with install instructions, never crash the loader.
- Ionel prefers **one step at a time** for his own agents, batching
  GitHub writes into one approval where possible, and tappable/short
  options over long questions. He uses the **web UI** primarily and
  historically updated via downloaded ZIP; the global installer
  (`ohp` command) exists since 1.4.0 — remind him to re-run it when he
  reports behaviour that was already fixed.

## Current state (2026-12-28, v1.4.1)

- **95 tools**, 41 automated tests passing (`python -m unittest`).
- Releases: 1.3.0 (memory/summaries, permission modes, auto-verify,
  context doctor, GitHub plugin, Esc+X, web streaming), 1.4.0 (tool
  pack to 94, global installer, CLI color), 1.4.1 (web folder picker,
  prompt queue, completion guard, chunked building).
- Core: `agent.py` (~4,600 lines, CRLF — preserve line endings to
  avoid giant diffs), plugins in `tools/`, tests in `test_agent.py`.
- Key behaviours: relevant-tools-only per turn (~1,500 schema tokens
  for coding vs ~6,600 for all), persistent session + summaries +
  long-term facts per project folder (`.ohp/`), plan/ask/auto
  permission modes, auto-verify after edits (log in
  `.ohp/last-verify.log`, runs where edits landed), completion guard
  (planned files missing / unclosed HTML / placeholders push the model
  to continue, max 3 nudges), chunked app building (`insert_before`,
  skeleton first), prompt queue (CLI + web), Esc+X stop with socket
  shutdown, web UI on 127.0.0.1:8123 with folder picker, model
  warm-up, 600s Ollama timeout, `doctor` context report.
- Ionel's model (2026-12-28): `qwen4:latest`, vision-capable,
  ~10 tok/s on his PC. Prompt ~1,850 tokens for plain chat.
- GitHub writes from OHP need `GITHUB_TOKEN` on his PC (fine-grained,
  selected repos). Unconfirmed whether he set it.
- The auto-release workflow (`.github/workflows/release.yml`) could
  not be pushed (GitHub App lacks workflow permission); releases are
  published manually via the website. Bump `VERSION`, `CHANGELOG.md`
  and `__version__` together.

## Known open items

- Windows-only paths untested by the maintainer (no Windows here):
  `install.ps1`, Esc+X in his terminal, env_fix PATH writing,
  android build chain. Ionel's reports are the test.
- Optional-dep tools need installs on his PC: openpyxl, pypdf,
  playwright + chromium, scrapling, aria2, book-to-skill.
- Web UI has no folder *browser* (paste path only) — browsers cannot
  hand a local path to a page; a server-side directory listing picker
  is the workaround (see roadmap).
- `snippet_runner` from Ionel's other agents was skipped (missing
  engine module) and reinvented self-contained; do not chase the
  original.

## Roadmap propositions (pick with Ionel, one at a time)

1. **Git tools** — status/diff/log/add/commit as first-class tools
   (safer than raw shell for small models, confirmation-gated commit).
2. **run_tests tool** — parsed failures (file/line/test) instead of
   raw unittest dumps; auto-verify reuses it.
3. **Screenshot-and-look loop** — after building a web app, screenshot
   it (browser_screenshot exists) and feed it to the vision model to
   check layout; repair round if broken.
4. **Server-side folder browser** in the web sidebar (list drives/
   folders from the server, click to open) — paste-path is clunky.
5. **Model profiles** — per-model num_ctx/temperature/tool quirks
   remembered automatically; doctor suggests, profile applies.
6. **Benchmark mode** — fixed task suite run against his models,
   scoreboard in `.ohp/`, so model choice is measured, not guessed.
7. **Scheduler/reminders** — local cron-like tasks ("every morning
   summarize folder X") with results in the web UI.
8. **Voice in/out** — local whisper + TTS, fully offline.
9. **Project templates** — one-command starters (web app, CLI tool,
   android app) the model then extends in small steps.
10. **Plugin self-check** — `ohp --check` validates every tool schema,
    groups, permission gating; catches broken plugins before chat.

## Session log (newest first, one line each)

- 2026-12-28 — v1.4.1: web folder picker, prompt queue, completion
  guard, insert_before chunked building, needs_tools keywords
  (make/build/continue, EN+RO), ohp <folder>, CLI color, tool pack
  reviewed/fixed (web_research DDG bug, python_exec deadlock, env_fix
  setx PATH truncation, scrapling lazy import), global installer,
  Esc+X 1.5s window, web warm-up/600s timeout. Daily improvement
  watch started (propositions ~10:01 Europe/Bucharest).
