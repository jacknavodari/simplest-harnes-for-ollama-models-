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

## Current state (2026-12-28, v1.6.0)

- **111 tools**, 41 automated tests passing (`python -m unittest`).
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
- **Verify always (Ionel, 2026-12-28):** "you never verify what you
  do. now always from now also verify no matter the time you waste
  i want only working things, small steps but ok steps." Before ANY
  release: run `python -m unittest` AND `python verify_e2e.py`
  (simulates his exact flows: calendar build without plan_edit,
  empty args, early stop, placeholder attr, steering, queue, context
  trim, Blood). Add a step to verify_e2e.py for every new feature
  and every bug he reports. Report the PASS lines, not just "done".
- **Release rule (Ionel, 2026-12-28, after defective 1.5.0):** never
  ship a version whose headline fix landed after the tag; every fix
  that changes behaviour bumps the version in the same push, and the
  exact user flow that failed gets an end-to-end simulated test
  (create -> edit without plan -> insert -> early-stop guard) before
  any release. He runs an extracted ZIP copy, so banner version is
  the only truth about what he has.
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

## Roadmap

Done 2026-12-28 (Ionel: "ok do all of those", v1.5.0): git tools,
run_tests with parsed failures, look_at_page screenshot+vision loop,
web folder browser, model profiles (~/.ohp/profiles.json), --benchmark,
scheduler (schedule_* tools + web due-check), offline voice
(speak/transcribe_audio), project templates, `ohp --check`.

Next candidates (propose, don't assume): android template, benchmark
scoreboard history, profile auto-tuning from doctor, scheduled runs in
CLI mode, wake-word voice, multi-model routing (small model drafts,
big model reviews — both local).

## Session log (newest first, one line each)

- 2026-12-31 — v1.7.0: OHP GUI clone (ohp_gui.pyw + ohp-gui.bat, native Tk window, no console hanging behind it, CREATE_NO_WINDOW for child commands; same core/tools/session as CLI+web) + OHP-GUI.exe release built by .github/workflows/release-exe.yml (PyInstaller windowed onefile on windows-latest, tag v* or manual dispatch). Verified here: GUI turn loop with fake model (tool+verify+done), real Tk window under Xvfb, 41 unit tests, verify_e2e ALL PASS. Ionel's retest pending: double-click exe, no black window, one coding prompt with his model.

- 2026-12-28 — v1.5.5: context overflow (auto num_ctx, budget trim, retry).
- 2026-12-28 — v1.5.4: Blood support (blood_check/guide, template, auto-verify).
- 2026-12-28 — v1.5.3: steering (CLI !msg, web Steer button).
- 2026-12-28 — v1.5.2: placeholder-attr false positive + stale command cache removed; calendar app had actually finished.
- 2026-12-28 — plan guard no longer blocks: undeclared files auto-declared (Ionel: 'fix this plan guard forever').
- 2026-12-28 — v1.5.0: all 10 roadmap items implemented (109 tools).
- 2026-12-28 — v1.4.1: web folder picker, prompt queue, completion
  guard, insert_before chunked building, needs_tools keywords
  (make/build/continue, EN+RO), ohp <folder>, CLI color, tool pack
  reviewed/fixed (web_research DDG bug, python_exec deadlock, env_fix
  setx PATH truncation, scrapling lazy import), global installer,
  Esc+X 1.5s window, web warm-up/600s timeout. Daily improvement
  watch started (propositions ~10:01 Europe/Bucharest).
