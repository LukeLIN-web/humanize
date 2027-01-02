#!/usr/bin/env bash
#
# Tests for hooks/goal-monitor-spawn.sh, run in its dry-run mode: every case feeds
# one hook payload and reads what the hook would spawn or kill. No tmux session,
# no claude.
#
#   `goal …` prompts     typed, pasted (wrapped in <pasted_content> tags), teardown words
#   `/goal …` prompts    a condition spawns, bare does nothing, the CLI's clear words tear down
#   the /goal's state    read off goal_status entries in the transcript at Stop,
#                        the idle notification and SessionStart: set -> spawn,
#                        met / impossible / cleared / never set -> tear down the
#                        overseer spawned for it, and only that one
#   a Codex goal         --codex-goals: an active goal gets a Claude overseer, any other
#                        state or a gone process closes it, others' goals are left alone;
#                        one at its own usage limit is reported, and replaced after the reset
#   the overseer         Codex CLI by default, with its tick driver; Claude Code on
#                        request, with the Codex review leg only it takes
#   the tick driver      moves a Codex overseer to another host on a usage limit, and
#                        starts a fresh session in its place after its ticks
#

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
source "$SCRIPT_DIR/test-helpers.sh"

HOOK="${GOAL_MONITOR_HOOK:-$PROJECT_ROOT/hooks/goal-monitor-spawn.sh}"

setup_test_dir

SID="7e57beef-0000-4000-8000-000000000001"
MON="mon-${SID:0:8}"
STATE_DIR="$TEST_DIR/claude-goal-monitor"
MARKER="$STATE_DIR/$MON.native"
TRANSCRIPT="$TEST_DIR/transcript.jsonl"
mkdir -p "$STATE_DIR" "$TEST_DIR/tmux"

# hook EVENT [JQ-ARGS…] — run the hook on a payload for EVENT; extra fields come
# from jq --arg pairs named prompt / notification_type. Prints what it would do.
# PROJ, when set, is the session's CLAUDE_PROJECT_DIR (unset otherwise).
# REVIEW_HOSTS, when set (even empty), stands in for GOAL_MONITOR_CODEX_REVIEW_HOSTS;
# FLEET, when set, for HUMANIZE_FLEET_CONFIG. Unset, the hook reads no fleet config.
hook() {
  local event="$1"; shift
  jq -n --arg ev "$event" --arg sid "$SID" --arg tp "$TRANSCRIPT" --arg cwd "$TEST_DIR" "$@" \
    '{hook_event_name: $ev, session_id: $sid, transcript_path: $tp, cwd: $cwd}
     + ($ARGS.named | del(.ev, .sid, .tp, .cwd))' \
  | env -u TMUX -u TMUX_PANE -u CLAUDE_GOAL_MONITOR \
      -u GOAL_MONITOR_CODEX_REVIEW_HOSTS -u CLAUDE_PROJECT_DIR \
      ${PROJ+"CLAUDE_PROJECT_DIR=$PROJ"} \
      TMPDIR="$TEST_DIR" TMUX_TMPDIR="$TEST_DIR/tmux" GOAL_MONITOR_DRYRUN=1 \
      ${REVIEW_HOSTS+"GOAL_MONITOR_CODEX_REVIEW_HOSTS=$REVIEW_HOSTS"} \
      HUMANIZE_FLEET_CONFIG="${FLEET-$TEST_DIR/no-fleet.yaml}" \
      GOAL_MONITOR_CLAUDE_BIN=/bin/true GOAL_MONITOR_CODEX_BIN=/bin/true \
      "$HOOK" 2>&1
}

# transcript ENTRY… — write the transcript as these goal_status entries (JSON
# objects for .attachment), in order. `-` writes an unrelated row instead.
transcript() {
  : > "$TRANSCRIPT"
  local e
  for e in "$@"; do
    if [ "$e" = "-" ]; then
      echo '{"type":"user","message":{"role":"user","content":"hello"}}' >> "$TRANSCRIPT"
    else
      jq -nc --argjson a "$e" '{type: "attachment", attachment: ({type: "goal_status"} + $a)}' >> "$TRANSCRIPT"
    fi
  done
}

SET='{"met":false,"sentinel":true,"condition":"ship it"}'
UNMET='{"met":false,"condition":"ship it","reason":"not yet"}'
MET='{"met":true,"condition":"ship it","reason":"done"}'
CLEARED='{"met":true,"sentinel":true,"condition":"ship it"}'
FAILED='{"met":false,"failed":true,"condition":"ship it","reason":"cannot"}'

# expect NAME OUTPUT PATTERN — PASS when OUTPUT matches the grep -E PATTERN
# ("" means the hook must say nothing at all).
expect() {
  if [ -z "$3" ]; then
    if [ -z "$2" ]; then pass "$1"; else fail "$1" "no output" "$2"; fi
  elif printf '%s' "$2" | grep -Eq -- "$3"; then
    pass "$1"
  else
    fail "$1" "$3" "$(printf '%s' "$2" | head -3)"
  fi
}

reset() { rm -f "$MARKER"; transcript; }

echo "== goal … prompts"
reset
expect "typed goal spawns" "$(hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')" "DRYRUN tmux session=$MON kind=goal "

