import AVFoundation
import CryptoKit
import Darwin
import Foundation
import Network
import Photos
import Security
import UIKit
import UniformTypeIdentifiers
import UserNotifications

struct SavedHost: Codable, Identifiable, Equatable {
    var id: String { macId }
    let macId: String
    var macName: String
    var authToken: String
    var sharedKeyData: Data?
    var tlsCertSha256: String?
    var lanUrls: [String]
    var relayUrl: String
    var readonly: Bool
}

struct ClipboardEntryItem: Identifiable, Equatable {
    let id: String
    let text: String
    let kind: String
    let imageB64: String?

    var imageData: Data? {
        guard let b64 = imageB64, !b64.isEmpty else { return nil }
        return Data(base64Encoded: b64)
    }

    var isImage: Bool {
        kind == "image" || (imageB64?.isEmpty == false)
    }
}

struct AppUpdateInfo: Equatable {
    let latestVersion: String
    let releaseNotesUrl: String
    let ipaUrl: String?
    let tag: String
}

final class PinnedTLSDelegate: NSObject, URLSessionDelegate {
    let expectedSha256Hex: String

    init(expectedSha256Hex: String) {
        self.expectedSha256Hex = Self.normalizeSha256(expectedSha256Hex)
    }

    static func normalizeSha256(_ raw: String?) -> String {
        (raw ?? "")
            .replacingOccurrences(of: ":", with: "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased()
    }

    static func verifyServerTrust(
        _ challenge: URLAuthenticationChallenge,
        expectedSha256Hex: String
    ) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else {
            return (.performDefaultHandling, nil)
        }
        let expected = normalizeSha256(expectedSha256Hex)
        guard !expected.isEmpty,
              SecTrustGetCertificateCount(trust) > 0,
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              let leaf = chain.first else {
            return (.cancelAuthenticationChallenge, nil)
        }
        let der = SecCertificateCopyData(leaf) as Data
        let actualHex = SHA256.hash(data: der).map { String(format: "%02x", $0) }.joined()
        if actualHex == expected {
            return (.useCredential, URLCredential(trust: trust))
        }
        return (.cancelAuthenticationChallenge, nil)
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let (disposition, credential) = Self.verifyServerTrust(challenge, expectedSha256Hex: expectedSha256Hex)
        completionHandler(disposition, credential)
    }
}

final class PinnedTLSAssetLoader: NSObject, AVAssetResourceLoaderDelegate, URLSessionDataDelegate {
    static let customScheme = "nb-https"

    private let expectedSha256Hex: String
    private let fileExtension: String
    let loaderQueue = DispatchQueue(label: "noborders.avloader")
    private lazy var opQueue: OperationQueue = {
        let q = OperationQueue()
        q.underlyingQueue = loaderQueue
        q.maxConcurrentOperationCount = 1
        return q
    }()
    private lazy var session: URLSession = {
        URLSession(configuration: .ephemeral, delegate: self, delegateQueue: opQueue)
    }()
    private var activeTasks: [Int: (request: AVAssetResourceLoadingRequest, isInfoOnly: Bool, task: URLSessionDataTask)] = [:]

    init(expectedSha256Hex: String, fileExtension: String) {
        self.expectedSha256Hex = PinnedTLSDelegate.normalizeSha256(expectedSha256Hex)
        self.fileExtension = fileExtension
    }

    static func rewriteToCustomScheme(_ url: URL) -> URL? {
        guard url.scheme?.lowercased() == "https",
              var comps = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            return nil
        }
        comps.scheme = customScheme
        return comps.url
    }

    func invalidate() {
        loaderQueue.async { [weak self] in
            guard let self else { return }
            self.activeTasks.removeAll()
            self.session.invalidateAndCancel()
        }
    }

    func resourceLoader(
        _ resourceLoader: AVAssetResourceLoader,
        shouldWaitForLoadingOfRequestedResource loadingRequest: AVAssetResourceLoadingRequest
    ) -> Bool {
        guard let reqUrl = loadingRequest.request.url,
              var comps = URLComponents(url: reqUrl, resolvingAgainstBaseURL: false) else {
            return false
        }
        comps.scheme = "https"
        guard let httpsUrl = comps.url else { return false }

        var req = URLRequest(url: httpsUrl)
        req.timeoutInterval = 60
        let isInfoOnly = (loadingRequest.dataRequest == nil)
        if let dataReq = loadingRequest.dataRequest {
            let start = dataReq.currentOffset != 0 ? dataReq.currentOffset : dataReq.requestedOffset
            if dataReq.requestsAllDataToEndOfResource {
                req.setValue("bytes=\(start)-", forHTTPHeaderField: "Range")
            } else {
                let end = start + Int64(dataReq.requestedLength) - 1
                req.setValue("bytes=\(start)-\(end)", forHTTPHeaderField: "Range")
            }
        } else {
            req.setValue("bytes=0-0", forHTTPHeaderField: "Range")
        }

        let task = session.dataTask(with: req)
        activeTasks[task.taskIdentifier] = (loadingRequest, isInfoOnly, task)
        task.resume()
        return true
    }

    func resourceLoader(
        _ resourceLoader: AVAssetResourceLoader,
        didCancel loadingRequest: AVAssetResourceLoadingRequest
    ) {
        if let match = activeTasks.first(where: { $0.value.request === loadingRequest }) {
            activeTasks.removeValue(forKey: match.key)
            match.value.task.cancel()
        }
    }

    func urlSession(
        _ session: URLSession,
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let (disposition, credential) = PinnedTLSDelegate.verifyServerTrust(challenge, expectedSha256Hex: expectedSha256Hex)
        completionHandler(disposition, credential)
    }

    func urlSession(
        _ session: URLSession,
        dataTask: URLSessionDataTask,
        didReceive response: URLResponse,
        completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
    ) {
        guard let entry = activeTasks[dataTask.taskIdentifier] else {
            completionHandler(.cancel)
            return
        }
        let loadingRequest = entry.request
        if let http = response as? HTTPURLResponse {
            if http.statusCode >= 400 {
                activeTasks.removeValue(forKey: dataTask.taskIdentifier)
                let err = NSError(domain: "NoBorders", code: http.statusCode, userInfo: [NSLocalizedDescriptionKey: "Stream HTTP \(http.statusCode)"])
                loadingRequest.finishLoading(with: err)
                completionHandler(.cancel)
                return
            }
            if let info = loadingRequest.contentInformationRequest {
                let rawMime = http.value(forHTTPHeaderField: "Content-Type")?
                    .split(separator: ";")
                    .first
                    .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                if let m = rawMime, let ut = UTType(mimeType: m) {
                    info.contentType = ut.identifier
                } else if !fileExtension.isEmpty, let ut = UTType(filenameExtension: fileExtension) {
                    info.contentType = ut.identifier
                } else {
                    info.contentType = UTType.mpeg4Movie.identifier
                }
                info.isByteRangeAccessSupported = true
                if let rangeHdr = http.value(forHTTPHeaderField: "Content-Range"),
                   let slashIdx = rangeHdr.lastIndex(of: "/"),
                   let total = Int64(rangeHdr[rangeHdr.index(after: slashIdx)...]) {
                    info.contentLength = total
                } else if http.statusCode == 200 && http.expectedContentLength >= 0 {
                    info.contentLength = http.expectedContentLength
                }
            }
        }
        completionHandler(.allow)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let entry = activeTasks[dataTask.taskIdentifier], !entry.isInfoOnly else { return }
        entry.request.dataRequest?.respond(with: data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let entry = activeTasks.removeValue(forKey: task.taskIdentifier) else { return }
        if let error = error {
            if (error as NSError).code != NSURLErrorCancelled {
                entry.request.finishLoading(with: error)
            }
        } else {
            entry.request.finishLoading()
        }
    }
}

