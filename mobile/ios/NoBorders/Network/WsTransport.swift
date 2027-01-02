import CryptoKit
import Foundation

@MainActor
final class WsTransport {
    struct UnlinkSocketContext {
        let sock: URLSessionWebSocketTask
        let key: SymmetricKey?
        let e2eeVersion: Int
        let nextSeq: Int
    }

    private struct PendingRpcEntry {
        let cont: CheckedContinuation<[String: Any], Error>
        let timeoutTask: Task<Void, Never>
    }

    private(set) var wsTask: URLSessionWebSocketTask?
    private var pingTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var pendingRpc: [String: PendingRpcEntry] = [:]
    private var activeSessionKey: SymmetricKey? = nil
    private var activeE2eeVersion: Int = 0
    private var activeTransportMode: String = ""
    private var activeSharedKey: SymmetricKey? = nil
    private var outboundSeq: Int = 0
    private var inboundSeq: Int = 0
    private var sendChainTask: Task<Void, Error>? = nil
    private var latestSendId: UUID? = nil
    private var activeRpcTasks: [UUID: Task<Void, Never>] = [:]
    private static let maxConcurrentInboundRpc = 24
    nonisolated static let defaultRpcTimeoutSeconds: TimeInterval = 60

    func cancelLoopAndSocket(status: String) {
        reconnectTask?.cancel()
        reconnectTask = nil
        pingTask?.cancel()
        pingTask = nil
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
        resetSessionCrypto()
        failAllPendingRpc(reason: status)
    }

    private func resetSessionCrypto() {
        activeSessionKey = nil
        activeE2eeVersion = 0
        activeTransportMode = ""
        activeSharedKey = nil
        outboundSeq = 0
        inboundSeq = 0
        sendChainTask?.cancel()
        sendChainTask = nil
        latestSendId = nil
        for t in activeRpcTasks.values {
            t.cancel()
        }
        activeRpcTasks.removeAll()
    }

    func reconnectNow() {
        wsTask?.cancel(with: .goingAway, reason: nil)
    }

    func clearSocketForUnlink() -> URLSessionWebSocketTask? {
        let old = wsTask
        wsTask = nil
        resetSessionCrypto()
        return old
    }

    func clearSocketForUnlinkContext() -> UnlinkSocketContext? {
        guard let old = wsTask else { return nil }
        let ctx = UnlinkSocketContext(
            sock: old,
            key: activeSessionKey,
            e2eeVersion: activeE2eeVersion,
            nextSeq: outboundSeq + 1
        )
        wsTask = nil
        resetSessionCrypto()
        return ctx
    }

    static func sendUnlinkNotifyAndClose(
        sock: URLSessionWebSocketTask,
        sharedKey: SymmetricKey?,
        e2eeVersion: Int = 1,
        nextSeq: Int = 1
    ) {
        Task {
            let notify: [String: Any] = [
                "type": "notify",
                "method": "peer.unlinked",
                "params": ["reason": "Unlinked by phone"]
            ]
            let wire: [String: Any]
            if let sk = sharedKey {
                if e2eeVersion == 2 {
                    wire = (try? CryptoManager.encryptEnvelopeV2(key: sk, payload: notify, direction: "p2h", seq: max(1, nextSeq))) ?? notify
                } else {
                    wire = (try? CryptoManager.encryptEnvelope(key: sk, payload: notify)) ?? notify
                }
            } else {
                wire = notify
            }
            if let data = try? JSONSerialization.data(withJSONObject: wire),
               let s = String(data: data, encoding: .utf8) {
                try? await sock.send(.string(s))
            }
            sock.cancel(
                with: URLSessionWebSocketTask.CloseCode(rawValue: 4003) ?? .normalClosure,
                reason: Data("Unlinked by phone".utf8)
            )
        }
    }

    func startLoop(step: @escaping @MainActor () async -> Void) {
        guard reconnectTask == nil else { return }
        reconnectTask = Task {
            while !Task.isCancelled {
                await step()
                if Task.isCancelled { break }
                try? await Task.sleep(nanoseconds: 2_000_000_000)
            }
        }
    }

