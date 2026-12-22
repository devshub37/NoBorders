import AppKit
import Combine
import CoreImage
import CryptoKit
import Darwin
import Foundation
@preconcurrency import UserNotifications

struct SavedRoot: Codable, Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
}

struct AppSettings: Codable, Equatable {
    var relayUrl: String = ""
    var publicRelayUrl: String = ""
    var deviceName: String = ""
    var autoMountFinder: Bool = true
    var customRoots: [SavedRoot] = []
    var recentlyUsedOptions: [String] = []

    enum CodingKeys: String, CodingKey {
        case relayUrl = "relay_url"
        case publicRelayUrl = "public_relay_url"
        case deviceName = "device_name"
        case autoMountFinder = "auto_mount_finder"
        case customRoots = "custom_roots"
        case recentlyUsedOptions = "recently_used_options"
    }

    init() {}

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        relayUrl = try c.decodeIfPresent(String.self, forKey: .relayUrl) ?? ""
        publicRelayUrl = try c.decodeIfPresent(String.self, forKey: .publicRelayUrl) ?? ""
        deviceName = try c.decodeIfPresent(String.self, forKey: .deviceName) ?? ""
        autoMountFinder = try c.decodeIfPresent(Bool.self, forKey: .autoMountFinder) ?? true
        customRoots = try c.decodeIfPresent([SavedRoot].self, forKey: .customRoots) ?? []
        recentlyUsedOptions = try c.decodeIfPresent([String].self, forKey: .recentlyUsedOptions) ?? []
    }
}

struct DeviceAccessPolicy: Equatable {
    var readonly: Bool = true
    var allowedRoots: [String]? = nil   // nil = all roots allowed
    var allowedPaths: [String]? = nil   // nil = no whitelist restriction
    var deniedPaths: [String] = []

    var isUnrestricted: Bool {
        allowedRoots == nil && allowedPaths == nil && deniedPaths.isEmpty
    }

    static func from(dict: [String: Any]?) -> DeviceAccessPolicy {
        guard let d = dict else { return DeviceAccessPolicy() }
        let ro = (d["readonly"] as? Bool) ?? true
        let ar = d["allowed_roots"] as? [String]
        let ap = d["allowed_paths"] as? [String]
        let dp = (d["denied_paths"] as? [String]) ?? []
        return DeviceAccessPolicy(readonly: ro, allowedRoots: ar, allowedPaths: ap, deniedPaths: dp)
    }

    func toPayload() -> [String: Any] {
        [
            "readonly": readonly,
            "allowed_roots": allowedRoots.map { $0 as Any } ?? NSNull(),
            "allowed_paths": allowedPaths.map { $0 as Any } ?? NSNull(),
            "denied_paths": deniedPaths,
        ]
    }

    func isPathDenied(_ vpath: String) -> Bool {
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if norm.isEmpty { return false }
        return deniedPaths.contains { norm == $0 || norm.hasPrefix($0 + "/") }
    }

    func isPathAllowed(_ vpath: String) -> Bool {
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        if norm.isEmpty { return true }
        if isPathDenied(norm) { return false }
        let rootId = norm.split(separator: "/", maxSplits: 1).first.map(String.init) ?? norm
        if allowedRoots == nil && allowedPaths == nil {
            return true
        }
        if let ar = allowedRoots, ar.contains(rootId) {
            return true
        }
        if let ap = allowedPaths, ap.contains(where: { norm == $0 || norm.hasPrefix($0 + "/") }) {
            return true
        }
        return false
    }

    func hasDeniedDescendant(under vpath: String) -> Bool {
        let prefix = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/"
        return deniedPaths.contains { $0.hasPrefix(prefix) }
    }

    func hasAllowedDescendant(under vpath: String) -> Bool {
        let prefix = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + "/"
        return (allowedPaths ?? []).contains { $0.hasPrefix(prefix) && !isPathDenied($0) }
    }

    func toggle(vpath: String, isRoot: Bool, allRootIds: [String], currentlyAllowed: Bool) -> DeviceAccessPolicy {
        var next = self
        let norm = vpath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard !norm.isEmpty else { return next }
        let rootId = norm.split(separator: "/", maxSplits: 1).first.map(String.init) ?? norm

        if currentlyAllowed {
            // Block this folder or file
            if isRoot {
                var roots = next.allowedRoots ?? allRootIds
                roots.removeAll { $0 == rootId }
                next.allowedRoots = roots
                next.allowedPaths = next.allowedPaths?.filter { $0 != rootId && !$0.hasPrefix(rootId + "/") }
                next.deniedPaths.removeAll { $0 == rootId || $0.hasPrefix(rootId + "/") }
            } else {
                // Remove from allowedPaths if present, and add to deniedPaths if parent root/path is allowed
                next.allowedPaths = next.allowedPaths?.filter { $0 != norm && !$0.hasPrefix(norm + "/") }
                let parentAllowed = (next.allowedRoots == nil)
                    || (next.allowedRoots?.contains(rootId) == true)
                    || (next.allowedPaths?.contains(where: { norm.hasPrefix($0 + "/") }) == true)
                if parentAllowed {
                    if !next.deniedPaths.contains(norm) {
                        next.deniedPaths.append(norm)
                    }
                    next.deniedPaths.removeAll { $0 != norm && $0.hasPrefix(norm + "/") }
                }
            }
        } else {
            // Allow this folder or file
            if isRoot {
                next.deniedPaths.removeAll { $0 == rootId || $0.hasPrefix(rootId + "/") }
                if var roots = next.allowedRoots {
                    if !roots.contains(rootId) { roots.append(rootId) }
                    let allSet = Set(allRootIds)
                    if allSet.isSubset(of: Set(roots)) && next.deniedPaths.isEmpty {
                        next.allowedRoots = nil
                        next.allowedPaths = nil
                    } else {
                        next.allowedRoots = roots
                    }
                }
            } else {
                next.deniedPaths.removeAll { $0 == norm || $0.hasPrefix(norm + "/") }
                // Also remove any strict ancestor from deniedPaths so this child is reachable?
                // Keep parent blocked if explicitly blocked — add to allowedPaths whitelist instead.
                if let roots = next.allowedRoots, !roots.contains(rootId) {
                    var wl = next.allowedPaths ?? []
                    if !wl.contains(norm) { wl.append(norm) }
                    next.allowedPaths = wl
                } else if next.allowedRoots == nil && next.isPathDenied(norm) {
                    // Already removed above
                }
            }
        }

        // Simplify back to unrestricted when all roots allowed and nothing denied
        if let ar = next.allowedRoots, Set(allRootIds).isSubset(of: Set(ar)), next.deniedPaths.isEmpty {
            next.allowedRoots = nil
            next.allowedPaths = nil
        }
        return next
    }

    func summaryText(totalRoots: Int, readonly: Bool = true) -> String {
        var parts: [String] = []
        if readonly { parts.append("View Only") }
        if isUnrestricted {
            if parts.isEmpty { return "All folders" }
        } else if let ar = allowedRoots {
            if ar.isEmpty && (allowedPaths?.isEmpty ?? true) {
                parts.append("No access")
            } else {
                parts.append("\(ar.count)/\(max(totalRoots, ar.count)) folders")
            }
        }
        if !deniedPaths.isEmpty {
            parts.append("\(deniedPaths.count) blocked")
        }
        return parts.isEmpty ? "All folders" : parts.joined(separator: " · ")
    }
}

struct FolderPermissionItem: Identifiable, Equatable {
    let id: String
    let name: String
    let path: String
    var status: String // "granted" | "denied" | "missing" | "unknown"
}

struct BundledHubConfig: Codable {
    var repoDir: String
    var pythonPath: String
    var apkPath: String?
    var isStandalone: Bool = false

    enum CodingKeys: String, CodingKey {
        case repoDir = "repo_dir"
        case pythonPath = "python_path"
        case apkPath = "apk_path"
    }
}

private struct ReleaseCandidate {
    let version: String
    let releaseNotesUrl: String?
    let macAssetUrl: String?
    let macAssetSha256: String?
}

