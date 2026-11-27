#!/usr/bin/env bash
set -euo pipefail

BIN_DIR="${HOME}/.local/bin"
APP_SUPPORT="${HOME}/Library/Application Support/MacMonitor"

echo "[MacMonitor] Stopping and removing LaunchAgents & Menu Bar..."
if [[ -x "${BIN_DIR}/macmonitor" ]]; then
  "${BIN_DIR}/macmonitor" autostart disable || true
  "${BIN_DIR}/macmonitor" menu --stop || true
  "${BIN_DIR}/macmonitor" stop || true
fi

rm -f "${BIN_DIR}/macmonitor" "${BIN_DIR}/macmon"
rm -rf "${APP_SUPPORT}"

echo "[MacMonitor] Uninstalled MacMonitor service, Menu Bar app, and CLI wrappers."
echo "Note: Config (${HOME}/.config/macmonitor) and logs (${HOME}/Library/Logs/MacMonitor) were preserved."
