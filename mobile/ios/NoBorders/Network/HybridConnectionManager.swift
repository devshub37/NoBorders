import Foundation
import CryptoKit
import Network
import UIKit

@MainActor
final class HybridConnectionManager: ObservableObject {
    @Published var isPaired: Bool = false
    @Published var isConnected: Bool = false
    @Published var transportMode: String = "offline"
    @Published var statusText: String = "Not paired"
    @Published var macName: String = ""
    @Published var clipboardHistory: [String] = []

    let storageHandler = StorageRpcHandler()
    private let privateKey = CryptoManager.loadOrCreatePrivateKey()
    private var sharedKey: SymmetricKey?
    private var wsTask: URLSessionWebSocketTask?
    private var pendingRpc: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private let monitor = NWPathMonitor()
    private var reconnectTask: Task<Void, Never>?

    init() {
        loadPairingState()
        monitor.pathUpdateHandler = { [weak self] _ in
            Task { @MainActor in
                self?.reconnectNow()
            }
        }
        monitor.start(queue: DispatchQueue(label: "noborders.netmon"))
    }

    private func loadPairingState() {
        let d = UserDefaults.standard
        if let _ = d.string(forKey: "nb.auth_token") {
            isPaired = true
            macName = d.string(forKey: "nb.mac_name") ?? "Mac"
            statusText = "Paired — connecting…"
            if let skData = d.data(forKey: "nb.shared_key") {
                sharedKey = SymmetricKey(data: skData)
            }
            startLoop()
        }
    }

    func pairWithPin(pin: String, macUrl: String?, relayUrl: String?, macId: String?) async throws {
        let d = UserDefaults.standard
        let deviceId = d.string(forKey: "nb.device_id") ?? String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(16))
        d.set(deviceId, forKey: "nb.device_id")

        var payload: [String: Any] = [
            "pin": pin.trimmingCharacters(in: .whitespacesAndNewlines),
            "device_id": deviceId,
            "device_name": UIDevice.current.name,
            "platform": "ios",
            "ecdh_public_b64": CryptoManager.spkiBase64(for: privateKey)
        ]

