import CryptoKit
import Darwin
import Foundation

final class UpdateDownloadDelegate: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
    private let destURL: URL
    private let maxBytes: Int64
    private let progressHandler: @Sendable (Double) -> Void
    private let lock = NSLock()
    private var continuation: CheckedContinuation<URL, Error>?
    private var moveError: Error?

    init(
        destURL: URL,
        maxBytes: Int64 = 512 * 1024 * 1024,
        continuation: CheckedContinuation<URL, Error>,
        progressHandler: @escaping @Sendable (Double) -> Void
    ) {
        self.destURL = destURL
        self.maxBytes = maxBytes
        self.continuation = continuation
        self.progressHandler = progressHandler
    }

    func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didWriteData bytesWritten: Int64,
        totalBytesWritten: Int64,
        totalBytesExpectedToWrite: Int64
    ) {
        if totalBytesWritten > maxBytes {
            downloadTask.cancel()
            return
        }
        if totalBytesExpectedToWrite > 0 {
            let pct = min(1.0, max(0.0, Double(totalBytesWritten) / Double(totalBytesExpectedToWrite)))
            progressHandler(pct)
        }
    }

    func urlSession(
        _ session: URLSession,
        downloadTask: URLSessionDownloadTask,
        didFinishDownloadingTo location: URL
    ) {
        do {
            let fm = FileManager.default
            if fm.fileExists(atPath: destURL.path) {
                try fm.removeItem(at: destURL)
            }
            try fm.moveItem(at: location, to: destURL)
        } catch {
            lock.lock()
            moveError = error
            lock.unlock()
        }
    }

    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        didCompleteWithError error: Error?
    ) {
        lock.lock()
        let cont = continuation
        let mErr = moveError
        continuation = nil
        lock.unlock()

        guard let cont else { return }
        if let error {
            cont.resume(throwing: error)
        } else if let mErr {
            cont.resume(throwing: mErr)
        } else if let http = task.response as? HTTPURLResponse, !(200..<300).contains(http.statusCode) {
            cont.resume(throwing: NSError(
                domain: "NoBordersUpdater",
                code: http.statusCode,
                userInfo: [NSLocalizedDescriptionKey: "Download failed (HTTP \(http.statusCode))"]
            ))
        } else {
            cont.resume(returning: destURL)
        }
    }
}

@MainActor
final class HubApiClient {
    let hubPort: Int
    var adminToken: String? = nil

    private var wsTask: URLSessionWebSocketTask? = nil
    private var wsReconnectTask: Task<Void, Never>? = nil
    private var wsGeneration: UInt64 = 0

    private nonisolated static let pathSegmentAllowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-._~"))

