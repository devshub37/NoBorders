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
    @Published var clipboardHistory: [ClipboardHistoryItem] = []
    @Published var sendingToPeerId: String? = nil
    @Published var discoveredHubs: [DiscoveredHubInfo] = []
    @Published var scanningHubs: Bool = false
    @Published var linkedRemoteHubName: String? = nil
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
    var remotePeerProcess: Process? = nil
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
        let ok = await api.createPairing()
        await refreshNetworkStatus()
        showToast(ok ? "Generated new QR & PIN" : "Failed to generate new QR & PIN")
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
        do {
            try proc.run()
        } catch {
            showToast("Failed to open Finder: \(error.localizedDescription)")
        }
    }

    func unlinkPeer(peerId: String) async {
        let ok = await api.unlinkPeer(peerId: peerId)
        await refreshPeers()
        showToast(ok ? "Device unlinked" : "Failed to unlink device")
    }

    func setPeerAccess(peerId: String, readonly: Bool) async {
        let basePolicy = peers.first(where: { $0.peerId == peerId })?.accessPolicy ?? DeviceAccessPolicy(readonly: readonly)
        let ok = await api.postPeerAccessPolicy(peerId: peerId, policy: basePolicy, readonly: readonly)
        await refreshPeers()
        if ok {
            showToast(readonly ? "Set device to View Only" : "Enabled Full Access")
        } else {
            showToast("Failed to update device access")
        }
    }

    func updatePeerAccessPolicy(peerId: String, policy: DeviceAccessPolicy, readonly: Bool? = nil) async {
        let ok = await api.postPeerAccessPolicy(peerId: peerId, policy: policy, readonly: readonly)
        await refreshPeers()
        if ok {
            recordRecentOption("access_control")
        } else {
            showToast("Failed to update folder access")
        }
    }

    func updateDefaultAccessPolicy(_ policy: DeviceAccessPolicy, applyToExisting: Bool = false) async {
        let previous = defaultAccessPolicy
        defaultAccessPolicy = policy
        let ok = await api.postDefaultAccessPolicy(policy, applyToExisting: applyToExisting)
        if !ok {
            defaultAccessPolicy = previous
            showToast("Failed to save default folder access")
            return
        }
        if applyToExisting {
            await refreshPeers()
        }
        recordRecentOption("default_access")
        showToast(applyToExisting ? "Applied folder access to all devices" : "Saved default folder access")
    }

    func clearOfflinePeers() async {
        guard let j = await api.clearOfflinePeers() else {
            showToast("Failed to clear offline devices")
            return
        }
        if let list = j["peers"] as? [[String: Any]] {
            parsePeers(list)
        }
        let removed = (j["removed"] as? Int) ?? 0
        showToast(removed > 0 ? "Removed \(removed) offline device(s)" : "No offline devices to remove")
    }

    func setAutoMountFinder(_ enabled: Bool) async {
        let previous = autoMountFinder
        autoMountFinder = enabled
        settings.autoMountFinder = enabled
        saveSettings()
        recordRecentOption("auto_mount")
        let ok = await api.setAutoMountFinder(enabled)
        if !ok {
            autoMountFinder = previous
            settings.autoMountFinder = previous
            saveSettings()
            showToast("Failed to update Auto-Finder setting")
            return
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
            if let rootArr = await api.addSharedRoot(path: url.path, name: url.lastPathComponent) {
                parseRoots(rootArr)
                if !settings.customRoots.contains(where: { $0.path == url.path }) {
                    let safeId = "custom_" + url.lastPathComponent.lowercased().filter { $0.isLetter || $0.isNumber }
                    settings.customRoots.append(SavedRoot(id: safeId, name: url.lastPathComponent, path: url.path))
                    saveSettings()
                }
                showToast("Shared folder: \(url.lastPathComponent)")
            } else {
                showToast("Failed to share folder: \(url.lastPathComponent)")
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
            } else {
                showToast("Failed to remove shared folder")
            }
        }
    }

    func sendClipboard(_ text: String) async {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let ok = await api.sendClipboard(text)
        if ok {
            await refreshClipboard()
            showToast("Clipboard synced to phone")
        } else {
            showToast("Failed to sync clipboard")
        }
    }

    func copyToPasteboard(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    func copyLatestImageToPasteboard() {
        guard let img = latestClipboardImage else {
            showToast("No clipboard image available")
            return
        }
        NSPasteboard.general.clearContents()
        if NSPasteboard.general.writeObjects([img]) {
            showToast("Copied image to Mac clipboard")
        } else {
            showToast("Failed to copy image to Mac clipboard")
        }
    }

    func saveLatestImage() {
        guard let img = latestClipboardImage,
              let tiff = img.tiffRepresentation,
              let rep = NSBitmapImageRep(data: tiff),
              let png = rep.representation(using: .png, properties: [:]) else {
            showToast("No clipboard image to save")
            return
        }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "noborders-clip.png"
        if panel.runModal() == .OK, let dest = panel.url {
            do {
                try png.write(to: dest)
                showToast("Saved \(dest.lastPathComponent)")
            } catch {
                showToast("Failed to save image: \(error.localizedDescription)")
            }
        }
    }

    func sendFilesToPeer(peerId: String, peerName: String) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = true
        panel.prompt = "Send to \(peerName)"
        panel.message = "Choose files to send to \(peerName)"
        guard panel.runModal() == .OK, !panel.urls.isEmpty else { return }
        let chosen = panel.urls

        Task {
            sendingToPeerId = peerId
            defer { sendingToPeerId = nil }
            let entries = await api.listRemoteEntries(side: "peer", peerId: peerId, path: "")
            let writable = entries.first {
                let isDir = ($0["is_dir"] as? Bool) ?? false
                let ro = ($0["readonly"] as? Bool) ?? false
                return isDir && !ro
            }
            guard let destPath = (writable?["path"] as? String), !destPath.isEmpty else {
                showToast("\(peerName) has no writable shared folder")
                return
            }
            var sentCount = 0
            for fileURL in chosen {
                do {
                    try await api.uploadPeerFile(peerId: peerId, destDir: destPath, fileURL: fileURL)
                    sentCount += 1
                } catch {
                    showToast("Send failed (\(sentCount)/\(chosen.count)): \(error.localizedDescription)")
                    return
                }
            }
            showToast("Sent \(sentCount) file\(sentCount == 1 ? "" : "s") to \(peerName)")
        }
    }

    func scanNearbyHubs() async {
        scanningHubs = true
        defer { scanningHubs = false }
        let myId = macId
        let found = await Task.detached(priority: .userInitiated) { () -> [DiscoveredHubInfo] in
            let sock = socket(AF_INET, SOCK_DGRAM, 0)
            guard sock >= 0 else { return [] }
            defer { close(sock) }
            var yes: Int32 = 1
            setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &yes, socklen_t(MemoryLayout<Int32>.size))
            var tv = timeval(tv_sec: 0, tv_usec: 850_000)
            setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, socklen_t(MemoryLayout<timeval>.size))

            var addr = sockaddr_in()
            addr.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
            addr.sin_family = sa_family_t(AF_INET)
            addr.sin_port = UInt16(8767).bigEndian
            addr.sin_addr.s_addr = inet_addr("255.255.255.255")

            let probe = Data("{\"discover\":\"noborders-v1\"}".utf8)
            probe.withUnsafeBytes { rawBuf in
                withUnsafePointer(to: &addr) { ptr in
                    ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        _ = sendto(sock, rawBuf.baseAddress, rawBuf.count, 0, sa, socklen_t(MemoryLayout<sockaddr_in>.size))
                    }
                }
            }

            var results: [DiscoveredHubInfo] = []
            var seen = Set<String>()
            var buf = [UInt8](repeating: 0, count: 4096)
            while true {
                var src = sockaddr_in()
                var srcLen = socklen_t(MemoryLayout<sockaddr_in>.size)
                let n = withUnsafeMutablePointer(to: &src) { ptr -> ssize_t in
                    ptr.withMemoryRebound(to: sockaddr.self, capacity: 1) { sa in
                        recvfrom(sock, &buf, buf.count, 0, sa, &srcLen)
                    }
                }
                if n <= 0 { break }
                let data = Data(buf.prefix(n))
                guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
                let did = (obj["device_id"] as? String) ?? ""
                if !myId.isEmpty && did == myId { continue }
                if !did.isEmpty && !seen.insert(did).inserted { continue }
                let name = (obj["device_name"] as? String) ?? "NoBorders Hub"
                let lan = (obj["lan_urls"] as? [String]) ?? []
                var pick = lan.first(where: { $0.hasPrefix("http://") }) ?? lan.first ?? ""
                if pick.isEmpty {
                    let ipStr = String(cString: inet_ntoa(src.sin_addr))
                    let port = (obj["port"] as? Int) ?? 8765
                    pick = "http://\(ipStr):\(port)"
                }
                results.append(DiscoveredHubInfo(deviceId: did, deviceName: name, url: pick))
            }
            return results
        }.value

        discoveredHubs = found
        if found.isEmpty {
            showToast("No other NoBorders Hubs found on LAN")
        } else {
            showToast("Found \(found.count) Hub\(found.count == 1 ? "" : "s") on LAN")
        }
    }

    func pairWithRemoteHub(hostUrl: String, pin: String, relayUrl: String, macId remoteMacId: String) async -> String? {
        let cleanPin = pin.filter { $0.isNumber }
        guard cleanPin.count == 6 else {
            return "Enter the 6-digit pairing PIN from the other PC/Mac."
        }
        let cleanHost = hostUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let cleanRelay = relayUrl.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let cleanMacId = remoteMacId.trimmingCharacters(in: .whitespacesAndNewlines)

        if cleanHost.isEmpty && (cleanRelay.isEmpty || cleanMacId.isEmpty) {
            return "Enter a Host URL, or enter both Relay URL and Host ID."
        }

        // Prefer launching noborders-phone / python -m noborders.phone.agent when available for full bidirectional sync
        if let cfg = resolveHubConfig(), !cfg.isStandalone {
            disconnectRemoteHub()
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: cfg.pythonPath)
            let peerState = stateDir.appendingPathComponent("mac_peer", isDirectory: true)
            try? FileManager.default.createDirectory(at: peerState, withIntermediateDirectories: true)
            var args = ["-m", "noborders.phone.agent", "--state-dir", peerState.path, "--pin", cleanPin]
            if !cleanHost.isEmpty {
                args += ["--mac-url", cleanHost]
            }
            if !cleanRelay.isEmpty {
                args += ["--relay", cleanRelay]
            }
            if !cleanMacId.isEmpty {
                args += ["--mac-id", cleanMacId]
            }
            proc.arguments = args
            proc.currentDirectoryURL = URL(fileURLWithPath: cfg.repoDir)
            var env = ProcessInfo.processInfo.environment
            env["PYTHONPATH"] = cfg.repoDir
            proc.environment = env
            let errPipe = Pipe()
            proc.standardError = errPipe
            proc.standardOutput = FileHandle.nullDevice
            proc.terminationHandler = { [weak self] finished in
                Task { @MainActor in
                    guard let self, self.remotePeerProcess === finished else { return }
                    self.remotePeerProcess = nil
                    self.linkedRemoteHubName = nil
                }
            }
            do {
                try proc.run()
                try? await Task.sleep(nanoseconds: 1_200_000_000)
                if !proc.isRunning {
                    let errData = errPipe.fileHandleForReading.readDataToEndOfFile()
                    let msg = String(data: errData, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "Pairing failed"
                    return msg.isEmpty ? "Pairing with remote Hub failed" : msg
                }
                remotePeerProcess = proc
                linkedRemoteHubName = !cleanHost.isEmpty ? cleanHost : cleanMacId
                showToast("Linked to \(linkedRemoteHubName ?? "Remote Hub")")
                return nil
            } catch {
                return error.localizedDescription
            }
        }

        // Standalone fallback: open the remote Hub web workspace directly with PIN query parameter
        let targetStr: String
        if !cleanHost.isEmpty {
            guard let parsed = URL(string: cleanHost),
                  let scheme = parsed.scheme?.lowercased(),
                  scheme == "http" || scheme == "https" else {
                return "Host URL must start with http:// or https://"
            }
            targetStr = cleanHost
        } else {
            let webRelay = cleanRelay
                .replacingOccurrences(of: "wss://", with: "https://")
                .replacingOccurrences(of: "ws://", with: "http://")
            guard let parsed = URL(string: webRelay),
                  let scheme = parsed.scheme?.lowercased(),
                  scheme == "http" || scheme == "https" else {
                return "Relay URL must start with http(s):// or ws(s)://"
            }
            targetStr = "\(webRelay)/r/\(HubApiClient.encodePathSegment(cleanMacId))/"
        }
        guard let url = URL(string: targetStr) else {
            return "Invalid remote Hub URL"
        }
        NSWorkspace.shared.open(url)
        showToast("Opened remote Hub in browser — enter PIN \(cleanPin)")
        return nil
    }

    func disconnectRemoteHub() {
        if let proc = remotePeerProcess {
            remotePeerProcess = nil
            if proc.isRunning {
                proc.terminate()
            }
        }
        linkedRemoteHubName = nil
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
