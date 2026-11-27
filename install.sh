#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_SUPPORT="${HOME}/Library/Application Support/MacMonitor"
APP_BIN="${APP_SUPPORT}/bin"
LOG_DIR="${HOME}/Library/Logs/MacMonitor"
CFG_DIR="${HOME}/.config/macmonitor"
BIN_DIR="${HOME}/.local/bin"

echo "[MacMonitor] Installing MacMonitor v1.0.0..."
mkdir -p "${APP_BIN}" "${LOG_DIR}" "${CFG_DIR}" "${BIN_DIR}"

if ! command -v swiftc >/dev/null 2>&1; then
  echo "Error: swiftc is required (run: xcode-select --install)" >&2
  exit 1
fi

echo "[MacMonitor] Compiling native CoreBluetooth helper & macOS Menu Bar app..."
mkdir -p "${SCRIPT_DIR}/bin"
swiftc -O -framework CoreBluetooth -framework Foundation \
  "${SCRIPT_DIR}/macmonitor/native/MacMonitorBLEHelper.swift" \
  -o "${SCRIPT_DIR}/bin/macmonitor-ble-helper"

swiftc -O -framework AppKit -framework Foundation \
  "${SCRIPT_DIR}/macmonitor/native/MacMonitorMenuBar.swift" \
  -o "${SCRIPT_DIR}/bin/macmonitor-menubar"

cp "${SCRIPT_DIR}/bin/macmonitor-ble-helper" "${APP_BIN}/macmonitor-ble-helper"
cp "${SCRIPT_DIR}/bin/macmonitor-menubar" "${APP_BIN}/macmonitor-menubar"
chmod +x "${APP_BIN}/macmonitor-ble-helper" "${APP_BIN}/macmonitor-menubar"

PYTHON_BIN="${PYTHON_BIN:-$(command -v python3.14 || command -v python3)}"
echo "[MacMonitor] Using Python: ${PYTHON_BIN}"

if [[ ! -f "${CFG_DIR}/config.toml" ]]; then
  cp "${SCRIPT_DIR}/config.example.toml" "${CFG_DIR}/config.toml"
  echo "[MacMonitor] Created default config at ${CFG_DIR}/config.toml"
fi

for cli_name in macmonitor macmon; do
  cat > "${BIN_DIR}/${cli_name}" <<EOF
#!/usr/bin/env bash
export PYTHONPATH="${SCRIPT_DIR}\${PYTHONPATH:+:\$PYTHONPATH}"
exec "${PYTHON_BIN}" -m macmonitor.main "\$@"
EOF
  chmod +x "${BIN_DIR}/${cli_name}"
done

echo "[MacMonitor] Ensuring pairing key in macOS Keychain..."
"${BIN_DIR}/macmonitor" pair-init >/dev/null

echo "[MacMonitor] Enabling auto-start on login (LaunchAgent + Menu Bar)..."
"${BIN_DIR}/macmonitor" stop >/dev/null 2>&1 || true
"${BIN_DIR}/macmonitor" autostart enable

echo "[MacMonitor] Installation complete! Service & Menu Bar are active and set to auto-start on login."