    nonisolated static func encodePathSegment(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: pathSegmentAllowed) ?? value
    }

    nonisolated static func isValidSha256Hex(_ value: String?) -> Bool {
        guard let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
              trimmed.count == 64 else {
            return false
        }
        return trimmed.unicodeScalars.allSatisfy { s in
            (s.value >= 48 && s.value <= 57) || (s.value >= 97 && s.value <= 102)
        }
    }

    nonisolated static func isSafeExternalNotesURL(_ url: URL) -> Bool {
        guard let scheme = url.scheme?.lowercased(), scheme == "https",
              let host = url.host, !host.isEmpty else {
            return false
        }
        return true
    }

    static var currentAppVersion: String {
        let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "0.6.9"
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.hasPrefix("v") || cleaned.hasPrefix("V") {
            return String(cleaned.dropFirst())
        }
        return cleaned.isEmpty ? "0.6.9" : cleaned
    }

    init(port: Int) {
        self.hubPort = port
    }

    // MARK: - Auth & Requests

    func fetchBootstrapToken() async -> String? {
        guard let url = URL(string: "http://127.0.0.1:\(hubPort)/api/local/bootstrap") else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 1.2
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let tok = obj["token"] as? String else {
                return nil
            }
            return tok
        } catch {
            return nil
        }
    }

    func authorizedRequest(path: String, method: String = "GET", body: [String: Any]? = nil) -> URLRequest? {
        guard let url = URL(string: "http://127.0.0.1:\(hubPort)\(path)"),
              let token = adminToken else { return nil }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.timeoutInterval = 8
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        return req
    }

    // MARK: - WebSocket Client

    func disconnectWebSocket() {
        wsGeneration &+= 1
        wsReconnectTask?.cancel()
        wsReconnectTask = nil
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
    }

    func connectClientWebSocket(
        onEvent: @escaping @MainActor ([String: Any]) -> Void,
        shouldReconnect: @escaping @MainActor () -> Bool
    ) {
        wsGeneration &+= 1
        let generation = wsGeneration
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsReconnectTask?.cancel()

        wsReconnectTask = Task { [weak self] in
            var backoffNs: UInt64 = 1_000_000_000
            let maxBackoffNs: UInt64 = 30_000_000_000

            while let self, !Task.isCancelled, self.wsGeneration == generation {
                if self.adminToken == nil {
                    self.adminToken = await self.fetchBootstrapToken()
                }
                guard let token = self.adminToken,
                      var comps = URLComponents(string: "ws://127.0.0.1:\(self.hubPort)/ws/client") else {
                    try? await Task.sleep(nanoseconds: backoffNs)
                    backoffNs = min(maxBackoffNs, backoffNs * 2)
                    continue
                }
                comps.queryItems = [URLQueryItem(name: "token", value: token)]
                guard let url = comps.url else { break }

                let task = URLSession.shared.webSocketTask(with: url)
                self.wsTask = task
                task.resume()

                do {
                    while !Task.isCancelled && self.wsGeneration == generation {
                        let msg = try await task.receive()
                        backoffNs = 1_000_000_000
                        if case .string(let text) = msg,
                           let data = text.data(using: .utf8),
                           let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                            onEvent(obj)
                        }
                    }
                    break
                } catch {
                    if self.wsTask === task {
                        self.wsTask = nil
                    }
                    task.cancel(with: .goingAway, reason: nil)
                    guard !Task.isCancelled, self.wsGeneration == generation, shouldReconnect() else {
                        break
                    }
                    if let refreshed = await self.fetchBootstrapToken() {
                        self.adminToken = refreshed
                    }
                    try? await Task.sleep(nanoseconds: backoffNs)
                    backoffNs = min(maxBackoffNs, backoffNs * 2)
                }
            }
        }
    }

    // MARK: - Hub REST APIs

    func fetchNetworkStatus() async throws -> (statusCode: Int, json: [String: Any]?) {
        guard let req = authorizedRequest(path: "/api/network/status") else {
            return (0, nil)
        }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse else { return (0, nil) }
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        return (http.statusCode, obj)
    }

    func fetchPeers() async -> [[String: Any]]? {
        guard let req = authorizedRequest(path: "/api/peers") else { return nil }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let arr = j["peers"] as? [[String: Any]] else { return nil }
            return arr
        } catch {
            return nil
        }
    }

    func fetchClipboardState() async -> (latest: [String: Any]?, history: [[String: Any]])? {
        guard let req = authorizedRequest(path: "/api/clipboard") else { return nil }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
            let latest = j["latest"] as? [String: Any]
            let history = (j["history"] as? [[String: Any]]) ?? []
            return (latest, history)
        } catch {
            return nil
        }
    }

    func fetchLatestClipboard() async -> [String: Any]? {
        await fetchClipboardState()?.latest
    }

    func createPairing() async -> Bool {
        guard let req = authorizedRequest(path: "/api/pair/create", method: "POST", body: [:]) else { return false }
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        } catch {
            return false
        }
    }

    func mountPeerInFinder(peerId: String) async throws -> [String: Any]? {
        guard let req = authorizedRequest(path: "/api/finder/mount", method: "POST", body: ["device_id": peerId, "open": true]) else {
            return nil
        }
        let (data, _) = try await URLSession.shared.data(for: req)
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    func unlinkPeer(peerId: String) async -> Bool {
        let safePeer = Self.encodePathSegment(peerId)
        guard let req = authorizedRequest(path: "/api/peers/\(safePeer)", method: "DELETE") else { return false }
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        } catch {
            return false
        }
    }

    func postPeerAccessPolicy(peerId: String, policy: DeviceAccessPolicy, readonly: Bool? = nil) async -> Bool {
        let payload = policy.toPeerAccessRequestBody(readonlyOverride: readonly)
        let safePeer = Self.encodePathSegment(peerId)
        guard let req = authorizedRequest(path: "/api/peers/\(safePeer)/access", method: "POST", body: payload) else { return false }
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        } catch {
            return false
        }
    }

    func postDefaultAccessPolicy(_ policy: DeviceAccessPolicy, applyToExisting: Bool) async -> Bool {
        let payload = policy.toDefaultAccessRequestBody(applyToExisting: applyToExisting)
        guard let req = authorizedRequest(path: "/api/access/default", method: "POST", body: payload) else { return false }
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        } catch {
            return false
        }
    }

    func clearOfflinePeers() async -> [String: Any]? {
        guard let req = authorizedRequest(path: "/api/peers/offline", method: "DELETE") else { return nil }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        return j
    }

    func setAutoMountFinder(_ enabled: Bool) async -> Bool {
        await setFinderSettings(autoMountFinder: enabled) != nil
    }

    func setAllowPermanentDelete(_ enabled: Bool) async -> [String: Any]? {
        await setFinderSettings(allowPermanentDelete: enabled)
    }

    func setFinderSettings(autoMountFinder: Bool? = nil, allowPermanentDelete: Bool? = nil) async -> [String: Any]? {
        var body: [String: Any] = [:]
        if let autoMountFinder { body["auto_mount_finder"] = autoMountFinder }
        if let allowPermanentDelete { body["allow_permanent_delete"] = allowPermanentDelete }
        guard !body.isEmpty,
              let req = authorizedRequest(path: "/api/finder/settings", method: "POST", body: body) else { return nil }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200 else {
            return nil
        }
        return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
    }

    func fetchDiagnostics() async -> [String: Any]? {
        guard let req = authorizedRequest(path: "/api/diagnostics") else { return nil }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200 else { return nil }
            return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        } catch {
            return nil
        }
    }

    func addSharedRoot(path: String, name: String) async -> [[String: Any]]? {
        guard let req = authorizedRequest(
            path: "/api/mac/roots",
            method: "POST",
            body: ["action": "add", "path": path, "name": name]
        ) else { return nil }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rootArr = j["roots"] as? [[String: Any]] else {
            return nil
        }
        return rootArr
    }

    func removeSharedRoot(id: String) async -> [[String: Any]]? {
        guard let req = authorizedRequest(
            path: "/api/mac/roots",
            method: "POST",
            body: ["action": "remove", "id": id]
        ) else { return nil }
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              let http = resp as? HTTPURLResponse, http.statusCode == 200,
              let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rootArr = j["roots"] as? [[String: Any]] else {
            return nil
        }
        return rootArr
    }

    func sendClipboard(_ text: String) async -> Bool {
        guard let req = authorizedRequest(path: "/api/clipboard", method: "POST", body: ["text": text]) else { return false }
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
        } catch {
            return false
        }
    }

    func uploadPeerFile(peerId: String, destDir: String, fileURL: URL) async throws {
        guard let token = adminToken, !token.isEmpty else {
            throw Self.updaterError("Not authenticated with local Hub")
        }
        let safePeer = Self.encodePathSegment(peerId)
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)/api/peers/\(safePeer)/fs/upload")
        comps?.queryItems = [URLQueryItem(name: "dir", value: destDir)]
        guard let url = comps?.url else {
            throw Self.updaterError("Invalid upload URL")
        }

        let boundary = "NoBordersBoundary-\(UUID().uuidString)"
        let tempBodyURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("nb-upload-\(UUID().uuidString).multipart")
        defer { try? FileManager.default.removeItem(at: tempBodyURL) }

        let filename = fileURL.lastPathComponent.replacingOccurrences(of: "\"", with: "_")
        try await Task.detached(priority: .userInitiated) {
            FileManager.default.createFile(atPath: tempBodyURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
            let outHandle = try FileHandle(forWritingTo: tempBodyURL)
            defer { try? outHandle.close() }
            let header = "--\(boundary)\r\nContent-Disposition: form-data; name=\"file\"; filename=\"\(filename)\"\r\nContent-Type: application/octet-stream\r\n\r\n"
            try outHandle.write(contentsOf: Data(header.utf8))
            let inHandle = try FileHandle(forReadingFrom: fileURL)
            defer { try? inHandle.close() }
            while true {
                let chunk = try inHandle.read(upToCount: 262_144) ?? Data()
                if chunk.isEmpty { break }
                try outHandle.write(contentsOf: chunk)
            }
            let footer = "\r\n--\(boundary)--\r\n"
            try outHandle.write(contentsOf: Data(footer.utf8))
        }.value

        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.timeoutInterval = 300
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

        let (data, resp) = try await URLSession.shared.upload(for: req, fromFile: tempBodyURL)
        guard let http = resp as? HTTPURLResponse else {
            throw Self.updaterError("Invalid upload response")
        }
        guard (200..<300).contains(http.statusCode) else {
            let msg = ((try? JSONSerialization.jsonObject(with: data)) as? [String: Any])?["message"] as? String
            throw Self.updaterError(msg ?? "Upload failed (HTTP \(http.statusCode))")
        }
    }

    func listRemoteEntries(side: String, peerId: String?, path: String) async -> [[String: Any]] {
        let basePath: String
        if side == "peer", let peerId, !peerId.isEmpty {
            basePath = "/api/peers/\(Self.encodePathSegment(peerId))/fs/list"
        } else {
            basePath = "/api/mac/fs/list"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(basePath)")
        comps?.queryItems = [URLQueryItem(name: "path", value: path)]
        guard let url = comps?.url, let token = adminToken else { return [] }
        var req = URLRequest(url: url)
        req.httpMethod = "GET"
        req.timeoutInterval = 8
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let arr = j["entries"] as? [[String: Any]] else { return [] }
            return arr
        } catch {
            return []
        }
    }

    func mintMediaToken(
        side: String,
        peerId: String?,
        path: String,
        ttlSeconds: Int = 300
    ) async -> (token: String, expiresAt: TimeInterval)? {
        var payload: [String: Any] = [
            "side": side,
            "path": path,
            "ttl_seconds": ttlSeconds,
        ]
        if side == "peer", let peerId, !peerId.isEmpty {
            payload["peer_id"] = peerId
        }
        for attempt in 0..<2 {
            if adminToken == nil || attempt > 0 {
                if let tok = await fetchBootstrapToken() {
                    adminToken = tok
                }
            }
            guard let req = authorizedRequest(path: "/api/media/token", method: "POST", body: payload) else {
                continue
            }
            do {
                let (data, resp) = try await URLSession.shared.data(for: req)
                guard let http = resp as? HTTPURLResponse else { continue }
                if http.statusCode == 401 && attempt == 0 {
                    continue
                }
                guard http.statusCode == 200,
                      let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                      let tok = j["media_token"] as? String, !tok.isEmpty else {
                    return nil
                }
                let exp = (j["expires_at"] as? NSNumber)?.doubleValue ?? (Date().timeIntervalSince1970 + Double(ttlSeconds))
                return (tok, exp)
            } catch {
                return nil
            }
        }
        return nil
    }

    func mediaDownloadRequest(side: String, peerId: String?, vpath: String, download: Bool = true) -> URLRequest? {
        guard let token = adminToken, !token.isEmpty else { return nil }
        let route: String
        if side == "peer", let peerId, !peerId.isEmpty {
            route = "/api/peers/\(Self.encodePathSegment(peerId))/fs/download"
        } else {
            route = "/api/mac/fs/download"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(route)")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "download", value: download ? "1" : "0"),
        ]
        guard let url = comps?.url else { return nil }
        var req = URLRequest(url: url)
        req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        return req
    }

    func mediaStreamURL(side: String, peerId: String?, vpath: String, mediaToken: String) -> URL? {
        guard !mediaToken.isEmpty else { return nil }
        let route: String
        if side == "peer", let peerId, !peerId.isEmpty {
            route = "/api/peers/\(Self.encodePathSegment(peerId))/fs/download"
        } else {
            route = "/api/mac/fs/download"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(route)")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "download", value: "0"),
            URLQueryItem(name: "media_token", value: mediaToken),
        ]
        return comps?.url
    }

    func mediaHlsURL(side: String, peerId: String?, vpath: String, mediaToken: String) -> URL? {
        guard !mediaToken.isEmpty else { return nil }
        let route: String
        if side == "peer", let peerId, !peerId.isEmpty {
            route = "/api/peers/\(Self.encodePathSegment(peerId))/fs/hls/playlist.m3u8"
        } else {
            route = "/api/mac/fs/hls/playlist.m3u8"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(route)")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "media_token", value: mediaToken),
        ]
        return comps?.url
    }

    // MARK: - Release Fetch & Download

    func fetchLatestRelease(manifestURLString: String, apiURLString: String) async throws -> ReleaseCandidate {
        let appVersion = Self.currentAppVersion
        if let manifestURL = try? Self.validateUpdateURL(manifestURLString) {
            var req = URLRequest(url: manifestURL)
            req.timeoutInterval = 12
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("NoBorders/\(appVersion)", forHTTPHeaderField: "User-Agent")

            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse,
               http.statusCode == 200,
               let parsed = Self.parseReleaseManifest(data: data) {
                return parsed
            }
        }

        let apiURL = try Self.validateUpdateURL(apiURLString)
        var req = URLRequest(url: apiURL)
        req.timeoutInterval = 12
        req.cachePolicy = .reloadIgnoringLocalCacheData
        req.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        req.setValue("NoBorders/\(appVersion)", forHTTPHeaderField: "User-Agent")

        let (data, resp) = try await URLSession.shared.data(for: req)
        guard let http = resp as? HTTPURLResponse else {
            throw Self.updaterError("Invalid response from GitHub")
        }
        guard http.statusCode == 200 else {
            throw Self.updaterError("GitHub returned HTTP \(http.statusCode)")
        }
        guard let parsed = Self.parseGitHubRelease(data: data) else {
            throw Self.updaterError("Invalid release metadata from GitHub")
        }
        return parsed
    }

    func downloadUpdateZip(
        from url: URL,
        to destURL: URL,
        progressHandler: @escaping @Sendable (Double) -> Void
    ) async throws -> URL {
        let userAgent = "NoBorders/\(Self.currentAppVersion)"
        return try await withCheckedThrowingContinuation { continuation in
            let delegate = UpdateDownloadDelegate(destURL: destURL, continuation: continuation, progressHandler: progressHandler)
            let config = URLSessionConfiguration.ephemeral
            config.timeoutIntervalForRequest = 30
            config.timeoutIntervalForResource = 600
            let session = URLSession(configuration: config, delegate: delegate, delegateQueue: nil)
            var req = URLRequest(url: url)
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue(userAgent, forHTTPHeaderField: "User-Agent")
            let task = session.downloadTask(with: req)
            task.resume()
            session.finishTasksAndInvalidate()
        }
    }

    // MARK: - Updater Helpers

    nonisolated static func updaterError(_ message: String) -> NSError {
        NSError(domain: "NoBordersUpdater", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }

    nonisolated static func validateUpdateURL(_ raw: String) throws -> URL {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: trimmed),
              let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased(),
              !host.isEmpty else {
            throw updaterError("Invalid update URL")
        }
        if scheme == "https" {
            return url
        }
        if scheme == "http" && (host == "127.0.0.1" || host == "localhost" || host == "::1") {
            return url
        }
        throw updaterError("Insecure update URL rejected")
    }

    nonisolated static func stripVersionPrefix(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.hasPrefix("v") || s.hasPrefix("V") {
            s.removeFirst()
        }
        return s
    }

    nonisolated static func parseVersionTuple(_ raw: String) -> ([Int], String) {
        let cleaned = stripVersionPrefix(raw)
        if cleaned.isEmpty {
            return ([0, 0, 0], "")
        }
        let parts = cleaned.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        let core = String(parts[0])
        let pre = parts.count > 1 ? String(parts[1]).trimmingCharacters(in: .whitespacesAndNewlines).lowercased() : ""
        var nums: [Int] = core.split(separator: ".").map { seg in
            let digits = seg.trimmingCharacters(in: .whitespaces).prefix { $0.isNumber }
            return Int(digits) ?? 0
        }
        while nums.count < 3 {
            nums.append(0)
        }
        return (nums, pre)
    }

    nonisolated static func isNewerVersion(current: String, candidate: String) -> Bool {
        let (curNumsRaw, curPre) = parseVersionTuple(current)
        let (candNumsRaw, candPre) = parseVersionTuple(candidate)
        let count = max(curNumsRaw.count, candNumsRaw.count)
        let curNums = curNumsRaw + Array(repeating: 0, count: max(0, count - curNumsRaw.count))
        let candNums = candNumsRaw + Array(repeating: 0, count: max(0, count - candNumsRaw.count))

        for i in 0..<count {
            if candNums[i] != curNums[i] {
                return candNums[i] > curNums[i]
            }
        }
        if !curPre.isEmpty && candPre.isEmpty {
            return true
        }
        if curPre.isEmpty && !candPre.isEmpty {
            return false
        }
        if curPre == candPre {
            return false
        }
        return comparePrerelease(curPre, candPre) < 0
    }

    private nonisolated static func comparePrerelease(_ lhs: String, _ rhs: String) -> Int {
        let lhsParts = lhs.split(separator: ".", omittingEmptySubsequences: false).map(String.init)
        let rhsParts = rhs.split(separator: ".", omittingEmptySubsequences: false).map(String.init)
        let shared = min(lhsParts.count, rhsParts.count)
        for i in 0..<shared {
            let l = lhsParts[i]
            let r = rhsParts[i]
            if l == r { continue }
            let lAllDigits = !l.isEmpty && l.unicodeScalars.allSatisfy { $0.value >= 48 && $0.value <= 57 }
            let rAllDigits = !r.isEmpty && r.unicodeScalars.allSatisfy { $0.value >= 48 && $0.value <= 57 }
            if lAllDigits && rAllDigits {
                let lNum = Int(l) ?? 0
                let rNum = Int(r) ?? 0
                if lNum != rNum {
                    return lNum < rNum ? -1 : 1
                }
                if l.count != r.count {
                    return l.count < r.count ? -1 : 1
                }
            } else if lAllDigits != rAllDigits {
                // SemVer 2.0.0: numeric identifiers have lower precedence than non-numeric
                return lAllDigits ? -1 : 1
            } else {
                return l < r ? -1 : 1
            }
        }
        if lhsParts.count != rhsParts.count {
            return lhsParts.count < rhsParts.count ? -1 : 1
        }
        return 0
    }

    nonisolated static func parseReleaseManifest(data: Data) -> ReleaseCandidate? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        let rawVer = (obj["version"] as? String) ?? (obj["tag"] as? String) ?? ""
        let version = stripVersionPrefix(rawVer)
        guard !version.isEmpty else { return nil }
        let notes = obj["release_notes_url"] as? String
        let assets = obj["assets"] as? [String: Any]
        let mac = assets?["macos"] as? [String: Any]
        let macUrl = mac?["url"] as? String
        let macSha = (mac?["sha256"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return ReleaseCandidate(
            version: version,
            releaseNotesUrl: notes,
            macAssetUrl: macUrl,
            macAssetSha256: macSha
        )
    }

    nonisolated static func parseGitHubRelease(data: Data) -> ReleaseCandidate? {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        let tag = (obj["tag_name"] as? String) ?? ""
        let version = stripVersionPrefix(tag)
        guard !version.isEmpty else { return nil }
        let notes = obj["html_url"] as? String
        let assets = obj["assets"] as? [[String: Any]] ?? []
        let macAsset = assets.first { ($0["name"] as? String) == "NoBorders-macOS.zip" }
        let macUrl = macAsset?["browser_download_url"] as? String
        var macSha: String? = nil
        if let digest = macAsset?["digest"] as? String {
            let trimmed = digest.trimmingCharacters(in: .whitespacesAndNewlines)
            if trimmed.lowercased().hasPrefix("sha256:"), let idx = trimmed.firstIndex(of: ":") {
                macSha = String(trimmed[trimmed.index(after: idx)...]).lowercased()
            }
        }
        return ReleaseCandidate(
            version: version,
            releaseNotesUrl: notes,
            macAssetUrl: macUrl,
            macAssetSha256: macSha
        )
    }

    nonisolated static func sha256Hex(of fileURL: URL) throws -> String {
        let handle = try FileHandle(forReadingFrom: fileURL)
        defer { try? handle.close() }
        var hasher = SHA256()
        while true {
            let chunk = try handle.read(upToCount: 262_144) ?? Data()
            if chunk.isEmpty { break }
            hasher.update(data: chunk)
        }
        let digest = hasher.finalize()
        return digest.map { String(format: "%02x", $0) }.joined()
    }

    nonisolated static func runSyncProcess(executable: String, arguments: [String]) throws {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: executable)
        proc.arguments = arguments
        let errPipe = Pipe()
        proc.standardError = errPipe
        try proc.run()
        let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
        proc.waitUntilExit()
        if proc.terminationStatus != 0 {
            let errMsg = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            throw updaterError(errMsg.isEmpty ? "Command \(executable) failed (\(proc.terminationStatus))" : errMsg)
        }
    }

    nonisolated static func findExtractedApp(in stagedDir: URL) -> URL? {
        let direct = stagedDir.appendingPathComponent("NoBorders.app", isDirectory: true)
        var isDir: ObjCBool = false
        if FileManager.default.fileExists(atPath: direct.path, isDirectory: &isDir), isDir.boolValue {
            return direct
        }
        if let enumerator = FileManager.default.enumerator(
            at: stagedDir,
            includingPropertiesForKeys: [.isDirectoryKey],
            options: [.skipsHiddenFiles]
        ) {
            for case let item as URL in enumerator {
                if item.lastPathComponent == "NoBorders.app" {
                    var subDir: ObjCBool = false
                    if FileManager.default.fileExists(atPath: item.path, isDirectory: &subDir), subDir.boolValue {
                        return item
                    }
                }
                if item.pathExtension == "app" {
                    enumerator.skipDescendants()
                }
            }
        }
        return nil
    }

    nonisolated static func shellQuote(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    nonisolated static func isTranslocatedPath(_ path: String) -> Bool {
        path.contains("/AppTranslocation/")
    }

    private nonisolated static func isVolumeReadOnly(_ url: URL) -> Bool {
        (try? url.resourceValues(forKeys: [.volumeIsReadOnlyKey]).volumeIsReadOnly) == true
    }

    private nonisolated static func resolveOriginalURLFromTranslocation(_ url: URL) -> (isTranslocated: Bool, originalURL: URL?) {
        guard let handle = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY) else {
            return (isTranslocatedPath(url.path), nil)
        }
        defer { dlclose(handle) }

        typealias IsTranslocatedFn = @convention(c) (CFURL, UnsafeMutablePointer<ObjCBool>, UnsafeMutablePointer<Unmanaged<CFError>?>?) -> Bool
        typealias CreateOriginalPathFn = @convention(c) (CFURL, UnsafeMutablePointer<Unmanaged<CFError>?>?) -> Unmanaged<CFURL>?

        var flagged = false
        if let isTransSym = dlsym(handle, "SecTranslocateIsTranslocatedURL") {
            let isTransFn = unsafeBitCast(isTransSym, to: IsTranslocatedFn.self)
            var isTrans: ObjCBool = false
            if isTransFn(url as CFURL, &isTrans, nil) {
                flagged = isTrans.boolValue
            }
        }
        let isTranslocated = flagged || isTranslocatedPath(url.path)
        guard isTranslocated else {
            return (false, nil)
        }
        guard let origSym = dlsym(handle, "SecTranslocateCreateOriginalPathForURL") else {
            return (true, nil)
        }
        let origFn = unsafeBitCast(origSym, to: CreateOriginalPathFn.self)
        guard let origCF = origFn(url as CFURL, nil)?.takeRetainedValue() else {
            return (true, nil)
        }
        let origURL = origCF as URL
        if origURL.standardizedFileURL.path == url.standardizedFileURL.path || isTranslocatedPath(origURL.path) {
            return (true, nil)
        }
        return (true, origURL)
    }

    nonisolated static func resolveUpdateTargetURL(
        launchedBundleURL: URL,
        isTranslocated: Bool,
        originalURL: URL?,
        isReadOnly: (URL) -> Bool,
        fileExists: (String) -> Bool,
        fallbackAppURL: URL = URL(fileURLWithPath: "/Applications/NoBorders.app", isDirectory: true)
    ) -> URL {
        let launched = launchedBundleURL.resolvingSymlinksInPath().standardizedFileURL
        let fallback = fallbackAppURL.standardizedFileURL

        if isTranslocated || isTranslocatedPath(launched.path) {
            if let orig = originalURL?.resolvingSymlinksInPath().standardizedFileURL,
               !isTranslocatedPath(orig.path),
               orig.pathExtension == "app",
               fileExists(orig.path),
               !isReadOnly(orig) {
                return orig
            }
            return fallback
        }

        let path = launched.path
        let inTempDir = path.hasPrefix("/private/var/folders/")
            || path.hasPrefix("/var/folders/")
            || path.hasPrefix("/private/tmp/")
            || path.hasPrefix("/tmp/")
        if isReadOnly(launched) || inTempDir {
            return fallback
        }
        return launched
    }

    nonisolated static func resolveUpdateTargetURL(for launchedBundleURL: URL) -> URL {
        let (isTranslocated, originalURL) = resolveOriginalURLFromTranslocation(launchedBundleURL)
        return resolveUpdateTargetURL(
            launchedBundleURL: launchedBundleURL,
            isTranslocated: isTranslocated,
            originalURL: originalURL,
            isReadOnly: { isVolumeReadOnly($0) },
            fileExists: { FileManager.default.fileExists(atPath: $0) }
        )
    }

    nonisolated static func writeUpdaterScript(
        updatesDir: URL,
        stagedAppURL: URL,
        stagedDir: URL,
        zipURL: URL,
        targetAppURL: URL,
        launchedAppURL: URL,
        parentPid: Int32,
        expectedZipSha256: String? = nil
    ) throws -> URL {
        let fm = FileManager.default
        let normalizedSha: String
        if let rawSha = expectedZipSha256?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased(),
           !rawSha.isEmpty {
            guard isValidSha256Hex(rawSha) else {
                throw updaterError("Invalid expected ZIP SHA-256")
            }
            normalizedSha = rawSha
        } else {
            normalizedSha = ""
        }

        let targetParent = targetAppURL.deletingLastPathComponent()
        let parentWritable = fm.isWritableFile(atPath: targetParent.path)
        let targetWritable = !fm.fileExists(atPath: targetAppURL.path) || fm.isWritableFile(atPath: targetAppURL.path)
        let needsAdmin = !(parentWritable && targetWritable)
        let scriptURL = updatesDir.appendingPathComponent("apply_update.sh")
        let logFileURL = updatesDir.appendingPathComponent("updater.log")
        let lsregisterPath = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

        let swapBlock: String
        if needsAdmin {
            swapBlock = """
            if /usr/bin/osascript - "$ZIP_FILE" "$STAGED_APP" "$TARGET_APP" "$EXPECTED_ZIP_SHA256" <<'APPLESCRIPT'
            on run argv
              set zipArg to quoted form of (item 1 of argv)
              set stagedArg to quoted form of (item 2 of argv)
              set targetArg to quoted form of (item 3 of argv)
              set shaArg to quoted form of (item 4 of argv)
              set rootCmd to "/bin/sh -c 'set -u; ZIP_SRC=\"$1\"; SRC=\"$2\"; DST=\"$3\"; EXP_SHA=\"$4\"; TMP_DIR=$(/usr/bin/mktemp -d /tmp/noborders-upd.XXXXXX) || exit 1; /bin/chmod 700 \"$TMP_DIR\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; if [ -n \"$EXP_SHA\" ]; then [ -f \"$ZIP_SRC\" ] || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; ROOT_ZIP=\"$TMP_DIR/update.zip\"; /bin/cp \"$ZIP_SRC\" \"$ROOT_ZIP\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; GOT_SHA=$(/usr/bin/shasum -a 256 \"$ROOT_ZIP\" | /usr/bin/awk \"{print \\$1}\"); [ \"$GOT_SHA\" = \"$EXP_SHA\" ] || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; /bin/mkdir -p \"$TMP_DIR/extract\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; /usr/bin/ditto -xk \"$ROOT_ZIP\" \"$TMP_DIR/extract\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; if [ -d \"$TMP_DIR/extract/NoBorders.app\" ]; then ROOT_COPY=\"$TMP_DIR/extract/NoBorders.app\"; else ROOT_COPY=$(/usr/bin/find \"$TMP_DIR/extract\" -maxdepth 3 -name \"NoBorders.app\" -type d | /usr/bin/head -n 1); fi; [ -n \"$ROOT_COPY\" ] && [ -d \"$ROOT_COPY\" ] || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; else ROOT_COPY=\"$TMP_DIR/NoBorders.app\"; /usr/bin/ditto \"$SRC\" \"$ROOT_COPY\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; fi; /usr/bin/xattr -dr com.apple.quarantine \"$ROOT_COPY\" 2>/dev/null || true; /usr/bin/xattr -cr \"$ROOT_COPY\" 2>/dev/null || true; /usr/bin/codesign --verify --deep --strict \"$ROOT_COPY\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; BUNDLE_ID=$(/usr/libexec/PlistBuddy -c \"Print :CFBundleIdentifier\" \"$ROOT_COPY/Contents/Info.plist\" 2>/dev/null || true); [ \"$BUNDLE_ID\" = \"com.noborders.app\" ] || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; BACKUP=\"${DST}.nb-backup.$$\"; /bin/rm -rf \"$BACKUP\"; if [ -e \"$DST\" ]; then /bin/mv \"$DST\" \"$BACKUP\" || { /bin/rm -rf \"$TMP_DIR\"; exit 1; }; fi; if /usr/bin/ditto \"$ROOT_COPY\" \"$DST\"; then /bin/rm -rf \"$BACKUP\" \"$TMP_DIR\"; exit 0; else /bin/rm -rf \"$DST\"; [ -e \"$BACKUP\" ] && /bin/mv \"$BACKUP\" \"$DST\"; /bin/rm -rf \"$TMP_DIR\"; exit 1; fi' _ " & zipArg & " " & stagedArg & " " & targetArg & " " & shaArg
              do shell script rootCmd with administrator privileges
            end run
            APPLESCRIPT
            then
              if [ -x "$LSREG" ]; then
                if [ "$LAUNCHED_APP" != "$TARGET_APP" ]; then
                  "$LSREG" -u "$LAUNCHED_APP" 2>/dev/null || true
                fi
                "$LSREG" -f "$TARGET_APP" 2>/dev/null || true
              fi
              rm -rf "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
              echo "Update complete; launching $TARGET_APP"
              /usr/bin/open "$TARGET_APP"
            else
              echo "Administrator authorization failed or was cancelled"
              rm -f "$SELF_SCRIPT"
              if [ -e "$TARGET_APP" ]; then
                /usr/bin/open "$TARGET_APP" 2>/dev/null || true
              elif [ -e "$LAUNCHED_APP" ]; then
                /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
              fi
              exit 1
            fi
            """
        } else {
            swapBlock = """
            TMP_DIR=$(/usr/bin/mktemp -d /tmp/noborders-upd.XXXXXX) || exit 1
            /bin/chmod 700 "$TMP_DIR" || { /bin/rm -rf "$TMP_DIR"; exit 1; }
            VERIFIED_APP=""
            if [ -n "$EXPECTED_ZIP_SHA256" ]; then
              if [ ! -f "$ZIP_FILE" ]; then
                echo "Update ZIP missing before install"
                /bin/rm -rf "$TMP_DIR"
                exit 1
              fi
              TMP_ZIP="$TMP_DIR/update.zip"
              /bin/cp "$ZIP_FILE" "$TMP_ZIP" || { /bin/rm -rf "$TMP_DIR"; exit 1; }
              ACTUAL_SHA=$(/usr/bin/shasum -a 256 "$TMP_ZIP" | /usr/bin/awk '{print $1}')
              if [ "$ACTUAL_SHA" != "$EXPECTED_ZIP_SHA256" ]; then
                echo "ZIP SHA-256 verification failed before swap"
                /bin/rm -rf "$TMP_DIR" "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
                exit 1
              fi
              /bin/mkdir -p "$TMP_DIR/extract" || { /bin/rm -rf "$TMP_DIR"; exit 1; }
              /usr/bin/ditto -xk "$TMP_ZIP" "$TMP_DIR/extract" || { /bin/rm -rf "$TMP_DIR"; exit 1; }
              if [ -d "$TMP_DIR/extract/NoBorders.app" ]; then
                VERIFIED_APP="$TMP_DIR/extract/NoBorders.app"
              else
                VERIFIED_APP=$(/usr/bin/find "$TMP_DIR/extract" -maxdepth 3 -name "NoBorders.app" -type d | /usr/bin/head -n 1)
              fi
              if [ -z "$VERIFIED_APP" ] || [ ! -d "$VERIFIED_APP" ]; then
                echo "NoBorders.app missing after verified ZIP extraction"
                /bin/rm -rf "$TMP_DIR" "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
                exit 1
              fi
            else
              VERIFIED_APP="$TMP_DIR/NoBorders.app"
              /usr/bin/ditto "$STAGED_APP" "$VERIFIED_APP" || { /bin/rm -rf "$TMP_DIR"; exit 1; }
            fi

            /usr/bin/xattr -dr com.apple.quarantine "$VERIFIED_APP" 2>/dev/null || true
            /usr/bin/xattr -cr "$VERIFIED_APP" 2>/dev/null || true
            if ! /usr/bin/codesign --verify --deep --strict "$VERIFIED_APP"; then
              echo "Code signature verification failed on verified app"
              /bin/rm -rf "$TMP_DIR" "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
              if [ -e "$TARGET_APP" ]; then
                /usr/bin/open "$TARGET_APP" 2>/dev/null || true
              elif [ -e "$LAUNCHED_APP" ]; then
                /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
              fi
              exit 1
            fi
            BUNDLE_ID=$(/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" "$VERIFIED_APP/Contents/Info.plist" 2>/dev/null || true)
            if [ "$BUNDLE_ID" != "com.noborders.app" ]; then
              echo "Bundle identifier verification failed ($BUNDLE_ID)"
              /bin/rm -rf "$TMP_DIR" "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
              if [ -e "$TARGET_APP" ]; then
                /usr/bin/open "$TARGET_APP" 2>/dev/null || true
              elif [ -e "$LAUNCHED_APP" ]; then
                /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
              fi
              exit 1
            fi

            BACKUP_APP="${TARGET_APP}.nb-backup.$$"
            rm -rf "$BACKUP_APP"
            if [ -e "$TARGET_APP" ]; then
              if ! mv "$TARGET_APP" "$BACKUP_APP"; then
                echo "Failed to move current bundle to backup"
                /bin/rm -rf "$TMP_DIR"
                if [ -e "$TARGET_APP" ]; then
                  /usr/bin/open "$TARGET_APP" 2>/dev/null || true
                elif [ -e "$LAUNCHED_APP" ]; then
                  /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
                fi
                exit 1
              fi
            fi
            if /usr/bin/ditto "$VERIFIED_APP" "$TARGET_APP"; then
              rm -rf "$BACKUP_APP" "$TMP_DIR"
              /usr/bin/xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true
              /usr/bin/xattr -cr "$TARGET_APP" 2>/dev/null || true
              if [ -x "$LSREG" ]; then
                if [ "$LAUNCHED_APP" != "$TARGET_APP" ]; then
                  "$LSREG" -u "$LAUNCHED_APP" 2>/dev/null || true
                fi
                "$LSREG" -f "$TARGET_APP" 2>/dev/null || true
              fi
              rm -rf "$STAGED_DIR" "$ZIP_FILE" "$SELF_SCRIPT"
              echo "Update complete; launching $TARGET_APP"
              /usr/bin/open "$TARGET_APP"
            else
              echo "Failed to install staged bundle; restoring previous bundle"
              rm -rf "$TARGET_APP"
              if [ -e "$BACKUP_APP" ]; then
                mv "$BACKUP_APP" "$TARGET_APP"
              fi
              /bin/rm -rf "$TMP_DIR"
              if [ -e "$TARGET_APP" ]; then
                /usr/bin/open "$TARGET_APP" 2>/dev/null || true
              elif [ -e "$LAUNCHED_APP" ]; then
                /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
              fi
              exit 1
            fi
            """
        }

        let body = """
        #!/bin/sh
        set -u
        PARENT_PID=\(parentPid)
        STAGED_APP=\(shellQuote(stagedAppURL.path))
        STAGED_DIR=\(shellQuote(stagedDir.path))
        ZIP_FILE=\(shellQuote(zipURL.path))
        TARGET_APP=\(shellQuote(targetAppURL.path))
        LAUNCHED_APP=\(shellQuote(launchedAppURL.standardizedFileURL.path))
        EXPECTED_ZIP_SHA256=\(shellQuote(normalizedSha))
        LSREG=\(shellQuote(lsregisterPath))
        LOG_FILE=\(shellQuote(logFileURL.path))
        SELF_SCRIPT=\(shellQuote(scriptURL.path))

        exec >> "$LOG_FILE" 2>&1
        echo "--- NoBorders updater started at $(date) ---"
        echo "Target: $TARGET_APP (launched from: $LAUNCHED_APP)"

        i=0
        while [ "$i" -lt 120 ]; do
          if ! kill -0 "$PARENT_PID" 2>/dev/null; then
            break
          fi
          sleep 0.25
          i=$((i + 1))
        done
        sleep 0.3

        /usr/bin/xattr -dr com.apple.quarantine "$STAGED_APP" 2>/dev/null || true
        /usr/bin/xattr -cr "$STAGED_APP" 2>/dev/null || true

        \(swapBlock)
        """

        let tmpScriptURL = updatesDir.appendingPathComponent("apply_update.\(UUID().uuidString).sh")
        guard fm.createFile(
            atPath: tmpScriptURL.path,
            contents: Data(body.utf8),
            attributes: [.posixPermissions: 0o700]
        ) else {
            throw updaterError("Failed to write updater script")
        }
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tmpScriptURL.path)
        if fm.fileExists(atPath: scriptURL.path) {
            try fm.removeItem(at: scriptURL)
        }
        try fm.moveItem(at: tmpScriptURL, to: scriptURL)
        try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: scriptURL.path)
        return scriptURL
    }

    nonisolated static func launchDetachedShellScript(_ scriptURL: URL) throws {
        let launcher = Process()
        launcher.executableURL = URL(fileURLWithPath: "/bin/sh")
        launcher.arguments = [
            "-c",
            "nohup /bin/sh \"$1\" >/dev/null 2>&1 </dev/null &",
            "_",
            scriptURL.path,
        ]
        launcher.standardInput = FileHandle.nullDevice
        launcher.standardOutput = FileHandle.nullDevice
        launcher.standardError = FileHandle.nullDevice
        try launcher.run()
        launcher.waitUntilExit()
        if launcher.terminationStatus != 0 {
            throw updaterError("Failed to start detached updater script")
        }
    }
}
