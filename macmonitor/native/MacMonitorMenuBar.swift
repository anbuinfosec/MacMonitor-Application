import AppKit
import Foundation

// MacMonitor v1.0.0 — Native macOS Status Bar Menu Application
// Zero third-party dependencies; communicates with macmonitor agent & status.json.

final class MenuBarController: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private let menu = NSMenu()

    private var statusFile = ""
    private var logFile = ""
    private var configFile = ""
    private var pythonBin = "/opt/homebrew/bin/python3"
    private var pythonPath = ""
    private var cliBin = ""

    private var showCpuInBar = true
    private var timer: Timer?

    // Dynamic menu items
    private let headerItem = NSMenuItem(title: "MacMonitor v1.0.0", action: nil, keyEquivalent: "")
    private let bleItem = NSMenuItem(title: "BLE: Checking...", action: nil, keyEquivalent: "")
    private let cpuGpuItem = NSMenuItem(title: "CPU: --   •   GPU: --", action: nil, keyEquivalent: "")
    private let ramItem = NSMenuItem(title: "RAM: --", action: nil, keyEquivalent: "")
    private let batTempItem = NSMenuItem(title: "Battery: --   •   Temp: --", action: nil, keyEquivalent: "")
    private let netVpnItem = NSMenuItem(title: "Net: --   •   VPN: --", action: nil, keyEquivalent: "")

    private let toggleAgentItem = NSMenuItem(title: "Restart Background Agent", action: #selector(restartAgent), keyEquivalent: "r")
    private let stopAgentItem = NSMenuItem(title: "Stop Background Agent", action: #selector(stopAgent), keyEquivalent: "")
    private let autostartItem = NSMenuItem(title: "Start Automatically at Login", action: #selector(toggleAutostart), keyEquivalent: "")
    private let showCpuItem = NSMenuItem(title: "Show Live CPU % in Menu Bar", action: #selector(toggleShowCpu), keyEquivalent: "")

    func configureFromArgs() {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        statusFile = "\(home)/Library/Application Support/MacMonitor/status.json"
        logFile = "\(home)/Library/Logs/MacMonitor/macmonitor.log"
        configFile = "\(home)/.config/macmonitor/config.toml"

        let args = CommandLine.arguments
        func argVal(_ flag: String) -> String? {
            guard let idx = args.firstIndex(of: flag), idx + 1 < args.count else { return nil }
            return args[idx + 1]
        }
        if let v = argVal("--status-file") { statusFile = v }
        if let v = argVal("--log-file") { logFile = v }
        if let v = argVal("--config-file") { configFile = v }
        if let v = argVal("--python") { pythonBin = v }
        if let v = argVal("--pythonpath") { pythonPath = v }
        if let v = argVal("--cli") { cliBin = v }
    }

    private func makeMonitorTemplateIcon() -> NSImage {
        let size = NSSize(width: 18, height: 18)
        let img = NSImage(size: size, flipped: false) { rect in
            NSColor.black.setStroke()
            NSColor.black.setFill()

            let screen = NSBezierPath(roundedRect: NSRect(x: 1.5, y: 4.5, width: 15.0, height: 11.0), xRadius: 2.2, yRadius: 2.2)
            screen.lineWidth = 1.5
            screen.stroke()

            let wave = NSBezierPath()
            wave.move(to: NSPoint(x: 3.5, y: 9.5))
            wave.line(to: NSPoint(x: 6.2, y: 9.5))
            wave.line(to: NSPoint(x: 7.8, y: 12.8))
            wave.line(to: NSPoint(x: 9.8, y: 6.8))
            wave.line(to: NSPoint(x: 11.4, y: 10.8))
            wave.line(to: NSPoint(x: 12.8, y: 9.5))
            wave.line(to: NSPoint(x: 14.5, y: 9.5))
            wave.lineWidth = 1.3
            wave.lineCapStyle = .round
            wave.lineJoinStyle = .round
            wave.stroke()

            let stand = NSBezierPath()
            stand.move(to: NSPoint(x: 9.0, y: 4.5))
            stand.line(to: NSPoint(x: 9.0, y: 2.2))
            stand.move(to: NSPoint(x: 5.5, y: 2.2))
            stand.line(to: NSPoint(x: 12.5, y: 2.2))
            stand.lineWidth = 1.4
            stand.lineCapStyle = .round
            stand.stroke()
            return true
        }
        img.isTemplate = true
        return img
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        configureFromArgs()

        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            btn.image = makeMonitorTemplateIcon()
            btn.imagePosition = .imageLeading
            btn.font = NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .medium)
            btn.title = " --%"
        }

        buildMenu()
        statusItem.menu = menu

        refreshStatus()
        timer = Timer.scheduledTimer(withTimeInterval: 1.5, repeats: true) { [weak self] _ in
            self?.refreshStatus()
        }
        RunLoop.main.add(timer!, forMode: .common)
    }

    private func buildMenu() {
        headerItem.isEnabled = false
        bleItem.isEnabled = false
        cpuGpuItem.isEnabled = false
        ramItem.isEnabled = false
        batTempItem.isEnabled = false
        netVpnItem.isEnabled = false

        menu.addItem(headerItem)
        menu.addItem(bleItem)
        menu.addItem(.separator())
        menu.addItem(cpuGpuItem)
        menu.addItem(ramItem)
        menu.addItem(batTempItem)
        menu.addItem(netVpnItem)
        menu.addItem(.separator())

        toggleAgentItem.target = self
        stopAgentItem.target = self
        autostartItem.target = self
        showCpuItem.target = self
        showCpuItem.state = .on

        menu.addItem(toggleAgentItem)
        menu.addItem(stopAgentItem)
        menu.addItem(autostartItem)
        menu.addItem(showCpuItem)
        menu.addItem(.separator())

        let copyKey = NSMenuItem(title: "Copy ESP32 Pairing Key", action: #selector(copyPairingKey), keyEquivalent: "k")
        copyKey.target = self
        menu.addItem(copyKey)

        let usbPair = NSMenuItem(title: "Provision USB-Connected ESP32", action: #selector(provisionUsbEsp32), keyEquivalent: "p")
        usbPair.target = self
        menu.addItem(usbPair)

        let openLogs = NSMenuItem(title: "Open Agent Logs", action: #selector(openLogsFile), keyEquivalent: "l")
        openLogs.target = self
        menu.addItem(openLogs)

        let openCfg = NSMenuItem(title: "Open Configuration (config.toml)", action: #selector(openConfigFile), keyEquivalent: ",")
        openCfg.target = self
        menu.addItem(openCfg)

        menu.addItem(.separator())
        let quit = NSMenuItem(title: "Quit MacMonitor Menu", action: #selector(quitApp), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
    }

    @discardableResult
    private func runCli(_ subargs: [String]) -> (Int32, String) {
        let proc = Process()
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + (env["PATH"] ?? "")
        if !pythonPath.isEmpty {
            env["PYTHONPATH"] = pythonPath
        }
        proc.environment = env

        if !cliBin.isEmpty && FileManager.default.isExecutableFile(atPath: cliBin) {
            proc.executableURL = URL(fileURLWithPath: cliBin)
            proc.arguments = subargs
        } else {
            proc.executableURL = URL(fileURLWithPath: pythonBin)
            proc.arguments = ["-m", "macmonitor.main"] + subargs
        }

        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = pipe
        do {
            try proc.run()
            proc.waitUntilExit()
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            return (proc.terminationStatus, String(data: data, encoding: .utf8) ?? "")
        } catch {
            return (1, error.localizedDescription)
        }
    }

    private func isAutostartPlistPresent() -> Bool {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        return FileManager.default.fileExists(atPath: "\(home)/Library/LaunchAgents/dev.anbuinfosec.macmonitor.plist")
    }

    private func refreshStatus() {
        autostartItem.state = isAutostartPlistPresent() ? .on : .off

        guard let data = try? Data(contentsOf: URL(fileURLWithPath: statusFile)),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            bleItem.title = "Agent: Stopped"
            toggleAgentItem.title = "Start Background Agent"
            stopAgentItem.isHidden = true
            if let btn = statusItem.button {
                btn.title = showCpuInBar ? " Off" : ""
            }
            return
        }

        let updatedAt = root["updated_at"] as? Double ?? 0
        let age = Date().timeIntervalSince1970 - updatedAt
        let running = (root["running"] as? Bool ?? false) && age < 15.0

        if !running {
            bleItem.title = "Agent: Stopped"
            toggleAgentItem.title = "Start Background Agent"
            stopAgentItem.isHidden = true
            if let btn = statusItem.button {
                btn.title = showCpuInBar ? " Off" : ""
            }
            return
        }

        toggleAgentItem.title = "Restart Background Agent"
        stopAgentItem.isHidden = false

        let centrals = root["centrals"] as? [[String: Any]] ?? []
        let authed = centrals.filter { ($0["authenticated"] as? Bool) == true }
        if let first = authed.first {
            let mtu = first["mtu"] as? Int ?? 247
            let page = first["active_page"] as? Int ?? 1
            bleItem.title = "BLE: ● MacMonitor Connected (Pg \(page)/8, MTU \(mtu))"
        } else {
            let bstate = root["ble_state"] as? String ?? "unknown"
            bleItem.title = "BLE: ○ Waiting for MacMonitor (\(bstate))"
        }

        if let t = root["telemetry"] as? [String: Any] {
            let cpu = t["cpu"] as? Double
            let gpu = t["gpu"] as? Double
            let ramPct = t["ram_pct"] as? Double
            let ramUsed = t["ram_used_gb"] as? Double
            let ramTot = t["ram_total_gb"] as? Double
            let bat = t["battery_pct"] as? Int
            let chg = t["charging"] as? Bool ?? false
            let temp = t["temp_c"] as? Double
            let dl = t["dl_kbps"] as? Double ?? 0
            let ul = t["ul_kbps"] as? Double ?? 0
            let vpn = t["vpn"] as? Bool ?? false

            let cpuStr = cpu != nil ? String(format: "%.1f%%", cpu!) : "N/A"
            let gpuStr = gpu != nil ? String(format: "%.0f%%", gpu!) : "N/A"
            cpuGpuItem.title = "CPU: \(cpuStr)   •   GPU: \(gpuStr)"

            if let ru = ramUsed, let rt = ramTot, let rp = ramPct {
                ramItem.title = String(format: "RAM: %.1f / %.0f GB (%.1f%%)", ru, rt, rp)
            }

            let batStr = bat != nil ? "\(bat!)%\(chg ? " ⚡" : "")" : "AC"
            let tmpStr = temp != nil ? String(format: "%.1f°C", temp!) : "N/A"
            batTempItem.title = "Battery: \(batStr)   •   Temp: \(tmpStr)"

            func rate(_ k: Double) -> String {
                return k >= 1000.0 ? String(format: "%.1f MB/s", k / 1000.0) : String(format: "%.0f KB/s", k)
            }
            netVpnItem.title = "Net: ▼ \(rate(dl))  ▲ \(rate(ul))   •   VPN: \(vpn ? "On" : "Off")"

            if let btn = statusItem.button {
                if showCpuInBar, let c = cpu {
                    btn.title = String(format: " %.0f%%", c)
                } else {
                    btn.title = ""
                }
            }
        }
    }

    @objc private func restartAgent() {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            _ = self.runCli(["restart"])
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) {
                self.refreshStatus()
            }
        }
    }

    @objc private func stopAgent() {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            _ = self.runCli(["stop"])
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6) {
                self.refreshStatus()
            }
        }
    }

    @objc private func toggleAutostart() {
        let enable = !isAutostartPlistPresent()
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            guard let self = self else { return }
            _ = self.runCli(["autostart", enable ? "enable" : "disable"])
            DispatchQueue.main.async {
                self.refreshStatus()
            }
        }
    }

    @objc private func toggleShowCpu() {
        showCpuInBar.toggle()
        showCpuItem.state = showCpuInBar ? .on : .off
        refreshStatus()
    }

    @objc private func copyPairingKey() {
        let (rc, out) = runCli(["pair-init", "--raw"])
        let key = out.trimmingCharacters(in: .whitespacesAndNewlines)
        if rc == 0 && key.count == 64 {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(key, forType: .string)
        }
    }

    @objc private func provisionUsbEsp32() {
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            _ = self?.runCli(["pair-esp32"])
        }
    }

    @objc private func openLogsFile() {
        let url = URL(fileURLWithPath: logFile)
        if FileManager.default.fileExists(atPath: logFile) {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func openConfigFile() {
        if !FileManager.default.fileExists(atPath: configFile) {
            _ = runCli(["config", "--init"])
        }
        NSWorkspace.shared.open(URL(fileURLWithPath: configFile))
    }

    @objc private func quitApp() {
        NSApplication.shared.terminate(nil)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = MenuBarController()
app.delegate = delegate
app.run()
