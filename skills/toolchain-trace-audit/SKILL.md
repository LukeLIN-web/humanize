---
name: toolchain-trace-audit
description: >-
  Trace-first audit of our own agent tooling (CLI invocations, API call sites, hooks, plugins). Use when the user asks to review or improve "our CLI and API", 根据使用的 trace 看看钩子、CLI、API 有没有能改进的地方, 工具链体检, "audit our hooks/plugins", or after a tool-chain incident (hook wedge, silent review skip, runaway overseer). A skill's own text: skill-trace-review; one session's retro: learn.
---

# Toolchain Trace Audit

Audit the agent tooling we built and operate — hooks, plugins, MCP servers, scripts that spawn `claude`/`codex`/other CLIs, and direct LLM API call sites — starting from **what the traces say actually happens**, not from what the code says should happen.

## Core principle: trace first, code second

Configured ≠ running. The highest-value findings are **zombie configs**: things registered and firing on every tool call that have never once succeeded, and quality gates that report success while checking nothing. Reading code finds bugs; reading traces finds which bugs are actually bleeding. Always establish the live picture before opening a single source file, and label every finding as either **verified-on-host** (backed by a trace artifact) or **code-read-only**.

## Phase 0 — Scope

Name the surfaces to audit. Typical set:
- Repos: each tooling repo the user names (plugin repos, automation frameworks).
- Host: the machine(s) where the tooling actually runs (record `hostname`, `claude --version`, `codex --version`, `which claude codex`).
- Config chain: `~/.claude/settings.json` → project `.claude/settings.json` → `.claude/settings.local.json` → installed plugin `hooks.json`.

## Phase 1 — Live-host trace sweep (cheap, high yield — do this first)

Run these probes before any code reading. Treat any counts or classifications carried over from a prior audit as **unverified hypotheses** — recount on the host.

1. **Hook stderr spam in transcripts.** For every hook command registered anywhere in the config chain, grep the project transcripts for its failure signature:
   ```bash
   command grep -l "No such file or directory" ~/.claude/projects/<proj-slug>/*.jsonl | wc -l
   ```
   A hook path that doesn't exist fires and fails on *every tool call*, pollutes every transcript, and nobody notices. Check that every registered hook's target file exists, is executable, and its interpreter/binaries (`jq`, `python3`, `codex`) are on the PATH **the hook actually runs with** (not your login shell): read it from a live CLI process's `/proc/<pid>/environ`, skipping the unreadable ones (another user's or a sandboxed process reads as empty, which looks like "missing"). MCP servers too: per host, count each server's tool calls against its connect failures (`failedMcpServers` in the transcripts' `deferred_tools_delta` attachments; the reason is in `~/.cache/claude-cli-nodejs/<project>/mcp-logs-<server>/`). Zero calls with failures at session start: ask the user whether to drop it or repair it.
