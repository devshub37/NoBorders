import AppKit
import Combine
import CoreImage
import Foundation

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

    enum CodingKeys: String, CodingKey {
        case relayUrl = "relay_url"
        case publicRelayUrl = "public_relay_url"
        case deviceName = "device_name"
        case autoMountFinder = "auto_mount_finder"
        case customRoots = "custom_roots"
    }
}

struct BundledHubConfig: Codable {
    var repoDir: String
    var pythonPath: String
    var apkPath: String?

    enum CodingKeys: String, CodingKey {
        case repoDir = "repo_dir"
        case pythonPath = "python_path"
        case apkPath = "apk_path"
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
    @Published var latestClipboard: String = ""
    @Published var latestClipboardKind: String = "text"
    @Published var latestClipboardImage: NSImage? = nil
    @Published var clipboardSource: String = ""
    @Published var settings: AppSettings = AppSettings()
    @Published var toastMessage: String? = nil

    let hubPort: Int
    private var adminToken: String? = nil
    private var hubProcess: Process? = nil
    private var pollTimer: Timer? = nil
    private var wsTask: URLSessionWebSocketTask? = nil
    private var wsReconnectTask: Task<Void, Never>? = nil
    private var toastClearTask: Task<Void, Never>? = nil
    private var isShuttingDown = false

    private let stateDir: URL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".noborders", isDirectory: true)
    private var settingsURL: URL { stateDir.appendingPathComponent("app_settings.json") }
    private var logURL: URL { stateDir.appendingPathComponent("mac-hub.log") }
    private var launchAgentURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/LaunchAgents/com.noborders.app.plist")
    }

    init(port: Int = 8765) {
        self.hubPort = port
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        loadSettings()
        self.autoMountFinder = settings.autoMountFinder
        self.launchAtLogin = FileManager.default.fileExists(atPath: launchAgentURL.path)
    }

    func start() {
        Task {
            await ensureHubRunning()
            startPolling()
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
            hubError = "Python runtime (.venv) not found. Re-run scripts/build-mac-app.sh."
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
        var args = ["-m", "noborders.mac.cli", "--port", "\(hubPort)", "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"]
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
        proc.currentDirectoryURL = URL(fileURLWithPath: cfg.repoDir)

        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = cfg.repoDir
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
        case "roots.changed":
            if let rootArr = data["roots"] as? [[String: Any]] {
                parseRoots(rootArr)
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
        peers = arr.map { item in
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
                readonly: (item["readonly"] as? Bool) ?? false
            )
        }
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

    func setAutoMountFinder(_ enabled: Bool) async {
        autoMountFinder = enabled
        settings.autoMountFinder = enabled
        saveSettings()
        if let req = authorizedRequest(path: "/api/finder/settings", method: "POST", body: ["auto_mount_finder": enabled]) {
            _ = try? await URLSession.shared.data(for: req)
        }
        await refreshPeers()
    }

    func saveRelay(urlText: String) async {
        let clean = urlText.trimmingCharacters(in: .whitespacesAndNewlines)
        settings.relayUrl = clean
        settings.publicRelayUrl = clean
        saveSettings()
        await restartHub()
    }

    func addSharedFolder() {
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
        showToast("NoBorders.apk not found in repo")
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

    func setLaunchAtLogin(_ enabled: Bool) {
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
}
