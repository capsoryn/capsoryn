#!/usr/bin/env bash
# The seven-step Capsoryn demo, in one take.
#
#   scripts/demo.sh                      # dry run: scripted models, no keys, about 2 minutes
#   MODEL_A=anthropic/claude-sonnet-5-5 MODEL_B=openai/gpt-5 \
#   FORK_MODELS=anthropic/claude-sonnet-5-5,openai/gpt-5,deepseek/deepseek-chat \
#   KEYSTORE=~/.foundry/keystores/my-anchor-key scripts/demo.sh     # the real thing
#
# Needs docker. Machine 2 is a fresh container with its own filesystem and hostname.
# Set PAUSE=1 to wait for Enter between steps while recording.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${WORK:-$(mktemp -d)}"
export CAPSORYN_HOME="${CAPSORYN_HOME:-$WORK/machine1}"
SANDBOX="${SANDBOX:-docker}"
NAME="${NAME:-demo}"

step() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; [ -n "${PAUSE:-}" ] && read -r -p "(enter) " _ || true; }
show() { printf '\033[2m$ %s\033[0m\n' "$*"; "$@"; }

# ---------------------------------------------------------------- scripted models for the dry run
mk_script() {  # $1 = file, $2 = calc body, $3 = "bug" to rewrite calc.py with it after the fork point
  python3 - "$1" "$2" "${3:-}" <<'PY'
import json, sys
path, body, bug = sys.argv[1], sys.argv[2], sys.argv[3]
test = ("import unittest\n\nfrom calc import add\n\n\nclass TestAdd(unittest.TestCase):\n"
        "    def test_ints(self):\n        self.assertEqual(add(2, 3), 5)\n\n"
        "    def test_negative(self):\n        self.assertEqual(add(-1, 1), 0)\n")
steps = [
    {"text": "Looking at the workspace.", "tool_calls": [{"name": "list_files", "arguments": {}}]},
    {"text": "Writing calc.py.", "tool_calls": [{"name": "write_file", "arguments": {
        "path": "calc.py", "content": f"def add(a, b):\n    return {body}\n"}}]},
    {"text": "Writing the tests.", "tool_calls": [{"name": "write_file", "arguments": {
        "path": "test_calc.py", "content": test}}]},
    {"text": "Running the tests.", "tool_calls": [{"name": "run_command", "arguments": {
        "command": "sleep 2; python -m unittest -v"}}]},
    {"text": "Done.", "tool_calls": [{"name": "finish", "arguments": {"summary": "calc.add with tests"}}]},
]
if bug:  # the step after the fork point also "simplifies" calc.py, wrongly
    steps[2]["tool_calls"].insert(0, {"name": "write_file", "arguments": {
        "path": "calc.py", "content": f"def add(a, b):\n    return {body}\n"}})
json.dump(steps, open(path, "w"))
PY
}
if [ -z "${MODEL_A:-}" ]; then
  echo "(dry run with scripted models; set MODEL_A/MODEL_B/FORK_MODELS for real ones)"
  mkdir -p "$WORK/models"
  for m in a b f1; do mk_script "$WORK/models/$m.json" "a + b"; done
  mk_script "$WORK/models/f2.json" "b + a"
  mk_script "$WORK/models/f3.json" "a - b" bug
  MODEL_A="fake:$WORK/models/a.json"
  MODEL_B="fake:$WORK/models/b.json"
  FORK_MODELS="fake:$WORK/models/f1.json,fake:$WORK/models/f2.json,fake:$WORK/models/f3.json"
fi
FORK_MODELS="${FORK_MODELS:-$MODEL_A,$MODEL_B}"

head_cp() { python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['head'])" \
  "$CAPSORYN_HOME/capsules/$1/manifest.json"; }
has_cp() { [ -f "$CAPSORYN_HOME/capsules/$1/checkpoints/$2.json" ]; }

# ---------------------------------------------------------------- 1
step "1. Create a capsule: a coding task with a success check"
show capsoryn new "$NAME" --task "$HERE/examples/add-feature/task.json" --model "$MODEL_A"

