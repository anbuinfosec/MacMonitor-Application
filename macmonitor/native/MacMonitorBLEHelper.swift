import Foundation
import CoreBluetooth

// MacMonitor v2 Native CoreBluetooth GATT Peripheral Helper
// Communicates with Python agent via newline-delimited JSON on stdin/stdout.

let SERVICE_UUID = CBUUID(string: "8f6a0001-9c4d-4a2e-8b3f-0d6a5c7e1000")
let CHAR_TELEMETRY_UUID = CBUUID(string: "8f6a0002-9c4d-4a2e-8b3f-0d6a5c7e1000")
let CHAR_COMMANDS_UUID = CBUUID(string: "8f6a0003-9c4d-4a2e-8b3f-0d6a5c7e1000")
let CHAR_DEVICE_INFO_UUID = CBUUID(string: "8f6a0004-9c4d-4a2e-8b3f-0d6a5c7e1000")
let CHAR_AUTH_UUID = CBUUID(string: "8f6a0005-9c4d-4a2e-8b3f-0d6a5c7e1000")
let CHAR_STATUS_UUID = CBUUID(string: "8f6a0006-9c4d-4a2e-8b3f-0d6a5c7e1000")

struct OutboundNotification {
    let characteristic: CBMutableCharacteristic
    let data: Data
    let centrals: [CBCentral]?
}

final class MacMonitorPeripheral: NSObject, CBPeripheralManagerDelegate {
    private let queue = DispatchQueue(label: "dev.anbuinfosec.macmonitor.ble")
    private var pm: CBPeripheralManager!
    private let deviceName: String

    private var telemetryChar: CBMutableCharacteristic!
    private var commandsChar: CBMutableCharacteristic!
    private var deviceInfoChar: CBMutableCharacteristic!
    private var authChar: CBMutableCharacteristic!
    private var statusChar: CBMutableCharacteristic!

    private var cachedTelemetry = Data()
    private var cachedDeviceInfo = Data("{\"v\":2}".utf8)
    private var cachedStatus = Data()

    private var subscribedCentrals: [UUID: CBCentral] = [:]
    private var pendingQueue: [OutboundNotification] = []
    private var serviceAdded = false
    private var advertising = false

    init(deviceName: String) {
        self.deviceName = deviceName
        super.init()
        self.pm = CBPeripheralManager(delegate: self, queue: queue)
    }

    private func emit(_ dict: [String: Any]) {
        guard let data = try? JSONSerialization.data(withJSONObject: dict, options: []),
              var line = String(data: data, encoding: .utf8) else { return }
        line.append("\n")
        FileHandle.standardOutput.write(Data(line.utf8))
    }

    private func stateName(_ state: CBManagerState) -> String {
        switch state {
        case .unknown: return "unknown"
        case .resetting: return "resetting"
        case .unsupported: return "unsupported"
        case .unauthorized: return "unauthorized"
        case .poweredOff: return "poweredOff"
        case .poweredOn: return "poweredOn"
        @unknown default: return "unknown"
        }
    }

    private func setupServiceAndAdvertise() {
        guard !serviceAdded else { return }

        telemetryChar = CBMutableCharacteristic(
            type: CHAR_TELEMETRY_UUID,
            properties: [.read, .notify],
            value: nil,
            permissions: [.readable]
        )
        commandsChar = CBMutableCharacteristic(
            type: CHAR_COMMANDS_UUID,
            properties: [.write],
            value: nil,
            permissions: [.writeable]
        )
        deviceInfoChar = CBMutableCharacteristic(
            type: CHAR_DEVICE_INFO_UUID,
            properties: [.read],
            value: nil,
            permissions: [.readable]
        )
        authChar = CBMutableCharacteristic(
            type: CHAR_AUTH_UUID,
            properties: [.write],
            value: nil,
            permissions: [.writeable]
        )
        statusChar = CBMutableCharacteristic(
            type: CHAR_STATUS_UUID,
            properties: [.read, .notify],
            value: nil,
            permissions: [.readable]
        )

        let service = CBMutableService(type: SERVICE_UUID, primary: true)
        service.characteristics = [telemetryChar, commandsChar, deviceInfoChar, authChar, statusChar]
        pm.add(service)
        serviceAdded = true
    }

    func peripheralManagerDidUpdateState(_ peripheral: CBPeripheralManager) {
        emit(["event": "state", "state": stateName(peripheral.state)])
        if peripheral.state == .poweredOn {
            setupServiceAndAdvertise()
        } else {
            advertising = false
        }
    }

    func peripheralManager(_ peripheral: CBPeripheralManager, didAdd service: CBService, error: Error?) {
        if let err = error {
            emit(["event": "error", "message": "didAdd service failed: \(err.localizedDescription)"])
            return
        }
        pm.startAdvertising([
            CBAdvertisementDataServiceUUIDsKey: [SERVICE_UUID],
            CBAdvertisementDataLocalNameKey: deviceName
        ])
    }

    func peripheralManagerDidStartAdvertising(_ peripheral: CBPeripheralManager, error: Error?) {
        if let err = error {
            emit(["event": "error", "message": "advertising failed: \(err.localizedDescription)"])
            return
        }
        advertising = true
        emit(["event": "advertising", "name": deviceName, "service": SERVICE_UUID.uuidString])
    }

