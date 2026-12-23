import AppKit
import Combine
import CoreImage
import Darwin
import Foundation
@preconcurrency import UserNotifications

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
    private let api: HubApiClient
    private var hubProcess: Process? = nil
    private var pollTimer: Timer? = nil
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
        HubApiClient.currentAppVersion
    }

    init(port: Int = 8765) {
        self.hubPort = port
        self.api = HubApiClient(port: port)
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

    func ensureHubRunning() async {
        hubStarting = true
        hubError = nil

        if let existingToken = await api.fetchBootstrapToken() {
            api.adminToken = existingToken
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
            if let tok = await api.fetchBootstrapToken() {
                api.adminToken = tok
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
        var args: [String] = cfg.isStandalone ? [] : ["-m", "noborders.hub.cli"]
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
        api.disconnectWebSocket()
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
        api.disconnectWebSocket()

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
                    if let tok = await self.api.fetchBootstrapToken() {
                        self.api.adminToken = tok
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
        api.connectClientWebSocket(
            onEvent: { [weak self] obj in
                self?.handleWsEvent(obj)
            },
            shouldReconnect: { [weak self] in
                self?.hubOnline == true
            }
        )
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

    func refreshAll() async {
        await refreshNetworkStatus()
        await refreshPeers()
        await refreshClipboard()
    }

    func refreshNetworkStatus() async {
        do {
            let (statusCode, maybeJson) = try await api.fetchNetworkStatus()
            if statusCode == 401 {
                api.adminToken = await api.fetchBootstrapToken()
                return
            }
            guard statusCode == 200, let j = maybeJson else { return }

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
        guard let arr = await api.fetchPeers() else { return }
        parsePeers(arr)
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
        guard let latest = await api.fetchLatestClipboard() else { return }
        applyClipboardDict(latest)
    }

    private func parsePeers(_ arr: [[String: Any]]) {
        let mapped = arr.map { item -> PeerInfo in
            let info = item["device_info"] as? [String: Any] ?? [:]
            let policy = DeviceAccessPolicy.from(dict: item)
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
                readonly: policy.readonly,
                deviceModel: item["device_model"] as? String,
                clientType: item["client_type"] as? String,
                hardwareId: item["hardware_id"] as? String,
                lastIp: item["last_ip"] as? String,
                accessPolicy: policy
            )
        }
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
        await api.createPairing()
        await refreshNetworkStatus()
        showToast("Generated new QR & PIN")
    }

    func openPeerInFinder(peerId: String) async {
        do {
            if let j = try await api.mountPeerInFinder(peerId: peerId),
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
        await api.unlinkPeer(peerId: peerId)
        await refreshPeers()
        showToast("Device unlinked")
    }

    func setPeerAccess(peerId: String, readonly: Bool) async {
        let basePolicy = peers.first(where: { $0.peerId == peerId })?.accessPolicy ?? DeviceAccessPolicy(readonly: readonly)
        await api.postPeerAccessPolicy(peerId: peerId, policy: basePolicy, readonly: readonly)
        await refreshPeers()
        showToast(readonly ? "Set device to View Only" : "Enabled Full Access")
    }

    func updatePeerAccessPolicy(peerId: String, policy: DeviceAccessPolicy, readonly: Bool? = nil) async {
        await api.postPeerAccessPolicy(peerId: peerId, policy: policy, readonly: readonly)
        await refreshPeers()
        recordRecentOption("access_control")
    }

    func updateDefaultAccessPolicy(_ policy: DeviceAccessPolicy, applyToExisting: Bool = false) async {
        defaultAccessPolicy = policy
        await api.postDefaultAccessPolicy(policy, applyToExisting: applyToExisting)
        if applyToExisting {
            await refreshPeers()
        }
        recordRecentOption("default_access")
        showToast(applyToExisting ? "Applied folder access to all devices" : "Saved default folder access")
    }

    func clearOfflinePeers() async {
        guard let j = await api.clearOfflinePeers() else { return }
        if let list = j["peers"] as? [[String: Any]] {
            parsePeers(list)
        }
        let removed = (j["removed"] as? Int) ?? 0
        showToast(removed > 0 ? "Removed \(removed) offline device(s)" : "No offline devices to remove")
    }

    func setAutoMountFinder(_ enabled: Bool) async {
        autoMountFinder = enabled
        settings.autoMountFinder = enabled
        saveSettings()
        recordRecentOption("auto_mount")
        await api.setAutoMountFinder(enabled)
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
            if let rootArr = await api.addSharedRoot(path: url.path, name: url.lastPathComponent) {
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
            if let rootArr = await api.removeSharedRoot(id: root.id) {
                parseRoots(rootArr)
                settings.customRoots.removeAll { $0.path == root.realPath || $0.id == root.id }
                saveSettings()
                showToast("Removed shared folder")
            }
        }
    }

    func sendClipboard(_ text: String) async {
        guard !text.isEmpty else { return }
        await api.sendClipboard(text)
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
        await api.listRemoteEntries(side: side, peerId: peerId, path: path)
    }

    func mediaStreamURL(side: String, peerId: String?, vpath: String) -> URL? {
        api.mediaStreamURL(side: side, peerId: peerId, vpath: vpath)
    }

    func mediaHlsURL(side: String, peerId: String?, vpath: String) -> URL? {
        api.mediaHlsURL(side: side, peerId: peerId, vpath: vpath)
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
            let candidate = try await api.fetchLatestRelease(manifestURLString: manifestURLString, apiURLString: apiURLString)
            let newer = HubApiClient.isNewerVersion(current: currentAppVersion, candidate: candidate.version)
            let cleanCandidate = candidate.version.trimmingCharacters(in: .whitespacesAndNewlines)

            latestVersion = cleanCandidate
            latestReleaseNotesUrl = candidate.releaseNotesUrl

            if newer {
                if let rawUrl = candidate.macAssetUrl, let validated = try? HubApiClient.validateUpdateURL(rawUrl) {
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
            let assetURL = try HubApiClient.validateUpdateURL(assetUrlStr)
            let fm = FileManager.default
            try fm.createDirectory(at: updatesDir, withIntermediateDirectories: true)

            _ = try await api.downloadUpdateZip(from: assetURL, to: zipPartURL) { [weak self] pct in
                Task { @MainActor in
                    self?.updateProgress = pct
                }
            }

            if let expectedSha, !expectedSha.isEmpty {
                updateStatusText = "Verifying SHA-256…"
                let actualSha = try await Task.detached(priority: .userInitiated) {
                    try HubApiClient.sha256Hex(of: zipPartURL)
                }.value
                guard actualSha == expectedSha else {
                    try? fm.removeItem(at: zipPartURL)
                    throw HubApiClient.updaterError("SHA-256 mismatch (expected \(expectedSha.prefix(12))…, got \(actualSha.prefix(12))…)")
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
                try HubApiClient.runSyncProcess(executable: "/usr/bin/ditto", arguments: ["-xk", zipURL.path, stagedDir.path])

                guard let foundApp = HubApiClient.findExtractedApp(in: stagedDir) else {
                    throw HubApiClient.updaterError("NoBorders.app not found inside update archive")
                }
                guard let candidateBundle = Bundle(url: foundApp),
                      candidateBundle.bundleIdentifier == "com.noborders.app" else {
                    throw HubApiClient.updaterError("Invalid bundle identifier in update")
                }
                guard let execURL = candidateBundle.executableURL,
                      localFm.isExecutableFile(atPath: execURL.path) else {
                    throw HubApiClient.updaterError("Missing executable in staged NoBorders.app")
                }
                return foundApp
            }.value

            let targetAppURL = HubApiClient.resolveUpdateTargetURL(for: bundleURL)
            if targetAppURL.standardizedFileURL.path != bundleURL.standardizedFileURL.path {
                updateStatusText = "Installing to \(targetAppURL.deletingLastPathComponent().lastPathComponent) & restarting…"
            } else {
                updateStatusText = "Installing update & restarting…"
            }
            stopManagedHubProcessSync()

            let scriptURL = try HubApiClient.writeUpdaterScript(
                updatesDir: updatesDir,
                stagedAppURL: stagedAppURL,
                stagedDir: stagedDir,
                zipURL: zipURL,
                targetAppURL: targetAppURL,
                launchedAppURL: bundleURL,
                parentPid: ProcessInfo.processInfo.processIdentifier
            )

            refreshLaunchAgentIfNeeded(targetAppURL: targetAppURL)
            try HubApiClient.launchDetachedShellScript(scriptURL)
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

    nonisolated static func isTranslocatedPath(_ path: String) -> Bool {
        HubApiClient.isTranslocatedPath(path)
    }

    nonisolated static func resolveUpdateTargetURL(
        launchedBundleURL: URL,
        isTranslocated: Bool,
        originalURL: URL?,
        isReadOnly: (URL) -> Bool,
        fileExists: (String) -> Bool,
        fallbackAppURL: URL = URL(fileURLWithPath: "/Applications/NoBorders.app", isDirectory: true)
    ) -> URL {
        HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: launchedBundleURL,
            isTranslocated: isTranslocated,
            originalURL: originalURL,
            isReadOnly: isReadOnly,
            fileExists: fileExists,
            fallbackAppURL: fallbackAppURL
        )
    }
}
