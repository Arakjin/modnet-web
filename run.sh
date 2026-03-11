#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

eval "$(
  DETACH=1 PRINT_ENV=1 "${ROOT_DIR}/start-virtual-camera.sh"
)"

cleanup() {
  if [[ "${MODEL_LINK_CREATED:-0}" == "1" && -L "${ROOT_DIR}/modnet.onnx" ]]; then
    rm -f "${ROOT_DIR}/modnet.onnx"
  fi
  if [[ -n "${BRIDGE_PID:-}" ]]; then
    kill "${BRIDGE_PID}" >/dev/null 2>&1 || true
  fi
  if [[ -n "${CHROMIUM_PID:-}" ]]; then
    kill "${CHROMIUM_PID}" >/dev/null 2>&1 || true
  fi
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill "${SERVER_PID}" >/dev/null 2>&1 || true
  fi
}

trap cleanup EXIT INT TERM

echo "Chromium ready at ${URL}"
echo "Model: ${MODEL_PATH}"
echo "Capturing Chromium app window directly, then streaming to /dev/video${VIDEO_NR}"

python3 "${ROOT_DIR}/x11-window-to-v4l2.py" "${CHROMIUM_PID}" "modnet" "/dev/video${VIDEO_NR}" "${WIDTH}" "${HEIGHT}" "${FPS}" &
BRIDGE_PID=$!

wait "${BRIDGE_PID}"