# ---------------------------------------------------------------- 2 + 3
step "2. Run it on model A, and 3. kill -9 it mid-task"
capsoryn run "$NAME" --sandbox "$SANDBOX" &
RUN=$!
until has_cp "$NAME" cp-0004; do sleep 0.2; done
sleep 0.5
printf '\033[1;31m$ kill -9 %s\033[0m\n' "$RUN"
kill -9 "$RUN"; wait "$RUN" 2>/dev/null || true
show capsoryn checkpoints "$NAME"
show capsoryn resume "$NAME" --sandbox "$SANDBOX" --max-steps 1 || true

# ---------------------------------------------------------------- 4
step "4. Switch to model B: same task, same files, same conversation"
show capsoryn switch "$NAME" --model "$MODEL_B"

# ---------------------------------------------------------------- 5
step "5. Move it to machine 2 and finish it there"
show capsoryn export "$NAME" -o "$WORK/$NAME.capsule"
docker build -q -t capsoryn-demo-machine2 -f - "$HERE" >/dev/null 2>"$WORK/build.log" <<'DOCKERFILE' || { cat "$WORK/build.log"; exit 1; }
FROM python:3.12-slim
RUN apt-get update -qq && apt-get install -y -qq git >/dev/null && rm -rf /var/lib/apt/lists/*
COPY . /src
RUN pip install -q --root-user-action=ignore /src
DOCKERFILE
KEYS=()
for v in ANTHROPIC_API_KEY OPENAI_API_KEY GEMINI_API_KEY DEEPSEEK_API_KEY; do
  [ -n "${!v:-}" ] && KEYS+=(-e "$v")
done
MODEL_B_IN=$MODEL_B
docker run --rm --hostname machine-two "${KEYS[@]}" -v "$WORK:/xfer" -v "$WORK/models:$WORK/models:ro" \
  capsoryn-demo-machine2 sh -ec "
  export CAPSORYN_HOME=/tmp/machine2
  echo '\$ hostname'; hostname
  capsoryn import /xfer/$NAME.capsule
  capsoryn resume $NAME --sandbox unsafe-local   # the container is machine 2's sandbox
  capsoryn export $NAME -o /xfer/$NAME-back.capsule && chmod 644 /xfer/$NAME-back.capsule
" 2>&1 | grep -v 'unsafe-local runs'
show capsoryn import "$WORK/$NAME-back.capsule" --as "$NAME-back"
NAME="$NAME-back"

# ---------------------------------------------------------------- 6
step "6. Fork from an earlier checkpoint onto three models, compare, promote the best"
show capsoryn fork "$NAME" --from cp-0003 --models "$FORK_MODELS" --run --sandbox "$SANDBOX" || true
show capsoryn compare "$NAME"
BEST=$(capsoryn compare "$NAME" --json | python3 -c "import json,sys; r=json.load(sys.stdin); print(r[0]['name'] if r and r[0]['passed'] else '')")
[ -n "$BEST" ] && show capsoryn promote "$NAME" "$BEST"

# ---------------------------------------------------------------- 7
step "7. Verify the record, tamper with it, anchor it on Robinhood Chain"
show capsoryn verify "$NAME"
cp -r "$CAPSORYN_HOME/capsules/$NAME" "$CAPSORYN_HOME/capsules/$NAME-tampered"
python3 - "$CAPSORYN_HOME/capsules/$NAME-tampered/events.jsonl" <<'PY'
import sys
p = sys.argv[1]
lines = open(p).read().splitlines()
lines[3] = lines[3].replace('"output_tokens":', '"output_tokens":1', 1)   # one changed digit
open(p, "w").write("\n".join(lines) + "\n")
PY
echo '(changed one number in the copy'"'"'s log)'
show capsoryn verify "$NAME-tampered" || true
if [ -n "${KEYSTORE:-}" ]; then
  show capsoryn anchor "$NAME" --network "${NETWORK:-rh-testnet}" --keystore "$KEYSTORE"
  show capsoryn verify "$NAME" --onchain
else
  echo "(set KEYSTORE=... to anchor on ${NETWORK:-rh-testnet} and check the receipt on-chain)"
fi
step "Done. Capsules are in $CAPSORYN_HOME"