    func peripheralManager(_ peripheral: CBPeripheralManager, central: CBCentral, didSubscribeTo characteristic: CBCharacteristic) {
        subscribedCentrals[central.identifier] = central
        emit([
            "event": "subscribed",
            "central": central.identifier.uuidString,
            "char": characteristic.uuid.uuidString.lowercased(),
            "max_update_len": central.maximumUpdateValueLength
        ])
    }

    func peripheralManager(_ peripheral: CBPeripheralManager, central: CBCentral, didUnsubscribeFrom characteristic: CBCharacteristic) {
        emit([
            "event": "unsubscribed",
            "central": central.identifier.uuidString,
            "char": characteristic.uuid.uuidString.lowercased()
        ])
    }

    func peripheralManager(_ peripheral: CBPeripheralManager, didReceiveRead request: CBATTRequest) {
        let uuid = request.characteristic.uuid
        let source: Data
        if uuid == CHAR_DEVICE_INFO_UUID {
            source = cachedDeviceInfo
        } else if uuid == CHAR_TELEMETRY_UUID {
            source = cachedTelemetry
        } else if uuid == CHAR_STATUS_UUID {
            source = cachedStatus
        } else {
            pm.respond(to: request, withResult: .readNotPermitted)
            return
        }

        if request.offset > source.count {
            pm.respond(to: request, withResult: .invalidOffset)
            return
        }
        request.value = source.subdata(in: request.offset..<source.count)
        pm.respond(to: request, withResult: .success)
    }

    func peripheralManager(_ peripheral: CBPeripheralManager, didReceiveWrite requests: [CBATTRequest]) {
        for req in requests {
            let uuid = req.characteristic.uuid
            if uuid != CHAR_COMMANDS_UUID && uuid != CHAR_AUTH_UUID {
                pm.respond(to: req, withResult: .writeNotPermitted)
                return
            }
            let payload = req.value ?? Data()
            subscribedCentrals[req.central.identifier] = req.central
            emit([
                "event": "write",
                "central": req.central.identifier.uuidString,
                "char": uuid.uuidString.lowercased(),
                "max_update_len": req.central.maximumUpdateValueLength,
                "data_b64": payload.base64EncodedString()
            ])
        }
        if let first = requests.first {
            pm.respond(to: first, withResult: .success)
        }
    }

    func peripheralManagerIsReady(toUpdateSubscribers peripheral: CBPeripheralManager) {
        drainQueue()
    }

    private func drainQueue() {
        while !pendingQueue.isEmpty {
            let item = pendingQueue[0]
            let ok = pm.updateValue(item.data, for: item.characteristic, onSubscribedCentrals: item.centrals)
            if ok {
                pendingQueue.removeFirst()
            } else {
                break
            }
        }
    }

    func handleCommand(_ json: [String: Any]) {
        guard let cmd = json["cmd"] as? String else { return }
        queue.async { [weak self] in
            guard let self = self else { return }
            switch cmd {
            case "set_device_info":
                if let b64 = json["data_b64"] as? String, let d = Data(base64Encoded: b64) {
                    self.cachedDeviceInfo = d
                }
            case "set_telemetry_cache":
                if let b64 = json["data_b64"] as? String, let d = Data(base64Encoded: b64) {
                    self.cachedTelemetry = d
                }
            case "set_status_cache":
                if let b64 = json["data_b64"] as? String, let d = Data(base64Encoded: b64) {
                    self.cachedStatus = d
                }
            case "notify":
                guard let charUuid = (json["char"] as? String)?.lowercased(),
                      let b64 = json["data_b64"] as? String,
                      let data = Data(base64Encoded: b64) else { return }
                let targetChar: CBMutableCharacteristic
                if charUuid.contains("8f6a0002") {
                    targetChar = self.telemetryChar
                    self.cachedTelemetry = data
                } else if charUuid.contains("8f6a0006") {
                    targetChar = self.statusChar
                    self.cachedStatus = data
                } else {
                    return
                }
                var targets: [CBCentral]? = nil
                if let centralId = json["central"] as? String,
                   let uuid = UUID(uuidString: centralId),
                   let c = self.subscribedCentrals[uuid] {
                    targets = [c]
                }
                guard self.pm.state == .poweredOn else { return }
                if self.pendingQueue.count > 128 {
                    self.pendingQueue.removeFirst(32)
                }
                self.pendingQueue.append(OutboundNotification(characteristic: targetChar, data: data, centrals: targets))
                self.drainQueue()
            case "stop":
                self.pm.stopAdvertising()
                self.pm.removeAllServices()
                self.emit(["event": "stopped"])
                exit(0)
            default:
                break
            }
        }
    }
}

var deviceName = "MacMonitor-Mac"
let args = CommandLine.arguments
if let idx = args.firstIndex(of: "--name"), idx + 1 < args.count {
    deviceName = args[idx + 1]
}

let peripheral = MacMonitorPeripheral(deviceName: deviceName)

DispatchQueue.global(qos: .userInitiated).async {
    while let line = readLine(strippingNewline: true) {
        guard !line.isEmpty,
              let data = line.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            continue
        }
        peripheral.handleCommand(obj)
    }
    peripheral.handleCommand(["cmd": "stop"])
}

RunLoop.main.run()