private final class UpdateDownloadDelegate: NSObject, URLSessionDownloadDelegate, @unchecked Sendable {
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

struct NetInterfaceInfo: Identifiable, Equatable {
    var id: String { "\(name)-\(ip)" }
    let name: String
    let ip: String
    let kind: String
}

struct MacRootInfo: Identifiable, Equatable {
    let id: String
    let name: String
    let realPath: String
}

struct PeerInfo: Identifiable, Equatable {
    var id: String { peerId }
    let peerId: String
    let name: String
    let platform: String
    let connected: Bool
    let transport: String
    let finderMounted: Bool
    let mountedPath: String?
    let mountError: String?
    let isBrowserBridge: Bool
    let readonly: Bool
    let deviceModel: String?
    let clientType: String?
    let hardwareId: String?
    let lastIp: String?
    let accessPolicy: DeviceAccessPolicy
}

struct PairingInfo: Equatable {
    let macId: String
    let macName: String
    let pin: String
    let pairToken: String
    let lanUrls: [String]
    let relayUrl: String?
    let relayWebUrl: String?
    let qrLanUrl: String?
    let qrRelayUrl: String?
    let qrUrl: String?
}

@MainActor
final class NoBordersHubClient: ObservableObject {
    @Published var hubOnline: Bool = false
    @Published var hubStarting: Bool = true
    @Published var attachedExternalHub: Bool = false
    @Published var hubError: String? = nil
    @Published var macName: String = Host.current().localizedName ?? "Mac"
    @Published var macId: String = ""
    @Published var relayConnected: Bool = false
    @Published var relayUrl: String? = nil
    @Published var apkAvailable: Bool = false
    @Published var autoMountFinder: Bool = true
    @Published var launchAtLogin: Bool = false
    @Published var drivesDir: String = (FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("NoBorders Drives")).path
    @Published var interfaces: [NetInterfaceInfo] = []
    @Published var lanUrls: [String] = []
    @Published var selectedLanBase: String = ""
    @Published var pairing: PairingInfo? = nil
    @Published var peers: [PeerInfo] = []
    @Published var macRoots: [MacRootInfo] = []
    @Published var defaultAccessPolicy: DeviceAccessPolicy = DeviceAccessPolicy()
    @Published var folderPermissions: [FolderPermissionItem] = []
    @Published var requestingPermissions: Bool = false
    @Published var latestClipboard: String = ""
    @Published var latestClipboardKind: String = "text"
    @Published var latestClipboardImage: NSImage? = nil
    @Published var clipboardSource: String = ""
    @Published var settings: AppSettings = AppSettings()
    @Published var toastMessage: String? = nil

    @Published var updateChecking: Bool = false
    @Published var updateAvailable: Bool = false
    @Published var latestVersion: String? = nil
    @Published var latestReleaseNotesUrl: String? = nil
    @Published var latestMacAssetUrl: String? = nil
    @Published var latestMacAssetSha256: String? = nil
    @Published var updateDownloading: Bool = false
    @Published var updateProgress: Double = 0.0
    @Published var updateStatusText: String? = nil
    @Published var updatePromptPending: Bool = false
    @Published var skippedUpdateVersion: String? = nil

    let hubPort: Int
    private var adminToken: String? = nil
    private var hubProcess: Process? = nil
    private var pollTimer: Timer? = nil
    private var wsTask: URLSessionWebSocketTask? = nil
    private var wsReconnectTask: Task<Void, Never>? = nil
    private var toastClearTask: Task<Void, Never>? = nil
    private var backgroundUpdateLoopTask: Task<Void, Never>? = nil
    private var didScheduleAutoUpdateCheck = false
    private var isShuttingDown = false

    private let lastUpdateCheckDefaultsKey = "noborders.lastUpdateCheckAt"
    private let lastNotifiedUpdateDefaultsKey = "noborders.lastNotifiedUpdateVersion"
    private let dismissedUpdatePromptDefaultsKey = "noborders.dismissedUpdatePromptVersion"
    private let skippedUpdateDefaultsKey = "noborders.skippedUpdateVersion"
    private let initialFolderPermDefaultsKey = "noborders.didRequestInitialFolderPermissions.v1"
    private let autoUpdateIntervalSeconds: TimeInterval = 15 * 60
    private let foregroundUpdateStaleSeconds: TimeInterval = 5 * 60
    private let defaultManifestURL = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-release.json"
    private let defaultReleasesAPIURL = "https://api.github.com/repos/devshub37/NoBorders/releases/latest"