out="$(hook UserPromptSubmit --arg prompt $'\n\n<pasted_content id="84f8">\ngoal  ## 一、先拆误差\n- 第 1 步\n</pasted_content id="84f8">')"
expect "pasted goal spawns" "$out" "kind=goal "
expect "pasted goal reaches the overseer without its tags" "$out" "^goal  ## 一、先拆误差"
if printf '%s' "$out" | grep -q pasted_content; then fail "no paste tags in the overseer prompt"; else pass "no paste tags in the overseer prompt"; fi

expect "goal done tears down" "$(hook UserPromptSubmit --arg prompt 'goal done')" "would kill tmux session '$MON' \(asked via 'goal done'\)"
expect "goal stop <more> is a new goal" "$(hook UserPromptSubmit --arg prompt 'goal stop the nightly trainer')" "kind=goal "
expect "an ordinary prompt does nothing" "$(hook UserPromptSubmit --arg prompt 'goals for today?')" ""

echo "== /goal … prompts"
reset
out="$(hook UserPromptSubmit --arg prompt '/goal all three evals land in docs/results.md')"
expect "/goal <condition> spawns as a /goal" "$out" "kind=/goal "
expect "the overseer is told the condition" "$out" "^all three evals land in docs/results.md$"
expect "bare /goal does nothing" "$(hook UserPromptSubmit --arg prompt '/goal')" ""
expect "/goal clear without a /goal overseer does nothing" "$(hook UserPromptSubmit --arg prompt '/goal clear')" ""
touch "$MARKER"
expect "/goal clear tears the /goal overseer down" "$(hook UserPromptSubmit --arg prompt '/goal Clear')" "would kill .*asked via '/goal Clear'"

echo "== a project that registers its own copy"
reset
proj="$TEST_DIR/proj"
mkdir -p "$proj/.claude/hooks"
cp "$HOOK" "$PROJECT_ROOT/hooks/goal_trigger.py" "$proj/.claude/hooks/"
printf '%s\n' '{"hooks":{"Stop":[{"hooks":[{"type":"command","command":"\"$CLAUDE_PROJECT_DIR/.claude/hooks/goal-monitor-spawn.sh\""}]}]}}' \
  > "$proj/.claude/settings.json"
expect "the plugin's copy steps aside" "$(PROJ=$proj hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')" ""
expect "the project's copy spawns" \
  "$(PROJ=$proj HOOK=$proj/.claude/hooks/goal-monitor-spawn.sh GOAL_MONITOR_SKILL_FILE=$PROJECT_ROOT/skills/monitor-claude-goal/SKILL.md hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')" "kind=goal "
echo '{}' > "$proj/.claude/settings.json"
expect "a copy the project does not register leaves the plugin's in charge" \
  "$(PROJ=$proj hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')" "kind=goal "

echo "== an overseer that cannot start"
reset
expect "the goal prompt tells the model" \
  "$(GOAL_MONITOR_CADENCE=soon hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')" "overseer did NOT start: GOAL_MONITOR_CADENCE=soon"
transcript "$SET"
out="$(GOAL_MONITOR_CADENCE=soon hook Stop || true)"
expect "a later retry stays a hook error" "$out" "^\[goal-monitor\] GOAL_MONITOR_CADENCE=soon"
if printf '%s' "$out" | grep -q "did NOT start"; then fail "  without telling the model again"; else pass "  without telling the model again"; fi
reset

echo "== the CLI's \"Goal set: …\" note (a /goal typed while busy)"
reset
transcript "$SET"
expect "Goal set: <the set condition> spawns as a /goal" "$(hook UserPromptSubmit --arg prompt 'Goal set: ship it')" "kind=/goal "
transcript
expect "Goal set: with no /goal in the transcript is a goal … prompt" "$(hook UserPromptSubmit --arg prompt 'Goal set: ship it')" "kind=goal "

echo "== the /goal's state"
reset
transcript - "$SET"
expect "Stop with a /goal set spawns" "$(hook Stop)" "kind=/goal "
transcript "$SET" "$UNMET"
expect "a check that fails keeps it set" "$(hook Stop)" "kind=/goal "
transcript "$SET" '-'
echo '{"type":"user","message":{"content":[{"type":"tool_result","content":"\"goal_status\" met true"}]}}' >> "$TRANSCRIPT"
expect "a row that only mentions goal_status is not an entry" "$(hook Stop)" "kind=/goal "
expect "SessionStart (a resumed /goal) spawns" "$(hook SessionStart)" "kind=/goal "

transcript "$SET" "$MET"
expect "met, overseer not the /goal's: left alone" "$(hook Notification --arg notification_type idle_prompt)" ""
touch "$MARKER"
expect "met, at the idle notification: torn down" "$(hook Notification --arg notification_type idle_prompt)" "would kill .*\(/goal met\)"
expect "other notifications don't read the state" "$(hook Notification --arg notification_type permission_prompt)" ""
transcript "$SET" "$CLEARED"
expect "cleared: torn down" "$(hook Stop)" "\(/goal cleared\)"
transcript "$SET" "$FAILED"
expect "judged impossible: torn down" "$(hook Stop)" "\(/goal judged impossible\)"
transcript -
expect "spawned on /goal text the CLI never set: torn down" "$(hook Stop)" "\(/goal never took\)"
rm -f "$MARKER"
expect "no /goal and no /goal overseer: nothing" "$(hook Stop)" ""