@MainActor
final class HybridConnectionManager: ObservableObject {
    @Published var isPaired: Bool = false
    @Published var isConnected: Bool = false
    @Published var transportMode: String = "offline"
    @Published var statusText: String = "Not paired"
    @Published var macName: String = ""
    @Published var activeLanHttpBase: String? = nil
    @Published var clipboardHistory: [ClipboardEntryItem] = []
    @Published var discoveredHosts: [[String: Any]] = []
    @Published var isDiscovering: Bool = false
    @Published var savedHosts: [SavedHost] = []
    @Published var activeMacId: String = ""
    @Published var isReadOnly: Bool = false
    @Published var availableUpdate: AppUpdateInfo? = nil
    @Published var checkingUpdate: Bool = false
    @Published var updateStatusMessage: String? = nil
    @Published var updatePromptPending: Bool = false
    @Published var skippedUpdateVersion: String? = nil
    @Published var recentOptions: [String] = []
    @Published var permissionStatuses: [String: String] = [:]
    @Published var customDeviceName: String = ""

    static let releaseManifestUrl = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-release.json"
    static let releasesApiUrl = "https://api.github.com/repos/devshub37/NoBorders/releases/latest"
    static let altStoreSourceUrl = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-altstore.json"
    static let releasesPageUrl = "https://github.com/devshub37/NoBorders/releases/latest"

    let storageHandler = StorageRpcHandler()
    private let privateKey = CryptoManager.loadOrCreatePrivateKey()
    private var sharedKey: SymmetricKey?
    private var wsTask: URLSessionWebSocketTask?
    private var pingTask: Task<Void, Never>?
    private var pendingRpc: [String: CheckedContinuation<[String: Any], Error>] = [:]
    private let monitor = NWPathMonitor()
    private var reconnectTask: Task<Void, Never>?
    private var lastSyncedClipboard: String = ""
    private var lastSyncedClipboardImageHash: String = ""
    private var lastHandledPasteboardChangeCount: Int = UIPasteboard.general.changeCount
    private var clipboardObserver: NSObjectProtocol?

    private var pinnedLanSession: URLSession?
    private var pinnedLanSha256: String = ""
    private var updateCheckUserInitiated: Bool = false
    private var backgroundUpdateLoopTask: Task<Void, Never>?
    private var updateNotificationDelegate: UpdateNotificationDelegate?

    private let savedHostsKey = "nb.saved_hosts"
    private let activeMacIdKey = "nb.active_mac_id"
    private let lastUpdateCheckAtKey = "nb.last_update_check_at"
    private let lastNotifiedUpdateKey = "nb.last_notified_update_ver"
    private let dismissedUpdatePromptKey = "nb.dismissed_update_prompt_ver"
    private let skippedUpdateVersionKey = "nb.skipped_update_ver"
    private let recentOptionsKey = "nb.recent_options"
    private let customDeviceNameKey = "nb.custom_device_name"
    private let didPromptPermsKey = "nb.did_prompt_initial_permissions_v1"
    private let autoUpdatePollIntervalSeconds: TimeInterval = 15 * 60
    private let foregroundUpdateStaleSeconds: TimeInterval = 5 * 60