    private let stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".noborders", isDirectory: true)
    private var settingsURL: URL { stateDir.appendingPathComponent("app_settings.json") }
    private var logURL: URL { stateDir.appendingPathComponent("mac-hub.log") }
    private var updatesDirURL: URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return appSupport.appendingPathComponent("NoBorders/updates", isDirectory: true)
    }
    private var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/com.noborders.app.plist")
    }

    var bundledHubExecutableURL: URL? {
        guard let resURL = Bundle.main.resourceURL else { return nil }
        let exe = resURL.appendingPathComponent("hub/NoBordersHub")
        if FileManager.default.isExecutableFile(atPath: exe.path) {
            return exe
        }
        return nil
    }

    var isStandaloneBundle: Bool {
        bundledHubExecutableURL != nil
    }

    var currentAppVersion: String {
        let raw = (Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String) ?? "0.4.2"
        let cleaned = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if cleaned.hasPrefix("v") || cleaned.hasPrefix("V") {
            return String(cleaned.dropFirst())
        }
        return cleaned.isEmpty ? "0.4.2" : cleaned
    }

    init(port: Int = 8765) {
        self.hubPort = port
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        loadSettings()
        self.autoMountFinder = settings.autoMountFinder
        self.launchAtLogin = FileManager.default.fileExists(atPath: launchAgentURL.path)
        let savedSkipped = UserDefaults.standard.string(forKey: skippedUpdateDefaultsKey)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        self.skippedUpdateVersion = (savedSkipped?.isEmpty == false) ? savedSkipped : nil
    }

    func start() {
        Task {
            await ensureHubRunning()
            startPolling()
        }
        scheduleBackgroundUpdateCheck()
        Task {
            try? await Task.sleep(nanoseconds: 600_000_000)
            await requestAllFolderPermissionsUpfront(force: false)
        }
    }

    func recordRecentOption(_ optionId: String) {
        var list = settings.recentlyUsedOptions.filter { $0 != optionId }
        list.insert(optionId, at: 0)
        if list.count > 6 {
            list = Array(list.prefix(6))
        }
        settings.recentlyUsedOptions = list
        saveSettings()
    }

    private func defaultPermissionTargets() -> [(id: String, name: String, path: String)] {
        let home = FileManager.default.homeDirectoryForCurrentUser
        var targets: [(String, String, String)] = [
            ("desktop", "Desktop", home.appendingPathComponent("Desktop").path),
            ("documents", "Documents", home.appendingPathComponent("Documents").path),
            ("downloads", "Downloads", home.appendingPathComponent("Downloads").path),
            ("pictures", "Pictures", home.appendingPathComponent("Pictures").path),
            ("movies", "Movies", home.appendingPathComponent("Movies").path),
            ("music", "Music", home.appendingPathComponent("Music").path),
        ]
        if let vols = try? FileManager.default.contentsOfDirectory(atPath: "/Volumes") {
            for vol in vols.sorted() {
                let full = "/Volumes/\(vol)"
                var isDir: ObjCBool = false
                if FileManager.default.fileExists(atPath: full, isDirectory: &isDir), isDir.boolValue {
                    let safeId = "vol_" + vol.lowercased().filter { $0.isLetter || $0.isNumber }
                    targets.append((safeId, "Drive: \(vol)", full))
                }
            }
        }
        for custom in settings.customRoots {
            if !targets.contains(where: { $0.2 == custom.path }) {
                targets.append((custom.id, custom.name, custom.path))
            }
        }
        return targets
    }

    /// Upfront permission probe for all standard shareable folders so macOS prompts once at launch
    /// instead of interrupting later when a connected device accesses a folder.
    func requestAllFolderPermissionsUpfront(force: Bool = false) async {
        guard !requestingPermissions else { return }
        let alreadyPrompted = UserDefaults.standard.bool(forKey: initialFolderPermDefaultsKey)
        if !force && alreadyPrompted {
            // Quietly refresh cached statuses without blocking launch
            let targets = defaultPermissionTargets()
            let checked = await Task.detached(priority: .utility) { () -> [FolderPermissionItem] in
                targets.map { t in
                    var isDir: ObjCBool = false
                    guard FileManager.default.fileExists(atPath: t.path, isDirectory: &isDir), isDir.boolValue else {
                        return FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "missing")
                    }
                    do {
                        _ = try FileManager.default.contentsOfDirectory(atPath: t.path)
                        return FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "granted")
                    } catch {
                        return FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "denied")
                    }
                }
            }.value
            folderPermissions = checked
            return
        }

        requestingPermissions = true
        defer { requestingPermissions = false }

        if force {
            recordRecentOption("permissions")
        }

        let targets = defaultPermissionTargets()
        folderPermissions = targets.map { FolderPermissionItem(id: $0.id, name: $0.name, path: $0.path, status: "unknown") }

        // Sequentially touch each expected shareable folder so macOS TCC presents all dialogs upfront
        let results = await Task.detached(priority: .userInitiated) { () -> [FolderPermissionItem] in
            var out: [FolderPermissionItem] = []
            for t in targets {
                var isDir: ObjCBool = false
                guard FileManager.default.fileExists(atPath: t.path, isDirectory: &isDir), isDir.boolValue else {
                    out.append(FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "missing"))
                    continue
                }
                do {
                    _ = try FileManager.default.contentsOfDirectory(atPath: t.path)
                    out.append(FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "granted"))
                } catch {
                    out.append(FolderPermissionItem(id: t.id, name: t.name, path: t.path, status: "denied"))
                }
            }
            return out
        }.value

        folderPermissions = results
        UserDefaults.standard.set(true, forKey: initialFolderPermDefaultsKey)

        if isRunningAsAppBundle {
            let center = UNUserNotificationCenter.current()
            center.getNotificationSettings { s in
                if s.authorizationStatus == .notDetermined {
                    center.requestAuthorization(options: [.alert, .sound]) { _, _ in }
                }
            }
        }

        if force {
            let grantedCount = results.filter { $0.status == "granted" }.count
            let deniedCount = results.filter { $0.status == "denied" }.count
            if deniedCount > 0 {
                showToast("\(grantedCount) folders granted · \(deniedCount) denied (open Privacy Settings)")
            } else {
                showToast("All \(grantedCount) shareable folders granted")
            }
        }
    }

    func openPrivacySettings(fullDisk: Bool = false) {
        let pane = fullDisk ? "Privacy_AllFiles" : "Privacy_FilesAndFolders"
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)") {
            NSWorkspace.shared.open(url)
        }
    }

    func showToast(_ message: String) {
        toastMessage = message
        toastClearTask?.cancel()
        toastClearTask = Task {
            try? await Task.sleep(nanoseconds: 2_600_000_000)
            if !Task.isCancelled {
                toastMessage = nil
            }
        }
    }

    private func loadSettings() {
        guard let data = try? Data(contentsOf: settingsURL),
              let decoded = try? JSONDecoder().decode(AppSettings.self, from: data) else {
            settings = AppSettings()
            return
        }
        settings = decoded
    }

    private func saveSettings() {
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        if let data = try? JSONEncoder().encode(settings) {
            try? data.write(to: settingsURL, options: .atomic)
        }
    }

    func resolveHubConfig() -> BundledHubConfig? {
        if let exe = bundledHubExecutableURL {
            let hubDir = exe.deletingLastPathComponent()
            let apkCandidates = [
                hubDir.appendingPathComponent("_internal/noborders/web/downloads/NoBorders.apk"),
                hubDir.appendingPathComponent("noborders/web/downloads/NoBorders.apk"),
            ]
            let foundApk = apkCandidates.first { FileManager.default.fileExists(atPath: $0.path) }?.path
            return BundledHubConfig(
                repoDir: hubDir.path,
                pythonPath: exe.path,
                apkPath: foundApk,
                isStandalone: true
            )
        }

        let candidates: [URL] = [
            Bundle.main.url(forResource: "hub-config", withExtension: "json"),
            stateDir.appendingPathComponent("hub-config.json"),
        ].compactMap { $0 }

        for url in candidates {
            if let data = try? Data(contentsOf: url),
               let cfg = try? JSONDecoder().decode(BundledHubConfig.self, from: data),
               FileManager.default.fileExists(atPath: cfg.pythonPath) {
                return cfg
            }
        }

        let home = FileManager.default.homeDirectoryForCurrentUser
        let bundleParent = Bundle.main.bundleURL.deletingLastPathComponent()
        let repoCandidates = [
            bundleParent,
            home.appendingPathComponent("no borders"),
            home.appendingPathComponent("NoBorders"),
        ]
        for repo in repoCandidates {
            let py = repo.appendingPathComponent(".venv/bin/python")
            if FileManager.default.fileExists(atPath: py.path) {
                return BundledHubConfig(
                    repoDir: repo.path,
                    pythonPath: py.path,
                    apkPath: repo.appendingPathComponent("noborders/web/downloads/NoBorders.apk").path
                )
            }
        }
        for sysPy in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"] {
            if FileManager.default.fileExists(atPath: sysPy) {
                return BundledHubConfig(repoDir: home.path, pythonPath: sysPy, apkPath: nil)
            }
        }
        return nil
    }

    private func fetchBootstrapToken() async -> String? {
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

    func ensureHubRunning() async {
        hubStarting = true
        hubError = nil

        if let existingToken = await fetchBootstrapToken() {
            adminToken = existingToken
            attachedExternalHub = (hubProcess == nil)
            hubOnline = true
            hubStarting = false
            await refreshAll()
            connectClientWebSocket()
            return
        }

        guard let cfg = resolveHubConfig() else {
            hubStarting = false
            hubOnline = false
            hubError = "NoBorders Hub runtime not found. Reinstall NoBorders.app or run scripts/build-mac-app.sh."
            return
        }

        launchHubProcess(cfg: cfg)

        for _ in 0..<45 {
            if let proc = hubProcess, !proc.isRunning {
                hubStarting = false
                hubOnline = false
                hubError = "Hub exited early (code \(proc.terminationStatus)). Check Log for details."
                return
            }
            if let tok = await fetchBootstrapToken() {
                adminToken = tok
                attachedExternalHub = false
                hubOnline = true
                hubStarting = false
                await refreshAll()
                connectClientWebSocket()
                return
            }
            try? await Task.sleep(nanoseconds: 250_000_000)
        }

        hubStarting = false
        hubOnline = false
        hubError = "Timed out waiting for NoBorders Hub to start."
    }

    private func launchHubProcess(cfg: BundledHubConfig) {
        stopManagedHubProcessSync()

        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        } else if let attrs = try? FileManager.default.attributesOfItem(atPath: logURL.path),
                  let size = attrs[.size] as? NSNumber, size.intValue > 2_000_000 {
            try? Data().write(to: logURL)
        }

        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: cfg.pythonPath)
        var args: [String] = cfg.isStandalone ? [] : ["-m", "noborders.mac.cli"]
        args += ["--port", "\(hubPort)", "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"]
        if !settings.autoMountFinder {
            args.append("--no-auto-mount")
        }
        let trimmedRelay = settings.relayUrl.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedRelay.isEmpty {
            args += ["--relay", trimmedRelay]
            let pub = settings.publicRelayUrl.trimmingCharacters(in: .whitespacesAndNewlines)
            if !pub.isEmpty {
                args += ["--public-relay", pub]
            }
        }
        let trimmedName = settings.deviceName.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedName.isEmpty {
            args += ["--name", trimmedName]
        }
        for root in settings.customRoots {
            args += ["--share", "\(root.name)=\(root.path)"]
        }
        proc.arguments = args
        proc.currentDirectoryURL = URL(fileURLWithPath: cfg.isStandalone ? stateDir.path : cfg.repoDir)

        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        if !cfg.isStandalone {
            env["PYTHONPATH"] = cfg.repoDir
        }
        proc.environment = env

        if let logHandle {
            proc.standardOutput = logHandle
            proc.standardError = logHandle
        }

        proc.terminationHandler = { [weak self] _ in
            Task { @MainActor in
                guard let self, !self.isShuttingDown else { return }
                self.hubOnline = false
            }
        }

        do {
            try proc.run()
            self.hubProcess = proc
        } catch {
            self.hubError = "Failed to launch Hub: \(error.localizedDescription)"
        }
    }

    func restartHub() async {
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil
        if attachedExternalHub && hubProcess == nil {
            showToast("Hub was started outside NoBorders.app — restart it in Terminal to apply new relay args.")
            return
        }
        stopManagedHubProcessSync()
        await ensureHubRunning()
        showToast("Hub restarted")
    }

    func stopManagedHubProcessSync() {
        isShuttingDown = true
        defer { isShuttingDown = false }
        wsReconnectTask?.cancel()
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsTask = nil

        guard let proc = hubProcess else { return }
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(2.5)
            while proc.isRunning && Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
        hubProcess = nil
    }

    private func startPolling() {
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 3.5, repeats: true) { [weak self] _ in
            Task { @MainActor in
                guard let self else { return }
                if !self.hubOnline && !self.hubStarting {
                    if let tok = await self.fetchBootstrapToken() {
                        self.adminToken = tok
                        self.hubOnline = true
                        self.hubError = nil
                        self.connectClientWebSocket()
                    }
                }
                if self.hubOnline {
                    await self.refreshAll()
                }
            }
        }
    }

    private func connectClientWebSocket() {
        guard let token = adminToken else { return }
        wsTask?.cancel(with: .goingAway, reason: nil)
        wsReconnectTask?.cancel()

        guard let encoded = token.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed),
              let url = URL(string: "ws://127.0.0.1:\(hubPort)/ws/client?token=\(encoded)") else { return }
        let task = URLSession.shared.webSocketTask(with: url)
        self.wsTask = task
        task.resume()

        wsReconnectTask = Task { [weak self] in
            while let self, !Task.isCancelled {
                do {
                    let msg = try await task.receive()
                    if case .string(let text) = msg,
                       let data = text.data(using: .utf8),
                       let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                        self.handleWsEvent(obj)
                    }
                } catch {
                    try? await Task.sleep(nanoseconds: 2_000_000_000)
                    if !Task.isCancelled && self.hubOnline {
                        self.connectClientWebSocket()
                    }
                    break
                }
            }
        }
    }

    private func handleWsEvent(_ obj: [String: Any]) {
        let event = obj["event"] as? String ?? ""
        let data = obj["data"] as? [String: Any] ?? [:]

        switch event {
        case "init":
            if let list = data["peers"] as? [[String: Any]] {
                parsePeers(list)
            }
            if let clip = data["clipboard"] as? [String: Any],
               let latest = clip["latest"] as? [String: Any] {
                applyClipboardDict(latest)
            }
            if let r = data["relay_connected"] as? Bool {
                relayConnected = r
            }
            if let auto = data["auto_mount_finder"] as? Bool {
                autoMountFinder = auto
            }
            if let rootArr = data["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
            }
            if let defPol = data["default_access_policy"] as? [String: Any] {
                defaultAccessPolicy = DeviceAccessPolicy.from(dict: defPol)
            }
        case "peers.changed":
            if let list = data["peers"] as? [[String: Any]] {
                parsePeers(list)
            }
            Task { await refreshNetworkStatus() }
        case "clipboard.changed":
            if let entry = data["entry"] as? [String: Any] {
                applyClipboardDict(entry)
            }
        case "relay.status":
            if let connected = data["connected"] as? Bool {
                relayConnected = connected
            }
        case "settings.changed":
            if let auto = data["auto_mount_finder"] as? Bool {
                autoMountFinder = auto
            }
            if let defPol = data["default_access_policy"] as? [String: Any] {
                defaultAccessPolicy = DeviceAccessPolicy.from(dict: defPol)
            }
        case "roots.changed":
            if let rootArr = data["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
            }
            if let defPol = data["default_access_policy"] as? [String: Any] {
                defaultAccessPolicy = DeviceAccessPolicy.from(dict: defPol)
            }
        default:
            break
        }
    }

    private func authorizedRequest(path: String, method: String = "GET", body: [String: Any]? = nil) -> URLRequest? {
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

    func refreshAll() async {
        await refreshNetworkStatus()
        await refreshPeers()
        await refreshClipboard()
    }

    func refreshNetworkStatus() async {
        guard let req = authorizedRequest(path: "/api/network/status") else { return }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse else { return }
            if http.statusCode == 401 {
                adminToken = await fetchBootstrapToken()
                return
            }
            guard http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }

            hubOnline = true
            macName = (j["mac_name"] as? String) ?? macName
            macId = (j["mac_id"] as? String) ?? macId
            relayConnected = (j["relay_connected"] as? Bool) ?? false
            relayUrl = j["relay_url"] as? String
            apkAvailable = (j["apk_available"] as? Bool) ?? false
            if let auto = j["auto_mount_finder"] as? Bool {
                autoMountFinder = auto
            }
            if let dir = j["finder_drives_dir"] as? String, !dir.isEmpty {
                drivesDir = dir
            }

            if let ifaceArr = j["interfaces"] as? [[String: Any]] {
                interfaces = ifaceArr.compactMap { item in
                    guard let name = item["name"] as? String,
                          let ip = item["ip"] as? String else { return nil }
                    return NetInterfaceInfo(name: name, ip: ip, kind: (item["kind"] as? String) ?? "other")
                }
            }
            let rawLanUrls = (j["lan_urls"] as? [String]) ?? []
            lanUrls = rawLanUrls.filter { $0.hasPrefix("http://") }
            if selectedLanBase.isEmpty || !lanUrls.contains(selectedLanBase) {
                selectedLanBase = lanUrls.first ?? ""
            }

            if let rootArr = j["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
            }
            if let defPol = j["default_access_policy"] as? [String: Any] {
                defaultAccessPolicy = DeviceAccessPolicy.from(dict: defPol)
            }
            if let p = j["pairing"] as? [String: Any] {
                pairing = PairingInfo(
                    macId: (p["mac_id"] as? String) ?? macId,
                    macName: (p["mac_name"] as? String) ?? macName,
                    pin: (p["pin"] as? String) ?? "------",
                    pairToken: (p["pair_token"] as? String) ?? "",
                    lanUrls: (p["lan_urls"] as? [String]) ?? rawLanUrls,
                    relayUrl: p["relay_url"] as? String,
                    relayWebUrl: p["relay_web_url"] as? String,
                    qrLanUrl: p["qr_lan_url"] as? String,
                    qrRelayUrl: p["qr_relay_url"] as? String,
                    qrUrl: p["qr_url"] as? String
                )
            }
        } catch {
            hubOnline = false
        }
    }

    func refreshPeers() async {
        guard let req = authorizedRequest(path: "/api/peers") else { return }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let arr = j["peers"] as? [[String: Any]] else { return }
            parsePeers(arr)
        } catch {}
    }

    private func applyClipboardDict(_ item: [String: Any]) {
        let kind = (item["kind"] as? String) ?? "text"
        latestClipboardKind = kind
        latestClipboard = (item["text"] as? String) ?? ""
        clipboardSource = (item["source_name"] as? String) ?? ""
        if kind == "image", let b64 = item["image_b64"] as? String,
           let raw = Data(base64Encoded: b64) {
            latestClipboardImage = NSImage(data: raw)
        } else {
            latestClipboardImage = nil
        }
    }

    func refreshClipboard() async {
        guard let req = authorizedRequest(path: "/api/clipboard") else { return }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            guard let http = resp as? HTTPURLResponse, http.statusCode == 200,
                  let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let latest = j["latest"] as? [String: Any] else { return }
            applyClipboardDict(latest)
        } catch {}
    }

    private func parsePeers(_ arr: [[String: Any]]) {
        let mapped = arr.map { item -> PeerInfo in
            let info = item["device_info"] as? [String: Any] ?? [:]
            return PeerInfo(
                peerId: (item["peer_id"] as? String) ?? "",
                name: (item["name"] as? String) ?? "Phone",
                platform: (item["platform"] as? String) ?? "unknown",
                connected: (item["connected"] as? Bool) ?? false,
                transport: (item["transport"] as? String) ?? "unknown",
                finderMounted: (item["finder_mounted"] as? Bool) ?? false,
                mountedPath: item["mounted_path"] as? String,
                mountError: item["mount_error"] as? String,
                isBrowserBridge: (info["browser_bridge"] as? Bool) ?? false,
                readonly: (item["readonly"] as? Bool) ?? true,
                deviceModel: item["device_model"] as? String,
                clientType: item["client_type"] as? String,
                hardwareId: item["hardware_id"] as? String,
                lastIp: item["last_ip"] as? String,
                accessPolicy: DeviceAccessPolicy.from(dict: item)
            )
        }
        // Client-side dedup safeguard so identical devices never appear twice
        var seenIds = Set<String>()
        var seenHw = Set<String>()
        var unique: [PeerInfo] = []
        for p in mapped.sorted(by: { ($0.connected ? 0 : 1) < ($1.connected ? 0 : 1) }) {
            if !p.peerId.isEmpty && !seenIds.insert(p.peerId).inserted {
                continue
            }
            if let hw = p.hardwareId, !hw.isEmpty && !seenHw.insert(hw).inserted {
                continue
            }
            unique.append(p)
        }
        peers = unique
    }

    private func parseRoots(_ arr: [[String: Any]]) {
        macRoots = arr.compactMap { item in
            guard let id = item["root_id"] as? String ?? item["path"] as? String,
                  let name = item["name"] as? String else { return nil }
            let real = (item["real_path"] as? String) ?? ""
            return MacRootInfo(id: id, name: name, realPath: real)
        }
    }

    func activeQrString(mode: Int) -> String? {
        guard let p = pairing else { return nil }
        if mode == 2 {
            let base = selectedLanBase.isEmpty ? (lanUrls.first ?? "") : selectedLanBase
            guard !base.isEmpty else { return nil }
            return "\(base.trimmingCharacters(in: CharacterSet(charactersIn: "/")))/download/NoBorders.apk"
        }
        if mode == 1 {
            return p.qrRelayUrl
        }
        if !selectedLanBase.isEmpty && !p.pairToken.isEmpty {
            return "\(selectedLanBase.trimmingCharacters(in: CharacterSet(charactersIn: "/")))/?pair_token=\(p.pairToken)"
        }
        return p.qrLanUrl ?? p.qrUrl
    }

    func generateQRImage(for text: String) -> NSImage? {
        guard let data = text.data(using: .utf8),
              let filter = CIFilter(name: "CIQRCodeGenerator") else { return nil }
        filter.setValue(data, forKey: "inputMessage")
        filter.setValue("M", forKey: "inputCorrectionLevel")
        guard let output = filter.outputImage else { return nil }

        let extent = output.extent.integral
        let targetSide: CGFloat = 420
        let scale = max(1, floor(targetSide / max(extent.width, 1)))
        let pixelSize = NSSize(width: extent.width * scale, height: extent.height * scale)

        let rep = NSCIImageRep(ciImage: output)
        let img = NSImage(size: pixelSize)
        img.lockFocus()
        NSGraphicsContext.current?.imageInterpolation = .none
        rep.draw(in: NSRect(origin: .zero, size: pixelSize))
        img.unlockFocus()
        return img
    }

    func refreshPairing() async {
        guard let req = authorizedRequest(path: "/api/pair/create", method: "POST", body: [:]) else { return }
        _ = try? await URLSession.shared.data(for: req)
        await refreshNetworkStatus()
        showToast("Generated new QR & PIN")
    }

    func openPeerInFinder(peerId: String) async {
        guard let req = authorizedRequest(path: "/api/finder/mount", method: "POST", body: ["device_id": peerId, "open": true]) else { return }
        do {
            let (data, _) = try await URLSession.shared.data(for: req)
            if let j = try JSONSerialization.jsonObject(with: data) as? [String: Any],
               let err = j["error"] as? String, !err.isEmpty {
                showToast("Finder mount error: \(err)")
            }
            await refreshPeers()
        } catch {
            showToast("Failed to open Finder")
        }
    }

    func openDrivesFolderInFinder() {
        recordRecentOption("drives_finder")
        let dirURL = URL(fileURLWithPath: drivesDir, isDirectory: true)
        try? FileManager.default.createDirectory(at: dirURL, withIntermediateDirectories: true)
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        proc.arguments = ["-a", "Finder", dirURL.path]
        try? proc.run()
    }

    func unlinkPeer(peerId: String) async {
        guard let req = authorizedRequest(path: "/api/peers/\(peerId)", method: "DELETE") else { return }
        _ = try? await URLSession.shared.data(for: req)
        await refreshPeers()
        showToast("Device unlinked")
    }

    func setPeerAccess(peerId: String, readonly: Bool) async {
        guard let req = authorizedRequest(path: "/api/peers/\(peerId)/access", method: "POST", body: ["readonly": readonly]) else { return }
        _ = try? await URLSession.shared.data(for: req)
        await refreshPeers()
        showToast(readonly ? "Set device to View Only" : "Enabled Full Access")
    }

    func updatePeerAccessPolicy(peerId: String, policy: DeviceAccessPolicy, readonly: Bool? = nil) async {
        var payload = policy.toPayload()
        if let readonly {
            payload["readonly"] = readonly
        }
        guard let req = authorizedRequest(path: "/api/peers/\(peerId)/access", method: "POST", body: payload) else { return }
        _ = try? await URLSession.shared.data(for: req)
        await refreshPeers()
        recordRecentOption("access_control")
    }

    func updateDefaultAccessPolicy(_ policy: DeviceAccessPolicy, applyToExisting: Bool = false) async {
        defaultAccessPolicy = policy
        var payload = policy.toPayload()
        payload["apply_to_existing"] = applyToExisting
        guard let req = authorizedRequest(path: "/api/access/default", method: "POST", body: payload) else { return }
        _ = try? await URLSession.shared.data(for: req)
        if applyToExisting {
            await refreshPeers()
        }
        recordRecentOption("default_access")
        showToast(applyToExisting ? "Applied folder access to all devices" : "Saved default folder access")
    }

    func clearOfflinePeers() async {
        guard let req = authorizedRequest(path: "/api/peers/offline", method: "DELETE") else { return }
        if let (data, resp) = try? await URLSession.shared.data(for: req),
           let http = resp as? HTTPURLResponse, http.statusCode == 200,
           let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
            if let list = j["peers"] as? [[String: Any]] {
                parsePeers(list)
            }
            let removed = (j["removed"] as? Int) ?? 0
            showToast(removed > 0 ? "Removed \(removed) offline device(s)" : "No offline devices to remove")
        }
    }

    func setAutoMountFinder(_ enabled: Bool) async {
        autoMountFinder = enabled
        settings.autoMountFinder = enabled
        saveSettings()
        recordRecentOption("auto_mount")
        if let req = authorizedRequest(path: "/api/finder/settings", method: "POST", body: ["auto_mount_finder": enabled]) {
            _ = try? await URLSession.shared.data(for: req)
        }
        await refreshPeers()
    }

    func saveRelay(urlText: String) async {
        recordRecentOption("relay")
        let clean = urlText.trimmingCharacters(in: .whitespacesAndNewlines)
        settings.relayUrl = clean
        settings.publicRelayUrl = clean
        saveSettings()
        await restartHub()
    }

    func addSharedFolder() {
        recordRecentOption("shared_folders")
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.prompt = "Share Folder"
        panel.message = "Choose a Mac folder to share with paired phones"
        guard panel.runModal() == .OK, let url = panel.url else { return }

        Task {
            guard let req = authorizedRequest(
                path: "/api/mac/roots",
                method: "POST",
                body: ["action": "add", "path": url.path, "name": url.lastPathComponent]
            ) else { return }
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse, http.statusCode == 200,
               let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let rootArr = j["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
                if !settings.customRoots.contains(where: { $0.path == url.path }) {
                    let safeId = "custom_" + url.lastPathComponent.lowercased().filter { $0.isLetter || $0.isNumber }
                    settings.customRoots.append(SavedRoot(id: safeId, name: url.lastPathComponent, path: url.path))
                    saveSettings()
                }
                showToast("Shared folder: \(url.lastPathComponent)")
            }
        }
    }

    func removeCustomRoot(_ root: MacRootInfo) {
        Task {
            guard let req = authorizedRequest(
                path: "/api/mac/roots",
                method: "POST",
                body: ["action": "remove", "id": root.id]
            ) else { return }
            if let (data, resp) = try? await URLSession.shared.data(for: req),
               let http = resp as? HTTPURLResponse, http.statusCode == 200,
               let j = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let rootArr = j["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
                settings.customRoots.removeAll { $0.path == root.realPath || $0.id == root.id }
                saveSettings()
                showToast("Removed shared folder")
            }
        }
    }

    func sendClipboard(_ text: String) async {
        guard !text.isEmpty,
              let req = authorizedRequest(path: "/api/clipboard", method: "POST", body: ["text": text]) else { return }
        _ = try? await URLSession.shared.data(for: req)
        await refreshClipboard()
        showToast("Clipboard synced to phone")
    }

    func copyToPasteboard(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    func copyLatestImageToPasteboard() {
        guard let img = latestClipboardImage else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.writeObjects([img])
        showToast("Copied image to Mac clipboard")
    }

    func saveLatestImage() {
        guard let img = latestClipboardImage,
              let tiff = img.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "noborders-clip.png"
        if panel.runModal() == .OK, let dest = panel.url {
            try? png.write(to: dest)
            showToast("Saved \(dest.lastPathComponent)")
        }
    }

    func revealApkInFinder() {
        if let cfg = resolveHubConfig() {
            let apk = cfg.apkPath ?? URL(fileURLWithPath: cfg.repoDir).appendingPathComponent("noborders/web/downloads/NoBorders.apk").path
            if FileManager.default.fileExists(atPath: apk) {
                NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: apk)])
                return
            }
        }
        showToast("NoBorders.apk not found")
    }

    func openHubLog() {
        if FileManager.default.fileExists(atPath: logURL.path) {
            NSWorkspace.shared.open(logURL)
        }
    }

    func openWebWorkspace() {
        if let url = URL(string: "http://127.0.0.1:\(hubPort)") {
            NSWorkspace.shared.open(url)
        }
    }

    func listRemoteEntries(side: String, peerId: String?, path: String) async -> [[String: Any]] {
        let basePath: String
        if side == "peer", let peerId, !peerId.isEmpty {
            basePath = "/api/peers/\(peerId)/fs/list"
        } else {
            basePath = "/api/mac/fs/list"
        }
        let encodedPath = path.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? ""
        guard let req = authorizedRequest(path: "\(basePath)?path=\(encodedPath)") else { return [] }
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

    func mediaStreamURL(side: String, peerId: String?, vpath: String) -> URL? {
        guard let token = adminToken, !token.isEmpty else { return nil }
        let route: String
        if side == "peer", let peerId, !peerId.isEmpty {
            route = "/api/peers/\(peerId)/fs/download"
        } else {
            route = "/api/mac/fs/download"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(route)")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "download", value: "0"),
            URLQueryItem(name: "token", value: token),
        ]
        return comps?.url
    }

    func mediaHlsURL(side: String, peerId: String?, vpath: String) -> URL? {
        guard let token = adminToken, !token.isEmpty else { return nil }
        let route: String
        if side == "peer", let peerId, !peerId.isEmpty {
            route = "/api/peers/\(peerId)/fs/hls/playlist.m3u8"
        } else {
            route = "/api/mac/fs/hls/playlist.m3u8"
        }
        var comps = URLComponents(string: "http://127.0.0.1:\(hubPort)\(route)")
        comps?.queryItems = [
            URLQueryItem(name: "path", value: vpath),
            URLQueryItem(name: "token", value: token),
        ]
        return comps?.url
    }

    func setLaunchAtLogin(_ enabled: Bool) {
        recordRecentOption("launch_login")
        if enabled {
            let launchDir = launchAgentURL.deletingLastPathComponent()
            try? FileManager.default.createDirectory(at: launchDir, withIntermediateDirectories: true)
            let appExec: String
            let installedExec = "/Applications/NoBorders.app/Contents/MacOS/NoBorders"
            if FileManager.default.isExecutableFile(atPath: installedExec) {
                appExec = installedExec
            } else if let currentExec = Bundle.main.executablePath {
                appExec = currentExec
            } else {
                return
            }
            let plist: [String: Any] = [
                "Label": "com.noborders.app",
                "ProgramArguments": [appExec, "--background"],
                "RunAtLoad": true,
                "ProcessType": "Interactive",
            ]
            if let data = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
                try? data.write(to: launchAgentURL, options: .atomic)
                launchAtLogin = true
                showToast("Launch at Login enabled")
            }
        } else {
            try? FileManager.default.removeItem(at: launchAgentURL)
            launchAtLogin = false
            showToast("Launch at Login disabled")
        }
    }

    // MARK: - In-App Self-Update (Option A)

    private var isRunningAsAppBundle: Bool {
        Bundle.main.bundleIdentifier != nil && Bundle.main.bundleURL.pathExtension == "app"
    }

    private func postUpdateAvailableNotification(latestVersion: String) {
        NSApp.requestUserAttention(.informationalRequest)
        guard isRunningAsAppBundle else { return }
        let center = UNUserNotificationCenter.current()
        let content = UNMutableNotificationContent()
        content.title = "NoBorders v\(latestVersion) Available"
        content.body = "Installed: v\(currentAppVersion). Click to choose whether to update."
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

    func checkForUpdatesIfStale() {
        let lastCheck = UserDefaults.standard.double(forKey: lastUpdateCheckDefaultsKey)
        let now = Date().timeIntervalSince1970
        if lastCheck > 0 && (now - lastCheck) < foregroundUpdateStaleSeconds {
            return
        }
        Task { [weak self] in
            await self?.checkForUpdates(userInitiated: false)
        }
    }

    func openUpdatePrompt() {
        guard updateAvailable, !updateDownloading, latestVersion != nil else { return }
        updatePromptPending = true
    }

    func dismissUpdatePrompt(skipVersion: Bool = false) {
        updatePromptPending = false
        if let latest = latestVersion?.trimmingCharacters(in: .whitespacesAndNewlines), !latest.isEmpty {
            UserDefaults.standard.set(latest, forKey: dismissedUpdatePromptDefaultsKey)
            if skipVersion {
                UserDefaults.standard.set(latest, forKey: skippedUpdateDefaultsKey)
                skippedUpdateVersion = latest
            }
        }
    }

    private func scheduleBackgroundUpdateCheck() {
        guard !didScheduleAutoUpdateCheck else { return }
        didScheduleAutoUpdateCheck = true

        backgroundUpdateLoopTask?.cancel()
        backgroundUpdateLoopTask = Task { [weak self] in
            try? await Task.sleep(nanoseconds: 2_500_000_000)
            guard let self, !Task.isCancelled else { return }

            let envOverride = (ProcessInfo.processInfo.environment["NOBORDERS_UPDATE_MANIFEST_URL"] ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let lastCheck = UserDefaults.standard.double(forKey: self.lastUpdateCheckDefaultsKey)
            let now = Date().timeIntervalSince1970
            if !envOverride.isEmpty || lastCheck == 0 || (now - lastCheck) >= self.foregroundUpdateStaleSeconds {
                await self.checkForUpdates(userInitiated: false)
            }

            let pollNs = UInt64(self.autoUpdateIntervalSeconds * 1_000_000_000)
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: pollNs)
                if Task.isCancelled { break }
                await self.checkForUpdates(userInitiated: false)
            }
        }
    }

    func checkForUpdates(userInitiated: Bool = false) async {
        if updateDownloading {
            if userInitiated { showToast("Update installation already in progress") }
            return
        }
        if updateChecking {
            if userInitiated { showToast("Already checking for updates…") }
            return
        }

        updateChecking = true
        if userInitiated {
            recordRecentOption("updates")
            updateStatusText = "Checking for updates…"
        }
        defer { updateChecking = false }

        UserDefaults.standard.set(Date().timeIntervalSince1970, forKey: lastUpdateCheckDefaultsKey)

        let envManifest = (ProcessInfo.processInfo.environment["NOBORDERS_UPDATE_MANIFEST_URL"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let manifestURLString = envManifest.isEmpty ? defaultManifestURL : envManifest
        let envAPI = (ProcessInfo.processInfo.environment["NOBORDERS_RELEASES_API_URL"] ?? "")
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let apiURLString = envAPI.isEmpty ? defaultReleasesAPIURL : envAPI

        do {
            let candidate = try await fetchLatestRelease(manifestURLString: manifestURLString, apiURLString: apiURLString)
            let newer = Self.isNewerVersion(current: currentAppVersion, candidate: candidate.version)
            let cleanCandidate = candidate.version.trimmingCharacters(in: .whitespacesAndNewlines)

            latestVersion = cleanCandidate
            latestReleaseNotesUrl = candidate.releaseNotesUrl

            if newer {
                if let rawUrl = candidate.macAssetUrl, let validated = try? Self.validateUpdateURL(rawUrl) {
                    latestMacAssetUrl = validated.absoluteString
                    latestMacAssetSha256 = candidate.macAssetSha256
                    updateAvailable = true
                    updateStatusText = "Update available: v\(cleanCandidate)"

                    let defaults = UserDefaults.standard
                    var skipped = defaults.string(forKey: skippedUpdateDefaultsKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    var dismissed = defaults.string(forKey: dismissedUpdatePromptDefaultsKey)?.trimmingCharacters(in: .whitespacesAndNewlines)
                    let lastNotified = defaults.string(forKey: lastNotifiedUpdateDefaultsKey)?.trimmingCharacters(in: .whitespacesAndNewlines)

                    if userInitiated {
                        if skipped?.caseInsensitiveCompare(cleanCandidate) == .orderedSame {
                            defaults.removeObject(forKey: skippedUpdateDefaultsKey)
                            skipped = nil
                            skippedUpdateVersion = nil
                        }
                        if dismissed?.caseInsensitiveCompare(cleanCandidate) == .orderedSame {
                            defaults.removeObject(forKey: dismissedUpdatePromptDefaultsKey)
                            dismissed = nil
                        }
                        showToast("NoBorders v\(cleanCandidate) is available")
                        updatePromptPending = true
                    } else {
                        let isSkipped = skipped?.caseInsensitiveCompare(cleanCandidate) == .orderedSame
                        let isDismissed = dismissed?.caseInsensitiveCompare(cleanCandidate) == .orderedSame
                        let isNotified = lastNotified?.caseInsensitiveCompare(cleanCandidate) == .orderedSame
                        if !isSkipped && !isNotified {
                            postUpdateAvailableNotification(latestVersion: cleanCandidate)
                            defaults.set(cleanCandidate, forKey: lastNotifiedUpdateDefaultsKey)
                        }
                        if !isSkipped && !isDismissed {
                            updatePromptPending = true
                        }
                    }
                } else {
                    latestMacAssetUrl = nil
                    latestMacAssetSha256 = nil
                    updateAvailable = false
                    updatePromptPending = false
                    updateStatusText = "v\(cleanCandidate) macOS package not published yet"
                    if userInitiated {
                        showToast("v\(cleanCandidate) has no macOS zip attached yet")
                    }
                }
            } else {
                latestMacAssetUrl = nil
                latestMacAssetSha256 = nil
                updateAvailable = false
                updatePromptPending = false
                updateStatusText = "Up to date (v\(currentAppVersion))"
                if userInitiated {
                    showToast("NoBorders v\(currentAppVersion) is up to date")
                }
            }
        } catch {
            if userInitiated {
                updateStatusText = "Update check failed"
                showToast("Update check failed: \(error.localizedDescription)")
            }
        }
    }

    private func fetchLatestRelease(manifestURLString: String, apiURLString: String) async throws -> ReleaseCandidate {
        if let manifestURL = try? Self.validateUpdateURL(manifestURLString) {
            var req = URLRequest(url: manifestURL)
            req.timeoutInterval = 12
            req.cachePolicy = .reloadIgnoringLocalCacheData
            req.setValue("NoBorders/\(currentAppVersion)", forHTTPHeaderField: "User-Agent")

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
        req.setValue("NoBorders/\(currentAppVersion)", forHTTPHeaderField: "User-Agent")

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

    private func refreshLaunchAgentIfNeeded(targetAppURL: URL) {
        let fm = FileManager.default
        guard fm.fileExists(atPath: launchAgentURL.path),
              let data = try? Data(contentsOf: launchAgentURL),
              var plist = (try? PropertyListSerialization.propertyList(from: data, options: [], format: nil)) as? [String: Any] else {
            return
        }
        let targetExec = targetAppURL.appendingPathComponent("Contents/MacOS/NoBorders").path
        var args = (plist["ProgramArguments"] as? [String]) ?? []
        if args.first != targetExec {
            if args.isEmpty {
                args = [targetExec, "--background"]
            } else {
                args[0] = targetExec
            }
            plist["ProgramArguments"] = args
            if let updated = try? PropertyListSerialization.data(fromPropertyList: plist, format: .xml, options: 0) {
                try? updated.write(to: launchAgentURL, options: .atomic)
            }
        }
    }

    func installAvailableUpdate() async {
        guard !updateDownloading else {
            showToast("Update installation already in progress")
            return
        }
        guard let assetUrlStr = latestMacAssetUrl else {
            showToast("No downloadable macOS update available")
            return
        }

        let bundleURL = Bundle.main.bundleURL
        guard bundleURL.pathExtension == "app" else {
            showToast("Self-update requires running from NoBorders.app")
            return
        }

        let targetVersionLabel = latestVersion ?? "latest"
        updateDownloading = true
        updateProgress = 0.0
        updateStatusText = "Downloading v\(targetVersionLabel)…"

        let updatesDir = updatesDirURL
        let zipURL = updatesDir.appendingPathComponent("NoBorders-macOS.zip")
        let zipPartURL = updatesDir.appendingPathComponent("NoBorders-macOS.zip.part")
        let stagedDir = updatesDir.appendingPathComponent("staged", isDirectory: true)
        let expectedSha = latestMacAssetSha256?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()

        do {
            let assetURL = try Self.validateUpdateURL(assetUrlStr)
            let fm = FileManager.default
            try fm.createDirectory(at: updatesDir, withIntermediateDirectories: true)

            _ = try await downloadUpdateZip(from: assetURL, to: zipPartURL)

            if let expectedSha, !expectedSha.isEmpty {
                updateStatusText = "Verifying SHA-256…"
                let actualSha = try await Task.detached(priority: .userInitiated) {
                    try Self.sha256Hex(of: zipPartURL)
                }.value
                guard actualSha == expectedSha else {
                    try? fm.removeItem(at: zipPartURL)
                    throw Self.updaterError("SHA-256 mismatch (expected \(expectedSha.prefix(12))…, got \(actualSha.prefix(12))…)")
                }
            }

            if fm.fileExists(atPath: zipURL.path) {
                try fm.removeItem(at: zipURL)
            }
            try fm.moveItem(at: zipPartURL, to: zipURL)

            updateStatusText = "Extracting update…"
            let stagedAppURL = try await Task.detached(priority: .userInitiated) { () -> URL in
                let localFm = FileManager.default
                if localFm.fileExists(atPath: stagedDir.path) {
                    try localFm.removeItem(at: stagedDir)
                }
                try localFm.createDirectory(at: stagedDir, withIntermediateDirectories: true)
                try Self.runSyncProcess(executable: "/usr/bin/ditto", arguments: ["-xk", zipURL.path, stagedDir.path])

                guard let foundApp = Self.findExtractedApp(in: stagedDir) else {
                    throw Self.updaterError("NoBorders.app not found inside update archive")
                }
                guard let candidateBundle = Bundle(url: foundApp),
                      candidateBundle.bundleIdentifier == "com.noborders.app" else {
                    throw Self.updaterError("Invalid bundle identifier in update")
                }
                guard let execURL = candidateBundle.executableURL,
                      localFm.isExecutableFile(atPath: execURL.path) else {
                    throw Self.updaterError("Missing executable in staged NoBorders.app")
                }
                return foundApp
            }.value

            let targetAppURL = Self.resolveUpdateTargetURL(for: bundleURL)
            if targetAppURL.standardizedFileURL.path != bundleURL.standardizedFileURL.path {
                updateStatusText = "Installing to \(targetAppURL.deletingLastPathComponent().lastPathComponent) & restarting…"
            } else {
                updateStatusText = "Installing update & restarting…"
            }
            stopManagedHubProcessSync()

            let scriptURL = try Self.writeUpdaterScript(
                updatesDir: updatesDir,
                stagedAppURL: stagedAppURL,
                stagedDir: stagedDir,
                zipURL: zipURL,
                targetAppURL: targetAppURL,
                launchedAppURL: bundleURL,
                parentPid: ProcessInfo.processInfo.processIdentifier
            )

            refreshLaunchAgentIfNeeded(targetAppURL: targetAppURL)
            try Self.launchDetachedShellScript(scriptURL)
            NSApp.terminate(nil)
        } catch {
            try? FileManager.default.removeItem(at: zipPartURL)
            updateDownloading = false
            updateProgress = 0.0
            updateStatusText = "Update failed"
            showToast("Update failed: \(error.localizedDescription)")
            if !hubOnline {
                await ensureHubRunning()
            }
        }
    }

    private func downloadUpdateZip(from url: URL, to destURL: URL) async throws -> URL {
        let userAgent = "NoBorders/\(currentAppVersion)"
        return try await withCheckedThrowingContinuation { continuation in
            let delegate = UpdateDownloadDelegate(destURL: destURL, continuation: continuation) { [weak self] pct in
                Task { @MainActor in
                    self?.updateProgress = pct
                }
            }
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

    private nonisolated static func updaterError(_ message: String) -> NSError {
        NSError(domain: "NoBordersUpdater", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
    }

    private nonisolated static func validateUpdateURL(_ raw: String) throws -> URL {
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

    private nonisolated static func stripVersionPrefix(_ raw: String) -> String {
        var s = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if s.hasPrefix("v") || s.hasPrefix("V") {
            s.removeFirst()
        }
        return s
    }

    private nonisolated static func parseVersionTuple(_ raw: String) -> ([Int], String) {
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

    private nonisolated static func isNewerVersion(current: String, candidate: String) -> Bool {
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
        return candPre > curPre
    }

    private nonisolated static func parseReleaseManifest(data: Data) -> ReleaseCandidate? {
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

    private nonisolated static func parseGitHubRelease(data: Data) -> ReleaseCandidate? {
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

    private nonisolated static func sha256Hex(of fileURL: URL) throws -> String {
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

    private nonisolated static func runSyncProcess(executable: String, arguments: [String]) throws {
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

    private nonisolated static func findExtractedApp(in stagedDir: URL) -> URL? {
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

    private nonisolated static func shellQuote(_ value: String) -> String {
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

    private nonisolated static func resolveUpdateTargetURL(for launchedBundleURL: URL) -> URL {
        let (isTranslocated, originalURL) = resolveOriginalURLFromTranslocation(launchedBundleURL)
        return resolveUpdateTargetURL(
            launchedBundleURL: launchedBundleURL,
            isTranslocated: isTranslocated,
            originalURL: originalURL,
            isReadOnly: { isVolumeReadOnly($0) },
            fileExists: { FileManager.default.fileExists(atPath: $0) }
        )
    }

    private nonisolated static func writeUpdaterScript(
        updatesDir: URL,
        stagedAppURL: URL,
        stagedDir: URL,
        zipURL: URL,
        targetAppURL: URL,
        launchedAppURL: URL,
        parentPid: Int32
    ) throws -> URL {
        let fm = FileManager.default
        let targetParent = targetAppURL.deletingLastPathComponent()
        let parentWritable = fm.isWritableFile(atPath: targetParent.path)
        let targetWritable = !fm.fileExists(atPath: targetAppURL.path) || fm.isWritableFile(atPath: targetAppURL.path)
        let needsAdmin = !(parentWritable && targetWritable)
        let targetUID = getuid()
        let targetGID = getgid()

        let scriptURL = updatesDir.appendingPathComponent("apply_update.sh")
        let rootScriptURL = updatesDir.appendingPathComponent("apply_update_root.sh")
        let logFileURL = updatesDir.appendingPathComponent("updater.log")
        let lsregisterPath = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

        let swapBlock: String
        if needsAdmin {
            let rootBody = """
            #!/bin/sh
            set -u
            STAGED_APP=\(shellQuote(stagedAppURL.path))
            TARGET_APP=\(shellQuote(targetAppURL.path))
            BACKUP_APP="${TARGET_APP}.nb-backup.$$"
            TARGET_UID=\(targetUID)
            TARGET_GID=\(targetGID)

            /usr/bin/xattr -dr com.apple.quarantine "$STAGED_APP" 2>/dev/null || true
            /usr/bin/xattr -cr "$STAGED_APP" 2>/dev/null || true
            rm -rf "$BACKUP_APP"
            if [ -e "$TARGET_APP" ]; then
              mv "$TARGET_APP" "$BACKUP_APP" || exit 1
            fi
            if /usr/bin/ditto "$STAGED_APP" "$TARGET_APP"; then
              rm -rf "$BACKUP_APP"
              /usr/bin/xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true
              /usr/bin/xattr -cr "$TARGET_APP" 2>/dev/null || true
              /usr/sbin/chown -R "$TARGET_UID:$TARGET_GID" "$TARGET_APP" 2>/dev/null || true
              exit 0
            else
              rm -rf "$TARGET_APP"
              if [ -e "$BACKUP_APP" ]; then
                mv "$BACKUP_APP" "$TARGET_APP"
              fi
              exit 1
            fi
            """
            try rootBody.write(to: rootScriptURL, atomically: true, encoding: .utf8)
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: rootScriptURL.path)

            swapBlock = """
            ROOT_SCRIPT=\(shellQuote(rootScriptURL.path))
            if /usr/bin/osascript - "$ROOT_SCRIPT" <<'APPLESCRIPT'
            on run argv
              do shell script "/bin/sh " & quoted form of (item 1 of argv) with administrator privileges
            end run
            APPLESCRIPT
            then
              if [ -x "$LSREG" ]; then
                if [ "$LAUNCHED_APP" != "$TARGET_APP" ]; then
                  "$LSREG" -u "$LAUNCHED_APP" 2>/dev/null || true
                fi
                "$LSREG" -f "$TARGET_APP" 2>/dev/null || true
              fi
              rm -rf "$STAGED_DIR" "$ZIP_FILE" "$ROOT_SCRIPT" "$SELF_SCRIPT"
              echo "Update complete; launching $TARGET_APP"
              /usr/bin/open "$TARGET_APP"
            else
              echo "Administrator authorization failed or was cancelled"
              rm -f "$ROOT_SCRIPT" "$SELF_SCRIPT"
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
            BACKUP_APP="${TARGET_APP}.nb-backup.$$"
            rm -rf "$BACKUP_APP"
            if [ -e "$TARGET_APP" ]; then
              if ! mv "$TARGET_APP" "$BACKUP_APP"; then
                echo "Failed to move current bundle to backup"
                if [ -e "$TARGET_APP" ]; then
                  /usr/bin/open "$TARGET_APP" 2>/dev/null || true
                elif [ -e "$LAUNCHED_APP" ]; then
                  /usr/bin/open "$LAUNCHED_APP" 2>/dev/null || true
                fi
                exit 1
              fi
            fi
            if /usr/bin/ditto "$STAGED_APP" "$TARGET_APP"; then
              rm -rf "$BACKUP_APP"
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

        try body.write(to: scriptURL, atomically: true, encoding: .utf8)
        try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: scriptURL.path)
        return scriptURL
    }

    private nonisolated static func launchDetachedShellScript(_ scriptURL: URL) throws {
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
