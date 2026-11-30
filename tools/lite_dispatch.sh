#!/usr/bin/env bash
# Lightweight review dispatch for one batch: create A (Gemini 4 Neon/Carbon) and B (GPT 6.1 Sol), wait, collect, archive.
# Override defaults via LITE_LANE_A_PROVIDER (e.g. antigravity/gemini-4-carbon), LITE_LANE_A_MODE, LITE_LANE_A_THINKING (and LITE_LANE_B_*).
# usage: tools/lite_dispatch.sh BATCH            (needs Paseo CLI and PASEO_AGENT_ID)
# LITE_LANE=B dispatches only B (B backfill batches, 2026-11-02; also used to re-dispatch one failed lane after
# moving its /tmp/lite-review/BATCH/*-LANE files aside).
set -euo pipefail
cd "$(dirname "$0")/.."
B=${1:?usage: tools/lite_dispatch.sh BATCH}
[[ $B =~ ^[0-9]{4}$ ]] || { echo "batch must be 4 digits" >&2; exit 1; }
D=.artifacts/i18n/lite-review/batches/$B
[ -f "$D/input.json" ] || D=evidence/lite-review/batches/$B
LN=${LITE_LANE:-A B}
W=${TOME_PASEO_WORKSPACE:-${PASEO_WORKSPACE_ID:?set TOME_PASEO_WORKSPACE or PASEO_WORKSPACE_ID}}
: "${PASEO_AGENT_ID:?set PASEO_AGENT_ID to the orchestrator agent ID}"
S=/tmp/lite-review/$B
[ -f "$D/input.json" ] || { echo "no input for $B" >&2; exit 1; }
for lane in $LN; do
  [[ $lane == A || $lane == B ]] && [ -s "$D/prompt-$lane.txt" ] || {
    echo "invalid lane or missing prompt: $B $lane" >&2; exit 1;
  }
done
mkdir -p "$S"

json_field() {
  python3 -B -c 'import json,sys; value=json.load(sys.stdin)[sys.argv[1]]; print(value if value is not None else "")' "$1"
}

# The CLI resolves PASEO_AGENT_ID on the daemon and otherwise creates a top-level agent.
caller=$(paseo inspect --json "$PASEO_AGENT_ID" | json_field Id)
[ "$caller" = "$PASEO_AGENT_ID" ] || { echo "Paseo caller ID did not resolve exactly" >&2; exit 1; }

create() {
  local lane=$1 provider=$2 mode=$3 thinking=$4 receipt id prompt
  receipt=$S/create-$lane.json
  if [ ! -e "$receipt" ]; then
    [ ! -e "/tmp/lite-review/$B-$lane.json" ] || {
      echo "move the old $B-$lane result aside before a new dispatch" >&2; return 1;
    }
    prompt=$(cat "$D/prompt-$lane.txt")
    # Keep an attempted create on disk even if the CLI loses its reply, so a retry cannot duplicate it.
    (set -o noclobber; paseo run --json --no-wait --title "lite-$B-$lane" \
      --workspace "$W" --provider "$provider" --mode "$mode" --thinking "$thinking" \
      --label role=reviewer --label purpose=lite-review --label "batch=$B" --label "lane=$lane" \
      "$prompt" > "$receipt") || {
        echo "reconcile the Paseo create for $B $lane before retrying" >&2; return 1;
      }
  fi
  id=$(json_field agentId < "$receipt") && [ -n "$id" ] || {
    echo "reconcile the Paseo create for $B $lane before retrying" >&2; return 1;
  }
  printf '%s\n' "$id" > "$S/agent-$lane"
}
LANE_A_PROVIDER=${LITE_LANE_A_PROVIDER:-antigravity/gemini-4-neon}
LANE_A_MODE=${LITE_LANE_A_MODE:-full-access}
LANE_A_THINKING=${LITE_LANE_A_THINKING:-high}
LANE_B_PROVIDER=${LITE_LANE_B_PROVIDER:-codex/gpt-6.1-sol}
LANE_B_MODE=${LITE_LANE_B_MODE:-auto-review}
LANE_B_THINKING=${LITE_LANE_B_THINKING:-medium}
for lane in $LN; do
  [ -s "$S/agent-$lane" ] && continue
  if [ "$lane" = A ]; then
    create A "$LANE_A_PROVIDER" "$LANE_A_MODE" "$LANE_A_THINKING"
  else
    create B "$LANE_B_PROVIDER" "$LANE_B_MODE" "$LANE_B_THINKING"
  fi
done
echo "agents $(for lane in $LN; do printf '%s=%s ' "$lane" "$(cat "$S/agent-$lane")"; done)"
for lane in $LN; do
  id=$(cat "$S/agent-$lane")
  paseo inspect --json "$id" > "$S/status-$lane.json"
  parent=$(json_field ParentAgentId < "$S/status-$lane.json")
  [ "$parent" = "$PASEO_AGENT_ID" ] || { echo "Paseo parent mismatch for $B $lane ($id)" >&2; exit 1; }
  archived=$(json_field ArchivedAt < "$S/status-$lane.json")
  if [ -z "$archived" ]; then
    paseo wait --json --timeout 1h "$id" > "$S/wait-$lane.json"
    st=$(json_field status < "$S/wait-$lane.json")
    echo "$lane $st"
    [ "$st" = idle ] || { echo "check Paseo agent $id before resuming $B $lane" >&2; exit 1; }
  fi
  raw=/tmp/lite-review/$B-$lane.json
  if [ ! -s "$raw" ]; then
    paseo logs --json --filter text --tail 1 "$id" |
      python3 -B -c 'import json,sys; print(next((x["text"] for x in json.load(sys.stdin)["items"] if x["type"] == "assistant_message"), ""))' \
      > "$S/final-$lane.txt"
    raw=$S/final-$lane.txt
  fi
  python3 -B tools/lite_review.py collect "$B" "$lane" "$raw" || { echo "COLLECT-$lane-FAIL" >&2; exit 1; }
  if [ -z "$archived" ]; then
    paseo archive --json "$id" > "$S/archive-$lane.json"
    archived=$(json_field archivedAt < "$S/archive-$lane.json")
    [ -n "$archived" ] || { echo "archive not confirmed for $B $lane ($id)" >&2; exit 1; }
  fi
  echo "$lane archived $archived"
done
echo DISPATCH-DONE
