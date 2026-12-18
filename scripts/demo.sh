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
# Set DASHBOARD=1 to follow the agent in the web dashboard as well: it is built and started for you
# from ../capsoryn-web (or CAPSORYN_WEB=/path/to/it), and stopped at the end.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${WORK:-$(mktemp -d)}"
export CAPSORYN_HOME="${CAPSORYN_HOME:-$WORK/machine1}"
SANDBOX="${SANDBOX:-docker}"
NAME="${NAME:-demo}"

step() { printf '\n\033[1;34m== %s\033[0m\n' "$*"; [ -n "${PAUSE:-}" ] && read -r -p "(enter) " _ || true; }
hold() { [ -z "${DASHBOARD:-}" ] || sleep "$1"; }  # leave time to see it in the dashboard
show() { printf '\033[2m$ %s\033[0m\n' "$*"; "$@"; }

# ---------------------------------------------------------------- the dashboard (optional)
WEB="${CAPSORYN_WEB:-$HERE/../capsoryn-web}"
API_PORT="${API_PORT:-7777}"
WEB_PORT="${WEB_PORT:-3000}"
PIDS=()
cleanup() { for p in "${PIDS[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT

wait_for() {  # $1 = url, $2 = pid, $3 = log
  for _ in $(seq 100); do
    curl -fs -o /dev/null "$1" && return 0
    kill -0 "$2" 2>/dev/null || break
    sleep 0.2
  done
  echo "$1 did not start:"; tail -n 20 "$3"; exit 1
}
start_dashboard() {
  [ -f "$WEB/package.json" ] || { echo "no dashboard at $WEB; clone capsoryn-web there or set CAPSORYN_WEB"; exit 1; }
  for port in "$API_PORT" "$WEB_PORT"; do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
      echo "port $port is in use; stop what is using it, or set API_PORT / WEB_PORT"; exit 1
    fi
  done
  echo "(building the dashboard)"
  ( cd "$WEB" && pnpm install --frozen-lockfile && CAPSORYN_API="http://127.0.0.1:$API_PORT" pnpm build ) \
    >"$WORK/web-build.log" 2>&1 || { tail -n 30 "$WORK/web-build.log"; exit 1; }
  capsoryn serve --port "$API_PORT" >"$WORK/api.log" 2>&1 &
  PIDS+=($!)
  wait_for "http://127.0.0.1:$API_PORT/api/meta" $! "$WORK/api.log"
  ( cd "$WEB" && exec node node_modules/next/dist/bin/next start -H 127.0.0.1 -p "$WEB_PORT" ) >"$WORK/web.log" 2>&1 &
  PIDS+=($!)
  wait_for "http://127.0.0.1:$WEB_PORT/" $! "$WORK/web.log"
}

# ---------------------------------------------------------------- scripted models for the dry run
mk_script() {  # $1 = file, $2 = calc body, $3 = "bug" to rewrite calc.py with it after the fork point
  python3 - "$1" "$2" "${3:-}" "${DASHBOARD:+5}" <<'PY'
import json, sys
path, body, bug = sys.argv[1:4]
wait = sys.argv[4] or 2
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
        "command": f"sleep {wait}; python -m unittest -v"}}]},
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

# ---------------------------------------------------------------- before the first step, so nothing stalls later
echo "(preparing machine 2)"
docker build -q -t capsoryn-demo-machine2 -f - "$HERE" >/dev/null 2>"$WORK/build.log" <<'DOCKERFILE' || { cat "$WORK/build.log"; exit 1; }
FROM python:3.12-slim
RUN apt-get update -qq && apt-get install -y -qq git >/dev/null && rm -rf /var/lib/apt/lists/*
COPY . /src
RUN pip install -q --root-user-action=ignore /src
DOCKERFILE
[ -z "${DASHBOARD:-}" ] || start_dashboard

# ---------------------------------------------------------------- 1
step "1. Create a capsule: a coding task with a success check"
show capsoryn new "$NAME" --task "$HERE/examples/add-feature/task.json" --model "$MODEL_A"
if [ -n "${DASHBOARD:-}" ]; then
  printf '\033[1;33mDashboard: http://localhost:%s/c/%s\033[0m\n' "$WEB_PORT" "$NAME"
  [ ! -t 0 ] || read -r -p "(open it beside this terminal, then press Enter) " _
fi

# ---------------------------------------------------------------- 2 + 3
step "2. Run it on model A, and 3. kill -9 it mid-task"
capsoryn run "$NAME" --sandbox "$SANDBOX" &
RUN=$!
until has_cp "$NAME" cp-0004; do sleep 0.2; done
sleep 0.5
[[ "$MODEL_A" != fake:* ]] || hold 3   # scripted steps are instant; let the run be seen first
printf '\033[1;31m$ kill -9 %s\033[0m\n' "$RUN"
kill -9 "$RUN"; wait "$RUN" 2>/dev/null || true
hold 4
show capsoryn checkpoints "$NAME"
show capsoryn resume "$NAME" --sandbox "$SANDBOX" --max-steps 1 || true
hold 3

# ---------------------------------------------------------------- 4
step "4. Switch to model B: same task, same files, same conversation"
show capsoryn switch "$NAME" --model "$MODEL_B"
hold 3

# ---------------------------------------------------------------- 5
step "5. Move it to machine 2 and finish it there"
show capsoryn export "$NAME" -o "$WORK/$NAME.capsule"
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
mkdir -p "$WORK/left"
show mv "$CAPSORYN_HOME/capsules/$NAME" "$WORK/left/"   # the old copy stays out of the way
show capsoryn import "$WORK/$NAME-back.capsule" --as "$NAME"
hold 5

# ---------------------------------------------------------------- 6
step "6. Fork from an earlier checkpoint onto three models, compare, promote the best"
show capsoryn fork "$NAME" --from cp-0003 --models "$FORK_MODELS" --run --sandbox "$SANDBOX" || true
hold 3
show capsoryn compare "$NAME"
BEST=$(capsoryn compare "$NAME" --json | python3 -c "import json,sys; r=json.load(sys.stdin); print(r[0]['name'] if r and r[0]['passed'] else '')")
[ -n "$BEST" ] && show capsoryn promote "$NAME" "$BEST"
hold 3

# ---------------------------------------------------------------- 7
step "7. Verify the record, tamper with it, anchor it on Robinhood Chain"
show capsoryn verify "$NAME"
mkdir -p "$WORK/tampered/capsules"
cp -r "$CAPSORYN_HOME/capsules/$NAME" "$WORK/tampered/capsules/"
python3 - "$WORK/tampered/capsules/$NAME/events.jsonl" <<'PY'
import sys
p = sys.argv[1]
lines = open(p).read().splitlines()
lines[3] = lines[3].replace('"output_tokens":', '"output_tokens":1', 1)   # one changed digit
open(p, "w").write("\n".join(lines) + "\n")
PY
echo '(changed one number in the copy'"'"'s log)'
show env CAPSORYN_HOME="$WORK/tampered" capsoryn verify "$NAME" || true
if [ -n "${KEYSTORE:-}" ]; then
  show capsoryn anchor "$NAME" --network "${NETWORK:-rh-testnet}" --keystore "$KEYSTORE"
  show capsoryn verify "$NAME" --onchain
else
  echo "(set KEYSTORE=... to anchor on ${NETWORK:-rh-testnet} and check the receipt on-chain)"
fi
step "Done. Capsules are in $CAPSORYN_HOME"
if [ -n "${DASHBOARD:-}" ] && [ -t 0 ]; then
  read -r -p "The dashboard is still running at http://localhost:$WEB_PORT. Press Enter to stop it. " _
fi
