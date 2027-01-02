import CryptoKit
import Darwin
import Foundation
#if canImport(UIKit)
import UIKit
#endif

enum PairingClient {
    static let savedHostsKey = "nb.saved_hosts"
    static let activeMacIdKey = "nb.active_mac_id"
    private static let hostSecretAccountPrefix = "nb.host.secrets."

    private struct HostSecretRecord: Codable {
        let authToken: String
        let sharedKeyData: Data?
    }

    struct QrPairingTarget {
        let pin: String?
        let pairToken: String?
        let macUrls: [String]
        let relayUrl: String?
        let macId: String?
        let initialTlsSha256: String?
    }

    static func ensureDeviceId() -> String {
        let account = "nb.device_id"
        let d = UserDefaults.standard
        if let data = CryptoManager.keychainGet(account: account),
           let existing = String(data: data, encoding: .utf8),
           !existing.isEmpty {
            if d.object(forKey: account) != nil {
                d.removeObject(forKey: account)
            }
            return existing
        }
        if let existing = d.string(forKey: account), !existing.isEmpty {
            if CryptoManager.keychainSet(account: account, data: Data(existing.utf8)) {
                d.removeObject(forKey: account)
            }
            return existing
        }
        let fresh = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(16))
        CryptoManager.keychainSet(account: account, data: Data(fresh.utf8))
        d.removeObject(forKey: account)
        return fresh
    }

    static func computeHardwareId() -> String {
        #if canImport(UIKit)
        guard let idfv = UIDevice.current.identifierForVendor?.uuidString, !idfv.isEmpty else {
            return ""
        }
        let digest = SHA256.hash(data: Data("ios:\(idfv)".utf8))
        return digest.prefix(16).map { String(format: "%02x", $0) }.joined()
        #else
        return ""
        #endif
    }

    static func deviceModelString() -> String {
        var sysinfo = utsname()
        uname(&sysinfo)
        let machine = withUnsafePointer(to: &sysinfo.machine) {
            $0.withMemoryRebound(to: CChar.self, capacity: 1) { String(cString: $0) }
        }
        #if canImport(UIKit)
        return machine.isEmpty ? UIDevice.current.model : machine
        #else
        return machine.isEmpty ? "macOS" : machine
        #endif
    }

    static func mergeDuplicateHosts(_ hosts: [SavedHost]) -> [SavedHost] {
        var out: [SavedHost] = []
        for h in hosts {
            let normSha = PinnedTLSDelegate.normalizeSha256(h.tlsCertSha256)
            if let idx = out.firstIndex(where: { existing in
                existing.macId == h.macId ||
                (!normSha.isEmpty && PinnedTLSDelegate.normalizeSha256(existing.tlsCertSha256) == normSha)
            }) {
                var merged = h
                var urls = h.lanUrls
                for u in out[idx].lanUrls where !urls.contains(u) { urls.append(u) }
                merged.lanUrls = urls
                if merged.macName.isEmpty { merged.macName = out[idx].macName }
                if PinnedTLSDelegate.normalizeSha256(merged.tlsCertSha256).isEmpty { merged.tlsCertSha256 = out[idx].tlsCertSha256 }
                if merged.relayUrl.isEmpty { merged.relayUrl = out[idx].relayUrl }
                if merged.sharedKeyData == nil { merged.sharedKeyData = out[idx].sharedKeyData }
                if merged.authToken.isEmpty { merged.authToken = out[idx].authToken }
                merged.readonly = merged.readonly || out[idx].readonly
                out[idx] = merged
            } else {
                out.append(h)
            }
        }
        return out
    }

    static func reconcileActiveMacId(
        currentActiveId: String?,
        previousHosts: [SavedHost],
        mergedHosts: [SavedHost],
        fallbackTlsSha256: String? = nil
    ) -> String? {
        guard !mergedHosts.isEmpty else { return nil }
        let cleanActive = currentActiveId?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        if !cleanActive.isEmpty, mergedHosts.contains(where: { $0.macId == cleanActive }) {
            return cleanActive
        }
        if !cleanActive.isEmpty,
           let prevHost = previousHosts.first(where: { $0.macId == cleanActive }) {
            let prevSha = PinnedTLSDelegate.normalizeSha256(prevHost.tlsCertSha256)
            if !prevSha.isEmpty,
               let match = mergedHosts.first(where: { PinnedTLSDelegate.normalizeSha256($0.tlsCertSha256) == prevSha }) {
                return match.macId
            }
            if !prevHost.authToken.isEmpty,
               let match = mergedHosts.first(where: { $0.authToken == prevHost.authToken }) {
                return match.macId
            }
        }
        let legacySha = PinnedTLSDelegate.normalizeSha256(fallbackTlsSha256)
        if !legacySha.isEmpty,
           let match = mergedHosts.first(where: { PinnedTLSDelegate.normalizeSha256($0.tlsCertSha256) == legacySha }) {
            return match.macId
        }
        return mergedHosts.first?.macId
    }

    static func resolvedTlsShaForAuthMetadata(
        existing: String?,
        incoming: String?,
        transportMode: String
    ) -> String? {
        guard transportMode == "lan" else { return nil }
        let existingNorm = PinnedTLSDelegate.normalizeSha256(existing)
        guard existingNorm.isEmpty else { return nil }
        let incomingNorm = PinnedTLSDelegate.normalizeSha256(incoming)
        return incomingNorm.isEmpty ? nil : incomingNorm
    }

    private static func saveHostSecrets(_ host: SavedHost) {
        let account = hostSecretAccountPrefix + host.macId
        if host.authToken.isEmpty && (host.sharedKeyData?.isEmpty ?? true) {
            CryptoManager.keychainDelete(account: account)
            return
        }
        let rec = HostSecretRecord(authToken: host.authToken, sharedKeyData: host.sharedKeyData)
        if let encoded = try? JSONEncoder().encode(rec) {
            CryptoManager.keychainSet(account: account, data: encoded)
        }
    }

    private static func loadHostSecrets(macId: String) -> HostSecretRecord? {
        guard let data = CryptoManager.keychainGet(account: hostSecretAccountPrefix + macId),
              let rec = try? JSONDecoder().decode(HostSecretRecord.self, from: data) else {
            return nil
        }
        return rec
    }

    static func persistSavedHosts(_ hosts: [SavedHost]) -> [SavedHost] {
        let d = UserDefaults.standard
        let merged = mergeDuplicateHosts(hosts)
        let activeIds = Set(merged.map(\.macId))

        if let prevData = d.data(forKey: savedHostsKey),
           let prevDecoded = try? JSONDecoder().decode([SavedHost].self, from: prevData) {
            for old in prevDecoded where !activeIds.contains(old.macId) {
                CryptoManager.keychainDelete(account: hostSecretAccountPrefix + old.macId)
            }
        }

        for host in merged {
            saveHostSecrets(host)
        }

        let sanitized = merged.map { host in
            SavedHost(
                macId: host.macId,
                macName: host.macName,
                authToken: "",
                sharedKeyData: nil,
                tlsCertSha256: host.tlsCertSha256,
                lanUrls: host.lanUrls,
                relayUrl: host.relayUrl,
                readonly: host.readonly
            )
        }
        if let encoded = try? JSONEncoder().encode(sanitized) {
            d.set(encoded, forKey: savedHostsKey)
        }
        d.removeObject(forKey: "nb.auth_token")
        d.removeObject(forKey: "nb.shared_key")
        return merged
    }

    static func loadSavedHosts() -> [SavedHost] {
        let d = UserDefaults.standard
        if let data = d.data(forKey: savedHostsKey),
           let decoded = try? JSONDecoder().decode([SavedHost].self, from: data) {
            var needsSanitize = d.object(forKey: "nb.auth_token") != nil || d.object(forKey: "nb.shared_key") != nil
            let legacyMacId = (d.string(forKey: "nb.mac_id") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let legacyTok = d.string(forKey: "nb.auth_token") ?? ""
            let legacyKey = d.data(forKey: "nb.shared_key")

            let rehydrated: [SavedHost] = decoded.map { item in
                if !item.authToken.isEmpty || item.sharedKeyData != nil {
                    needsSanitize = true
                }
                let kc = loadHostSecrets(macId: item.macId)
                let fallbackTok = (item.macId == legacyMacId) ? legacyTok : ""
                let fallbackKey = (item.macId == legacyMacId) ? legacyKey : nil
                let resolvedTok = (kc?.authToken.isEmpty == false ? kc?.authToken : nil)
                    ?? (!item.authToken.isEmpty ? item.authToken : fallbackTok)
                let resolvedKey = kc?.sharedKeyData ?? item.sharedKeyData ?? fallbackKey
                return SavedHost(
                    macId: item.macId,
                    macName: item.macName,
                    authToken: resolvedTok,
                    sharedKeyData: resolvedKey,
                    tlsCertSha256: item.tlsCertSha256,
                    lanUrls: item.lanUrls,
                    relayUrl: item.relayUrl,
                    readonly: item.readonly
                )
            }
            if needsSanitize {
                return persistSavedHosts(rehydrated)
            }
            return rehydrated
        }
        if let tok = d.string(forKey: "nb.auth_token"), !tok.isEmpty {
            let legacyMacId = (d.string(forKey: "nb.mac_id") ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let resolvedId = legacyMacId.isEmpty ? "host_\(tok.prefix(8))" : legacyMacId
            let migrated = SavedHost(
                macId: resolvedId,
                macName: d.string(forKey: "nb.mac_name") ?? "Device",
                authToken: tok,
                sharedKeyData: d.data(forKey: "nb.shared_key"),
                tlsCertSha256: d.string(forKey: "nb.tls_cert_sha256"),
                lanUrls: d.stringArray(forKey: "nb.lan_urls") ?? [],
                relayUrl: d.string(forKey: "nb.relay_url") ?? "",
                readonly: d.object(forKey: "nb.readonly") != nil ? d.bool(forKey: "nb.readonly") : true
            )
            let merged = persistSavedHosts([migrated])
            d.set(migrated.macId, forKey: activeMacIdKey)
            return merged
        }
        return []
    }

    static func syncLegacyUserDefaults(for host: SavedHost?) {
        let d = UserDefaults.standard
        // Never duplicate auth tokens or shared E2EE keys into plaintext UserDefaults.
        d.removeObject(forKey: "nb.auth_token")
        d.removeObject(forKey: "nb.shared_key")
        if let host = host {
            d.set(host.macId, forKey: "nb.mac_id")
            d.set(host.macName, forKey: "nb.mac_name")
            d.set(host.lanUrls, forKey: "nb.lan_urls")
            d.set(host.relayUrl, forKey: "nb.relay_url")
            d.set(host.readonly, forKey: "nb.readonly")
            if let sha = host.tlsCertSha256, !sha.isEmpty {
                d.set(sha, forKey: "nb.tls_cert_sha256")
            } else {
                d.removeObject(forKey: "nb.tls_cert_sha256")
            }
        } else {
            for key in ["nb.mac_id", "nb.mac_name", "nb.lan_urls", "nb.relay_url", "nb.tls_cert_sha256", "nb.readonly"] {
                d.removeObject(forKey: key)
            }
        }
    }

    static func discoverLanHosts(timeout: TimeInterval = 0.9) async -> [[String: Any]] {
        await Task.detached(priority: .userInitiated) {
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
                    if let tlsPort = info["tls_port"] as? Int, tlsPort > 0 {
                        info["https_url"] = "https://\(responderIp):\(tlsPort)"
                    }
                }
                let id = (info["device_id"] as? String) ?? (info["responder_ip"] as? String) ?? UUID().uuidString
                if !seenIds.contains(id) {
                    seenIds.insert(id)
                    results.append(info)
                }
            }
            return results
        }.value
    }

    static func parseQrPayload(_ rawText: String) throws -> QrPairingTarget {
        let trimmed = rawText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Empty QR payload"])
        }

        if trimmed.hasPrefix("{"),
           let data = trimmed.data(using: .utf8),
           let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            let jsonSha = (json["tls_cert_sha256"] as? String).flatMap { $0.isEmpty ? nil : $0 }
                ?? (json["fp"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            return QrPairingTarget(
                pin: json["pin"] as? String,
                pairToken: json["pair_token"] as? String,
                macUrls: json["lan_urls"] as? [String] ?? [],
                relayUrl: json["relay_url"] as? String,
                macId: json["mac_id"] as? String,
                initialTlsSha256: jsonSha
            )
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
        let qrTlsSha = comps.queryItems?.first(where: { $0.name == "tls_cert_sha256" && !($0.value ?? "").isEmpty })?.value
            ?? comps.queryItems?.first(where: { $0.name == "fp" && !($0.value ?? "").isEmpty })?.value

        let pathParts = comps.path.split(separator: "/").map(String.init)
        if let rIdx = pathParts.firstIndex(of: "r"), rIdx + 1 < pathParts.count {
            let macId = pathParts[rIdx + 1]
            return QrPairingTarget(
                pin: pin,
                pairToken: pairToken,
                macUrls: [],
                relayUrl: origin,
                macId: macId,
                initialTlsSha256: qrTlsSha
            )
        }

        return QrPairingTarget(
            pin: pin,
            pairToken: pairToken,
            macUrls: [origin],
            relayUrl: nil,
            macId: nil,
            initialTlsSha256: qrTlsSha
        )
    }

    static func completePairingRequest(
        pin: String?,
        pairToken: String?,
        macUrls: [String],
        relayUrl: String?,
        macId: String?,
        initialTlsSha256: String?,
        deviceName: String,
        privateKey: P256.KeyAgreement.PrivateKey
    ) async throws -> SavedHost {
        let deviceId = ensureDeviceId()
        let hwId = computeHardwareId()
        let pubB64 = CryptoManager.spkiBase64(for: privateKey)
        let cleanPin = pin?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let cleanPairToken = pairToken?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let pinOrPairToken = cleanPairToken.isEmpty ? cleanPin : cleanPairToken
        let popTs = Int(Date().timeIntervalSince1970)
        let popMessage = "noborders-pair-pop-v1:\(pinOrPairToken):\(pubB64):\(popTs)"
        let popSigB64 = try CryptoManager.signPop(message: popMessage, privateKey: privateKey)

        var payload: [String: Any] = [
            "device_id": deviceId,
            "device_name": deviceName,
            "platform": "ios",
            "device_model": deviceModelString(),
            "client_type": "native",
            "ecdh_public_b64": pubB64,
            "pop_ts": popTs,
            "pop_sig_b64": popSigB64
        ]
        if !hwId.isEmpty {
            payload["hardware_id"] = hwId
        }
        if !cleanPin.isEmpty {
            payload["pin"] = cleanPin
        }
        if !cleanPairToken.isEmpty {
            payload["pair_token"] = cleanPairToken
        }

        let normInitialSha = PinnedTLSDelegate.normalizeSha256(initialTlsSha256)
        let cleanLanUrls = macUrls
            .map { $0.trimmingCharacters(in: CharacterSet(charactersIn: "/ ")) }
            .filter { !$0.isEmpty }
        let orderedLanUrls: [String]
        if normInitialSha.isEmpty {
            orderedLanUrls = cleanLanUrls.filter { $0.hasPrefix("http://") } + cleanLanUrls.filter { !$0.hasPrefix("http://") }
        } else {
            orderedLanUrls = cleanLanUrls.filter { $0.hasPrefix("https://") } + cleanLanUrls.filter { !$0.hasPrefix("https://") }
        }

        var attemptEndpoints: [(endpoint: String, bodyPayload: [String: Any], isLan: Bool)] = orderedLanUrls.map {
            ($0 + "/api/pair/complete", payload, true)
        }
        if let r = relayUrl?.trimmingCharacters(in: CharacterSet(charactersIn: "/ ")), !r.isEmpty,
           let mid = macId?.trimmingCharacters(in: .whitespacesAndNewlines), !mid.isEmpty {
            var relayPayload = payload
            relayPayload["mac_id"] = mid
            attemptEndpoints.append((r + "/api/relay/pair", relayPayload, false))
        }

        guard !attemptEndpoints.isEmpty else {
            throw NSError(
                domain: "NoBorders",
                code: 400,
                userInfo: [NSLocalizedDescriptionKey: "No host found automatically on Wi-Fi/Hotspot. Enter the Host URL or Relay URL + Host ID, or scan the QR code."]
            )
        }

        var lastError: Error? = nil
        var pairedJson: [String: Any]? = nil

        for attempt in attemptEndpoints {
            guard let url = URL(string: attempt.endpoint) else { continue }
            let isLanHttps = attempt.isLan && url.scheme?.lowercased() == "https"
            if isLanHttps && normInitialSha.isEmpty {
                lastError = NSError(
                    domain: "NoBorders",
                    code: 495,
                    userInfo: [NSLocalizedDescriptionKey: "Missing TLS certificate fingerprint for HTTPS LAN pairing"]
                )
                continue
            }
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.timeoutInterval = 8
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: attempt.bodyPayload)

            let usePinned = isLanHttps && !normInitialSha.isEmpty
            let session: URLSession
            if usePinned {
                let cfg = URLSessionConfiguration.ephemeral
                cfg.timeoutIntervalForRequest = 8
                session = URLSession(
                    configuration: cfg,
                    delegate: PinnedTLSDelegate(expectedSha256Hex: normInitialSha),
                    delegateQueue: nil
                )
            } else {
                session = URLSession.shared
            }
            defer {
                if usePinned {
                    session.finishTasksAndInvalidate()
                }
            }

            do {
                let (data, resp) = try await session.data(for: req)
                guard let http = resp as? HTTPURLResponse,
                      let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                    lastError = NSError(domain: "NoBorders", code: 500, userInfo: [NSLocalizedDescriptionKey: "Bad server response"])
                    continue
                }
                if http.statusCode != 200 {
                    let msg = (json["message"] as? String) ?? "Pairing failed"
                    throw NSError(domain: "NoBorders", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: msg])
                }
                pairedJson = json
                break
            } catch let nsErr as NSError where nsErr.domain == "NoBorders" && nsErr.code == 403 {
                throw nsErr
            } catch {
                lastError = error
            }
        }

        guard let json = pairedJson else {
            throw lastError ?? NSError(domain: "NoBorders", code: 500, userInfo: [NSLocalizedDescriptionKey: "Pairing failed"])
        }

        guard let authToken = json["auth_token"] as? String, !authToken.isEmpty else {
            throw NSError(domain: "NoBorders", code: 500, userInfo: [NSLocalizedDescriptionKey: "Missing auth token in pairing response"])
        }

        let resolvedMacId = (json["mac_id"] as? String).flatMap { $0.isEmpty ? nil : $0 }
            ?? macId?.trimmingCharacters(in: .whitespacesAndNewlines)
            ?? "host_\(authToken.prefix(8))"
        let resolvedMacName = (json["mac_name"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? "Host"
        let resolvedLanUrls = (json["lan_urls"] as? [String]) ?? orderedLanUrls
        let resolvedRelayUrl = (json["relay_url"] as? String) ?? relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let rawTlsSha = (json["tls_cert_sha256"] as? String) ?? initialTlsSha256
        let resolvedTlsSha = PinnedTLSDelegate.normalizeSha256(rawTlsSha)

        // Canonical access_policy first (nested under peer.access_policy or json.access_policy),
        // falling back to top-level readonly only if access_policy is absent; defaults to View Only (true).
        let peerDict = json["peer"] as? [String: Any]
        let resolvedReadOnly: Bool = {
            if let peer = peerDict, peer["access_policy"] is [String: Any] {
                return CanonicalAccessPolicy.parse(from: peer).readonly
            }
            if json["access_policy"] is [String: Any] {
                return CanonicalAccessPolicy.parse(from: json).readonly
            }
            if let peerRo = peerDict?["readonly"] as? Bool {
                return peerRo
            }
            if let topRo = json["readonly"] as? Bool {
                return topRo
            }
            return true
        }()

        var skData: Data? = nil
        if let macPub = json["mac_pub_b64"] as? String, !macPub.isEmpty {
            let sk = try CryptoManager.deriveSharedKey(privateKey: privateKey, peerSpkiBase64: macPub)
            skData = sk.withUnsafeBytes { Data($0) }
        }

        return SavedHost(
            macId: resolvedMacId,
            macName: resolvedMacName,
            authToken: authToken,
            sharedKeyData: skData,
            tlsCertSha256: resolvedTlsSha.isEmpty ? nil : resolvedTlsSha,
            lanUrls: resolvedLanUrls,
            relayUrl: resolvedRelayUrl,
            readonly: resolvedReadOnly
        )
    }
}
