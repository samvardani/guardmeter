#!/bin/sh
# Run after each sanitized export, e.g. via a private scheduled CI job.
set -eu
umask 077
root=${3:-workflow-history}
mkdir -p "$root"
run=$(mktemp -d "$root/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
status=0
guardmeter workflow --policy "$1" --records "$2" --out "$run/report.html" > "$run/result.json" || status=$?
if [ ! -s "$run/report.html" ]; then
  echo "Invalid evidence or policy. Hold release." >&2
  exit 2
fi
python - "$root" "$run" <<'PY'
import json,sys
from pathlib import Path
root,run=map(Path,sys.argv[1:])
previous=root/"last-verdict"
before=previous.read_text() if previous.exists() else "first check"
now=json.loads((run/"result.json").read_text())["verdict"]
print(f"Previous {before} | Current {now} | {run}")
(run/"verdict").write_text(now)
(run/"verdict").replace(previous)
PY
exit "$status"
