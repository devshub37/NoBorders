import Foundation
import CryptoKit
import Darwin
import Network
import UIKit

@MainActor
final class HybridConnectionManager: ObservableObject {
    @Published var isPaired: Bool = false
    @Published var isConnected: Bool = false
    @Published var transportMode: String = "offline"
    @Published var statusText: String = "Not paired"
    @Published var macName: String = ""
    @Published var activeLanHttpBase: String? = nil
    @Published var clipboardHistory: [String] = []
    @Published var discoveredHosts: [[String: Any]] = []
    @Published var isDiscovering: Bool = false

    let storageHandler = StorageRpcHandler()
    private let privateKey = CryptoManager.loadOrCreatePrivateKey()
    private var sharedKey: SymmetricKey?
    private var wsTask: URLSessionWebSocketTask?
    private var pingTask: Task<Void, Never>?
    private var pendingRpc: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private let monitor = NWPathMonitor()
    private var reconnectTask: Task<Void, Never>?
    private var lastSyncedClipboard: String = ""
    private var clipboardObserver: NSObjectProtocol?

    init() {
        loadPairingState()
        monitor.pathUpdateHandler = { [weak self] _ in
            Task { @MainActor in
                self?.reconnectNow()
            }
        }
        monitor.start(queue: DispatchQueue(label: "noborders.netmon"))
        clipboardObserver = NotificationCenter.default.addObserver(
            forName: UIPasteboard.changedNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor in
                await self?.syncClipboardIfChanged()
            }
        }
    }

    deinit {
        if let obs = clipboardObserver {
            NotificationCenter.default.removeObserver(obs)
        }
        monitor.cancel()
    }

    var currentAuthToken: String {
        UserDefaults.standard.string(forKey: "nb.auth_token") ?? ""
    }

    private func loadPairingState() {
        let d = UserDefaults.standard
        if let tok = d.string(forKey: "nb.auth_token"), !tok.isEmpty {
            isPaired = true
            macName = d.string(forKey: "nb.mac_name") ?? "Device"
            statusText = "Paired — connecting…"
            if let skData = d.data(forKey: "nb.shared_key") {
                sharedKey = SymmetricKey(data: skData)
            }
            startLoop()
        } else {
            isPaired = false
            isConnected = false
            transportMode = "offline"
            activeLanHttpBase = nil
            macName = ""
            if !statusText.hasPrefix("Disconnected") {
                statusText = "Disconnected"
            }
        }
    }

    private func ensureDeviceId() -> String {
        let d = UserDefaults.standard
        if let existing = d.string(forKey: "nb.device_id"), !existing.isEmpty {
            return existing
        }
        let fresh = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(16))
        d.set(fresh, forKey: "nb.device_id")
        return fresh
    }

    func discoverLanHosts(timeout: TimeInterval = 0.9) async -> [[String: Any]] {
        isDiscovering = true
        defer { isDiscovering = false }

        let found: [[String: Any]] = await Task.detached(priority: .userInitiated) {
            var results: [[String: Any]] = []
            var seenIds = Set<String>()

            let fd = Darwin.socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP)
            guard fd >= 0 else { return [] }
            defer { Darwin.close(fd) }

            var broadcast: Int32 = 1
            setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &broadcast, socklen_t(MemoryLayout<Int32>.size))

            let sec = Int(timeout)
            let usec = Int32((timeout - Double(sec)) * 1_000_000)
            var tv = timeval(tv_sec: sec, tv_usec: usec)
            setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

            var dst = sockaddr_in()
            dst.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            dst.sin_family = sa_family_t(AF_INET)
            dst.sin_port = in_port_t(8767).bigEndian
            dst.sin_addr = in_addr(s_addr: INADDR_BROADCAST)

            let probe = Data(#"{"discover":"noborders-v1"}"#.utf8)
            _ = probe.withUnsafeBytes { ptr in
                withUnsafePointer(to: &dst) { dstPtr in
                    dstPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        Darwin.sendto(fd, ptr.baseAddress, probe.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }

            let deadline = Date().addingTimeInterval(timeout)
            var buf = [UInt8](repeating: 0, count: 4096)
            while Date() < deadline {
                var from = sockaddr_in()
                var fromLen = socklen_t(MemoryLayout<sockaddr_in>.size)
                let n = withUnsafeMutablePointer(to: &from) { fromPtr in
                    fromPtr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        Darwin.recvfrom(fd, &buf, buf.count, 0, sa, &fromLen)
                    }
                }
                if n <= 0 { break }
                let data = Data(buf[0..<n])
                guard var info = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
                var ipBuf = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
                var addrCopy = from.sin_addr
                if inet_ntop(AF_INET, &addrCopy, &ipBuf, socklen_t(INET_ADDRSTRLEN)) != nil {
                    let responderIp = String(cString: ipBuf)
                    info["responder_ip"] = responderIp
                    let port = (info["port"] as? Int) ?? 8765
                    info["http_url"] = "http://\(responderIp):\(port)"
                }
                let id = (info["device_id"] as? String) ?? (info["responder_ip"] as? String) ?? UUID().uuidString
                if !seenIds.contains(id) {
                    seenIds.insert(id)
                    results.append(info)
                }
            }
            return results
        }.value

        discoveredHosts = found
        return found
    }

    func pairWithQrText(_ rawText: String) async throws {
        let trimmed = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Empty QR payload"])
        }

        if trimmed.hasPrefix("{"),
           let data = trimmed.data(using: .utf8),
           let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            let lanUrls = json["lan_urls"] as? [String] ?? []
            try await completePairingRequest(
                pin: json["pin"] as? String,
                pairToken: json["pair_token"] as? String,
                macUrl: lanUrls.first,
                relayUrl: json["relay_url"] as? String,
                macId: json["mac_id"] as? String
            )
            return
        }

        guard let comps = URLComponents(string: trimmed),
              let scheme = comps.scheme,
              let host = comps.host else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Unrecognized QR format"])
        }

        let portPart = comps.port.map { ":\($0)" } ?? ""
        let origin = "\(scheme)://\(host)\(portPart)"
        let pairToken = comps.queryItems?.first(where: { $0.name == "pair_token" })?.value
        let pin = comps.queryItems?.first(where: { $0.name == "pin" })?.value

        let pathParts = comps.path.split(separator: "/").map(String.init)
        if let rIdx = pathParts.firstIndex(of: "r"), rIdx + 1 < pathParts.count {
            let macId = pathParts[rIdx + 1]
            try await completePairingRequest(
                pin: pin,
                pairToken: pairToken,
                macUrl: nil,
                relayUrl: origin,
                macId: macId
            )
        } else {
            try await completePairingRequest(
                pin: pin,
                pairToken: pairToken,
                macUrl: origin,
                relayUrl: nil,
                macId: nil
            )
        }
    }

    func pairWithPin(pin: String, macUrl: String?, relayUrl: String?, macId: String?) async throws {
        let cleanMacUrl = macUrl?.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanRelayUrl = relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanMacId = macId?.trimmingCharacters(in: .whitespacesAndNewlines)

        var resolvedMacUrl = (cleanMacUrl?.isEmpty == false) ? cleanMacUrl : nil
        if resolvedMacUrl == nil && (cleanRelayUrl?.isEmpty ?? true) {
            let found = await discoverLanHosts(timeout: 1.0)
            if let first = found.first {
                if let httpUrl = first["http_url"] as? String, !httpUrl.isEmpty {
                    resolvedMacUrl = httpUrl
                } else if let urls = first["lan_urls"] as? [String], let firstUrl = urls.first {
                    resolvedMacUrl = firstUrl
                }
            }
        }

        try await completePairingRequest(
            pin: pin,
            pairToken: nil,
            macUrl: resolvedMacUrl,
            relayUrl: cleanRelayUrl,
            macId: cleanMacId
        )
    }

    private func completePairingRequest(
        pin: String?,
        pairToken: String?,
        macUrl: String?,
        relayUrl: String?,
        macId: String?
    ) async throws {
        let deviceId = ensureDeviceId()
        var payload: [String: Any] = [
            "device_id": deviceId,
            "device_name": UIDevice.current.name,
            "platform": "ios",
            "ecdh_public_b64": CryptoManager.spkiBase64(for: privateKey)
        ]
        if let pin = pin?.trimmingCharacters(in: .whitespacesAndNewlines), !pin.isEmpty {
            payload["pin"] = pin
        }
        if let pairToken = pairToken?.trimmingCharacters(in: .whitespacesAndNewlines), !pairToken.isEmpty {
            payload["pair_token"] = pairToken
        }

        let endpoint: String
        if let m = macUrl?.trimmingCharacters(in: .whitespacesAndNewlines), !m.isEmpty {
            endpoint = m.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/pair/complete"
        } else if let r = relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines), !r.isEmpty,
                  let mid = macId?.trimmingCharacters(in: .whitespacesAndNewlines), !mid.isEmpty {
            payload["mac_id"] = mid
            endpoint = r.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/api/relay/pair"
        } else {
            throw NSError(
                domain: "NoBorders",
                code: 400,
                userInfo: [NSLocalizedDescriptionKey: "No host found automatically on Wi-Fi/Hotspot. Enter the Host URL or Relay URL + Host ID, or scan the QR code."]
            )
        }

        guard let url = URL(string: endpoint) else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Invalid pairing URL"])
        }
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 8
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

        let d = UserDefaults.standard
        d.set(json["auth_token"] as? String, forKey: "nb.auth_token")
        d.set(json["mac_id"] as? String, forKey: "nb.mac_id")
        d.set(json["mac_name"] as? String ?? "Host", forKey: "nb.mac_name")
        d.set(json["lan_urls"] as? [String] ?? (macUrl.map { [$0] } ?? []), forKey: "nb.lan_urls")
        d.set(json["relay_url"] as? String ?? relayUrl ?? "", forKey: "nb.relay_url")

        if let macPub = json["mac_pub_b64"] as? String, !macPub.isEmpty {
            let sk = try CryptoManager.deriveSharedKey(privateKey: privateKey, peerSpkiBase64: macPub)
            sharedKey = sk
            d.set(sk.withUnsafeBytes { Data($0) }, forKey: "nb.shared_key")
        }

        reconnectTask?.cancel()
        reconnectTask = nil
        wsTask?.cancel(with: .goingAway, reason: nil)
        loadPairingState()
    }

    private func clearStoredPairing(reason: String) {
        reconnectTask?.cancel()
        reconnectTask = nil
        pingTask?.cancel()
        pingTask = nil
        failAllPendingRpc(reason: reason)

        let d = UserDefaults.standard
        for key in ["nb.auth_token", "nb.mac_id", "nb.mac_name", "nb.lan_urls", "nb.relay_url", "nb.shared_key"] {
            d.removeObject(forKey: key)
        }
        sharedKey = nil
        clipboardHistory = []
        statusText = reason
        loadPairingState()
    }

    func unpair() {
        let oldWs = wsTask
        let oldKey = sharedKey
        wsTask = nil
        clearStoredPairing(reason: "Disconnected")

        if let sock = oldWs {
            Task {
                let notify: [String: Any] = [
                    "type": "notify",
                    "method": "peer.unlinked",
                    "params": ["reason": "Unlinked by phone"]
                ]
                let wire: [String: Any] = (oldKey != nil ? (try? CryptoManager.encryptEnvelope(key: oldKey!, payload: notify)) : nil) ?? notify
                if let data = try? JSONSerialization.data(withJSONObject: wire),
                   let s = String(data: data, encoding: .utf8) {
                    try? await sock.send(.string(s))
                }
                sock.cancel(with: URLSessionWebSocketTask.CloseCode(rawValue: 4003) ?? .normalClosure, reason: Data("Unlinked by phone".utf8))
            }
        }
    }

    func reconnectNow() {
        wsTask?.cancel(with: .goingAway, reason: nil)
    }

    func startLoop() {
        guard reconnectTask == nil else { return }
        reconnectTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                await self.connectOnce()
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    private func toWs(_ http: String) -> String {
        let trimmed = http.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if trimmed.hasPrefix("https://") { return "wss://" + trimmed.dropFirst(8) }
        if trimmed.hasPrefix("http://") { return "ws://" + trimmed.dropFirst(7) }
        return trimmed
    }

    private func probeLanBase() async -> String? {
        let d = UserDefaults.standard
        let macId = d.string(forKey: "nb.mac_id") ?? ""
        var candidates = d.stringArray(forKey: "nb.lan_urls") ?? []

        if candidates.isEmpty {
            let discovered = await discoverLanHosts(timeout: 0.7)
            for host in discovered {
                if let did = host["device_id"] as? String, !macId.isEmpty, did != macId {
                    continue
                }
                if let u = host["http_url"] as? String {
                    candidates.append(u)
                }
                if let urls = host["lan_urls"] as? [String] {
                    candidates.append(contentsOf: urls)
                }
            }
        }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 0.9
        let probeSession = URLSession(configuration: cfg)

        for rawBase in candidates {
            let cleanBase = rawBase.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            guard let u = URL(string: cleanBase + "/api/health") else { continue }
            if let (data, resp) = try? await probeSession.data(from: u),
               let http = resp as? HTTPURLResponse, http.statusCode == 200,
               let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               macId.isEmpty || (j["device_id"] as? String) == macId {
                return cleanBase
            }
        }
        return nil
    }

    private func failAllPendingRpc(reason: String) {
        let pending = pendingRpc
        pendingRpc.removeAll()
        let err = NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: reason])
        for (_, cont) in pending {
            cont.resume(throwing: err)
        }
    }

    private func connectOnce() async {
        let d = UserDefaults.standard
        guard let token = d.string(forKey: "nb.auth_token"), !token.isEmpty else { return }
        let macId = d.string(forKey: "nb.mac_id") ?? ""
        let relay = d.string(forKey: "nb.relay_url") ?? ""

        let lanHttp = await probeLanBase()
        let mode: String
        let wsUrlStr: String
        if let lan = lanHttp {
            mode = "lan"
            activeLanHttpBase = lan
            wsUrlStr = toWs(lan) + "/ws/peer"
        } else if !relay.isEmpty && !macId.isEmpty {
            mode = "relay"
            activeLanHttpBase = nil
            wsUrlStr = toWs(relay) + "/ws/peer/\(macId)"
        } else {
            activeLanHttpBase = nil
            statusText = isPaired ? "Disconnected — retrying…" : "Disconnected"
            return
        }

        guard let url = URL(string: wsUrlStr) else { return }
        let task = URLSession.shared.webSocketTask(with: url)
        task.maximumMessageSize = 16 * 1024 * 1024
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
                        if let name = rawObj["mac_name"] as? String, !name.isEmpty {
                            macName = name
                            d.set(name, forKey: "nb.mac_name")
                        }
                        statusText = mode == "lan" ? "Connected via LAN / Hotspot" : "Connected via Encrypted Relay"

                        pingTask?.cancel()
                        pingTask = Task { [weak self, weak task] in
                            while !Task.isCancelled {
                                try? await Task.sleep(nanoseconds: 20_000_000_000)
                                guard let t = task, t.state == .running else { break }
                                t.sendPing { err in
                                    if err != nil {
                                        Task { @MainActor in self?.reconnectNow() }
                                    }
                                }
                            }
                        }

                        Task { [weak self] in
                            await self?.pullInitialClipboard()
                        }
                    } else if (rawObj["type"] as? String) == "peer_auth_error",
                              (rawObj["error"] as? String) == "unauthorized" {
                        task.cancel(with: .normalClosure, reason: nil)
                        clearStoredPairing(reason: "Disconnected — unlinked from device")
                        return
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
                    let handler = storageHandler
                    let resp: [String: Any]
                    do {
                        let res = try await Task.detached(priority: .userInitiated) {
                            try handler.handle(method: method, params: params)
                        }.value
                        resp = ["type": "res", "id": id, "result": res]
                    } catch let err as NSError {
                        resp = ["type": "res", "id": id, "error": ["code": "storage_error", "status": err.code, "message": err.localizedDescription]]
                    }
                    try? await sendRpcFrame(resp)
                } else if mtype == "notify" {
                    let method = msg["method"] as? String ?? ""
                    if method == "clipboard.changed" {
                        if let params = msg["params"] as? [String: Any],
                           let entry = params["entry"] as? [String: Any],
                           let clipText = entry["text"] as? String {
                            lastSyncedClipboard = clipText
                            UIPasteboard.general.string = clipText
                            if clipboardHistory.first != clipText {
                                clipboardHistory.insert(clipText, at: 0)
                            }
                        }
                    } else if method == "peer.unlinked" {
                        task.cancel(with: .normalClosure, reason: nil)
                        clearStoredPairing(reason: "Disconnected — unlinked from device")
                        return
                    }
                }
            } catch {
                if task.closeCode.rawValue == 4003 {
                    clearStoredPairing(reason: "Disconnected — unlinked from device")
                    return
                }
                break
            }
        }
        pingTask?.cancel()
        pingTask = nil
        failAllPendingRpc(reason: "Connection lost")
        isConnected = false
        transportMode = "offline"
        activeLanHttpBase = nil
        if isPaired {
            statusText = "Disconnected — reconnecting…"
        } else if !statusText.hasPrefix("Disconnected") {
            statusText = "Disconnected"
        }
    }

    private func pullInitialClipboard() async {
        guard let res = try? await callMac(method: "clipboard.get") else { return }
        if let hist = res["history"] as? [[String: Any]] {
            let texts = hist.compactMap { $0["text"] as? String }
            if !texts.isEmpty {
                clipboardHistory = texts
                lastSyncedClipboard = texts[0]
            }
        }
    }

    private func sendRpcFrame(_ obj: [String: Any]) async throws {
        guard let ws = wsTask else {
            throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "Not connected"])
        }
        let wire: [String: Any]
        if let sk = sharedKey {
            wire = try CryptoManager.encryptEnvelope(key: sk, payload: obj)
        } else {
            wire = obj
        }
        let data = try JSONSerialization.data(withJSONObject: wire)
        guard let s = String(data: data, encoding: .utf8) else { return }
        try await ws.send(.string(s))
    }

    func callMac(method: String, params: [String: Any] = [:]) async throws -> [String: Any] {
        let id = String(UUID().uuidString.prefix(12))
        let msg: [String: Any] = try await withCheckedThrowingContinuation { cont in
            pendingRpc[id] = cont
            Task {
                do {
                    try await sendRpcFrame(["type": "req", "id": id, "method": method, "params": params])
                } catch {
                    if let c = pendingRpc.removeValue(forKey: id) {
                        c.resume(throwing: error)
                    }
                }
            }
        }
        if let err = msg["error"] as? [String: Any] {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: (err["message"] as? String) ?? "RPC error"])
        }
        return (msg["result"] as? [String: Any]) ?? [:]
    }

    func lanFileDownloadURL(vpath: String, download: Bool = false) -> URL? {
        guard let base = activeLanHttpBase, !currentAuthToken.isEmpty else { return nil }
        var comps = URLComponents(string: base + "/api/mac/fs/download")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "token", value: currentAuthToken),
            URLQueryItem(name: "download", value: download ? "1" : "0")
        ]
        return comps?.url
    }

    func fetchThumbnailData(vpath: String) async -> Data? {
        if let base = activeLanHttpBase, !currentAuthToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/thumbnail")
            comps?.queryItems = [URLQueryItem(name: "path", value: vpath)]
            if let url = comps?.url {
                var req = URLRequest(url: url)
                req.timeoutInterval = 5
                req.setValue("Bearer \(currentAuthToken)", forHTTPHeaderField: "Authorization")
                if let (data, resp) = try? await URLSession.shared.data(for: req),
                   let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                    return data
                }
            }
        }
        if let res = try? await callMac(method: "fs.thumbnail", params: ["path": vpath, "max_size": 320]),
           let b64 = res["data_b64"] as? String {
            return Data(base64Encoded: b64)
        }
        return nil
    }

    func downloadMacFileToTemp(vpath: String, fileName: String) async throws -> URL {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("noborders_preview", isDirectory: true)
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let safe = fileName.replacingOccurrences(of: "/", with: "_")
        let dest = dir.appendingPathComponent(safe.isEmpty ? "file.bin" : safe)
        if FileManager.default.fileExists(atPath: dest.path) {
            try? FileManager.default.removeItem(at: dest)
        }

        if let lanUrl = lanFileDownloadURL(vpath: vpath, download: true) {
            var req = URLRequest(url: lanUrl)
            req.timeoutInterval = 300
            let (tmpUrl, resp) = try await URLSession.shared.download(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                try FileManager.default.moveItem(at: tmpUrl, to: dest)
                return dest
            }
        }

        // Fallback / Relay: 1 MB x 4 pipelined RPC chunks
        let stat = try await callMac(method: "fs.stat", params: ["path": vpath])
        let total = (stat["size"] as? NSNumber)?.intValue ?? 0
        FileManager.default.createFile(atPath: dest.path, contents: nil)
        let handle = try FileHandle(forWritingTo: dest)
        defer { try? handle.close() }

        let chunkSize = 1_048_576
        if total <= chunkSize {
            var offset = 0
            while true {
                let res = try await callMac(method: "fs.read_chunk", params: ["path": vpath, "offset": offset, "length": chunkSize])
                let b64 = (res["data_b64"] as? String) ?? ""
                if let chunk = Data(base64Encoded: b64), !chunk.isEmpty {
                    try handle.write(contentsOf: chunk)
                    offset += chunk.count
                }
                if (res["eof"] as? Bool) ?? true { break }
            }
            return dest
        }

        var offsets: [Int] = []
        var cur = 0
        while cur < total {
            offsets.append(cur)
            cur += chunkSize
        }

        for batchStart in stride(from: 0, to: offsets.count, by: 4) {
            let batch = Array(offsets[batchStart..<min(batchStart + 4, offsets.count)])
            let chunks: [(Int, Data)] = try await withThrowingTaskGroup(of: (Int, Data).self) { group in
                for off in batch {
                    group.addTask {
                        let res = try await self.callMac(method: "fs.read_chunk", params: ["path": vpath, "offset": off, "length": chunkSize])
                        let b64 = (res["data_b64"] as? String) ?? ""
                        return (off, Data(base64Encoded: b64) ?? Data())
                    }
                }
                var out: [(Int, Data)] = []
                for try await pair in group {
                    out.append(pair)
                }
                return out.sorted { $0.0 < $1.0 }
            }
            for (off, data) in chunks where !data.isEmpty {
                try handle.seek(toOffset: UInt64(off))
                try handle.write(contentsOf: data)
            }
        }
        return dest
    }

    func uploadDataToMac(data: Data, destDirVpath: String, fileName: String) async throws {
        let dir = destDirVpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !dir.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Open a destination folder first"])
        }

        if let base = activeLanHttpBase, !currentAuthToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/upload")
            comps?.queryItems = [URLQueryItem(name: "dir", value: dir)]
            if let url = comps?.url {
                let boundary = "NoBordersBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
                var req = URLRequest(url: url)
                req.httpMethod = "POST"
                req.timeoutInterval = 300
                req.setValue("Bearer \(currentAuthToken)", forHTTPHeaderField: "Authorization")
                req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

                var body = Data()
                body.append(Data("--\(boundary)\r\n".utf8))
                body.append(Data("Content-Disposition: form-data; name=\"file\"; filename=\"\(fileName)\"\r\n".utf8))
                body.append(Data("Content-Type: application/octet-stream\r\n\r\n".utf8))
                body.append(data)
                body.append(Data("\r\n--\(boundary)--\r\n".utf8))

                let (_, resp) = try await URLSession.shared.upload(for: req, from: body)
                if let http = resp as? HTTPURLResponse, http.statusCode >= 200 && http.statusCode < 300 {
                    return
                }
            }
        }

        let targetPath = "\(dir)/\(fileName)"
        let chunkSize = 1_048_576
        if data.isEmpty {
            _ = try await callMac(method: "fs.write_chunk", params: [
                "path": targetPath,
                "offset": 0,
                "truncate": true,
                "data_b64": ""
            ])
            return
        }
        var offset = 0
        while offset < data.count {
            let end = min(offset + chunkSize, data.count)
            let slice = data.subdata(in: offset..<end)
            _ = try await callMac(method: "fs.write_chunk", params: [
                "path": targetPath,
                "offset": offset,
                "truncate": offset == 0,
                "data_b64": slice.base64EncodedString()
            ])
            offset = end
        }
    }

    func uploadFileToMac(localURL: URL, destDirVpath: String, fileName: String) async throws {
        let dir = destDirVpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !dir.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Open a destination folder first"])
        }
        let fh = try FileHandle(forReadingFrom: localURL)
        defer { try? fh.close() }
        let attrs = try FileManager.default.attributesOfItem(atPath: localURL.path)
        let total = (attrs[.size] as? NSNumber)?.intValue ?? 0

        if let base = activeLanHttpBase, !currentAuthToken.isEmpty, total <= 32 * 1024 * 1024 {
            let all = try Data(contentsOf: localURL)
            try await uploadDataToMac(data: all, destDirVpath: dir, fileName: fileName)
            return
        }

        let targetPath = "\(dir)/\(fileName)"
        let chunkSize = 1_048_576
        var offset = 0
        while true {
            let chunk = fh.readData(ofLength: chunkSize)
            if chunk.isEmpty && offset > 0 { break }
            _ = try await callMac(method: "fs.write_chunk", params: [
                "path": targetPath,
                "offset": offset,
                "truncate": offset == 0,
                "data_b64": chunk.base64EncodedString()
            ])
            if chunk.isEmpty { break }
            offset += chunk.count
        }
    }

    func syncClipboardIfChanged() async {
        guard isConnected, let text = UIPasteboard.general.string, !text.isEmpty else { return }
        if text != lastSyncedClipboard {
            await pushClipboard(text)
        }
    }

    func pushClipboard(_ text: String) async {
        guard !text.isEmpty else { return }
        lastSyncedClipboard = text
        try? await sendRpcFrame([
            "type": "notify",
            "method": "clipboard.changed",
            "params": ["text": text]
        ])
        if clipboardHistory.first != text {
            clipboardHistory.insert(text, at: 0)
        }
    }
}
