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

    private(set) var wsTask: URLSessionWebSocketTask?
    private var pingTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var pendingRpc: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private var activeSessionKey: SymmetricKey? = nil
    private var activeE2eeVersion: Int = 0
    private var outboundSeq: Int = 0
    private var inboundSeq: Int = 0
    private var sendChainTask: Task<Void, Error>? = nil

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
        outboundSeq = 0
        inboundSeq = 0
        sendChainTask = nil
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
        for (_, cont) in pending {
            cont.resume(throwing: err)
        }
    }

    func sendRpcFrame(_ obj: [String: Any], sharedKey: SymmetricKey?) async throws {
        guard let ws = wsTask else {
            throw NSError(domain: "NoBorders", code: 503, userInfo: [NSLocalizedDescriptionKey: "Not connected"])
        }
        let wire: [String: Any]
        if let sk = activeSessionKey {
            if activeE2eeVersion == 2 {
                outboundSeq += 1
                wire = try CryptoManager.encryptEnvelopeV2(key: sk, payload: obj, direction: "p2h", seq: outboundSeq)
            } else {
                wire = try CryptoManager.encryptEnvelope(key: sk, payload: obj)
            }
        } else if let sk = sharedKey {
            wire = try CryptoManager.encryptEnvelope(key: sk, payload: obj)
        } else {
            wire = obj
        }
        let data = try JSONSerialization.data(withJSONObject: wire)
        guard let s = String(data: data, encoding: .utf8) else { return }
        let prev = sendChainTask
        let sendTask = Task { @MainActor in
            _ = try? await prev?.value
            try await ws.send(.string(s))
        }
        sendChainTask = sendTask
        try await sendTask.value
    }

    func callMac(method: String, params: [String: Any], sharedKey: SymmetricKey?) async throws -> [String: Any] {
        let id = String(UUID().uuidString.prefix(12))
        let msg: [String: Any] = try await withCheckedThrowingContinuation { cont in
            pendingRpc[id] = cont
            Task {
                do {
                    try await sendRpcFrame(["type": "req", "id": id, "method": method, "params": params], sharedKey: sharedKey)
                } catch {
                    if let c = pendingRpc.removeValue(forKey: id) {
                        c.resume(throwing: error)
                    }
                }
            }
        }
        if let err = msg["error"] as? [String: Any] {
            throw NSError(
                domain: "NoBorders",
                code: 400,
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
            mode = "lan"
            callbacks.onLanBaseChanged(lan)
            wsUrlStr = Self.toWs(lan) + "/ws/peer"
            wsSession = wsSessionForLan(lan, tlsPin)
        } else if !relay.isEmpty && !targetMacId.isEmpty {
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
        let task = wsSession.webSocketTask(with: url)
        task.maximumMessageSize = 16 * 1024 * 1024
        wsTask = task
        task.resume()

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
                        if let staticKey = sharedKey {
                            let e2eeV = (!(rawObj["e2ee_v"] is Bool) ? (rawObj["e2ee_v"] as? Int) : nil) ?? 1
                            let peerEphPub = (rawObj["ephemeral_pub_b64"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                            if e2eeV == 2 && !peerEphPub.isEmpty {
                                let respMacId = (rawObj["mac_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? targetMacId
                                let respPeerId = (rawObj["peer_id"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? PairingClient.ensureDeviceId()
                                activeSessionKey = try CryptoManager.deriveSessionKey(
                                    staticSharedKey: staticKey,
                                    ephemeralPrivateKey: ephPriv,
                                    peerEphemeralPublicB64: peerEphPub,
                                    macId: respMacId,
                                    peerId: respPeerId
                                )
                                activeE2eeVersion = 2
                            } else {
                                activeSessionKey = staticKey
                                activeE2eeVersion = 1
                            }
                            outboundSeq = 0
                            inboundSeq = 0
                        } else {
                            activeSessionKey = nil
                            activeE2eeVersion = 0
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

                let msg: [String: Any]
                if let sk = activeSessionKey {
                    if activeE2eeVersion == 2 {
                        let decoded = try CryptoManager.decryptEnvelopeV2(
                            key: sk,
                            envelope: rawObj,
                            direction: "h2p",
                            expectedMinSeq: inboundSeq + 1
                        )
                        inboundSeq = decoded.seq
                        msg = decoded.payload
                    } else {
                        msg = try CryptoManager.decryptEnvelope(key: sk, envelope: rawObj)
                    }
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
                        let res = try await callbacks.onHandleRpcRequest(method, params)
                        resp = ["type": "res", "id": id, "result": res]
                    } catch let err as NSError {
                        resp = ["type": "res", "id": id, "error": ["code": "storage_error", "status": err.code, "message": err.localizedDescription]]
                    }
                    try? await sendRpcFrame(resp, sharedKey: sharedKey)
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
