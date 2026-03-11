#!/usr/bin/env bash
set -euo pipefail

if ! command -v pw-dump >/dev/null 2>&1; then
  echo "Missing required command: pw-dump" >&2
  exit 1
fi

python3 - <<'PY'
import json
import subprocess
import sys

try:
    raw = subprocess.check_output(["pw-dump"], text=True)
except subprocess.CalledProcessError as exc:
    sys.stderr.write(exc.output)
    raise SystemExit(exc.returncode)

nodes = json.loads(raw)
matches = []
for item in nodes:
    if item.get("type") != "PipeWire:Interface:Node":
        continue
    info = item.get("info") or {}
    props = info.get("props") or {}
    media_class = props.get("media.class", "")
    if not media_class.startswith("Video/"):
        continue
    matches.append(
        (
            item.get("id"),
            props.get("node.name", ""),
            props.get("node.description", ""),
            media_class,
        )
    )

if not matches:
    print("No PipeWire video nodes found.")
    raise SystemExit(0)

for node_id, node_name, description, media_class in matches:
    label = description or node_name or "(unnamed)"
    print(f"{node_id}\t{media_class}\t{label}")
PY