echo "== the overseer"
reset
out="$(hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')"
expect "Codex is the default overseer" "$out" "kind=goal overseer=codex "
expect "it runs gpt-6-astra at high effort" "$out" "^opts=\('-m' 'gpt-6-astra' '-c' 'model_reasoning_effort=high' "
expect "no trust, update or cheaper-model prompt takes its keys" "$out" \
  "'-c' 'check_for_update_on_startup=false' '-c' 'notice.hide_rate_limit_model_nudge=true' '-c' 'projects=\{\"$TEST_DIR\"=\{trust_level=\"trusted\"\}\}'"
expect "it is pointed at the skill's SKILL.md" "$out" "^Read /.*/skills/monitor-claude-goal/SKILL.md "
expect "its recurrence is the tick driver in window 1" "$out" "goal-monitor-spawn.sh' --drive '$MON' 3600 "
expect "it is told to create none of its own" "$out" "create no recurrence yourself"
expect "each tick it is typed runs unscheduled" "$out" "^Tick from the driver .* --no-schedule, "
expect "its teardown takes the driver with it" "$out" "and the tick driver in window 1 with it"
out="$(GOAL_MONITOR_CODEX_MODEL=gpt-6.1-sol:xhigh GOAL_MONITOR_CADENCE=30m hook UserPromptSubmit --arg prompt 'goal x')"
expect "model, effort and cadence are tunable" "$out" "'-m' 'gpt-6.1-sol' '-c' 'model_reasoning_effort=xhigh'"
expect "the driver ticks at the cadence" "$out" "--drive '$MON' 1800 "
expect "the first check waits one cadence" "$out" "^delay=1800 "
expect "a cadence the driver can't keep is refused" \
  "$(GOAL_MONITOR_CADENCE=1h30m hook UserPromptSubmit --arg prompt 'goal x')" "wants Ns, Nm or Nh"
expect "a session runs 6 ticks by default" "$out" "^GOAL_MONITOR_SESSION_TICKS=6 .* bash '"
expect "  tunable" "$(GOAL_MONITOR_SESSION_TICKS=4 hook UserPromptSubmit --arg prompt 'goal x')" \
  "^GOAL_MONITOR_SESSION_TICKS=4 .* bash '.*' --drive '$MON' 3600 "
expect "  a count that is no number is refused" \
  "$(GOAL_MONITOR_SESSION_TICKS=six hook UserPromptSubmit --arg prompt 'goal x')" "want a number of ticks"
expect "an unknown overseer is refused" \
  "$(GOAL_MONITOR_OVERSEER=gemini hook UserPromptSubmit --arg prompt 'goal x')" "want codex or claude"

out="$(GOAL_MONITOR_OVERSEER=claude hook UserPromptSubmit --arg prompt 'goal 跑一下 plan')"
expect "GOAL_MONITOR_OVERSEER=claude brings Claude Code back" "$out" "^bin='/bin/true'$"
expect "  with its own arguments" "$out" "^opts=\('--permission-mode' 'bypassPermissions'\)$"
expect "a Claude overseer invokes the skill" "$out" "^Invoke the monitor-claude-goal skill \(Skill tool"
expect "a Claude overseer schedules its own cron" "$out" "self-schedule the recurring cron per §6"
if printf '%s' "$out" | grep -q -- '--drive'; then fail "a Claude overseer gets no tick driver"; else pass "a Claude overseer gets no tick driver"; fi

HOST="$(hostname -s)"
expect "on a review host a Claude overseer takes the Codex review leg" \
  "$(REVIEW_HOSTS="$HOST" GOAL_MONITOR_OVERSEER=claude hook UserPromptSubmit --arg prompt 'goal x')" \
  "--codex-review gpt-6.1-sol:high"
if REVIEW_HOSTS="$HOST" hook UserPromptSubmit --arg prompt 'goal x' | grep -q -- '--codex-review'; then
  fail "a Codex overseer never takes the review leg"
else
  pass "a Codex overseer never takes the review leg"
fi
printf 'goal_monitor:\n  codex_review_hosts: ["%s"]\n' "$HOST" > "$TEST_DIR/fleet.yaml"
expect "with no override the fleet config names the review hosts" \
  "$(FLEET="$TEST_DIR/fleet.yaml" GOAL_MONITOR_OVERSEER=claude hook UserPromptSubmit --arg prompt 'goal x')" \
  "--codex-review gpt-6.1-sol:high"
if FLEET="$TEST_DIR/fleet.yaml" REVIEW_HOSTS="" GOAL_MONITOR_OVERSEER=claude hook UserPromptSubmit --arg prompt 'goal x' \
  | grep -q -- '--codex-review'; then
  fail "an empty override turns the review leg off over the fleet config"
else
  pass "an empty override turns the review leg off over the fleet config"
fi
if GOAL_MONITOR_OVERSEER=claude hook UserPromptSubmit --arg prompt 'goal x' | grep -q -- '--codex-review'; then
  fail "no override and no fleet config: no review leg"