2. **Has each hook ever succeeded?** Find its output artifact (event log, state file, review log) and check mtime + content. A registered hook with a 900s timeout and zero output artifacts in a month is a zombie. First line of its event log being a hand-run smoke test is a tell: verified once at install, never after. Also count the *event* itself in transcripts: a hook on an event these sessions never emit (a task-completed hook where no tool creates tasks) is a zombie that never errors.
3. **Version drift, three-copies problem.** Compare: installed plugin version/sha (`~/.claude/plugins/cache/...`) vs dev checkout HEAD vs any hand-copied hooks in `<project>/.claude/hooks/`. If the plugin version string was never bumped, `/plugin update` has nothing to latch onto and the installed copy silently ages. List every divergent copy of the same script on disk. Two registrations of one stateful hook (plugin and project copy) run concurrently on each event and race on shared names (tmux sessions, locks): the plugin copy must step aside when the project registers its own.
4. **Runtime residue.** `tmux ls` (orphaned overseer/monitor sessions, note their age), state dirs under `/tmp` (orphaned prompt/lock/marker files; dirs not keyed by UID on shared hosts), PID files (`ps -p` each — are they all dead?), project locks (`*.lock` — who holds them and for how long), long-lived `claude` processes (`ps -eo pid,etime,cmd | grep claude`).
5. **Log liveness.** For any event/telemetry log: tail it, check the last-written timestamp per event kind. On multi-host clusters a `$HOME`-relative hook path writing to a shared log produces per-host silent data loss — the log looks alive because *other* hosts append. A tool that reads transcripts must cover every CLI in use: run it on one session of each. An unsupported format has to fail loudly, not print an empty table.
6. **Transcript scale.** `du -sh ~/.claude/projects/*` — outsized transcripts are often hook-error inflation, not real work.
7. **Trigger coverage per host.** For a hook that fires on a prompt convention, count per host the prompts that match the convention against the injections the hook left in transcripts. Wiring done machine by machine silently leaves the other hosts without it — prefer registering the hook where every host reads it (the repo's `.claude/settings.json`).
8. **Sibling hooks that parse the same trigger.** Feed every hook that reads the same convention one corpus — plain, wrapped in the CLI's paste markup, the CLI's own slash form. When one learns a new form and the others don't, they drift; give them one shared parser.
9. **Residue is two classes — don't conflate them.** Dead residue (crashed-session leftovers) is delete-once. A *live leak* — files that reappear minutes after you sweep — means the producer is still broken, and a single sweep hides it. Before "fixing cleanup at X's exit path", `grep` who actually writes the file: **same-name ≠ same-thing.** Check the consumer/registrar, not the filename.
10. **Recurring failure signatures across sessions.** Count the sessions whose tool results carry each failure signature since the last pass. Transcripts are per host: where this host can read the other hosts' homes (a shared mount), give every host's store as a PATH in one run; otherwise run it on each host the sessions ran on:
    ```bash
    python3 <this skill>/scripts/failure-signatures.py --since <last pass, YYYY-MM-DD> --cwd <repo> ~/.claude/projects ~/.codex/sessions
    ```
    The default signatures are in the script (`--sig <regex>` replaces them; what its groups capture splits the count). It prints what was missing, the sessions per PATH and the command that ran into it. A signature seen in several sessions is fixed where the agent learned the command (environment, dispatch prompt, skill); check the friction ledger's earlier fixes for recurrence.
11. **Guards and reminders, measured.** A guard's denials in transcripts give its false-positive rate; read a sample. Before registering a new reminder or guard, replay its matcher over past tool calls: how often it would fire, and on what. When the text cannot tell the cases apart (CPU work from a GPU eval), gate the note on the live condition it reports instead of widening the matcher.

## Phase 2 — Repo audits (fan out one subagent per repo)

Give each subagent the checklists below and require **file:line + evidence + concrete fix** per finding.

### CLI invocation checklist
- **Verify every flag against the installed CLI's `--help`**, never from memory or docs — flags drift, and hidden/undocumented flags (still in the binary, gone from help) are removal candidates upstream. Verify the CLI's **I/O shape** the same way: a code comment describing an old output format (e.g. "2.x emits an event array") outlives the CLI (now a single JSON dict) — the comment is not evidence of current behavior, and a parser accreting patches for old formats is a `--json`/`--json-schema` opportunity.
- **Model IDs vs retirement schedule.** A doc or default pointing at a retired model 404s today; a default two generations behind silently downgrades every run.
- **Prompt via argv or env.** Linux `MAX_ARG_STRLEN` is 128 KiB per single argument *and per environment string*. Any prompt that can embed file contents must go via stdin (`claude -p` reads stdin; `codex exec -`); so must a hook's payload (a post-tool payload carries the whole tool output), never `export X="$(cat)"`.
- **Process lifecycle.** Timeout kills must signal the process *group* (`detached` + `kill(-pid)` or `timeout -k 30s`) and escalate SIGTERM→SIGKILL; a child that ignores SIGTERM must not wedge the caller forever. Inner timeouts must be budgeted against the outer hook timeout (two sequential 5400s calls under a 7200s hook = guaranteed mid-flight kill).
- **Output parsing.** Scraping human-readable stdout (regex for scores/verdicts, last-line markers, column-anchored tags, ANSI-sensitive matches) is fragile. Prefer structured output: `--output-format json`/`stream-json`, `--json-schema`, `codex exec --json`, `--output-last-message`.
- **Unused modern capabilities.** Grep for zero-usage of: `--fallback-model`, `--max-budget-usd`, `--session-id` (make thread continuity an input, not a parsed output), `--bg`/`claude agents` (replaces hand-rolled PID+poll job layers), cloud routines/`/schedule` (an overnight loop parasitic on a living local session is a design smell).

### API call-site checklist
- **Retries.** 429 / 5xx / 529 / connect errors need exponential backoff + jitter; "retry only on 504, no sleep" is not retry logic. Respect `Retry-After`.
- **Token params.** Hardcoded `max_tokens: 4096` truncates long outputs; newer OpenAI models require `max_completion_tokens` (400 otherwise); on current Anthropic models check thinking-enabled defaults change the `max_tokens` envelope.
- **Streaming** for anything long-running; a 300–600s non-streaming request on a reasoning model is a timeout waiting to happen.
- **Prompt caching.** Zero usage across a multi-round review pipeline means paying full price for the same prefix every round (`cache_control` on Anthropic; `cachedContents` on Gemini; stable prefixes for OpenAI auto-caching).
- **Error scope.** `except TimeoutExpired` alone lets `OSError` (E2BIG etc.) kill the whole server; a top-level `except: break` turns one bad request into a dead MCP server.
- **Secret hygiene.** API keys in URL query strings enter shell history, tool logs, and traces — use headers. Check what hooks log (command prefixes can contain keys).

### Gate audit (quality gates deserve their own pass)
For every review/verdict/quality gate, enumerate its failure paths and classify each **fail-open vs fail-closed**:
- Unparseable verdict must be its own outcome ("verdict unparsed — review not applied"), never reported as APPROVED/pass.
- Scan windows (last-N-lines) and column-anchored markers drop findings — scan whole files, strip ANSI first. **But before flipping "marker not found" from pass to block, identify the gate's *positive* success signal.** In some pipelines absence-of-marker *is* the clean-pass signal (a reviewer emits no `[P0]` when it finds nothing), and blocking on absence deadlocks every clean run — worse when the review phase skips max-iterations. The right fix there is to add a positive completion signal (done-marker / exit code / structured field) that separates "clean" from "couldn't read", not to block on absence.
- Liveness probes must never fail open forever. Give every park/skip state a hard expiry — but stamp the expiry timestamp **once, on first park** (re-stamping it every tick means it never fires), and pair it with an **owner-liveness** check (an expiry alone doesn't cover a lock whose owning session already died — a foreign session keeps seeing "parked by another session" forever). Liveness-by-PID is subtle on shared hosts: `kill -0` returning EPERM means *someone else's live process*, not dead — also test `/proc/<pid>` existence, and compare `/proc/<pid>/stat` field 22 to a stored `procStart` to catch PID reuse. Superficially-similar task kinds carry different record shapes (an Agent launch record has an output-file path; a bash background task doesn't) — probe each accordingly, don't assume one probe fits both.
- Circuit breakers need narrowly anchored triggers (`\b429\b`, `insufficient_quota`) — a bare `insufficient` match disables the gate globally on innocent prose.
- **Version-gated gates go inert in old sessions.** A hook that bails out when a harness input field is absent does nothing in long-lived sessions started on an older build. Read the version recorded in the session's transcript, not the installed binary, and give the hook a fallback.
- **A safety net that fails to start must say so where the model reads.** A non-blocking hook error (stderr, nonzero exit) is not an instruction to the model; when a missing prerequisite disables an overseer or a review gate, print it on stdout so the model relays it, and retry on a later event.
- **Fake-green tests hide gate regressions.** After you fix a gate, a still-green suite proves nothing unless the tests load the *real* code — hand-copied "helper" duplicates or mocks of the code-under-test stay green no matter what you change. Confirm the test exercises the actual path; a behavior change usually means *rewriting* tests that encoded the old implementation's shape, not just re-running them.

### Multi-host / multi-user discipline
- No `$HOME`-relative paths for anything shared across hosts; no `/tmp` state dirs without UID + mode 700 on shared machines; no predictable `/tmp` log paths (symlink attack). An absolute hook path is not safe either — it breaks silently when the repo it points into is moved or renamed; record that dependency where the path is configured.
- **Session resume mints a new session id**, so any state *derived from* or *keyed by* it silently misaligns: reconstructed `/tmp/.../<sid>/tasks` paths, `mon-<sid>` monitor names, per-session throttle counters, `<sid>.lock` files. Prefer an identifier the record already carries (e.g. the output-file path in a launch event) over a path you rebuild from the session id.
- **Capability claims in memory and docs are claims about the harness** ("use one persistent Monitor"): check them against the live tool schema (`ToolSearch select:<tool>`), and check commands in the agent's own shell (`type grep` — a shell function can shadow the binary there and not in your login shell).
- **Steering a session by typing into its TUI** (tmux send-keys) competes with the human's unsent draft and is recorded as human input; prefer a message channel the harness provides between sessions, and never clear the input box to get through.
- Spawned monitors must not inherit the target's cwd (they land in the target's lock namespace) and must have a teardown path that works when the session is already gone (`kill-session || return 0` before `rm -f` leaks state forever).

## Phase 3 — Report

Order findings: **正在流血 (bleeding now, verified on host) → fail-open gates → security → robustness/leaks → modernization → hygiene**. Each finding: file:line, evidence (quote the trace artifact for verified-on-host items), one-sentence problem, concrete fix.

**A finding's file:line is a starting point, not the blast radius** — sweep sibling / translated / mirror files (`*_CN`, the other-language doc, every call site) for the same defect before calling it fixed.

End with:
- a "fix first" top-10 list the user can act on directly;
- a **keep-list**: designs that are good and must not be "fixed"; and
- a **not-changed log**: checklist items are defaults, not mandates. When the code's real contract makes an item defense-for-an-impossible-state (a client that only ever speaks one API dialect; a deliberately strict cross-model audit), record "not changed, because …" rather than applying it.

## Phase 4 — Iterate

On each pass:
1. Read the previous audit entry (if any) and diff: which findings were fixed, which regressed, what's new.
2. Append a dated entry to the audited repo's audit log (e.g. `docs/audits/YYYY-MM-DD-trace-audit.md`): scope, host, top findings, fixes landed since last pass.
3. **Verify each fix in-vivo, not by re-reading config.** The strongest confirmation is watching the corrected behavior happen — a hook that now logs its own tool call, a review that now actually runs — not that the file now looks right. A probe you start by hand, from another path or shell, is not that: read the CLI's own record from a session opened after the fix, on every host it was meant to reach.
4. **Registering the fix can be part of the fix.** Adding a skill / tool / hook may require a manifest entry, and a registry test may fail until you add it — but first confirm whether the surface is auto-discovered or list-driven.
5. Fold any *new class* of failure discovered (not instances — classes) back into the checklists above, committed per this repo's flow — **including corrections to this skill's own advice** when a fix pass proves a checklist line wrong. The checklists are the accumulated lesson list; keep them distilled — one line per class, no war stories.
