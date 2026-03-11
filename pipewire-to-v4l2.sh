#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 5 ]]; then
  echo "Usage: $0 <pipewire-node-id> [device] [width] [height] [fps]" >&2
  exit 1
fi

NODE_ID="$1"
DEVICE="${2:-/dev/video10}"
WIDTH="${3:-1280}"
HEIGHT="${4:-720}"
FPS="${5:-30}"

if ! command -v gst-launch-1.0 >/dev/null 2>&1; then
  echo "Missing required command: gst-launch-1.0" >&2
  exit 1
fi

if [[ ! -e "${DEVICE}" ]]; then
  echo "Target video device does not exist: ${DEVICE}" >&2
  exit 1
fi

echo "Streaming PipeWire node ${NODE_ID} to ${DEVICE} (${WIDTH}x${HEIGHT} @ ${FPS}fps)"
exec gst-launch-1.0 -e \
  pipewiresrc target-object="${NODE_ID}" do-timestamp=true keepalive-time=1000 ! \
  queue max-size-buffers=2 leaky=downstream ! \
  videoconvert ! \
  videoscale ! \
  videorate ! \
  video/x-raw,format=YUY2,width="${WIDTH}",height="${HEIGHT}",framerate="${FPS}/1" ! \
  v4l2sink device="${DEVICE}" sync=false
