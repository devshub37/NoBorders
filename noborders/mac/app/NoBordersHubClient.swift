import AppKit
import Combine
import CoreImage
import Foundation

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
    @Published var allowPermanentDelete: Bool = false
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
    let api: HubApiClient
    var hubProcess: Process? = nil
    var pollTimer: Timer? = nil
    var toastClearTask: Task<Void, Never>? = nil
    var backgroundUpdateLoopTask: Task<Void, Never>? = nil
    var didScheduleAutoUpdateCheck = false
    var isShuttingDown = false

    let lastUpdateCheckDefaultsKey = "noborders.lastUpdateCheckAt"
    let lastNotifiedUpdateDefaultsKey = "noborders.lastNotifiedUpdateVersion"
    let dismissedUpdatePromptDefaultsKey = "noborders.dismissedUpdatePromptVersion"
    let skippedUpdateDefaultsKey = "noborders.skippedUpdateVersion"
    let initialFolderPermDefaultsKey = "noborders.didRequestInitialFolderPermissions.v1"
    let allowPermanentDeleteDefaultsKey = "noborders.allowPermanentDelete"
    let autoUpdateIntervalSeconds: TimeInterval = 15 * 60
    let foregroundUpdateStaleSeconds: TimeInterval = 5 * 60
    let defaultManifestURL = "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-release.json"
    let defaultReleasesAPIURL = "https://api.github.com/repos/devshub37/NoBorders/releases/latest"

    let stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".noborders", isDirectory: true)
    var settingsURL: URL { stateDir.appendingPathComponent("app_settings.json") }
    var logURL: URL { stateDir.appendingPathComponent("mac-hub.log") }
    var updatesDirURL: URL {
        let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support", isDirectory: true)
        return appSupport.appendingPathComponent("NoBorders/updates", isDirectory: true)
    }
    var launchAgentURL: URL {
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
        self.allowPermanentDelete = settings.allowPermanentDelete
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

    func mintMediaToken(side: String, peerId: String?, path: String, ttlSeconds: Int = 300) async -> String? {
        await api.mintMediaToken(side: side, peerId: peerId, path: path, ttlSeconds: ttlSeconds)?.token
    }

    func mediaStreamURL(side: String, peerId: String?, vpath: String, mediaToken: String) -> URL? {
        api.mediaStreamURL(side: side, peerId: peerId, vpath: vpath, mediaToken: mediaToken)
    }

    func mediaHlsURL(side: String, peerId: String?, vpath: String, mediaToken: String) -> URL? {
        api.mediaHlsURL(side: side, peerId: peerId, vpath: vpath, mediaToken: mediaToken)
    }
}
