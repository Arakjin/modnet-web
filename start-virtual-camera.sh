#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${PORT:-8765}"
VIDEO_NR="${VIDEO_NR:-10}"
WIDTH="${WIDTH:-1280}"
HEIGHT="${HEIGHT:-720}"
FPS="${FPS:-30}"
CARD_LABEL="${CARD_LABEL:-MODNet Virtual Camera}"
EXCLUSIVE_CAPS="${EXCLUSIVE_CAPS:-0}"
PROFILE_DIR="${PROFILE_DIR:-/tmp/modnet-web-chromium-profile}"
LOG_DIR="${LOG_DIR:-${ROOT_DIR}/.logs}"
MODEL_FILE="${MODEL_FILE:-}"
SHOW_CONTROLS="${SHOW_CONTROLS:-0}"
SHOW_STATUS="${SHOW_STATUS:-0}"
MIRROR="${MIRROR:-0}"
MODEL_EP="${MODEL_EP:-auto}"
WINDOW_MODE="${WINDOW_MODE:-kiosk}"
CHROMIUM_FLAGS="${CHROMIUM_FLAGS:---ozone-platform=x11 --enable-features=Vulkan --enable-unsafe-webgpu --enable-webgpu-developer-features --ignore-gpu-blocklist --disable-session-crashed-bubble --disable-infobars --autoplay-policy=no-user-gesture-required}"
URL_BASE="http://127.0.0.1:${PORT}/?autostart=1&capture=1"
DETACH="${DETACH:-0}"
PRINT_ENV="${PRINT_ENV:-0}"

log() {
  if [[ "${PRINT_ENV}" != "1" ]]; then
    echo "$@"
  fi
}

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    echo "Missing required command: $1" >&2
    exit 1
  fi
}

run_privileged() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
    return
  fi
  if command -v sudo >/dev/null 2>&1; then
    sudo "$@"
    return
  fi
  echo "Need root privileges for: $*" >&2
  exit 1
}

cleanup() {
  if [[ -n "${MODEL_LINK_CREATED:-}" && -L "${ROOT_DIR}/modnet.onnx" ]]; then
    rm -f "${ROOT_DIR}/modnet.onnx"
  fi
  if [[ -n "${SERVER_PID:-}" ]]; then
    kill "${SERVER_PID}" >/dev/null 2>&1 || true
  fi
  if [[ -n "${CHROMIUM_PID:-}" ]]; then
    kill "${CHROMIUM_PID}" >/dev/null 2>&1 || true
  fi
}

find_model() {
  local candidate

  if [[ -n "${MODEL_FILE}" ]]; then
    candidate="${MODEL_FILE}"
    [[ "${candidate}" = /* ]] || candidate="${ROOT_DIR}/${candidate}"
    if [[ -f "${candidate}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
    return 1
  fi

  for candidate in \
    "${ROOT_DIR}/modnet.onnx" \
    "${ROOT_DIR}/model.onnx" \
    "${ROOT_DIR}/modnet-webcam-portrait-matting.onnx"
  do
    if [[ -f "${candidate}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done

  return 1
}

require_cmd python3
require_cmd chromium
require_cmd modprobe

mkdir -p "${LOG_DIR}"

if ! MODEL_PATH="$(find_model)"; then
  echo "Model file not found. Looked for modnet.onnx, model.onnx, and modnet-webcam-portrait-matting.onnx in ${ROOT_DIR}" >&2
  exit 1
fi

if [[ "${MODEL_PATH}" != "${ROOT_DIR}/modnet.onnx" ]]; then
  ln -sfn "${MODEL_PATH}" "${ROOT_DIR}/modnet.onnx"
  MODEL_LINK_CREATED=1
fi

URL="${URL_BASE}&controls=${SHOW_CONTROLS}&status=${SHOW_STATUS}&mirror=${MIRROR}&ep=${MODEL_EP}&model=$(basename "${MODEL_PATH}")"

CHROMIUM_WINDOW_ARGS=()
case "${WINDOW_MODE}" in
  kiosk)
    CHROMIUM_WINDOW_ARGS+=(--kiosk "${URL}")
    ;;
  app)
    CHROMIUM_WINDOW_ARGS+=(--app="${URL}" --window-size="${WIDTH},${HEIGHT}")
    ;;
  fullscreen)
    CHROMIUM_WINDOW_ARGS+=(--app="${URL}" --start-fullscreen --window-size="${WIDTH},${HEIGHT}")
    ;;
  *)
    echo "Unsupported WINDOW_MODE: ${WINDOW_MODE}" >&2
    exit 1
    ;;
esac

trap cleanup EXIT INT TERM

log "Preparing /dev/video${VIDEO_NR} with v4l2loopback"
if [[ ! -e "/dev/video${VIDEO_NR}" ]]; then
  run_privileged modprobe v4l2loopback \
    video_nr="${VIDEO_NR}" \
    card_label="${CARD_LABEL}" \
    exclusive_caps="${EXCLUSIVE_CAPS}"
fi

mkdir -p "${PROFILE_DIR}"

log "Starting local server on http://127.0.0.1:${PORT}"
python3 -m http.server "${PORT}" --bind 127.0.0.1 --directory "${ROOT_DIR}" >"${LOG_DIR}/server.log" 2>&1 &
SERVER_PID=$!

log "Starting Chromium MODNet window"
chromium \
  --user-data-dir="${PROFILE_DIR}" \
  "${CHROMIUM_WINDOW_ARGS[@]}" \
  ${CHROMIUM_FLAGS} \
  >"${LOG_DIR}/chromium.log" 2>&1 &
CHROMIUM_PID=$!

if [[ "${PRINT_ENV}" == "1" ]]; then
  cat <<EOF
ROOT_DIR='${ROOT_DIR}'
PORT='${PORT}'
VIDEO_NR='${VIDEO_NR}'
WIDTH='${WIDTH}'
HEIGHT='${HEIGHT}'
FPS='${FPS}'
MODEL_PATH='${MODEL_PATH}'
MODEL_LINK_CREATED='${MODEL_LINK_CREATED:-0}'
SERVER_PID='${SERVER_PID}'
CHROMIUM_PID='${CHROMIUM_PID}'
PROFILE_DIR='${PROFILE_DIR}'
URL='${URL}'
WINDOW_MODE='${WINDOW_MODE}'
EOF
fi

if [[ "${DETACH}" == "1" ]]; then
  trap - EXIT INT TERM
  exit 0
fi

cat <<EOF
Chromium is running.
Model: ${MODEL_PATH}

Next:
1. Grant camera access in the Chromium window if prompted.
2. Create a PipeWire screencast source for that Chromium window using your desktop portal.
3. Find the PipeWire node id for the shared window:

   ${ROOT_DIR}/list-pipewire-video-nodes.sh

4. Run:

   ${ROOT_DIR}/pipewire-to-v4l2.sh <pipewire-node-id> /dev/video${VIDEO_NR} ${WIDTH} ${HEIGHT} ${FPS}

Virtual device target: /dev/video${VIDEO_NR}
EOF

wait "${CHROMIUM_PID}"
