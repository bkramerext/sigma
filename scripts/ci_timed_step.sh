#!/usr/bin/env bash
# Time an existing Actions shell script without changing its command, environment,
# exit status, internal traps, or failure semantics.
set -uo pipefail
mode="$1"
label="$2"
script="$3"
started="$(python3 -c 'import time; print(time.time_ns())')"
case "$mode" in
    strict) bash --noprofile --norc -e -o pipefail "$script" ;;
    default) bash -e "$script" ;;
    *) echo "Unknown CI shell mode: $mode" >&2; exit 2 ;;
esac
status=$?
finished="$(python3 -c 'import time; print(time.time_ns())')"
python3 - "$label" "$started" "$finished" "$status" <<'PY'
import json
import os
import sys
from pathlib import Path

label, start, end, status = sys.argv[1:]
duration = round((int(end) - int(start)) / 1_000_000_000, 3)
row = {
    "step": label,
    "started_ns": int(start),
    "finished_ns": int(end),
    "duration_seconds": duration,
    "exit_code": int(status),
}
path = Path(os.environ["RUNNER_TEMP"]) / "sigma-ci-step-timing.jsonl"
with path.open("a", encoding="utf-8") as stream:
    stream.write(json.dumps(row) + "\n")
with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
    stream.write(f"- {label}: {duration:.3f}s (exit {status})\n")
print(f"SIGMA_CI_WORKFLOW_STEP {json.dumps(row)}", flush=True)
PY
report_status=$?
if [[ "$status" != 0 ]]; then
    exit "$status"
fi
exit "$report_status"
