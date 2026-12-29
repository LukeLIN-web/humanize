# A Codex CLI target

Read by `monitor-claude-goal` when the target is a Codex CLI thread with its own `/goal`. The judgments (§4 step 4), the read-only contract (§3) and the findings log with its checkpoints (§2.1.1, §4) hold unchanged. What differs:

## Report only

`--notify-only` always applies, and with no approval path: `inject.py` and `pane.py` know only Claude Code's composer, so send no key to the pane, approved or not. Skip §5 and `references/stalls.md`. Write each finding to the findings log with its evidence and the steer you would have sent, worded so that a human can paste it.

A problem that needs someone to act also goes to the repo's dispatcher card, with the `say` command in your first prompt: one sentence with the thread id, what is wrong and what it affects, and the path of the findings log. Send each problem once, and nothing for a clean tick, a doubt you have not settled or the end of the goal. Log what you sent. When `say` exits non-zero it was not sent: log that and try once more at the next tick. When it says the card sits on a dialog, only the user can free that card: send the sentence to the dispatcher card of another repo (`<directory>-dispatcher`; the repos are under `dispatch.repos` of the fleet config) and ask it to tell the user.

## Reading the target

- `tick-state.py <thread-id>` returns, under `session`, the goal as Codex records it (`status`, the objective, whole until your log has a checkpoint, tokens and seconds used) and the last turn (`turn.open`, `since`). `transcript` is the thread's rollout. `screen` is always null.
- `transcript-delta.py` reads the rollout with the same offsets and `--raw`; its docstring says what each item means for Codex. A long thread can continue in a new file (`…_<page>.jsonl`): when the path is not the one of the last checkpoint, start at `0`. Add `path=<rollout file name>` to your `CHECKPOINT` line for that.
- Reasoning and the messages between the target and its subagents are encrypted in the rollout. A subagent's own commands and words are in its own rollout: take the thread id from its `NOTE` item, get the path from `python3 scripts/codex_thread.py rollout <thread-id>`, and read it with `transcript-delta.py`. Work that a report credits to a subagent is checked there, or in the artifact itself.
- The objective is the human's or a dispatcher's instruction, and so is every `USER` item. The files it names (a ledger entry, a brief) are part of the criteria: read them.

## Liveness

- One goal turn can run for many hours; a long open turn is not a stall.
- A command appears in the rollout only once it has finished. When nothing was written since the last tick and the turn is open, look at the children of `session.pid` (`ps --ppid`) and at the job they wait on before you call it wedged.
- An idle target with an `active` goal is normal for a few seconds between turns, not for a whole cadence: report that.

## The end

You never close your own session, so §6.1 does not apply: `goal-monitor-spawn.sh --codex-goals` closes it once the goal is no longer `active` or the Codex process is gone. When the work looks finished, or finished on paper only, log that verdict and keep ticking.
