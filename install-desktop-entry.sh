#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TARGET_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
TARGET_FILE="${TARGET_DIR}/modnet-native-camera.desktop"

mkdir -p "${TARGET_DIR}"
install -m 0644 "${ROOT_DIR}/modnet-native-camera.desktop" "${TARGET_FILE}"

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "${TARGET_DIR}" >/dev/null 2>&1 || true
fi

echo "Installed desktop entry:"
echo "  ${TARGET_FILE}"