        let endpoint: String
        if let m = macUrl?.trimmingCharacters(in: .whitespacesAndNewlines), !m.isEmpty {
            endpoint = m.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/pair/complete"
        } else if let r = relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines), !r.isEmpty,
                  let mid = macId?.trimmingCharacters(in: .whitespacesAndNewlines), !mid.isEmpty {
            payload["mac_id"] = mid
            endpoint = r.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/relay/pair"
        } else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Provide Mac LAN URL or Relay URL + Mac ID"])
        }

        var req = URLRequest(url: URL(string: endpoint)!)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: payload)

        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse,
              let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw NSError(domain: "NoBorders", code: 500, userInfo: [NSLocalizedDescriptionKey: "Bad server response"])
        }
        if http.statusCode != 200 {
            let msg = (json["message"] as? String) ?? "Pairing failed"
            throw NSError(domain: "NoBorders", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: msg])
        }

        d.set(json["auth_token"] as? String, forKey: "nb.auth_token")
        d.set(json["mac_id"] as? String, forKey: "nb.mac_id")
        d.set(json["mac_name"] as? String ?? "Mac", forKey: "nb.mac_name")
        d.set(json["lan_urls"] as? [String] ?? (macUrl.map { [$0] } ?? []), forKey: "nb.lan_urls")
        d.set(json["relay_url"] as? String ?? relayUrl ?? "", forKey: "nb.relay_url")

        if let macPub = json["mac_pub_b64"] as? String, !macPub.isEmpty {
            let sk = try CryptoManager.deriveSharedKey(privateKey: privateKey, peerSpkiBase64: macPub)
            sharedKey = sk
            d.set(sk.withUnsafeBytes { Data($0) }, forKey: "nb.shared_key")
        }

        loadPairingState()
    }

    func reconnectNow() {
        wsTask?.cancel(with: .goingAway, reason: nil)
    }

    func startLoop() {
        guard reconnectTask == nil else { return }
        reconnectTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                await self.connectOnce()
                try? await Task.sleep(nanoseconds: 2_500_000_000)
            }
        }
    }

    private func toWs(_ http: String) -> String {
        let trimmed = http.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if trimmed.hasPrefix("https://") { return "wss://" + trimmed.dropFirst(8) }
        if trimmed.hasPrefix("http://") { return "ws://" + trimmed.dropFirst(7) }
        return trimmed
    }

    private func probeLanUrl() async -> String? {
        let d = UserDefaults.standard
        let macId = d.string(forKey: "nb.mac_id") ?? ""
        let urls = d.stringArray(forKey: "nb.lan_urls") ?? []
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 1.0
        let probeSession = URLSession(configuration: cfg)

        for base in urls {
            guard let u = URL(string: base.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/health") else { continue }
            if let (data, resp) = try? await probeSession.data(from: u),
               let http = resp as? HTTPURLResponse, http.statusCode == 200,
               let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               macId.isEmpty || (j["device_id"] as? String) == macId {
                return toWs(base) + "/ws/peer"
            }
        }
        return nil
    }

    private func connectOnce() async {
        let d = UserDefaults.standard
        guard let token = d.string(forKey: "nb.auth_token") else { return }
        let macId = d.string(forKey: "nb.mac_id") ?? ""
        let relay = d.string(forKey: "nb.relay_url") ?? ""

        let lanWs = await probeLanUrl()
        let mode: String
        let wsUrlStr: String
        if let lan = lanWs {
            mode = "lan"
            wsUrlStr = lan
        } else if !relay.isEmpty && !macId.isEmpty {
            mode = "relay"
            wsUrlStr = toWs(relay) + "/ws/peer/\(macId)"
        } else {
            statusText = "Mac unreachable"
            return
        }

        guard let url = URL(string: wsUrlStr) else { return }
        let task = URLSession.shared.webSocketTask(with: url)
        wsTask = task
        task.resume()

        let authPayload: [String: Any] = [
            "type": "peer_auth",
            "token": token,
            "e2ee": sharedKey != nil,
            "device_info": [
                "platform": "ios",
                "roots": storageHandler.listRootsEntries()
            ]
        ]
        guard let authData = try? JSONSerialization.data(withJSONObject: authPayload),
              let authStr = String(data: authData, encoding: .utf8) else { return }
        try? await task.send(.string(authStr))

        var authenticated = false
        while !Task.isCancelled {
            do {
                let message = try await task.receive()
                guard case .string(let text) = message,
                      let rawData = text.data(using: .utf8),
                      let rawObj = try JSONSerialization.jsonObject(with: rawData) as? [String: Any] else { continue }

                if !authenticated {
                    if (rawObj["type"] as? String) == "peer_auth_ok" {
                        authenticated = true
                        isConnected = true
                        transportMode = mode
                        statusText = mode == "lan" ? "Connected via LAN / Hotspot" : "Connected via Encrypted Relay"
                    } else {
                        break
                    }
                    continue
                }

                let msg: [String: Any]
                if (rawObj["e2ee"] as? Int) == 1, let sk = sharedKey {
                    msg = try CryptoManager.decryptEnvelope(key: sk, envelope: rawObj)
                } else {
                    msg = rawObj
                }

                let mtype = msg["type"] as? String ?? ""
                if mtype == "res", let id = msg["id"] as? String, let cont = pendingRpc.removeValue(forKey: id) {
                    cont.resume(returning: msg)
                } else if mtype == "req", let id = msg["id"] as? String, let method = msg["method"] as? String {
                    let params = (msg["params"] as? [String: Any]) ?? [:]
                    let resp: [String: Any]
                    do {
                        let res = try storageHandler.handle(method: method, params: params)
                        resp = ["type": "res", "id": id, "result": res]
                    } catch let err as NSError {
                        resp = ["type": "res", "id": id, "error": ["code": "storage_error", "status": err.code, "message": err.localizedDescription]]
                    }
                    try? await sendRpcFrame(resp)
                } else if mtype == "notify", (msg["method"] as? String) == "clipboard.changed" {
                    if let params = msg["params"] as? [String: Any],
                       let entry = params["entry"] as? [String: Any],
                       let clipText = entry["text"] as? String {
                        UIPasteboard.general.string = clipText
                        clipboardHistory.insert(clipText, at: 0)
                    }
                }
            } catch {
                break
            }
        }
        isConnected = false
        transportMode = "offline"
        statusText = "Reconnecting…"
    }

    private func sendRpcFrame(_ obj: [String: Any]) async throws {
        guard let ws = wsTask else { return }
        let wire = if let sk = sharedKey {
            try CryptoManager.encryptEnvelope(key: sk, payload: obj)
        } else {
            obj
        }
        let data = try JSONSerialization.data(withJSONObject: wire)
        if let s = String(data: data, encoding: .utf8) {
            try await ws.send(.string(s))
        }
    }

    func callMac(method: String, params: [String: Any] = [:]) async throws -> [String: Any] {
        let id = String(UUID().uuidString.prefix(12))
        let msg: [String: Any] = try await withCheckedThrowingContinuation { cont in
            pendingRpc[id] = cont
            Task {
                try? await sendRpcFrame(["type": "req", "id": id, "method": method, "params": params])
            }
        }
        if let err = msg["error"] as? [String: Any] {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: (err["message"] as? String) ?? "RPC error"])
        }
        return (msg["result"] as? [String: Any]) ?? [:]
    }

    func downloadMacFileToTemp(vpath: String, fileName: String) async throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("noborders_preview", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let safe = fileName.replacingOccurrences(of: "/", with: "_")
        let dest = dir.appendingPathComponent(safe.isEmpty ? "file.bin" : safe)
        if FileManager.default.fileExists(atPath: dest.path) {
            try? FileManager.default.removeItem(at: dest)
        }
        FileManager.default.createFile(atPath: dest.path, contents: nil)
        let handle = try FileHandle(forWritingTo: dest)
        defer { try? handle.close() }
        var offset = 0
        while true {
            let res = try await callMac(method: "fs.read_chunk", params: ["path": vpath, "offset": offset, "length": 262_144])
            let b64 = (res["data_b64"] as? String) ?? ""
            if let chunk = Data(base64Encoded: b64), !chunk.isEmpty {
                try handle.write(contentsOf: chunk)
                offset += chunk.count
            } else if (res["eof"] as? Bool) ?? true {
                break
            }
            if (res["eof"] as? Bool) ?? false {
                break
            }
        }
        return dest
    }

    func pushClipboard(_ text: String) async {
        try? await sendRpcFrame([
            "type": "notify",
            "method": "clipboard.changed",
            "params": ["text": text]
        ])
        clipboardHistory.insert(text, at: 0)
    }
}