    init() {
        loadPairingState()
        recentOptions = UserDefaults.standard.stringArray(forKey: recentOptionsKey) ?? []
        customDeviceName = UserDefaults.standard.string(forKey: customDeviceNameKey) ?? ""
        refreshPermissionStatuses()
        let savedSkipped = UserDefaults.standard.string(forKey: skippedUpdateVersionKey)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        skippedUpdateVersion = (savedSkipped?.isEmpty == false) ? savedSkipped : nil
        let notifDel = UpdateNotificationDelegate { [weak self] in
            Task { @MainActor in
                guard let self else { return }
                if self.availableUpdate != nil {
                    self.openUpdatePrompt()
                } else {
                    await self.checkForAppUpdate(userInitiated: true)
                }
            }
        }
        updateNotificationDelegate = notifDel
        UNUserNotificationCenter.current().delegate = notifDel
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
        backgroundUpdateLoopTask = Task { @MainActor [weak self] in
            guard let self else { return }
            await self.checkForAppUpdate(userInitiated: false)
            let pollNs = UInt64(self.autoUpdatePollIntervalSeconds * 1_000_000_000)
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: pollNs)
                if Task.isCancelled { break }
                await self.checkForAppUpdate(userInitiated: false)
            }
        }
    }

    deinit {
        backgroundUpdateLoopTask?.cancel()
        if let obs = clipboardObserver {
            NotificationCenter.default.removeObserver(obs)
        }
        monitor.cancel()
        pinnedLanSession?.invalidateAndCancel()
    }

    var activeHost: SavedHost? {
        savedHosts.first(where: { $0.macId == activeMacId })
    }

    var currentAuthToken: String {
        activeHost?.authToken ?? ""
    }

    var activeTlsCertSha256: String {
        PinnedTLSDelegate.normalizeSha256(activeHost?.tlsCertSha256)
    }

    private func pinnedSession(for sha256: String) -> URLSession {
        let norm = PinnedTLSDelegate.normalizeSha256(sha256)
        if let existing = pinnedLanSession, pinnedLanSha256 == norm {
            return existing
        }
        pinnedLanSession?.finishTasksAndInvalidate()
        let cfg = URLSessionConfiguration.default
        cfg.waitsForConnectivity = false
        let session = URLSession(
            configuration: cfg,
            delegate: PinnedTLSDelegate(expectedSha256Hex: norm),
            delegateQueue: nil
        )
        pinnedLanSession = session
        pinnedLanSha256 = norm
        return session
    }

    private func lanSession(for url: URL) -> URLSession {
        if url.scheme?.lowercased() == "https" {
            let sha = activeTlsCertSha256
            if !sha.isEmpty {
                return pinnedSession(for: sha)
            }
        }
        return URLSession.shared
    }

    nonisolated static func makeAVPlayer(
        for url: URL,
        fileExtension: String,
        tlsCertSha256: String
    ) -> (player: AVPlayer, loader: PinnedTLSAssetLoader?) {
        let sha = PinnedTLSDelegate.normalizeSha256(tlsCertSha256)
        if url.scheme?.lowercased() == "https",
           !sha.isEmpty,
           let customUrl = PinnedTLSAssetLoader.rewriteToCustomScheme(url) {
            let loader = PinnedTLSAssetLoader(expectedSha256Hex: sha, fileExtension: fileExtension)
            let asset = AVURLAsset(url: customUrl)
            asset.resourceLoader.setDelegate(loader, queue: loader.loaderQueue)
            let item = AVPlayerItem(asset: asset)
            return (AVPlayer(playerItem: item), loader)
        }
        return (AVPlayer(url: url), nil)
    }

    private func mergeDuplicateHosts(_ hosts: [SavedHost]) -> [SavedHost] {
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
                out[idx] = merged
            } else {
                out.append(h)
            }
        }
        return out
    }

    private func persistSavedHosts() {
        savedHosts = mergeDuplicateHosts(savedHosts)
        let d = UserDefaults.standard
        if let encoded = try? JSONEncoder().encode(savedHosts) {
            d.set(encoded, forKey: savedHostsKey)
        }
    }

    func recordRecentOption(_ label: String) {
        let clean = label.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        recentOptions = [clean] + recentOptions.filter { $0 != clean }
        if recentOptions.count > 8 { recentOptions = Array(recentOptions.prefix(8)) }
        UserDefaults.standard.set(recentOptions, forKey: recentOptionsKey)
    }

    func saveCustomDeviceName(_ name: String) {
        let clean = name.trimmingCharacters(in: .whitespacesAndNewlines)
        customDeviceName = clean
        UserDefaults.standard.set(clean, forKey: customDeviceNameKey)
        if !clean.isEmpty { recordRecentOption("Device Name") }
    }

    var effectiveDeviceName: String {
        let trimmed = customDeviceName.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? UIDevice.current.name : trimmed
    }

    private func computeHardwareId() -> String {
        guard let idfv = UIDevice.current.identifierForVendor?.uuidString, !idfv.isEmpty else {
            return ""
        }
        let digest = SHA256.hash(data: Data("ios:\(idfv)".utf8))
        return digest.prefix(16).map { String(format: "%02x", $0) }.joined()
    }

    private func deviceModelString() -> String {
        var sysinfo = utsname()
        uname(&sysinfo)
        let machine = withUnsafePointer(to: &sysinfo.machine) {
            $0.withMemoryRebound(to: CChar.self, capacity: 1) { String(cString: $0) }
        }
        return machine.isEmpty ? UIDevice.current.model : machine
    }

    func refreshPermissionStatuses() {
        let photoStatus = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        let photoLabel: String = {
            switch photoStatus {
            case .authorized: return "Allowed"
            case .limited: return "Limited"
            case .denied, .restricted: return "Denied"
            default: return "Not Set"
            }
        }()
        let camStatus = AVCaptureDevice.authorizationStatus(for: .video)
        let camLabel: String = {
            switch camStatus {
            case .authorized: return "Allowed"
            case .denied, .restricted: return "Denied"
            default: return "Not Set"
            }
        }()
        permissionStatuses["Photos"] = photoLabel
        permissionStatuses["Camera"] = camLabel
        permissionStatuses["Files"] = storageHandler.sharedFolders.isEmpty ? "App Folder Only" : "\(storageHandler.sharedFolders.count) shared"
        UNUserNotificationCenter.current().getNotificationSettings { [weak self] settings in
            let label: String = {
                switch settings.authorizationStatus {
                case .authorized, .provisional, .ephemeral: return "Allowed"
                case .denied: return "Denied"
                default: return "Not Set"
                }
            }()
            Task { @MainActor in
                self?.permissionStatuses["Notifications"] = label
            }
        }
    }

    func requestAllPermissionsUpfrontIfNeeded(force: Bool = false) async {
        let d = UserDefaults.standard
        if !force && d.bool(forKey: didPromptPermsKey) {
            refreshPermissionStatuses()
            return
        }
        d.set(true, forKey: didPromptPermsKey)
        if force { recordRecentOption("Grant All Permissions") }
        // 1. Photos
        if PHPhotoLibrary.authorizationStatus(for: .readWrite) == .notDetermined {
            _ = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        }
        // 2. Camera
        if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
            _ = await AVCaptureDevice.requestAccess(for: .video)
        }
        // 3. Notifications
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        if settings.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound])
        }
        // 4. Benign UDP probe triggers Local Network permission prompt upfront
        _ = await discoverLanHosts(timeout: 0.4)
        refreshPermissionStatuses()
    }

    private func syncLegacyUserDefaults(for host: SavedHost?) {
        let d = UserDefaults.standard
        if let host = host {
            d.set(host.authToken, forKey: "nb.auth_token")
            d.set(host.macId, forKey: "nb.mac_id")
            d.set(host.macName, forKey: "nb.mac_name")
            d.set(host.lanUrls, forKey: "nb.lan_urls")
            d.set(host.relayUrl, forKey: "nb.relay_url")
            d.set(host.readonly, forKey: "nb.readonly")
            if let skData = host.sharedKeyData {
                d.set(skData, forKey: "nb.shared_key")
            } else {
                d.removeObject(forKey: "nb.shared_key")
            }
            if let sha = host.tlsCertSha256, !sha.isEmpty {
                d.set(sha, forKey: "nb.tls_cert_sha256")
            } else {
                d.removeObject(forKey: "nb.tls_cert_sha256")
            }
        } else {
            for key in ["nb.auth_token", "nb.mac_id", "nb.mac_name", "nb.lan_urls", "nb.relay_url", "nb.shared_key", "nb.tls_cert_sha256", "nb.readonly"] {
                d.removeObject(forKey: key)
            }
        }
    }

    private func loadPairingState() {
        let d = UserDefaults.standard
        if let data = d.data(forKey: savedHostsKey),
           let decoded = try? JSONDecoder().decode([SavedHost].self, from: data) {
            savedHosts = decoded
        } else if let tok = d.string(forKey: "nb.auth_token"), !tok.isEmpty {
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
                readonly: d.bool(forKey: "nb.readonly")
            )
            savedHosts = [migrated]
            persistSavedHosts()
            d.set(migrated.macId, forKey: activeMacIdKey)
        } else {
            savedHosts = []
        }

        let targetId: String?
        if d.object(forKey: activeMacIdKey) != nil {
            let stored = d.string(forKey: activeMacIdKey) ?? ""
            targetId = stored.isEmpty ? nil : stored
        } else {
            targetId = savedHosts.first?.macId
        }

        let chosen = targetId.flatMap { id in savedHosts.first(where: { $0.macId == id }) }
        applyActiveHost(chosen)
    }

    private func applyActiveHost(_ host: SavedHost?) {
        storageHandler.setActiveHost(macId: host?.macId)
        let d = UserDefaults.standard
        if let host = host {
            activeMacId = host.macId
            d.set(host.macId, forKey: activeMacIdKey)
            isPaired = true
            macName = host.macName
            isReadOnly = host.readonly
            statusText = "Paired — connecting…"
            if let skData = host.sharedKeyData {
                sharedKey = SymmetricKey(data: skData)
            } else {
                sharedKey = nil
            }
            let sha = PinnedTLSDelegate.normalizeSha256(host.tlsCertSha256)
            if pinnedLanSha256 != sha {
                pinnedLanSession?.finishTasksAndInvalidate()
                pinnedLanSession = nil
                pinnedLanSha256 = ""
            }
            syncLegacyUserDefaults(for: host)
            startLoop()
        } else {
            activeMacId = ""
            d.set("", forKey: activeMacIdKey)
            isPaired = false
            isConnected = false
            isReadOnly = false
            transportMode = "offline"
            activeLanHttpBase = nil
            macName = ""
            sharedKey = nil
            pinnedLanSession?.finishTasksAndInvalidate()
            pinnedLanSession = nil
            pinnedLanSha256 = ""
            syncLegacyUserDefaults(for: nil)
            if !statusText.hasPrefix("Disconnected") {
                statusText = "Disconnected"
            }
        }
    }

    private func ensureDeviceId() -> String {
        let account = "nb.device_id"
        if let data = CryptoManager.keychainGet(account: account),
           let existing = String(data: data, encoding: .utf8),
           !existing.isEmpty {
            return existing
        }
        let d = UserDefaults.standard
        if let existing = d.string(forKey: account), !existing.isEmpty {
            CryptoManager.keychainSet(account: account, data: Data(existing.utf8))
            return existing
        }
        let fresh = String(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(16))
        CryptoManager.keychainSet(account: account, data: Data(fresh.utf8))
        d.set(fresh, forKey: account)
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
            let qrTlsSha = json["tls_cert_sha256"] as? String
            try await completePairingRequest(
                pin: json["pin"] as? String,
                pairToken: json["pair_token"] as? String,
                macUrls: lanUrls,
                relayUrl: json["relay_url"] as? String,
                macId: json["mac_id"] as? String,
                initialTlsSha256: qrTlsSha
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
        let qrTlsSha = comps.queryItems?.first(where: { $0.name == "tls_cert_sha256" })?.value

        let pathParts = comps.path.split(separator: "/").map(String.init)
        if let rIdx = pathParts.firstIndex(of: "r"), rIdx + 1 < pathParts.count {
            let macId = pathParts[rIdx + 1]
            try await completePairingRequest(
                pin: pin,
                pairToken: pairToken,
                macUrls: [],
                relayUrl: origin,
                macId: macId,
                initialTlsSha256: qrTlsSha
            )
        } else {
            try await completePairingRequest(
                pin: pin,
                pairToken: pairToken,
                macUrls: [origin],
                relayUrl: nil,
                macId: nil,
                initialTlsSha256: qrTlsSha
            )
        }
    }

    func pairWithPin(pin: String, macUrl: String?, relayUrl: String?, macId: String?) async throws {
        let cleanMacUrl = macUrl?.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanRelayUrl = relayUrl?.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanMacId = macId?.trimmingCharacters(in: .whitespacesAndNewlines)

        var resolvedMacUrls: [String] = []
        if let u = cleanMacUrl, !u.isEmpty {
            resolvedMacUrls = [u]
        } else if cleanRelayUrl?.isEmpty ?? true {
            let found = await discoverLanHosts(timeout: 1.0)
            if let first = found.first {
                if let httpUrl = first["http_url"] as? String, !httpUrl.isEmpty {
                    resolvedMacUrls.append(httpUrl)
                }
                if let urls = first["lan_urls"] as? [String] {
                    for u in urls where !resolvedMacUrls.contains(u) {
                        resolvedMacUrls.append(u)
                    }
                }
            }
        }

        try await completePairingRequest(
            pin: pin,
            pairToken: nil,
            macUrls: resolvedMacUrls,
            relayUrl: cleanRelayUrl,
            macId: cleanMacId,
            initialTlsSha256: nil
        )
    }

    private func completePairingRequest(
        pin: String?,
        pairToken: String?,
        macUrls: [String],
        relayUrl: String?,
        macId: String?,
        initialTlsSha256: String?
    ) async throws {
        let deviceId = ensureDeviceId()
        let hwId = computeHardwareId()
        var payload: [String: Any] = [
            "device_id": deviceId,
            "device_name": effectiveDeviceName,
            "platform": "ios",
            "device_model": deviceModelString(),
            "client_type": "native",
            "ecdh_public_b64": CryptoManager.spkiBase64(for: privateKey)
        ]
        if !hwId.isEmpty {
            payload["hardware_id"] = hwId
        }
        if let pin = pin?.trimmingCharacters(in: .whitespacesAndNewlines), !pin.isEmpty {
            payload["pin"] = pin
        }
        if let pairToken = pairToken?.trimmingCharacters(in: .whitespacesAndNewlines), !pairToken.isEmpty {
            payload["pair_token"] = pairToken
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
            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.timeoutInterval = 8
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: attempt.bodyPayload)

            let usePinned = attempt.isLan && url.scheme?.lowercased() == "https" && !normInitialSha.isEmpty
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
        let peerDict = json["peer"] as? [String: Any]
        let resolvedReadOnly = (json["readonly"] as? Bool) ?? (peerDict?["readonly"] as? Bool) ?? false

        var skData: Data? = nil
        if let macPub = json["mac_pub_b64"] as? String, !macPub.isEmpty {
            let sk = try CryptoManager.deriveSharedKey(privateKey: privateKey, peerSpkiBase64: macPub)
            skData = sk.withUnsafeBytes { Data($0) }
        }

        let host = SavedHost(
            macId: resolvedMacId,
            macName: resolvedMacName,
            authToken: authToken,
            sharedKeyData: skData,
            tlsCertSha256: resolvedTlsSha.isEmpty ? nil : resolvedTlsSha,
            lanUrls: resolvedLanUrls,
            relayUrl: resolvedRelayUrl,
            readonly: resolvedReadOnly
        )

        if let idx = savedHosts.firstIndex(where: { $0.macId == host.macId }) {
            savedHosts[idx] = host
        } else {
            savedHosts.insert(host, at: 0)
        }
        persistSavedHosts()
        UserDefaults.standard.set(host.macId, forKey: activeMacIdKey)

        disconnectActiveTransport(status: "Paired — connecting…", clearClipboard: true)
        loadPairingState()
    }

    private func disconnectActiveTransport(status: String, clearClipboard: Bool) {
        reconnectTask?.cancel()
        reconnectTask = nil
        pingTask?.cancel()
        pingTask = nil
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
        failAllPendingRpc(reason: status)
        isConnected = false
        transportMode = "offline"
        activeLanHttpBase = nil
        if clearClipboard {
            clipboardHistory = []
            lastSyncedClipboard = ""
            lastSyncedClipboardImageHash = ""
        }
        statusText = status
    }

    func switchHost(macId: String) {
        guard let target = savedHosts.first(where: { $0.macId == macId }) else { return }
        if macId == activeMacId && isPaired {
            if !isConnected {
                reconnectNow()
            }
            return
        }
        disconnectActiveTransport(status: "Switching device…", clearClipboard: true)
        applyActiveHost(target)
    }

    func unpair(macId: String? = nil) {
        let targetId = macId ?? activeMacId
        guard !targetId.isEmpty else {
            disconnectActiveTransport(status: "Disconnected", clearClipboard: true)
            applyActiveHost(nil)
            return
        }

        let isRemovingActive = (targetId == activeMacId)
        let oldWs = isRemovingActive ? wsTask : nil
        let oldKey = isRemovingActive ? sharedKey : nil

        savedHosts.removeAll { $0.macId == targetId }
        persistSavedHosts()

        if isRemovingActive {
            wsTask = nil
            disconnectActiveTransport(status: "Disconnected", clearClipboard: true)
            applyActiveHost(nil)
        }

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

    private func removeHostOnRemoteUnlink(macId: String, reason: String) {
        savedHosts.removeAll { $0.macId == macId }
        persistSavedHosts()
        if activeMacId == macId {
            disconnectActiveTransport(status: reason, clearClipboard: true)
            applyActiveHost(nil)
        }
    }

    private func updateHostReadOnly(macId: String, readonly: Bool) {
        if let idx = savedHosts.firstIndex(where: { $0.macId == macId }) {
            if savedHosts[idx].readonly != readonly {
                savedHosts[idx].readonly = readonly
                persistSavedHosts()
            }
        }
        if activeMacId == macId {
            isReadOnly = readonly
            UserDefaults.standard.set(readonly, forKey: "nb.readonly")
        }
    }

    private func updateHostMetadata(macId: String, macName newName: String?, tlsSha newSha: String?, lanUrls newLanUrls: [String]? = nil) {
        guard let idx = savedHosts.firstIndex(where: { $0.macId == macId }) else { return }
        var changed = false
        if let n = newName, !n.isEmpty, savedHosts[idx].macName != n {
            savedHosts[idx].macName = n
            changed = true
            if activeMacId == macId {
                self.macName = n
                UserDefaults.standard.set(n, forKey: "nb.mac_name")
            }
        }
        let normSha = PinnedTLSDelegate.normalizeSha256(newSha)
        if !normSha.isEmpty && savedHosts[idx].tlsCertSha256 != normSha {
            savedHosts[idx].tlsCertSha256 = normSha
            changed = true
            if activeMacId == macId {
                UserDefaults.standard.set(normSha, forKey: "nb.tls_cert_sha256")
            }
        }
        if let urls = newLanUrls, !urls.isEmpty, savedHosts[idx].lanUrls != urls {
            savedHosts[idx].lanUrls = urls
            changed = true
            if activeMacId == macId {
                UserDefaults.standard.set(urls, forKey: "nb.lan_urls")
            }
        }
        if changed {
            persistSavedHosts()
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
                if Task.isCancelled { break }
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

    private func partitionLanCandidates(_ rawList: [String], includeSynthesizedTls: Bool) -> (https: [String], http: [String]) {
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

    private func probeCandidates(_ urls: [String], macId: String, tlsPin: String?) async -> String? {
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

    private func probeLanBase(for host: SavedHost) async -> String? {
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

        let discovered = await discoverLanHosts(timeout: 0.7)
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
                    updateHostMetadata(macId: host.macId, macName: nil, tlsSha: nil, lanUrls: freshLanUrls)
                }
                return httpsHit
            }
        }
        if let httpHit = await probeCandidates(freshParts.http, macId: host.macId, tlsPin: nil) {
            if !freshLanUrls.isEmpty {
                updateHostMetadata(macId: host.macId, macName: nil, tlsSha: nil, lanUrls: freshLanUrls)
            }
            return httpHit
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
        guard let host = activeHost, !host.authToken.isEmpty else { return }
        let targetMacId = host.macId
        let token = host.authToken
        let relay = host.relayUrl
        let tlsPin = PinnedTLSDelegate.normalizeSha256(host.tlsCertSha256)

        let lanHttp = await probeLanBase(for: host)
        guard !Task.isCancelled, activeMacId == targetMacId else { return }

        let mode: String
        let wsUrlStr: String
        let wsSession: URLSession
        if let lan = lanHttp {
            mode = "lan"
            activeLanHttpBase = lan
            wsUrlStr = toWs(lan) + "/ws/peer"
            if lan.hasPrefix("https://") && !tlsPin.isEmpty {
                wsSession = pinnedSession(for: tlsPin)
            } else {
                wsSession = URLSession.shared
            }
        } else if !relay.isEmpty && !targetMacId.isEmpty {
            mode = "relay"
            activeLanHttpBase = nil
            wsUrlStr = toWs(relay) + "/ws/peer/\(targetMacId)"
            wsSession = URLSession.shared
        } else {
            activeLanHttpBase = nil
            statusText = isPaired ? "Disconnected — retrying…" : "Disconnected"
            return
        }

        guard let url = URL(string: wsUrlStr) else { return }
        let task = wsSession.webSocketTask(with: url)
        task.maximumMessageSize = 16 * 1024 * 1024
        wsTask = task
        task.resume()

        let hwId = computeHardwareId()
        var devInfo: [String: Any] = [
            "platform": "ios",
            "device_name": effectiveDeviceName,
            "device_model": deviceModelString(),
            "client_type": "native",
            "roots": storageHandler.listRootsEntries()
        ]
        if !hwId.isEmpty {
            devInfo["hardware_id"] = hwId
        }
        let authPayload: [String: Any] = [
            "type": "peer_auth",
            "token": token,
            "e2ee": sharedKey != nil,
            "device_info": devInfo
        ]
        guard let authData = try? JSONSerialization.data(withJSONObject: authPayload),
              let authStr = String(data: authData, encoding: .utf8) else { return }
        try? await task.send(.string(authStr))

        var authenticated = false
        while !Task.isCancelled && activeMacId == targetMacId {
            do {
                let message = try await task.receive()
                guard case .string(let text) = message,
                      let rawData = text.data(using: .utf8),
                      let rawObj = try JSONSerialization.jsonObject(with: rawData) as? [String: Any] else { continue }

                if !authenticated {
                    if (rawObj["type"] as? String) == "peer_auth_ok" {
                        guard activeMacId == targetMacId else {
                            task.cancel(with: .goingAway, reason: nil)
                            return
                        }
                        authenticated = true
                        isConnected = true
                        transportMode = mode
                        updateHostMetadata(
                            macId: targetMacId,
                            macName: rawObj["mac_name"] as? String,
                            tlsSha: rawObj["tls_cert_sha256"] as? String
                        )
                        if let ro = rawObj["readonly"] as? Bool {
                            updateHostReadOnly(macId: targetMacId, readonly: ro)
                        }
                        if mode == "lan" {
                            statusText = (lanHttp?.hasPrefix("https://") == true)
                                ? "Connected via Encrypted LAN"
                                : "Connected via LAN / Hotspot"
                        } else {
                            statusText = "Connected via Encrypted Relay"
                        }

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
                        removeHostOnRemoteUnlink(macId: targetMacId, reason: "Disconnected — unlinked from device")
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
                        if let params = msg["params"] as? [String: Any] {
                            let entryDict = (params["entry"] as? [String: Any]) ?? params
                            if let item = parseClipboardEntry(entryDict) {
                                applyRemoteClipboardEntry(item)
                            }
                        }
                    } else if method == "peer.access_changed" {
                        if let params = msg["params"] as? [String: Any],
                           let ro = params["readonly"] as? Bool {
                            updateHostReadOnly(macId: targetMacId, readonly: ro)
                        }
                    } else if method == "peer.unlinked" {
                        task.cancel(with: .normalClosure, reason: nil)
                        removeHostOnRemoteUnlink(macId: targetMacId, reason: "Disconnected — unlinked from device")
                        return
                    }
                }
            } catch {
                if task.closeCode.rawValue == 4003 {
                    removeHostOnRemoteUnlink(macId: targetMacId, reason: "Disconnected — unlinked from device")
                    return
                }
                break
            }
        }

        if activeMacId == targetMacId && (wsTask == nil || wsTask === task) {
            pingTask?.cancel()
            pingTask = nil
            if wsTask === task {
                wsTask = nil
            }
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
    }

    private func parseClipboardEntry(_ dict: [String: Any]) -> ClipboardEntryItem? {
        let rawId = (dict["id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let id = rawId.isEmpty ? UUID().uuidString : rawId
        let text = (dict["text"] as? String) ?? ""
        let imageB64 = (dict["image_b64"] as? String) ?? (dict["imageB64"] as? String)
        let kind = (dict["kind"] as? String) ?? ((imageB64?.isEmpty == false) ? "image" : "text")
        if text.isEmpty && (imageB64?.isEmpty ?? true) {
            return nil
        }
        return ClipboardEntryItem(id: id, text: text, kind: kind, imageB64: imageB64)
    }

    private func insertClipboardHistory(_ item: ClipboardEntryItem) {
        if let first = clipboardHistory.first {
            if item.isImage && first.isImage && item.imageB64 == first.imageB64 {
                return
            }
            if !item.isImage && !first.isImage && item.text == first.text {
                return
            }
        }
        clipboardHistory.insert(item, at: 0)
        if clipboardHistory.count > 40 {
            clipboardHistory.removeLast(clipboardHistory.count - 40)
        }
    }

    private func applyRemoteClipboardEntry(_ item: ClipboardEntryItem) {
        if item.isImage, let data = item.imageData, let img = UIImage(data: data) {
            lastSyncedClipboardImageHash = Self.sha256Hex(of: data)
            UIPasteboard.general.image = img
            lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
        } else if !item.text.isEmpty {
            lastSyncedClipboard = item.text
            UIPasteboard.general.string = item.text
            lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
        }
        insertClipboardHistory(item)
    }

    private func pullInitialClipboard() async {
        guard let res = try? await callMac(method: "clipboard.get") else { return }
        if let hist = res["history"] as? [[String: Any]] {
            let items = hist.compactMap { parseClipboardEntry($0) }
            if !items.isEmpty {
                clipboardHistory = items
                if let first = items.first {
                    if first.isImage, let data = first.imageData {
                        lastSyncedClipboardImageHash = Self.sha256Hex(of: data)
                    } else {
                        lastSyncedClipboard = first.text
                    }
                }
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
                if let (data, resp) = try? await lanSession(for: url).data(for: req),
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
            let (tmpUrl, resp) = try await lanSession(for: lanUrl).download(for: req)
            if let http = resp as? HTTPURLResponse, http.statusCode == 200 {
                try FileManager.default.moveItem(at: tmpUrl, to: dest)
                return dest
            }
        }

        // Fallback / Relay: 1 MB x 6 sliding-window pipelined RPC chunks
        let stat = try await callMac(method: "fs.stat", params: ["path": vpath])
        let total = (stat["size"] as? NSNumber)?.int64Value ?? 0
        FileManager.default.createFile(atPath: dest.path, contents: nil)
        let handle = try FileHandle(forWritingTo: dest)
        defer { try? handle.close() }

        let chunkSize = 1_048_576
        do {
            if total <= Int64(chunkSize) {
                var offset: Int64 = 0
                while true {
                    let res = try await callMac(method: "fs.read_chunk", params: [
                        "path": vpath,
                        "offset": offset,
                        "length": chunkSize
                    ])
                    let b64 = (res["data_b64"] as? String) ?? ""
                    if let chunk = Data(base64Encoded: b64), !chunk.isEmpty {
                        try handle.write(contentsOf: chunk)
                        offset += Int64(chunk.count)
                    }
                    if (res["eof"] as? Bool) ?? true { break }
                }
                return dest
            }

            var offsets: [Int64] = []
            var cur: Int64 = 0
            while cur < total {
                offsets.append(cur)
                cur += Int64(chunkSize)
            }

            let maxConcurrency = 6
            try await withThrowingTaskGroup(of: (Int64, Data).self) { group in
                var nextIdx = 0
                let initial = min(maxConcurrency, offsets.count)
                for _ in 0..<initial {
                    let off = offsets[nextIdx]
                    nextIdx += 1
                    group.addTask {
                        let res = try await self.callMac(method: "fs.read_chunk", params: [
                            "path": vpath,
                            "offset": off,
                            "length": chunkSize
                        ])
                        let b64 = (res["data_b64"] as? String) ?? ""
                        return (off, Data(base64Encoded: b64) ?? Data())
                    }
                }
                while let (off, data) = try await group.next() {
                    if !data.isEmpty {
                        try handle.seek(toOffset: UInt64(off))
                        try handle.write(contentsOf: data)
                    }
                    if nextIdx < offsets.count {
                        let nextOff = offsets[nextIdx]
                        nextIdx += 1
                        group.addTask {
                            let res = try await self.callMac(method: "fs.read_chunk", params: [
                                "path": vpath,
                                "offset": nextOff,
                                "length": chunkSize
                            ])
                            let b64 = (res["data_b64"] as? String) ?? ""
                            return (nextOff, Data(base64Encoded: b64) ?? Data())
                        }
                    }
                }
            }
            return dest
        } catch {
            try? FileManager.default.removeItem(at: dest)
            throw error
        }
    }

    private func uploadViaRpcResumable(
        totalSize: Int64,
        destDirVpath: String,
        fileName: String,
        readChunk: (Int64, Int) throws -> Data
    ) async throws {
        let targetPath = "\(destDirVpath)/\(fileName)"
        let partPath = "\(destDirVpath)/.\(fileName).noborders.part"
        let chunkSize = 1_048_576

        if totalSize <= 0 {
            _ = try await callMac(method: "fs.write_chunk", params: [
                "path": partPath,
                "offset": 0,
                "truncate": true,
                "eof": true,
                "total_size": 0,
                "data_b64": ""
            ])
            _ = try await callMac(method: "fs.move", params: [
                "src": partPath,
                "dst": targetPath,
                "overwrite": true
            ])
            return
        }

        // Resume check: inspect existing partial upload (.noborders.part) for start_offset
        var startOffset: Int64 = 0
        if let stat = try? await callMac(method: "fs.stat", params: ["path": partPath]),
           (stat["is_dir"] as? Bool) != true,
           let existingSize = (stat["size"] as? NSNumber)?.int64Value,
           existingSize > 0,
           existingSize <= totalSize {
            startOffset = existingSize
        }

        var offset = startOffset
        while offset < totalSize {
            let len = Int(min(Int64(chunkSize), totalSize - offset))
            let chunk = try readChunk(offset, len)
            if chunk.isEmpty { break }
            let isEof = (offset + Int64(chunk.count)) >= totalSize
            _ = try await callMac(method: "fs.write_chunk", params: [
                "path": partPath,
                "offset": offset,
                "truncate": offset == 0,
                "eof": isEof,
                "total_size": totalSize,
                "data_b64": chunk.base64EncodedString()
            ])
            offset += Int64(chunk.count)
        }

        _ = try await callMac(method: "fs.move", params: [
            "src": partPath,
            "dst": targetPath,
            "overwrite": true
        ])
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

                let (respData, resp) = try await lanSession(for: url).upload(for: req, from: body)
                if let http = resp as? HTTPURLResponse {
                    if http.statusCode >= 200 && http.statusCode < 300 {
                        return
                    }
                    if http.statusCode == 403 {
                        let msg = (try? JSONSerialization.jsonObject(with: respData) as? [String: Any])?["message"] as? String
                        throw NSError(domain: "NoBorders", code: 403, userInfo: [NSLocalizedDescriptionKey: msg ?? "View-only access enabled"])
                    }
                }
            }
        }

        try await uploadViaRpcResumable(totalSize: Int64(data.count), destDirVpath: dir, fileName: fileName) { offset, len in
            let start = Int(offset)
            let end = min(start + len, data.count)
            return data.subdata(in: start..<end)
        }
    }

    func uploadFileToMac(localURL: URL, destDirVpath: String, fileName: String) async throws {
        let dir = destDirVpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !dir.isEmpty else {
            throw NSError(domain: "NoBorders", code: 400, userInfo: [NSLocalizedDescriptionKey: "Open a destination folder first"])
        }
        let attrs = try FileManager.default.attributesOfItem(atPath: localURL.path)
        let total = (attrs[.size] as? NSNumber)?.int64Value ?? 0

        if let base = activeLanHttpBase, !currentAuthToken.isEmpty {
            var comps = URLComponents(string: base + "/api/mac/fs/upload")
            comps?.queryItems = [URLQueryItem(name: "dir", value: dir)]
            if let url = comps?.url {
                let boundary = "NoBordersBoundary\(UUID().uuidString.replacingOccurrences(of: "-", with: ""))"
                let tempMultipart = FileManager.default.temporaryDirectory
                    .appendingPathComponent("nb-upload-\(UUID().uuidString).tmp")
                FileManager.default.createFile(atPath: tempMultipart.path, contents: nil)
                defer { try? FileManager.default.removeItem(at: tempMultipart) }

                do {
                    do {
                        let outFh = try FileHandle(forWritingTo: tempMultipart)
                        let srcFh = try FileHandle(forReadingFrom: localURL)
                        defer {
                            try? outFh.close()
                            try? srcFh.close()
                        }
                        let safeFileName = fileName.replacingOccurrences(of: "\"", with: "_")
                        outFh.write(Data("--\(boundary)\r\n".utf8))
                        outFh.write(Data("Content-Disposition: form-data; name=\"file\"; filename=\"\(safeFileName)\"\r\n".utf8))
                        outFh.write(Data("Content-Type: application/octet-stream\r\n\r\n".utf8))
                        while true {
                            let chunk = srcFh.readData(ofLength: 262_144)
                            if chunk.isEmpty { break }
                            outFh.write(chunk)
                        }
                        outFh.write(Data("\r\n--\(boundary)--\r\n".utf8))
                    }

                    var req = URLRequest(url: url)
                    req.httpMethod = "POST"
                    req.timeoutInterval = 300
                    req.setValue("Bearer \(currentAuthToken)", forHTTPHeaderField: "Authorization")
                    req.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")

                    let (respData, resp) = try await lanSession(for: url).upload(for: req, fromFile: tempMultipart)
                    if let http = resp as? HTTPURLResponse {
                        if http.statusCode >= 200 && http.statusCode < 300 {
                            return
                        }
                        if http.statusCode == 403 {
                            let msg = (try? JSONSerialization.jsonObject(with: respData) as? [String: Any])?["message"] as? String
                            throw NSError(domain: "NoBorders", code: 403, userInfo: [NSLocalizedDescriptionKey: msg ?? "View-only access enabled"])
                        }
                    }
                } catch let err as NSError where err.code == 403 {
                    throw err
                } catch {
                    // Fall back to resumable WS RPC chunked streaming below
                }
            }
        }

        let fh = try FileHandle(forReadingFrom: localURL)
        defer { try? fh.close() }
        try await uploadViaRpcResumable(totalSize: total, destDirVpath: dir, fileName: fileName) { offset, len in
            try fh.seek(toOffset: UInt64(offset))
            return fh.readData(ofLength: len)
        }
    }

    private static func sha256Hex(of data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    private static func encodeClipboardImage(_ image: UIImage) -> (data: Data, mime: String)? {
        let maxDim: CGFloat = 2048
        let orig = image.size
        guard orig.width > 0 && orig.height > 0 else { return nil }
        let scale = min(1.0, maxDim / max(orig.width, orig.height))
        let rendered: UIImage
        if scale < 1.0 {
            let targetSize = CGSize(width: max(1, (orig.width * scale).rounded()), height: max(1, (orig.height * scale).rounded()))
            let fmt = UIGraphicsImageRendererFormat()
            fmt.scale = 1.0
            rendered = UIGraphicsImageRenderer(size: targetSize, format: fmt).image { _ in
                image.draw(in: CGRect(origin: .zero, size: targetSize))
            }
        } else {
            rendered = image
        }
        if let png = rendered.pngData(), png.count <= 1_500_000 {
            return (png, "image/png")
        }
        if let jpeg = rendered.jpegData(compressionQuality: 0.85) {
            return (jpeg, "image/jpeg")
        }
        if let png = rendered.pngData() {
            return (png, "image/png")
        }
        return nil
    }

    func copyTextToPasteboard(_ text: String) {
        lastSyncedClipboard = text
        UIPasteboard.general.string = text
        lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
    }

    func copyImageToPasteboard(_ image: UIImage) {
        if let encoded = Self.encodeClipboardImage(image) {
            lastSyncedClipboardImageHash = Self.sha256Hex(of: encoded.data)
        }
        UIPasteboard.general.image = image
        lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
    }

    func syncClipboardIfChanged() async {
        guard isConnected else { return }
        let currentChangeCount = UIPasteboard.general.changeCount
        guard currentChangeCount != lastHandledPasteboardChangeCount else { return }
        lastHandledPasteboardChangeCount = currentChangeCount

        let cleanedText = UIPasteboard.general.string?
            .replacingOccurrences(of: "\u{fffc}", with: "")
        if UIPasteboard.general.hasImages,
           (cleanedText?.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ?? true),
           let image = UIPasteboard.general.image {
            if let encoded = Self.encodeClipboardImage(image) {
                let hash = Self.sha256Hex(of: encoded.data)
                if hash != lastSyncedClipboardImageHash {
                    await pushClipboardImageData(encoded.data, mime: encoded.mime)
                }
            }
        } else if let text = cleanedText, !text.isEmpty {
            if text != lastSyncedClipboard {
                await pushClipboard(text)
            }
        }
    }

    func pushClipboard(_ text: String) async {
        guard !text.isEmpty else { return }
        lastSyncedClipboard = text
        try? await sendRpcFrame([
            "type": "notify",
            "method": "clipboard.changed",
            "params": [
                "kind": "text",
                "text": text
            ]
        ])
        let entry = ClipboardEntryItem(id: UUID().uuidString, text: text, kind: "text", imageB64: nil)
        insertClipboardHistory(entry)
    }

    func pushClipboardImage(_ image: UIImage) async {
        guard let encoded = Self.encodeClipboardImage(image) else { return }
        await pushClipboardImageData(encoded.data, mime: encoded.mime)
    }

    private func pushClipboardImageData(_ data: Data, mime: String) async {
        let hash = Self.sha256Hex(of: data)
        lastSyncedClipboardImageHash = hash
        let b64 = data.base64EncodedString()
        try? await sendRpcFrame([
            "type": "notify",
            "method": "clipboard.changed",
            "params": [
                "kind": "image",
                "text": "[Image]",
                "image_b64": b64,
                "mime": mime
            ]
        ])
        let entry = ClipboardEntryItem(id: UUID().uuidString, text: "[Image]", kind: "image", imageB64: b64)
        insertClipboardHistory(entry)
    }

    // MARK: - App Update Notifier

    var currentAppVersion: String {
        let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0.3.6")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        return raw.isEmpty ? "0.3.6" : raw
    }

    private nonisolated static func stripLeadingV(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        while s.first == "v" || s.first == "V" {
            s.removeFirst()
        }
        return s
    }

    private nonisolated static func parseVersionTuple(_ raw: String) -> (nums: [Int], pre: String) {
        let cleaned = stripLeadingV(raw)
        if cleaned.isEmpty {
            return ([0, 0, 0], "")
        }
        let parts = cleaned.split(separator: "-", maxSplits: 1, omittingEmptySubsequences: false)
        let core = String(parts[0])
        let pre = parts.count > 1
            ? String(parts[1]).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
            : ""
        var nums: [Int] = core.split(separator: ".", omittingEmptySubsequences: false).map { seg in
            let trimmed = seg.trimmingCharacters(in: .whitespacesAndNewlines)
            let digits = trimmed.prefix(while: { $0.isNumber })
            return Int(digits) ?? 0
        }
        while nums.count < 3 {
            nums.append(0)
        }
        return (nums, pre)
    }

    nonisolated static func isNewerVersion(current: String, candidate: String) -> Bool {
        let cur = parseVersionTuple(current)
        let cand = parseVersionTuple(candidate)
        let count = max(cur.nums.count, cand.nums.count)
        for idx in 0..<count {
            let cVal = idx < cur.nums.count ? cur.nums[idx] : 0
            let nVal = idx < cand.nums.count ? cand.nums[idx] : 0
            if nVal != cVal {
                return nVal > cVal
            }
        }
        if !cur.pre.isEmpty && cand.pre.isEmpty {
            return true
        }
        if cur.pre.isEmpty && !cand.pre.isEmpty {
            return false
        }
        return cand.pre > cur.pre
    }

    func checkForAppUpdateIfStale() async {
        let last = UserDefaults.standard.double(forKey: lastUpdateCheckAtKey)
        let now = Date().timeIntervalSince1970
        if last > 0 && (now - last) < foregroundUpdateStaleSeconds {
            return
        }
        await checkForAppUpdate(userInitiated: false)
    }

    func openUpdatePrompt() {
        if availableUpdate != nil {
            updatePromptPending = true
        }
    }

    func dismissUpdatePrompt(skipVersion: Bool = false) {
        updatePromptPending = false
        if let latest = availableUpdate?.latestVersion.trimmingCharacters(in: .whitespacesAndNewlines), !latest.isEmpty {
            UserDefaults.standard.set(latest, forKey: dismissedUpdatePromptKey)
            if skipVersion {
                UserDefaults.standard.set(latest, forKey: skippedUpdateVersionKey)
                skippedUpdateVersion = latest
                UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers: ["noborders.update.\(latest)"])
            }
        }
    }

    private func postUpdateAvailableNotification(latestVersion: String) {
        let center = UNUserNotificationCenter.current()
        let content = UNMutableNotificationContent()
        content.title = "NoBorders v\(latestVersion) Available"
        content.body = "Installed: v\(currentAppVersion). Tap to choose whether to update."
        content.sound = .default
        content.userInfo = ["noborders_open_update_prompt": true]

        let req = UNNotificationRequest(
            identifier: "noborders.update.\(latestVersion)",
            content: content,
            trigger: nil
        )
        center.getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .authorized, .provisional, .ephemeral:
                center.add(req, withCompletionHandler: nil)
            case .notDetermined:
                center.requestAuthorization(options: [.alert, .sound]) { granted, _ in
                    if granted {
                        center.add(req, withCompletionHandler: nil)
                    }
                }
            default:
                break
            }
        }
    }

    func checkForAppUpdate(userInitiated: Bool = false) async {
        if checkingUpdate {
            if userInitiated {
                updateCheckUserInitiated = true
            }
            return
        }
        checkingUpdate = true
        updateCheckUserInitiated = userInitiated
        if userInitiated {
            updateStatusMessage = nil
        }
        UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: lastUpdateCheckAtKey)
        defer {
            checkingUpdate = false
            updateCheckUserInitiated = false
        }

        do {
            let info = try await Self.fetchLatestAppUpdateInfo(userAgent: "NoBorders-iOS/\(currentAppVersion)")
            let current = currentAppVersion
            let cleanLatest = info.latestVersion.trimmingCharacters(in: .whitespacesAndNewlines)
            if Self.isNewerVersion(current: current, candidate: cleanLatest) {
                availableUpdate = info
                let defaults = UserDefaults.standard
                var skipped = defaults.string(forKey: skippedUpdateVersionKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
                var dismissed = defaults.string(forKey: dismissedUpdatePromptKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
                let lastNotified = defaults.string(forKey: lastNotifiedUpdateKey)?.trimmingCharacters(in: .whitespacesAndNewlines)

                if updateCheckUserInitiated {
                    if skipped?.caseInsensitiveCompare(cleanLatest) == .orderedSame {
                        defaults.removeObject(forKey: skippedUpdateVersionKey)
                        skipped = nil
                        skippedUpdateVersion = nil
                    }
                    if dismissed?.caseInsensitiveCompare(cleanLatest) == .orderedSame {
                        defaults.removeObject(forKey: dismissedUpdatePromptKey)
                        dismissed = nil
                    }
                    updateStatusMessage = "Version \(cleanLatest) is available."
                    updatePromptPending = true
                } else {
                    let isSkipped = skipped?.caseInsensitiveCompare(cleanLatest) == .orderedSame
                    let isDismissed = dismissed?.caseInsensitiveCompare(cleanLatest) == .orderedSame
                    let isNotified = lastNotified?.caseInsensitiveCompare(cleanLatest) == .orderedSame
                    if !isSkipped && !isNotified {
                        postUpdateAvailableNotification(latestVersion: cleanLatest)
                        defaults.set(cleanLatest, forKey: lastNotifiedUpdateKey)
                    }
                    if !isSkipped && !isDismissed {
                        updatePromptPending = true
                    }
                }
            } else {
                availableUpdate = nil
                updatePromptPending = false
                if updateCheckUserInitiated {
                    updateStatusMessage = "You're up to date (v\(current))."
                }
            }
        } catch {
            if updateCheckUserInitiated {
                if let urlErr = error as? URLError,
                   urlErr.code == .notConnectedToInternet
                    || urlErr.code == .networkConnectionLost
                    || urlErr.code == .timedOut
                    || urlErr.code == .cannotFindHost
                    || urlErr.code == .cannotConnectToHost {
                    updateStatusMessage = "Offline — could not check for updates."
                } else {
                    updateStatusMessage = "Update check failed: \(error.localizedDescription)"
                }
            }
        }
    }

    private nonisolated static func fetchLatestAppUpdateInfo(userAgent: String) async throws -> AppUpdateInfo {
        if let manifestUrl = URL(string: releaseManifestUrl) {
            var req = URLRequest(url: manifestUrl)
            req.timeoutInterval = 10
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue(userAgent, forHTTPHeaderField: "User-Agent")
            req.setValue("application/json", forHTTPHeaderField: "Accept")
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse,
               http.statusCode == 200,
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                let rawVer = (obj["version"] as? String) ?? (obj["tag"] as? String) ?? ""
                let ver = stripLeadingV(rawVer)
                if !ver.isEmpty {
                    let rawTag = (obj["tag"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let tag = (rawTag?.isEmpty == false ? rawTag! : "v\(ver)")
                    let rawNotes = (obj["release_notes_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let notesUrl = (rawNotes?.isEmpty == false ? rawNotes! : releasesPageUrl)
                    let iosAsset = (obj["assets"] as? [String: Any])?["ios"] as? [String: Any]
                    let rawIpa = (iosAsset?["url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let ipaUrl = (rawIpa?.isEmpty == false ? rawIpa : nil)
                    return AppUpdateInfo(
                        latestVersion: ver,
                        releaseNotesUrl: notesUrl,
                        ipaUrl: ipaUrl,
                        tag: tag
                    )
                }
            }
        }

        guard let apiUrl = URL(string: releasesApiUrl) else {
            throw URLError(.badURL)
        }
        var apiReq = URLRequest(url: apiUrl)
        apiReq.timeoutInterval = 12
        apiReq.cachePolicy = .reloadIgnoringLocalCacheData
        apiReq.setValue(userAgent, forHTTPHeaderField: "User-Agent")
        apiReq.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")

        let (data, resp) = try await URLSession.shared.data(for: apiReq)
        guard let http = resp as? HTTPURLResponse else {
            throw URLError(.badServerResponse)
        }
        guard http.statusCode == 200 else {
            throw NSError(
                domain: "NoBorders",
                code: http.statusCode,
                userInfo: [NSLocalizedDescriptionKey: "HTTP \(http.statusCode)"]
            )
        }
        guard let obj = try JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw URLError(.cannotParseResponse)
        }
        let rawTag = (obj["tag_name"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let ver = stripLeadingV(rawTag)
        guard !ver.isEmpty else {
            throw URLError(.cannotParseResponse)
        }
        let tag = rawTag.isEmpty ? "v\(ver)" : rawTag
        let rawNotes = (obj["html_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let notesUrl = (rawNotes?.isEmpty == false ? rawNotes! : releasesPageUrl)
        let assets = obj["assets"] as? [[String: Any]] ?? []
        let ipaAsset = assets.first { ($0["name"] as? String) == "NoBorders-iOS-Unsigned.ipa" }
        let rawIpa = (ipaAsset?["browser_download_url"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines)
        let ipaUrl = (rawIpa?.isEmpty == false ? rawIpa : nil)

        return AppUpdateInfo(
            latestVersion: ver,
            releaseNotesUrl: notesUrl,
            ipaUrl: ipaUrl,
            tag: tag
        )
    }
}

private final class UpdateNotificationDelegate: NSObject, UNUserNotificationCenterDelegate {
    private let onOpenUpdatePrompt: @Sendable () -> Void

    init(onOpenUpdatePrompt: @escaping @Sendable () -> Void) {
        self.onOpenUpdatePrompt = onOpenUpdatePrompt
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        [.banner, .sound]
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let userInfo = response.notification.request.content.userInfo
        if (userInfo["noborders_open_update_prompt"] as? Bool) == true {
            onOpenUpdatePrompt()
        }
    }
}
