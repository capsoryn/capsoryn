#!/usr/bin/env bash
# Move a half-finished capsule to a second machine (a fresh container with its own
# filesystem and hostname), finish it there, bring it back and verify everything.
# Needs: docker, and capsoryn installed in the current environment.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
export CAPSORYN_HOME="$WORK/machine1"

echo "== machine 1: start the task, stop after 2 steps"
capsoryn new mover --task "$HERE/examples/add-feature/task.json" \
  --script "$HERE/examples/add-feature/fake-script.json" >/dev/null
capsoryn run mover --max-steps 2 -q || true
capsoryn checkpoints mover
capsoryn export mover -o "$WORK/mover.capsule"

echo "== machine 2: import, resume, finish, export"
docker run --rm --hostname machine-two -v "$HERE:/src:ro" -v "$WORK:/xfer" python:3.12-slim sh -ec '
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq >/dev/null && apt-get install -y -qq git >/dev/null 2>&1
  pip install -q /src >/dev/null 2>&1
  export CAPSORYN_HOME=/tmp/machine2
  capsoryn import /xfer/mover.capsule
  capsoryn resume mover --sandbox unsafe-local -q
  capsoryn verify mover
  capsoryn export mover -o /xfer/back.capsule
  chmod 644 /xfer/back.capsule
'

echo "== machine 1: bring it back and check"
capsoryn import "$WORK/back.capsule" --as mover-back
capsoryn validate mover-back
capsoryn verify mover-back
python3 - "$CAPSORYN_HOME/capsules/mover-back" <<'PY'
import json, sys, pathlib
root = pathlib.Path(sys.argv[1])
ev = [json.loads(l) for l in (root / "events.jsonl").read_text().splitlines()]
mig = [e["data"] for e in ev if e["type"] == "migrate"]
acc = [e["data"] for e in ev if e["type"] == "acceptance"]
print("migrations:", [(m["from_host"], m["to_host"]) for m in mig])
assert len(mig) == 2 and mig[0]["to_host"] != mig[0]["from_host"], "expected two hops between hosts"
assert acc and acc[-1]["passed"], "task should be completed on machine 2"
print("status:", json.loads((root / "manifest.json").read_text())["status"], "| acceptance passed")
PY
echo "== migration demo OK"