    func failAllPendingRpc(reason: String) {
        let pending = pendingRpc
        pendingRpc.removeAll()
        let err = NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: reason])
        for (_, entry) in pending {
            entry.timeoutTask.cancel()
            entry.cont.resume(throwing: err)
        }
    }

    func sendRpcFrame(_ obj: [String: Any], sharedKey: SymmetricKey?) async throws {
        guard let ws = wsTask else {
            throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "Not connected"])
        }
        let effectiveStaticKey = sharedKey ?? activeSharedKey
        let wire: [String: Any]
        if let sk = activeSessionKey {
            if activeE2eeVersion == 2 {
                outboundSeq += 1
                wire = try CryptoManager.encryptEnvelopeV2(key: sk, payload: obj, direction: "p2h", seq: outboundSeq)
            } else if activeE2eeVersion == 1 {
                wire = try CryptoManager.encryptEnvelope(key: sk, payload: obj)
            } else {
                throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "Invalid E2EE session version"])
            }
        } else if effectiveStaticKey != nil || activeTransportMode == "relay" {
            // Fail closed: never fall back to static v1 or plaintext when keys exist or on relay
            throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "E2EE session not established"])
        } else {
            wire = obj
        }
        let data = try JSONSerialization.data(withJSONObject: wire)
        guard let s = String(data: data, encoding: .utf8) else { return }
        let prev = sendChainTask
        let sendId = UUID()
        latestSendId = sendId
        let sendTask = Task { @MainActor [weak self] in
            _ = try? await prev?.value
            try Task.checkCancellation()
            guard let self, self.wsTask === ws else {
                throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "Connection closed"])
            }
            try await ws.send(.string(s))
        }
        sendChainTask = sendTask
        defer {
            if latestSendId == sendId {
                sendChainTask = nil
            }
        }
        try await withTaskCancellationHandler {
            try await sendTask.value
        } onCancel: {
            sendTask.cancel()
        }
    }

    func callMac(
        method: String,
        params: [String: Any],
        sharedKey: SymmetricKey?,
        timeoutSeconds: TimeInterval = WsTransport.defaultRpcTimeoutSeconds
    ) async throws -> [String: Any] {
        let id = String(UUID().uuidString.prefix(12))
        let msg: [String: Any] = try await withCheckedThrowingContinuation { cont in
            let timeoutTask = Task { @MainActor [weak self] in
                let ns = UInt64(max(1.0, timeoutSeconds) * 1_000_000_000)
                try? await Task.sleep(nanoseconds: ns)
                guard !Task.isCancelled, let self else { return }
                if let entry = self.pendingRpc.removeValue(forKey: id) {
                    let err = NSError(
                        domain: "NoBorders",
                        code: 504,
                        userInfo: [NSLocalizedDescriptionKey: "RPC '\(method)' timed out after \(Int(timeoutSeconds))s"]
                    )
                    entry.cont.resume(throwing: err)
                }
            }
            pendingRpc[id] = PendingRpcEntry(cont: cont, timeoutTask: timeoutTask)
            Task { @MainActor [weak self] in
                guard let self else { return }
                do {
                    try await self.sendRpcFrame(["type": "req", "id": id, "method": method, "params": params], sharedKey: sharedKey)
                } catch {
                    if let entry = self.pendingRpc.removeValue(forKey: id) {
                        entry.timeoutTask.cancel()
                        entry.cont.resume(throwing: error)
                    }
                }
            }
        }
        if let err = msg["error"] as? [String: Any] {
            throw NSError(
                domain: "NoBorders",
                code: (err["status"] as? Int) ?? 400,
                userInfo: [NSLocalizedDescriptionKey: (err["message"] as? String) ?? "RPC error"]
            )
        }
        return (msg["result"] as? [String: Any]) ?? [:]
    }

    static func toWs(_ http: String) -> String {
        let trimmed = http.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if trimmed.hasPrefix("https://") { return "wss://" + trimmed.dropFirst(8) }
        if trimmed.hasPrefix("http://") { return "ws://" + trimmed.dropFirst(7) }
        return trimmed
    }

    static func partitionLanCandidates(_ rawList: [String], includeSynthesizedTls: Bool) -> (https: [String], http: [String]) {
        var seen = Set<String>()
        var httpsList: [String] = []
        var httpList: [String] = []

        for raw in rawList {
            let clean = raw.trimmingCharacters(in: CharacterSet(charactersIn: "/ "))
            guard !clean.isEmpty, seen.insert(clean).inserted else { continue }
            if clean.hasPrefix("https://") {
                httpsList.append(clean)
            } else if clean.hasPrefix("http://") {
                httpList.append(clean)
            }
        }

        if includeSynthesizedTls {
            let existingHttpsHosts: Set<String> = Set(httpsList.compactMap { URLComponents(string: $0)?.host })
            for httpBase in httpList {
                if let host = URLComponents(string: httpBase)?.host, !host.isEmpty, !existingHttpsHosts.contains(host) {
                    let hostPart = host.contains(":") ? "[\(host)]" : host
                    let derived = "https://\(hostPart):8766"
                    if seen.insert(derived).inserted {
                        httpsList.append(derived)
                    }
                }
            }
        }

        return (httpsList, httpList)
    }

    static func probeCandidates(_ urls: [String], macId: String, tlsPin: String?) async -> String? {
        let clean = urls.map { $0.trimmingCharacters(in: CharacterSet(charactersIn: "/ ")) }.filter { !$0.isEmpty }
        guard !clean.isEmpty else { return nil }

        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 0.9
        cfg.timeoutIntervalForResource = 0.9
        let delegate: PinnedTLSDelegate? = tlsPin.flatMap { $0.isEmpty ? nil : PinnedTLSDelegate(expectedSha256Hex: $0) }
        let probeSession = URLSession(configuration: cfg, delegate: delegate, delegateQueue: nil)
        defer { probeSession.finishTasksAndInvalidate() }

        return await withTaskGroup(of: (Int, String)?.self) { group in
            for (idx, base) in clean.enumerated() {
                if base.lowercased().hasPrefix("https://") && PinnedTLSDelegate.normalizeSha256(tlsPin).isEmpty {
                    continue
                }
                group.addTask {
                    guard let u = URL(string: base + "/api/health") else { return nil }
                    var req = URLRequest(url: u)
                    req.timeoutInterval = 0.9
                    guard let (data, resp) = try? await probeSession.data(for: req),
                          let http = resp as? HTTPURLResponse, http.statusCode == 200,
                          let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                          macId.isEmpty || (j["device_id"] as? String) == macId else {
                        return nil
                    }
                    return (idx, base)
                }
            }
            var best: (Int, String)? = nil
            for await res in group {
                if let hit = res {
                    if best == nil || hit.0 < best!.0 {
                        best = hit
                    }
                    if !hit.1.contains("127.0.0.1") {
                        group.cancelAll()
                        return hit.1
                    }
                }
            }
            return best?.1
        }
    }

    static func probeLanBase(
        for host: SavedHost,
        discover: () async -> [[String: Any]],
        onDiscoveredLanUrls: ([String]) -> Void
    ) async -> String? {
        let tlsPin = PinnedTLSDelegate.normalizeSha256(host.tlsCertSha256)
        let hasTlsPin = !tlsPin.isEmpty

        if !host.lanUrls.isEmpty {
            let parts = partitionLanCandidates(host.lanUrls, includeSynthesizedTls: hasTlsPin)
            if hasTlsPin {
                if let httpsHit = await probeCandidates(parts.https, macId: host.macId, tlsPin: tlsPin) {
                    return httpsHit
                }
            }
            if let httpHit = await probeCandidates(parts.http, macId: host.macId, tlsPin: nil) {
                return httpHit
            }
        }

        let discovered = await discover()
        var freshCandidates: [String] = []
        var freshLanUrls: [String] = []
        for entry in discovered {
            if let did = entry["device_id"] as? String, !host.macId.isEmpty, did != host.macId {
                continue
            }
            if let u = entry["https_url"] as? String {
                freshCandidates.append(u)
            }
            if let urls = entry["lan_urls"] as? [String] {
                freshCandidates.append(contentsOf: urls)
                if freshLanUrls.isEmpty { freshLanUrls = urls }
            }
            if let u = entry["http_url"] as? String {
                freshCandidates.append(u)
            }
        }
        guard !freshCandidates.isEmpty else { return nil }
        let freshParts = partitionLanCandidates(freshCandidates, includeSynthesizedTls: hasTlsPin)
        if hasTlsPin {
            if let httpsHit = await probeCandidates(freshParts.https, macId: host.macId, tlsPin: tlsPin) {
                if !freshLanUrls.isEmpty {
                    onDiscoveredLanUrls(freshLanUrls)
                }
                return httpsHit
            }
        }
        if let httpHit = await probeCandidates(freshParts.http, macId: host.macId, tlsPin: nil) {
            if !freshLanUrls.isEmpty {
                onDiscoveredLanUrls(freshLanUrls)
            }
            return httpHit
        }
        return nil
    }

    struct ConnectionCallbacks {
        let isStillActiveHost: (String) -> Bool
        let isPaired: () -> Bool
        let onLanBaseChanged: (String?) -> Void
        let onStatusChanged: (String) -> Void
        let onAuthOk: (_ mode: String, _ lanHttp: String?, _ rawObj: [String: Any]) -> Void
        let onUnauthorized: (_ reason: String) -> Void
        let onHandleRpcRequest: (_ method: String, _ params: [String: Any]) async throws -> Any
        let onClipboardChanged: (_ params: [String: Any]) -> Void
        let onAccessChanged: (_ policy: CanonicalAccessPolicy) -> Void
        let onDisconnected: () -> Void
    }

    static func validateAuthOkAndNegotiate(
        rawObj: [String: Any],
        mode: String,
        sharedKey: SymmetricKey?,
        ephPriv: P256.KeyAgreement.PrivateKey,
        targetMacId: String,
        deviceId: String
    ) throws -> (sessionKey: SymmetricKey?, e2eeVersion: Int) {
        if mode == "relay" && sharedKey == nil {
            throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Relay connection requires E2EE shared key"])
        }
        guard let staticKey = sharedKey else {
            if (rawObj["e2ee"] as? Bool) == true {
                throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Missing local E2EE key"])
            }
            return (nil, 0)
        }

        if let e2eeFlag = rawObj["e2ee"] as? Bool, !e2eeFlag {
            throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Server disabled E2EE despite shared key"])
        }

        let e2eeV: Int
        if let rawV = rawObj["e2ee_v"] {
            guard !(rawV is Bool), let parsedV = rawV as? Int, parsedV == 1 || parsedV == 2 else {
                throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Invalid E2EE version"])
            }
            e2eeV = parsedV
        } else {
            e2eeV = 1
        }
        let peerEphPub = (rawObj["ephemeral_pub_b64"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""

        if e2eeV == 2 {
            guard !peerEphPub.isEmpty else {
                throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Missing server ephemeral key for E2EE v2"])
            }
            let respMacId = (rawObj["mac_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? targetMacId
            let respPeerId = (rawObj["peer_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? deviceId
            let sessionKey = try CryptoManager.deriveSessionKey(
                staticSharedKey: staticKey,
                ephemeralPrivateKey: ephPriv,
                peerEphemeralPublicB64: peerEphPub,
                macId: respMacId,
                peerId: respPeerId
            )
            return (sessionKey, 2)
        } else if e2eeV == 1 && mode != "relay" {
            return (staticKey, 1)
        } else {
            throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Unsupported or downgraded E2EE version"])
        }
    }

    static func decryptInboundMessage(
        rawObj: [String: Any],
        activeSessionKey: SymmetricKey?,
        activeE2eeVersion: Int,
        sharedKey: SymmetricKey?,
        mode: String,
        inboundSeq: inout Int
    ) throws -> [String: Any] {
        if let sk = activeSessionKey {
            if activeE2eeVersion == 2 {
                let decoded = try CryptoManager.decryptEnvelopeV2(
                    key: sk,
                    envelope: rawObj,
                    direction: "h2p",
                    expectedMinSeq: inboundSeq + 1
                )
                inboundSeq = decoded.seq
                return decoded.payload
            } else if activeE2eeVersion == 1 {
                return try CryptoManager.decryptEnvelope(key: sk, envelope: rawObj)
            } else {
                throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Invalid E2EE session version"])
            }
        }
        if sharedKey != nil || mode == "relay" {
            throw NSError(domain: "NoBorders", code: 4003, userInfo: [NSLocalizedDescriptionKey: "Rejected unencrypted frame"])
        }
        return rawObj
    }

    func connectOnce(
        host: SavedHost,
        lanHttp: String?,
        sharedKey: SymmetricKey?,
        deviceInfo: [String: Any],
        wsSessionForLan: (String, String) -> URLSession,
        callbacks: ConnectionCallbacks
    ) async {
        let targetMacId = host.macId
        let token = host.authToken
        let relay = host.relayUrl
        let tlsPin = PinnedTLSDelegate.normalizeSha256(host.tlsCertSha256)

        let mode: String
        let wsUrlStr: String
        let wsSession: URLSession
        if let lan = lanHttp {
            if lan.lowercased().hasPrefix("https://") && tlsPin.isEmpty {
                callbacks.onLanBaseChanged(nil)
                callbacks.onStatusChanged("Disconnected — missing LAN TLS pin")
                return
            }
            mode = "lan"
            callbacks.onLanBaseChanged(lan)
            wsUrlStr = Self.toWs(lan) + "/ws/peer"
            wsSession = wsSessionForLan(lan, tlsPin)
        } else if !relay.isEmpty && !targetMacId.isEmpty {
            guard sharedKey != nil else {
                callbacks.onLanBaseChanged(nil)
                callbacks.onStatusChanged("Disconnected — missing E2EE key for relay")
                return
            }
            mode = "relay"
            callbacks.onLanBaseChanged(nil)
            wsUrlStr = Self.toWs(relay) + "/ws/peer/\(targetMacId)"
            wsSession = URLSession.shared
        } else {
            callbacks.onLanBaseChanged(nil)
            callbacks.onStatusChanged(callbacks.isPaired() ? "Disconnected — retrying…" : "Disconnected")
            return
        }

        guard let url = URL(string: wsUrlStr) else { return }
        resetSessionCrypto()
        activeTransportMode = mode
        activeSharedKey = sharedKey
        let task = wsSession.webSocketTask(with: url)
        task.maximumMessageSize = 16 * 1024 * 1024
        wsTask = task
        task.resume()
        defer {
            if wsTask == nil || wsTask === task {
                pingTask?.cancel()
                pingTask = nil
            }
        }

        let (ephPriv, ephPubB64) = CryptoManager.generateEphemeralKeyPair()
        let authPayload: [String: Any] = [
            "type": "peer_auth",
            "token": token,
            "e2ee": true,
            "ephemeral_pub_b64": ephPubB64,
            "device_info": deviceInfo
        ]
        guard let authData = try? JSONSerialization.data(withJSONObject: authPayload),
              let authStr = String(data: authData, encoding: .utf8) else { return }
        try? await task.send(.string(authStr))

        var authenticated = false
        while !Task.isCancelled && callbacks.isStillActiveHost(targetMacId) {
            do {
                let message = try await task.receive()
                guard case .string(let text) = message,
                      let rawData = text.data(using: .utf8),
                      let rawObj = try JSONSerialization.jsonObject(with: rawData) as? [String: Any] else { continue }

                if !authenticated {
                    if (rawObj["type"] as? String) == "peer_auth_ok" {
                        guard callbacks.isStillActiveHost(targetMacId) else {
                            task.cancel(with: .goingAway, reason: nil)
                            return
                        }
                        do {
                            let negotiated = try Self.validateAuthOkAndNegotiate(
                                rawObj: rawObj,
                                mode: mode,
                                sharedKey: sharedKey,
                                ephPriv: ephPriv,
                                targetMacId: targetMacId,
                                deviceId: PairingClient.ensureDeviceId()
                            )
                            activeSessionKey = negotiated.sessionKey
                            activeE2eeVersion = negotiated.e2eeVersion
                            outboundSeq = 0
                            inboundSeq = 0
                        } catch {
                            task.cancel(with: URLSessionWebSocketTask.CloseCode(rawValue: 4003) ?? .normalClosure, reason: nil)
                            callbacks.onStatusChanged("Disconnected — \(error.localizedDescription)")
                            break
                        }
                        authenticated = true
                        callbacks.onAuthOk(mode, lanHttp, rawObj)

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
                    } else if (rawObj["type"] as? String) == "peer_auth_error" {
                        let errCode = (rawObj["error"] as? String) ?? ""
                        if errCode == "unauthorized" {
                            task.cancel(with: .normalClosure, reason: nil)
                            callbacks.onUnauthorized("Disconnected — unlinked from device")
                            return
                        }
                        task.cancel(with: .normalClosure, reason: nil)
                        callbacks.onStatusChanged("Disconnected — \(errCode.isEmpty ? "auth error" : errCode)")
                        break
                    } else {
                        break
                    }
                    continue
                }

                let msg = try Self.decryptInboundMessage(
                    rawObj: rawObj,
                    activeSessionKey: activeSessionKey,
                    activeE2eeVersion: activeE2eeVersion,
                    sharedKey: sharedKey,
                    mode: mode,
                    inboundSeq: &inboundSeq
                )

                let mtype = msg["type"] as? String ?? ""
                if mtype == "res", let id = msg["id"] as? String, let entry = pendingRpc.removeValue(forKey: id) {
                    entry.timeoutTask.cancel()
                    entry.cont.resume(returning: msg)
                } else if mtype == "req", let id = msg["id"] as? String, let method = msg["method"] as? String {
                    let params = (msg["params"] as? [String: Any]) ?? [:]
                    if activeRpcTasks.count >= Self.maxConcurrentInboundRpc {
                        let busyResp: [String: Any] = [
                            "type": "res",
                            "id": id,
                            "error": ["code": "busy", "status": 429, "message": "Too many concurrent RPC requests"]
                        ]
                        Task { @MainActor [weak self] in
                            guard let self, self.wsTask === task else { return }
                            try? await self.sendRpcFrame(busyResp, sharedKey: sharedKey)
                        }
                        continue
                    }
                    let taskId = UUID()
                    let reqTask = Task { @MainActor [weak self] in
                        defer {
                            self?.activeRpcTasks.removeValue(forKey: taskId)
                        }
                        let resp: [String: Any]
                        do {
                            let res = try await callbacks.onHandleRpcRequest(method, params)
                            resp = ["type": "res", "id": id, "result": res]
                        } catch is CancellationError {
                            return
                        } catch let err as NSError {
                            resp = ["type": "res", "id": id, "error": ["code": "storage_error", "status": err.code, "message": err.localizedDescription]]
                        }
                        guard let self, !Task.isCancelled, self.wsTask === task else { return }
                        try? await self.sendRpcFrame(resp, sharedKey: sharedKey)
                    }
                    activeRpcTasks[taskId] = reqTask
                } else if mtype == "notify" {
                    let method = msg["method"] as? String ?? ""
                    if method == "clipboard.changed" {
                        if let params = msg["params"] as? [String: Any] {
                            callbacks.onClipboardChanged(params)
                        }
                    } else if method == "peer.access_changed" {
                        if let params = msg["params"] as? [String: Any] {
                            let policy = CanonicalAccessPolicy.parse(from: params)
                            callbacks.onAccessChanged(policy)
                        }
                    } else if method == "peer.unlinked" {
                        task.cancel(with: .normalClosure, reason: nil)
                        callbacks.onUnauthorized("Disconnected — unlinked from device")
                        return
                    }
                }
            } catch {
                if task.closeCode.rawValue == 4003 {
                    callbacks.onUnauthorized("Disconnected — unlinked from device")
                    return
                }
                break
            }
        }

        if callbacks.isStillActiveHost(targetMacId) && (wsTask == nil || wsTask === task) {
            pingTask?.cancel()
            pingTask = nil
            if wsTask === task {
                wsTask = nil
                resetSessionCrypto()
            }
            failAllPendingRpc(reason: "Connection lost")
            callbacks.onDisconnected()
        }
    }
}
