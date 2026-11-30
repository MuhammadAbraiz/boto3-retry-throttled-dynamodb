#!/usr/bin/env bash
# One full run: create the stack, run the cases, delete the stack, check for leftovers.
# Usage: TARGET=emulator|aws OWNER_TAG=you scripts/run.sh RUN_NAME ROTATE
#   emulator: also set EMULATOR_ENV (file that sets EMU_HOME, EMU_BIN, EMU_FILES and AWS_*)
#   aws:      also set CONFIRM_REAL_AWS=yes and EXPECTED_ACCOUNT_ID, plus credentials
set -uo pipefail
cd "$(dirname "$0")/.."
run="${1:?run name}"; rotate="${2:?case order, 0-3}"
: "${OWNER_TAG:?set OWNER_TAG}"
raw="$PWD/results/raw/$run"
[ -e "$raw" ] && { echo "$raw exists; raw results are never overwritten"; exit 2; }
export PYTHONDONTWRITEBYTECODE=1
PY=.venv/bin/python
RUN_ID=$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n'); export RUN_ID
pid=""; created=no
cleanup() {
  trap - EXIT INT TERM
  down=0; left=0
  if [ "$created" = yes ]; then
    $PY -m lab.stack down >"$raw/stack-down.txt" 2>&1; down=$?
    $PY -m lab.stack leftovers >"$raw/leftovers.txt" 2>&1; left=$?
    cat "$raw/stack-down.txt" "$raw/leftovers.txt"
  fi
  [ -n "$pid" ] && { kill "$pid"; wait "$pid"; } 2>/dev/null
  echo "experiment=${code:-99} stack_down=$down leftovers=$left" | tee "$raw/exit-codes.txt"
  [ "${code:-99}$down$left" = 000 ]; exit $?
}
if [ "${TARGET:-}" = emulator ]; then
  source "${EMULATOR_ENV:?set EMULATOR_ENV}"
  ss -ltn | grep -q "127.0.0.1:$EMU_PORT " && { echo "port in use"; exit 2; }
  mkdir -p "$raw"
  HOME="$EMU_HOME" EMULATOR_TELEMETRY=off "$EMU_BIN" >"$raw/emulator.log" 2>&1 & pid=$!
  for _ in $(seq 60); do
    [ -f "$EMU_FILES/ca.pem" ] && curl -sf --cacert "$EMU_FILES/ca.pem" "$AWS_ENDPOINT_URL/__admin/health" >/dev/null && break
    sleep 1
  done
  export AWS_CA_BUNDLE="$EMU_FILES/ca.pem"
else
  mkdir -p "$raw"
fi
trap cleanup EXIT; trap 'exit 130' INT TERM
{ $PY --version; $PY -m pip freeze | grep -E '^(boto3|botocore)=='; } >"$raw/versions.txt"
find lab scripts infra tests -type f -not -path '*__pycache__*' | sort | xargs sha256sum >"$raw/code-hashes.txt"
echo "$RUN_ID" >"$raw/run-id.txt"
env | grep -E '^AWS_(RETRY_MODE|MAX_ATTEMPTS)=' >"$raw/retry-env.txt" || echo "no retry settings in the environment" >"$raw/retry-env.txt"
$PY -m lab.stack leftovers >"$raw/leftovers-before.txt" 2>&1 || { cat "$raw/leftovers-before.txt"; echo "pre-check failed"; exit 1; }
created=yes
$PY -m lab.stack up 2>&1 | tee "$raw/stack-up.txt"
[ "${PIPESTATUS[0]}" = 0 ] || exit 1
date -u +%FT%TZ >"$raw/started.txt"
$PY -m lab.experiment "$raw/cases.jsonl" "$rotate" 2>&1 | tee "$raw/output.txt"; code=${PIPESTATUS[0]}
date -u +%FT%TZ >"$raw/finished.txt"
exit "$code"