else
  pass "no override and no fleet config: no review leg"
fi

expect "the driver is handed the hosts to move to" \
  "$(GOAL_MONITOR_CODEX_HOSTS="h1 h2" hook UserPromptSubmit --arg prompt 'goal x')" "--drive '$MON' 3600 '[^']*' 'h1 h2'$"
printf 'goal_monitor:\n  codex_hosts: [h3, h4]\n' > "$TEST_DIR/fleet.yaml"
expect "with no override the fleet config names them" \
  "$(FLEET="$TEST_DIR/fleet.yaml" hook UserPromptSubmit --arg prompt 'goal x')" "--drive '$MON' 3600 '[^']*' 'h3 h4'$"
expect "the driver is handed the dispatcher card to tell" \
  "$(hook UserPromptSubmit --arg prompt 'goal x')" \
  "GOAL_MONITOR_TELL='[^']*/todo-dispatch/scripts/dispatch.py' GOAL_MONITOR_TELL_CARD='$(basename "$TEST_DIR")-dispatcher'"

out="$(hook UserPromptSubmit --arg prompt 'goal x')"
expect "a target with no pane is only reported on" "$out" "Never send a key to the target"
expect "  to the repo's dispatcher card" "$out" "dispatch.py' say '$(basename "$TEST_DIR")-dispatcher' '旁观者：…'$"
expect "  and the overseer skips the project's session-start reading" "$out" "skip the rules of its CLAUDE.md or AGENTS.md"

echo "== lifecycle edges"
expect "SessionEnd tears down" "$(hook SessionEnd --arg reason clear)" "would kill .*target session ended: clear"
transcript "$SET"
out="$(printf '{"hook_event_name":"Stop","session_id":"%s","transcript_path":"%s"}' "$SID" "$TRANSCRIPT" \
  | CLAUDE_GOAL_MONITOR=x TMPDIR="$TEST_DIR" GOAL_MONITOR_DRYRUN=1 "$HOOK" 2>&1)"
expect "an overseer's own session never spawns one" "$out" ""

echo "== a Codex goal (goals_1.sqlite, a live process named codex)"
CX="01a2ba9e-ddec-7c92-b7c2-54a24a3fc3f3"
CXMON="mon-01a2ba9e-ddec"
CXHOME="$TEST_DIR/codex-home"
CXPROJ="$TEST_DIR/work/proj"
mkdir -p "$CXHOME/sessions/2026/12/27" "$CXHOME/thread-writer-locks" "$CXPROJ"
CXROLL="$CXHOME/sessions/2026/12/27/rollout-2026-12-27T19-08-23-$CX.jsonl"
jq -nc --arg cwd "$CXPROJ" '{type: "session_meta", payload: {cwd: $cwd}}' > "$CXROLL"
# goal STATUS — the thread's goal row in that state; no STATUS, no row (cleared).
goal() {
  python3 - "$CXHOME/goals_1.sqlite" "$CX" "${1:-}" <<'PY'
import sqlite3, sys
db, thread, status = sys.argv[1:]
con = sqlite3.connect(db)
con.execute("CREATE TABLE IF NOT EXISTS thread_goals (thread_id TEXT, objective TEXT, status TEXT,"
            " tokens_used INTEGER, time_used_seconds INTEGER, created_at_ms INTEGER, updated_at_ms INTEGER)")
con.execute("DELETE FROM thread_goals")
if status:
    con.execute("INSERT INTO thread_goals VALUES (?, 'ship \"it\"\nin two steps', ?, 1, 1, 1, 1)", (thread, status))
con.commit()
PY
}
FAKE="$TEST_DIR/fake"
mkdir -p "$FAKE"
# dispatch.py: keeps what it is asked to say, and the session id it was given.
cat > "$FAKE/dispatch.py" <<'EOF'
import os, sys
with open(os.environ["FAKE_DIR"] + "/told", "a") as f:
    print(*sys.argv[1:], os.environ.get("CLAUDE_CODE_SESSION_ID", "no-session"), sep="|", file=f)
