# Flags and overseer hosts outside the hook's default run

Read by `monitor-claude-goal` only when the invocation carries `--discover`, `--codex-review`, `--notify-only` or `--principles`, or when the overseer host is not the Codex CLI spawned by `goal-monitor-spawn.sh`. Section numbers refer to that skill's SKILL.md.

## Flags (§2)

- `--discover` — list candidate active `/goal` sessions (recently-modified transcripts whose tail shows an in-flight `/goal`) + live tmux windows; **the human confirms the exact (session, window) pair** before anything runs.
- `--codex-review <MODEL:EFFORT>` — add a fourth audit leg: an independent, read-only **Codex review** of each tick's progress (below), e.g. `--codex-review gpt-6.1-sol:high`. Default **off**.
- `--notify-only` — **kill-switch**: no gated action in §5–§5.6 (steer, interrupt, menu pick, approve, wake) fires on its own. Send the drafted keys or text with a draft timestamp through the host notification channel and wait; act only on human approval that arrives ≤10 min after that timestamp, otherwise re-inspect, redraft, re-notify and re-time. Never inject a stale draft.
- `--principles "<extra rules>"` — additional steering criteria merged with whatever the human has stated inside the target transcript.

### Codex review leg (`--codex-review`)

Only when `--codex-review` was passed: read `references/codex-review.md` in this skill's directory before the first tick and follow it.

- §4 step 3 gains a fourth leg, (d): the Codex review of the same delta, launched first so it runs alongside (a)–(c).
- §4 step 4: a Codex finding counts only once you have verified it yourself.

## Overseer hosts (§2.1, §6)

Identify the overseer host before the first tick. The target does not matter here; only the scheduling and notification surfaces differ. Never claim that hourly monitoring exists until the recurring job/task has been created and its identifier or visible schedule has been reported.

| Overseer host | Recurrence | Notification |
|---|---|---|
| Claude Code | `CronCreate` / `CronDelete` | tick output + the findings log (§2.1.1) |
| Any other host (e.g. Codex run by hand) | none | current output |

After the first tick (§6), unless `--no-schedule` is set:

- **Claude Code:** create a recurring cron with `CronCreate` (default hourly; take the minute that has just passed, so that the next tick is one cadence away, not a few minutes), and report the cron id. At a true terminal (§6.1), in this order: send the verdict through the notification channel (so the human learns *why* the watcher stopped), `CronDelete` the cron, then as the final action kill your own tmux session: `tmux -S <socket> kill-session -t '=<monitor-session>'`.
- **Any other host:** run one tick and state plainly that **no recurrence was created**. Never leave a detached `sleep` loop and call it a monitor.
