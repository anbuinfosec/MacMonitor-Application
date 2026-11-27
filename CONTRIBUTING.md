# Contributing to MacMonitor macOS Agent

1. Run the Python unit test suite before submitting changes:
   ```bash
   make test
   ```
2. Build both native Swift helpers (`macmonitor-ble-helper` and `macmonitor-menubar`) and verify zero warnings:
   ```bash
   make build
   ```
3. Verify PyPI distribution packaging:
   ```bash
   make pypi
   ```
4. Never collect or transmit command-line arguments (`argv`), environment variables, or personal file paths in `processes.py`.