print("sent to h:1")
EOF
# codex_goals [DIR] — one run over the goals under DIR.
codex_goals() {
  env -u CLAUDE_GOAL_MONITOR -u CLAUDE_PROJECT_DIR CODEX_HOME="$CXHOME" \
    GOAL_MONITOR_TELL="$FAKE/dispatch.py" FAKE_DIR="$TEST_DIR" \
    TMPDIR="$TEST_DIR" TMUX_TMPDIR="$TEST_DIR/tmux" GOAL_MONITOR_DRYRUN="${DRY-1}" \
    GOAL_MONITOR_CODEX_REVIEW_HOSTS="$HOST" HUMANIZE_FLEET_CONFIG="${FLEET-$TEST_DIR/no-fleet.yaml}" \
    GOAL_MONITOR_CLAUDE_BIN="${CLAUDE_FAKE-/bin/true}" "$HOOK" --codex-goals "${1:-$TEST_DIR/work}" 2>&1
}
cp "$BASH" "$TEST_DIR/codex"; mkfifo "$TEST_DIR/idle"   # not sleep: the Rust coreutils refuse to run under another name
goal active
expect "no live process holds the thread: nothing" "$(codex_goals)" ""
env -u TMUX -u TMUX_PANE "$TEST_DIR/codex" -c 'read -r -t 300 _ <> "$1"' codex "$TEST_DIR/idle" 9> "$CXHOME/thread-writer-locks/$CX.lock" &
CXPID=$!
trap 'kill "$CXPID" 2>/dev/null || true; rm -rf "$TEST_DIR"' EXIT
sleep 0.3
out="$(codex_goals)"
expect "an active goal gets a Claude overseer" "$out" "session=$CXMON kind=/goal overseer=claude cwd=$CXPROJ "
expect "  told what it watches" "$out" "of a DIFFERENT Codex CLI session"
expect "  pointed at the skill and its Codex page" "$out" "^Read /.*/monitor-claude-goal/SKILL.md .* references/codex-target.md"
expect "  report only, and no Codex review leg" "$out" "^/monitor-claude-goal $CX  --cadence 1h --notify-only$"
expect "  given the objective" "$out" '^ship "it"$'
expect "  and one line per problem to the repo's dispatcher card" "$out" "dispatch.py' say '$(basename "$CXPROJ")-dispatcher' '旁观者：…'$"
expect "  asked for one line on a clean first check, and no question" "$out" "^Run one tick now \(clean: answer with the verdict line only, and ask nothing here"
expect "  with a cron prompt that names the skill file, not a slash command" "$out" "^Run exactly one tick of /.*/monitor-claude-goal/SKILL.md .* --notify-only --no-schedule, "
expect "  that never closes itself" "$out" "^Never close this tmux session yourself"
if printf '%s' "$out" | grep -Eq 'SELF-TEARDOWN|injection'; then
  fail "  and hears nothing of keys or self-teardown"
else
  pass "  and hears nothing of keys or self-teardown"
fi
printf 'dispatch:\n  no_card_hosts: {"%s": "why"}\n' "$(hostname -s | tail -c 3)" > "$TEST_DIR/shut.yaml"
expect "no Claude overseer where the fleet config opens no Claude card" "$(FLEET="$TEST_DIR/shut.yaml" codex_goals)" \
  "^\[goal-monitor\] no overseer for $CX: dispatch.no_card_hosts .* runs unwatched.$"
printf 'dispatch:\n  no_card_hosts: {"no-such-host": "why"}\n' > "$TEST_DIR/shut.yaml"
expect "  another host on that list changes nothing" "$(FLEET="$TEST_DIR/shut.yaml" codex_goals)" "session=$CXMON kind=/goal overseer=claude"
expect "a goal outside the given directories is someone else's" "$(codex_goals "$TEST_DIR/work/pro")" ""
goal usage_limited
expect "a goal that is not active: nothing" "$(codex_goals)" ""
echo "$CX " > "$STATE_DIR/$CXMON.native"
expect "  and its overseer goes" "$(codex_goals)" "would kill tmux session '$CXMON' \(the Codex goal is no longer active"
goal
expect "a cleared goal's overseer goes" "$(codex_goals)" "would kill tmux session '$CXMON'"
touch "$MARKER"
if codex_goals | grep -q "'$MON'"; then fail "a Claude session's overseer is left alone"; else pass "a Claude session's overseer is left alone"; fi
rm -f "$MARKER" "$STATE_DIR/$CXMON.native"
goal active
echo "$CX " > "$STATE_DIR/$CXMON.native"
mv "$CXHOME/goals_1.sqlite" "$CXHOME/kept"; echo "not a database, and longer than its header" > "$CXHOME/goals_1.sqlite"
if codex_goals | grep -q "would kill"; then fail "a database it cannot read tears nothing down"; else pass "a database it cannot read tears nothing down"; fi
mv "$CXHOME/kept" "$CXHOME/goals_1.sqlite"; rm -f "$STATE_DIR/$CXMON.native"

# For real, on this test's own tmux server.
printf '#!/bin/sh\nexec sleep 300\n' > "$TEST_DIR/claude-fake"; chmod +x "$TEST_DIR/claude-fake"
cxtm() { env -u TMUX TMUX_TMPDIR="$TEST_DIR/tmux" tmux "$@" 2>/dev/null; }
expect "it starts" "$(DRY=0 CLAUDE_FAKE="$TEST_DIR/claude-fake" codex_goals)" "overseer \(Claude Code\) started in tmux session '$CXMON'"
expect "  and leaves word of its thread" "$(cat "$STATE_DIR/$CXMON.native")" "^$CX "
expect "a second run changes nothing" "$(DRY=0 CLAUDE_FAKE="$TEST_DIR/claude-fake" codex_goals)" ""
goal complete
expect "a complete goal closes it" "$(DRY=0 codex_goals)" "overseer '$CXMON' stopped"
if cxtm has-session -t "=$CXMON"; then fail "  its tmux session is gone"; else pass "  its tmux session is gone"; fi

