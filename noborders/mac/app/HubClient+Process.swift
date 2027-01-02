import AppKit
import Darwin
import Foundation

extension NoBordersHubClient {
    func loadSettings() {
        let defaults = UserDefaults.standard
        if let data = try? Data(contentsOf: settingsURL),
           let decoded = try? JSONDecoder().decode(AppSettings.self, from: data) {
            settings = decoded
        } else {
            settings = AppSettings()
            if defaults.object(forKey: allowPermanentDeleteDefaultsKey) != nil {
                settings.allowPermanentDelete = defaults.bool(forKey: allowPermanentDeleteDefaultsKey)
            }
        }
        defaults.set(settings.allowPermanentDelete, forKey: allowPermanentDeleteDefaultsKey)
    }

    func saveSettings() {
        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        if let data = try? JSONEncoder().encode(settings) {
            try? data.write(to: settingsURL, options: .atomic)
        }
        UserDefaults.standard.set(settings.allowPermanentDelete, forKey: allowPermanentDeleteDefaultsKey)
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

        let hubSettingsExisted = FileManager.default.fileExists(
            atPath: stateDir.appendingPathComponent("hub_settings.json").path
        )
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
                if !hubSettingsExisted && settings.allowPermanentDelete {
                    _ = await api.setAllowPermanentDelete(true)
                }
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

    func launchHubProcess(cfg: BundledHubConfig) {
        stopManagedHubProcessSync()

        try? FileManager.default.createDirectory(at: stateDir, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(
                atPath: logURL.path,
                contents: nil,
                attributes: [.posixPermissions: 0o600]
            )
        } else {
            try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: logURL.path)
            if let attrs = try? FileManager.default.attributesOfItem(atPath: logURL.path),
               let size = attrs[.size] as? NSNumber, size.intValue > 2_000_000 {
                try? Data().write(to: logURL)
                try? FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: logURL.path)
            }
        }

        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()
        defer { try? logHandle?.close() }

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

        proc.terminationHandler = { [weak self] finishedProc in
            Task { @MainActor in
                guard let self, !self.isShuttingDown, self.hubProcess === finishedProc else { return }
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
        await stopManagedHubProcess()
        await ensureHubRunning()
        startPolling()
        showToast("Hub restarted")
    }

    func stopManagedHubProcess() async {
        isShuttingDown = true
        defer { isShuttingDown = false }
        pollTimer?.invalidate()
        pollTimer = nil
        api.disconnectWebSocket()

        guard let proc = hubProcess else { return }
        hubProcess = nil
        if proc.isRunning {
            proc.terminate()
            let deadline = Date().addingTimeInterval(2.5)
            while proc.isRunning && Date() < deadline {
                try? await Task.sleep(nanoseconds: 50_000_000)
            }
            if proc.isRunning {
                kill(proc.processIdentifier, SIGKILL)
            }
        }
    }

    func stopManagedHubProcessSync() {
        isShuttingDown = true
        defer { isShuttingDown = false }
        pollTimer?.invalidate()
        pollTimer = nil
        api.disconnectWebSocket()

        guard let proc = hubProcess else { return }
        hubProcess = nil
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
    }

    func startPolling() {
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

    func connectClientWebSocket() {
        api.connectClientWebSocket(
            onEvent: { [weak self] obj in
                self?.handleWsEvent(obj)
            },
            shouldReconnect: { [weak self] in
                self?.hubOnline == true
            }
        )
    }

    func handleWsEvent(_ obj: [String: Any]) {
        let event = obj["event"] as? String ?? ""
        let data = obj["data"] as? [String: Any] ?? [:]

        switch event {
        case "init":
            if let list = data["peers"] as? [[String: Any]] {
                parsePeers(list)
            }
            if let clip = data["clipboard"] as? [String: Any] {
                if let latest = clip["latest"] as? [String: Any] {
                    applyClipboardDict(latest)
                }
                if let hist = clip["history"] as? [[String: Any]] {
                    parseClipboardHistory(hist)
                }
            }
            if let r = data["relay_connected"] as? Bool {
                relayConnected = r
            }
            if let auto = data["auto_mount_finder"] as? Bool {
                autoMountFinder = auto
            }
            if let permDel = data["allow_permanent_delete"] as? Bool {
                applyRemoteAllowPermanentDelete(permDel)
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
                Task { await refreshClipboard() }
            }
        case "relay.status":
            if let connected = data["connected"] as? Bool {
                relayConnected = connected
            }
        case "settings.changed":
            if let auto = data["auto_mount_finder"] as? Bool {
                autoMountFinder = auto
            }
            if let permDel = data["allow_permanent_delete"] as? Bool {
                applyRemoteAllowPermanentDelete(permDel)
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

    func applyRemoteAllowPermanentDelete(_ enabled: Bool) {
        if allowPermanentDelete != enabled || settings.allowPermanentDelete != enabled {
            allowPermanentDelete = enabled
            settings.allowPermanentDelete = enabled
            saveSettings()
        }
    }

    func setAllowPermanentDelete(_ enabled: Bool) async {
        allowPermanentDelete = enabled
        settings.allowPermanentDelete = enabled
        saveSettings()
        recordRecentOption("permanent_delete")
        if let updated = await api.setAllowPermanentDelete(enabled),
           let confirmed = updated["allow_permanent_delete"] as? Bool {
            applyRemoteAllowPermanentDelete(confirmed)
        }
        showToast(enabled ? "Permanent delete enabled" : "Deletions move to Trash only")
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
            if let permDel = j["allow_permanent_delete"] as? Bool {
                applyRemoteAllowPermanentDelete(permDel)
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

    func applyClipboardDict(_ item: [String: Any]) {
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

    func parseClipboardHistory(_ arr: [[String: Any]]) {
        clipboardHistory = arr.enumerated().map { idx, item in
            let entryId = (item["id"] as? String) ?? "clip_\(idx)_\((item["created_at"] as? NSNumber)?.doubleValue ?? 0)"
            return ClipboardHistoryItem(
                id: entryId,
                kind: (item["kind"] as? String) ?? "text",
                text: (item["text"] as? String) ?? "",
                sourceName: (item["source_name"] as? String) ?? "",
                createdAt: (item["created_at"] as? NSNumber)?.doubleValue ?? 0,
                imageB64: item["image_b64"] as? String
            )
        }
    }

    func refreshClipboard() async {
        guard let state = await api.fetchClipboardState() else { return }
        if let latest = state.latest {
            applyClipboardDict(latest)
        }
        parseClipboardHistory(state.history)
    }

    func parsePeers(_ arr: [[String: Any]]) {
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

    func parseRoots(_ arr: [[String: Any]]) {
        macRoots = arr.compactMap { item in
            guard let id = item["root_id"] as? String ?? item["path"] as? String,
                  let name = item["name"] as? String else { return nil }
            let real = (item["real_path"] as? String) ?? ""
            return MacRootInfo(id: id, name: name, realPath: real)
        }
    }
}