# An overseer that stands at its own usage limit. This claude registers as the CLI does; its
# transcript is $OVER.
CLHOME="$TEST_DIR/claude-home"
OVER="$CLHOME/projects/-work/over.jsonl"
mkdir -p "$CLHOME/sessions" "$CLHOME/projects/-work"
cat > "$TEST_DIR/claude-quota" <<EOF
#!/bin/sh
echo "{\"pid\": \$\$, \"sessionId\": \"over\"}" > "$CLHOME/sessions/\$\$.json"
exec env CLAUDE_CONFIG_DIR="$CLHOME" sleep 300
EOF
chmod +x "$TEST_DIR/claude-quota"
LIMIT="You've hit your weekly limit · resets 9pm (America/Los_Angeles)"
# said DATE TEXT [FIELDS] — the overseer's last turn: TEXT at DATE, with these further fields.
said() {
  jq -nc --arg at "$(date -u -d "$1" +%FT%T.000Z)" --arg text "$2" --argjson more "${3:-{\}}" \
    '{type: "assistant", timestamp: $at, message: {content: [{type: "text", text: $text}]}} + $more' >> "$OVER"
  echo '{"type":"system","subtype":"informational","content":"Usage limit reached · set to continue automatically at 9pm"}' >> "$OVER"
}
quota_goals() { TZ=America/Los_Angeles DRY=0 GOAL_MONITOR_CADENCE="${1:-1s}" CLAUDE_FAKE="$TEST_DIR/claude-quota" codex_goals; }
up() { for _ in $(seq 30); do ls "$CLHOME/sessions" | grep -q . && break; sleep 0.5; done; sleep 0.5; }
ERROR='{"isApiErrorMessage": true, "error": "rate_limit"}'
goal active
quota_goals > /dev/null; up
said now "The target stopped: $LIMIT"
expect "an overseer that quotes a usage limit is left alone" "$(quota_goals)" ""
said now "$LIMIT" "$ERROR"
expect "one that stands at its own is reported" "$(quota_goals)" "overseer '$CXMON' is at its own usage limit until 20.* 21:00 .*unwatched"
expect "  to the repo's dispatcher card" "$(cat "$TEST_DIR/told" 2>/dev/null)" \
  "^say\|$(basename "$CXPROJ")-dispatcher\|旁观者：会话 $CX（$HOST，$CXPROJ）的 goal 现在没人看：旁观者撞了 Claude 限额，20.* 21:00 .*恢复.*\|no-session$"
expect "  and in spawn.log" "$(tail -n 1 "$STATE_DIR/spawn.log")" "$CX"$'\t'"unwatched: Claude usage limit until 20"
expect "  once" "$(quota_goals; wc -l < "$TEST_DIR/told")" "^1$"
if cxtm has-session -t "=$CXMON"; then pass "  and stays for the reset"; else fail "  and stays for the reset"; fi
said now "back at work"
expect "one that went on at the reset is left alone" "$(quota_goals)" ""
said "2 days ago" "$LIMIT" "$ERROR"
expect "one still at its limit after the reset is closed" "$(quota_goals)" "overseer '$CXMON' stopped \(its usage limit reset"
if cxtm has-session -t "=$CXMON"; then fail "  its tmux session is gone"; else pass "  its tmux session is gone"; fi
rm -f "$CLHOME/sessions/"*; : > "$OVER"
expect "  the next run starts one that checks at once" "$(quota_goals 1h)" "started in tmux session '$CXMON' .*first check now, then every 1h"
up
expect "  without the wait" "$(ls "$CLHOME/sessions" | wc -l)" "^1$"
goal complete; quota_goals > /dev/null
goal active
expect "  a later goal of the thread waits as usual" "$(quota_goals 1h)" "first check in 1h, then every 1h"
goal complete; quota_goals > /dev/null
rm -f "$TEST_DIR/told"
goal active; DRY=0 CLAUDE_FAKE="$TEST_DIR/claude-fake" codex_goals > /dev/null
kill "$CXPID"; wait "$CXPID" 2>/dev/null || true
expect "a Codex that exits closes it too" "$(DRY=0 codex_goals)" "overseer '$CXMON' stopped"
cxtm kill-server || true

echo "== a usage limit moves the overseer (a real tmux server; codex and ssh are fakes)"
# ssh [-opts] HOST CMD: runs CMD here, as if on HOST. codex: records the host it ran
# on and its prompt, is out of quota on the hosts in $FAKE_LIMITED and shows the
# sign-in screen on the hosts in $FAKE_NOLOGIN. With
# $FAKE_DIR/turns present it runs a 1 s turn on every line typed into it, and that
# file names the hosts out of quota.
cat > "$FAKE/ssh" <<'EOF'
#!/usr/bin/env bash
while [ "${1#-}" != "$1" ]; do case "$1" in -o) shift 2 ;; *) shift ;; esac; done
FAKE_HOST="$1" exec env -u FLEET_PASSIVE bash -c "$2"   # ssh carries no environment
EOF
cat > "$FAKE/codex" <<'EOF'
#!/usr/bin/env bash
h="${FAKE_HOST:-origin}"
printf '%s\n' "${@: -1}" > "$FAKE_DIR/prompt.$h"
echo launched >> "$FAKE_DIR/launches.$h"
[ -e "$FAKE_DIR/turns" ] && FAKE_LIMITED="$(cat "$FAKE_DIR/turns")"
printf '%s\n' "${FLEET_PASSIVE-unset}" > "$FAKE_DIR/passive.$h"
case " $FAKE_NOLOGIN " in
  *" $h "*) printf '%s\n' "  Welcome to Codex" "> 1. Sign in with ChatGPT" "  2. Sign in with Device Code"; exec sleep 300 ;;
esac
case " $FAKE_LIMITED " in
  *" $h "*) echo "■ You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more credits or try again at Nov 20th, 2026 11:15 AM." ;;
esac
[ -e "$FAKE_DIR/turns" ] || exec sleep 300
# Not a shell loop: the driver takes a pane whose command is a shell for an overseer that exited.
exec python3 -c 'import sys, time
for line in sys.stdin:
    print("working (esc to interrupt)", flush=True); time.sleep(1); print("\033[H\033[2J", end="", flush=True)'
EOF
chmod +x "$FAKE/ssh" "$FAKE/codex"
SOCK="$TEST_DIR/tmux/live.sock"
TMX=(tmux -S "$SOCK" -f /dev/null)
# live SID HOSTS — spawn a real overseer for SID on the test server (2 s cadence) and
# print its tmux session name. TICKS, when set, stands in for GOAL_MONITOR_SESSION_TICKS. tmux gives a new pane the PATH of the client that made
# it, so the fakes go on the hook's.
live() {
  jq -n --arg sid "$1" --arg cwd "$TEST_DIR" \
    '{hook_event_name: "UserPromptSubmit", session_id: $sid, cwd: $cwd, prompt: "goal x"}' \
  | env -u CLAUDE_GOAL_MONITOR HUMANIZE_FLEET_CONFIG="$TEST_DIR/no-fleet.yaml" TMUX="$SOCK,0,0" TMUX_PANE="$TPANE" \
      GOAL_MONITOR_TELL="$FAKE/dispatch.py" \
      TMPDIR="$TEST_DIR" GOAL_MONITOR_CODEX_BIN="$FAKE/codex" GOAL_MONITOR_CADENCE=2s \
      GOAL_MONITOR_CODEX_HOSTS="$2" ${TICKS+"GOAL_MONITOR_SESSION_TICKS=$TICKS"} \
      PATH="$FAKE:$PATH" "$HOOK" >/dev/null 2>&1
  echo "mon-${1:0:8}"
}
# settle LOG PATTERN — wait up to 30 s for the drive log to match.
settle() { for _ in $(seq 30); do grep -Eq "$2" "$1" 2>/dev/null && return 0; sleep 1; done; return 1; }
if command -v tmux >/dev/null 2>&1; then
  ORIGIN="$(hostname -s)"
  env FAKE_DIR="$TEST_DIR" FAKE_LIMITED="origin h1" FAKE_NOLOGIN="h5" "${TMX[@]}" new-session -d -s target "sleep 300"
  TPANE="$("${TMX[@]}" display-message -p -t target '#{pane_id}')"

  m="$(live 7e57bee1-0000-4000-8000-000000000001 "h1 h2 h3")"
  log="$STATE_DIR/$m.drive.log"
  settle "$log" "moved to h2" || true
  sleep 6   # three more polls: h2 has quota, so it must stay there
  expect "out of quota here: moved to the first host" "$(cat "$log")" "usage limit on $ORIGIN: overseer moved to h1$"
  expect "out of quota there too: moved to the next" "$(cat "$log")" "usage limit on h1: overseer moved to h2$"
  if [ -e "$TEST_DIR/told" ]; then fail "nothing goes to the board while a host is left"; else pass "nothing goes to the board while a host is left"; fi
  if grep -q "moved to h3" "$log"; then fail "a host with quota keeps the overseer"; else pass "a host with quota keeps the overseer"; fi
  expect "the moved Codex is told where the target is" "$(cat "$TEST_DIR/prompt.h2" 2>/dev/null)" \
    "ssh -o BatchMode=yes $ORIGIN bash -s <<'EOF'"
  expect "  after the same prompt" "$(cat "$TEST_DIR/prompt.h2" 2>/dev/null)" "^You are the read-only third-party overseer"
  expect "the overseer gets no board card here" "$(cat "$TEST_DIR/passive.origin" 2>/dev/null)" "^1$"
  expect "  nor on the host it moved to" "$(cat "$TEST_DIR/passive.h2" 2>/dev/null)" "^1$"
  expect "the moved overseer is still up in window 0" \
    "$("${TMX[@]}" display-message -p -t "=$m:0.0" '#{pane_current_command}')" "^sleep$"

  m="$(live 7e57bee2-0000-4000-8000-000000000001 "")"
  log="$STATE_DIR/$m.drive.log"
  settle "$log" "no host left" || true
  expect "with no host to move to it stays" "$(cat "$log")" "usage limit on $ORIGIN, no host left to move to"
  settle "$log" "told " || true
  sleep 5   # two more polls: it is said once
  expect "  and tells the repo's dispatcher card that nobody watches the goal" "$(cat "$TEST_DIR/told" 2>/dev/null)" \
    "^say\|$(basename "$TEST_DIR")-dispatcher\|旁观者：会话 7e57bee2（$ORIGIN，$TEST_DIR）的 goal 现在没人看.*\|no-session$"
  expect "  once" "$(wc -l < "$TEST_DIR/told")" "^1$"
  expect "  and logs the answer" "$(cat "$log")" "told $(basename "$TEST_DIR")-dispatcher: sent to h:1$"

  m="$(live 7e57bee6-0000-4000-8000-000000000001 "h5 h6")"
  log="$STATE_DIR/$m.drive.log"
  settle "$log" "moved to h6" || true
  expect "a host with no Codex login is left like one out of quota" "$(cat "$log")" "no Codex login on h5: overseer moved to h6$"

  echo "== a session that ran its ticks is replaced by a fresh one"
  : > "$TEST_DIR/turns"
  rm -f "$TEST_DIR"/launches.*
  m="$(TICKS=2 live 7e57bee3-0000-4000-8000-000000000001 "h2")"
  log="$STATE_DIR/$m.drive.log"
  if [ -e "$TEST_DIR/launches.origin" ]; then fail "no overseer starts before the first cadence is over"; else pass "no overseer starts before the first cadence is over"; fi
  # On a slow runner the pane's shell has printed nothing yet when the hook returns; the line then stays until the first move.
  for _ in $(seq 25); do
    pane="$("${TMX[@]}" capture-pane -p -t "=$m:0.0")" || true
    grep -q "first check at" <<<"$pane" && break
    sleep 0.2
  done
  expect "  and the pane says when it will" "$pane" "^\[goal-monitor\] first check at 20"
  settle "$log" "fresh session" || true
  expect "the first session is typed one tick, two with its opening one" "$(sed '/fresh session/q' "$log")" \
    "tick sent$"
  if [ "$(sed '/fresh session/q' "$log" | grep -c 'tick sent$')" = 1 ]; then pass "  and no more"; else fail "  and no more" "1 tick sent" "$(cat "$log")"; fi
  expect "then the driver starts a fresh one on the same host" "$(cat "$log")" "fresh session after 2 ticks, on $ORIGIN$"
  for _ in $(seq 10); do [ "$(wc -l < "$TEST_DIR/launches.origin" 2>/dev/null)" = 2 ] && break; sleep 0.5; done
  expect "Codex was started a second time, here" "$(wc -l < "$TEST_DIR/launches.origin")" "^2$"
  if [ -e "$TEST_DIR/launches.h2" ]; then fail "  not on a host kept for usage limits"; else pass "  not on a host kept for usage limits"; fi
  expect "the fresh session gets the same prompt" "$(cat "$TEST_DIR/prompt.origin")" "^You are the read-only third-party overseer"
  expect "  and is sent to the last checkpoint" "$(cat "$TEST_DIR/prompt.origin")" \
    "^FRESH SESSION: .* Start from the last checkpoint that tick-state.py returns"
  if grep -q "^MOVED:" "$TEST_DIR/prompt.origin"; then fail "  with no move note"; else pass "  with no move note"; fi
  for _ in $(seq 30); do sed '1,/fresh session/d' "$log" | grep -q 'tick sent$' && break; sleep 1; done
  expect "the fresh session is ticked like the first" "$(sed '1,/fresh session/d' "$log")" "tick sent$"
  expect "  in the same window 0" "$("${TMX[@]}" display-message -p -t "=$m:0.0" '#{pane_current_command}')" "^python3?$"

  echo origin > "$TEST_DIR/turns"
  rm -f "$TEST_DIR"/launches.* "$TEST_DIR"/prompt.*
  m="$(TICKS=2 live 7e57bee5-0000-4000-8000-000000000001 "h2")"
  log="$STATE_DIR/$m.drive.log"
  settle "$log" "fresh session" || true
  expect "a moved overseer gets its fresh session on the host it moved to" "$(cat "$log")" "fresh session after 2 ticks, on h2$"
  for _ in $(seq 10); do [ "$(wc -l < "$TEST_DIR/launches.h2" 2>/dev/null)" = 2 ] && break; sleep 0.5; done
  expect "  where it is still told where the target is" "$(cat "$TEST_DIR/prompt.h2")" "^MOVED: "
  expect "  and to start from the last checkpoint" "$(cat "$TEST_DIR/prompt.h2")" "^FRESH SESSION: "

  : > "$TEST_DIR/turns"
  rm -f "$TEST_DIR"/launches.*
  m="$(TICKS=0 live 7e57bee4-0000-4000-8000-000000000001 "")"
  log="$STATE_DIR/$m.drive.log"
  for _ in $(seq 30); do [ "$(grep -c 'tick sent$' "$log" 2>/dev/null || true)" -ge 3 ] 2>/dev/null && break; sleep 1; done
  expect "GOAL_MONITOR_SESSION_TICKS=0 keeps one session" "$(wc -l < "$TEST_DIR/launches.origin")" "^1$"
  if grep -q "fresh session" "$log"; then fail "  through every tick"; else pass "  through every tick"; fi
  "${TMX[@]}" kill-server 2>/dev/null
else
  skip "tmux not installed"
fi

print_test_summary "goal-monitor-spawn.sh"
[ "$TESTS_FAILED" -eq 0 ]
