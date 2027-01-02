import AVFoundation
import CryptoKit
import Foundation
import Network
import Photos
import UIKit
import UserNotifications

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
    @Published var isReadOnly: Bool = true
    @Published var availableUpdate: AppUpdateInfo? = nil
    @Published var checkingUpdate: Bool = false
    @Published var updateStatusMessage: String? = nil
    @Published var updatePromptPending: Bool = false
    @Published var skippedUpdateVersion: String? = nil
    @Published var recentOptions: [String] = []
    @Published var permissionStatuses: [String: String] = [:]
    @Published var customDeviceName: String = ""
    @Published var autoClipboardSync: Bool = true {
        didSet {
            UserDefaults.standard.set(autoClipboardSync, forKey: autoClipboardSyncKey)
        }
    }

    static let releaseManifestUrl = AppUpdater.releaseManifestUrl
    static let releasesApiUrl = AppUpdater.releasesApiUrl
    static let altStoreSourceUrl = AppUpdater.altStoreSourceUrl
    static let releasesPageUrl = AppUpdater.releasesPageUrl

    let storageHandler = StorageRpcHandler()
    private let privateKey = CryptoManager.loadOrCreatePrivateKey()
    private var sharedKey: SymmetricKey?
    private let wsTransport = WsTransport()
    private let monitor = NWPathMonitor()
    private var lastSyncedClipboard: String = ""
    private var lastSyncedClipboardImageHash: String = ""
    private var lastHandledPasteboardChangeCount: Int = UIPasteboard.general.changeCount
    private var clipboardObserver: NSObjectProtocol?

    private var pinnedLanSession: URLSession?
    private var pinnedLanSha256: String = ""
    private var updateCheckUserInitiated: Bool = false
    private var backgroundUpdateLoopTask: Task<Void, Never>?
    private var updateNotificationDelegate: UpdateNotificationDelegate?

    private let activeMacIdKey = PairingClient.activeMacIdKey
    private let lastUpdateCheckAtKey = "nb.last_update_check_at"
    private let lastNotifiedUpdateKey = "nb.last_notified_update_ver"
    private let dismissedUpdatePromptKey = "nb.dismissed_update_prompt_ver"
    private let skippedUpdateVersionKey = "nb.skipped_update_ver"
    private let recentOptionsKey = "nb.recent_options"
    private let customDeviceNameKey = "nb.custom_device_name"
    private let autoClipboardSyncKey = "nb.ios.auto_clipboard_sync"
    private let didPromptPermsKey = "nb.did_prompt_initial_permissions_v1"
    private let rejectAllTlsSession: URLSession = {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.waitsForConnectivity = false
        return URLSession(
            configuration: cfg,
            delegate: PinnedTLSDelegate(expectedSha256Hex: ""),
            delegateQueue: nil
        )
    }()
    private let autoUpdatePollIntervalSeconds: TimeInterval = 15 * 60
    private let foregroundUpdateStaleSeconds: TimeInterval = 5 * 60

    init() {
        let defaults = UserDefaults.standard
        if defaults.object(forKey: autoClipboardSyncKey) != nil {
            self.autoClipboardSync = defaults.bool(forKey: autoClipboardSyncKey)
        } else {
            self.autoClipboardSync = true
        }
        loadPairingState()
        recentOptions = defaults.stringArray(forKey: recentOptionsKey) ?? []
        customDeviceName = defaults.string(forKey: customDeviceNameKey) ?? ""
        refreshPermissionStatuses()
        let savedSkipped = defaults.string(forKey: skippedUpdateVersionKey)?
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
        let pollNs = UInt64(autoUpdatePollIntervalSeconds * 1_000_000_000)
        backgroundUpdateLoopTask = Task { @MainActor [weak self] in
            await self?.checkForAppUpdate(userInitiated: false)
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: pollNs)
                guard !Task.isCancelled, let strongSelf = self else { break }
                await strongSelf.checkForAppUpdate(userInitiated: false)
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
        rejectAllTlsSession.invalidateAndCancel()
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
        guard !norm.isEmpty else {
            return rejectAllTlsSession
        }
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
            return pinnedSession(for: activeTlsCertSha256)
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
           let customUrl = PinnedTLSAssetLoader.rewriteToCustomScheme(url) {
            let loader = PinnedTLSAssetLoader(expectedSha256Hex: sha, fileExtension: fileExtension)
            let asset = AVURLAsset(url: customUrl)
            asset.resourceLoader.setDelegate(loader, queue: loader.loaderQueue)
            let item = AVPlayerItem(asset: asset)
            return (AVPlayer(playerItem: item), loader)
        }
        return (AVPlayer(url: url), nil)
    }

    private func persistSavedHosts() {
        let previousHosts = savedHosts
        savedHosts = PairingClient.persistSavedHosts(savedHosts)
        if !activeMacId.isEmpty && !savedHosts.contains(where: { $0.macId == activeMacId }) {
            let reconciled = PairingClient.reconcileActiveMacId(
                currentActiveId: activeMacId,
                previousHosts: previousHosts,
                mergedHosts: savedHosts,
                fallbackTlsSha256: UserDefaults.standard.string(forKey: "nb.tls_cert_sha256")
            ) ?? ""
            activeMacId = reconciled
            UserDefaults.standard.set(reconciled, forKey: activeMacIdKey)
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
        if PHPhotoLibrary.authorizationStatus(for: .readWrite) == .notDetermined {
            _ = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        }
        if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
            _ = await AVCaptureDevice.requestAccess(for: .video)
        }
        let center = UNUserNotificationCenter.current()
        let settings = await center.notificationSettings()
        if settings.authorizationStatus == .notDetermined {
            _ = try? await center.requestAuthorization(options: [.alert, .sound])
        }
        _ = await discoverLanHosts(timeout: 0.4)
        refreshPermissionStatuses()
    }

    private func loadPairingState() {
        let d = UserDefaults.standard
        savedHosts = PairingClient.loadSavedHosts()

        let targetId: String?
        if d.object(forKey: activeMacIdKey) != nil {
            let stored = d.string(forKey: activeMacIdKey) ?? ""
            if stored.isEmpty {
                targetId = nil
            } else if savedHosts.contains(where: { $0.macId == stored }) {
                targetId = stored
            } else {
                targetId = PairingClient.reconcileActiveMacId(
                    currentActiveId: stored,
                    previousHosts: [],
                    mergedHosts: savedHosts,
                    fallbackTlsSha256: d.string(forKey: "nb.tls_cert_sha256")
                )
            }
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
            PairingClient.syncLegacyUserDefaults(for: host)
            startLoop()
        } else {
            activeMacId = ""
            d.set("", forKey: activeMacIdKey)
            isPaired = false
            isConnected = false
            isReadOnly = true
            transportMode = "offline"
            activeLanHttpBase = nil
            macName = ""
            sharedKey = nil
            pinnedLanSession?.finishTasksAndInvalidate()
            pinnedLanSession = nil
            pinnedLanSha256 = ""
            PairingClient.syncLegacyUserDefaults(for: nil)
            if !statusText.hasPrefix("Disconnected") {
                statusText = "Disconnected"
            }
        }
    }

    // MARK: - Discovery & Pairing

    func discoverLanHosts(timeout: TimeInterval = 0.9) async -> [[String: Any]] {
        isDiscovering = true
        defer { isDiscovering = false }
        let found = await PairingClient.discoverLanHosts(timeout: timeout)
        discoveredHosts = found
        return found
    }

    func pairWithQrText(_ rawText: String) async throws {
        let parsed = try PairingClient.parseQrPayload(rawText)
        try await completePairingRequest(
            pin: parsed.pin,
            pairToken: parsed.pairToken,
            macUrls: parsed.macUrls,
            relayUrl: parsed.relayUrl,
            macId: parsed.macId,
            initialTlsSha256: parsed.initialTlsSha256
        )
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
        let host = try await PairingClient.completePairingRequest(
            pin: pin,
            pairToken: pairToken,
            macUrls: macUrls,
            relayUrl: relayUrl,
            macId: macId,
            initialTlsSha256: initialTlsSha256,
            deviceName: effectiveDeviceName,
            privateKey: privateKey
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
        wsTransport.cancelLoopAndSocket(status: status)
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
        let oldWsCtx = isRemovingActive ? wsTransport.clearSocketForUnlinkContext() : nil
        let oldKey = isRemovingActive ? sharedKey : nil

        savedHosts.removeAll { $0.macId == targetId }
        persistSavedHosts()

        if isRemovingActive {
            disconnectActiveTransport(status: "Disconnected", clearClipboard: true)
            applyActiveHost(nil)
        }

        if let ctx = oldWsCtx {
            WsTransport.sendUnlinkNotifyAndClose(
                sock: ctx.sock,
                sharedKey: ctx.key ?? oldKey,
                e2eeVersion: ctx.e2eeVersion,
                nextSeq: ctx.nextSeq
            )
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
        let existingSha = PinnedTLSDelegate.normalizeSha256(savedHosts[idx].tlsCertSha256)
        let normSha = PinnedTLSDelegate.normalizeSha256(newSha)
        if existingSha.isEmpty && !normSha.isEmpty {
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

    // MARK: - Transport & RPC

    func reconnectNow() {
        wsTransport.reconnectNow()
    }

    func startLoop() {
        wsTransport.startLoop { [weak self] in
            await self?.connectOnce()
        }
    }

    private func connectOnce() async {
        guard let host = activeHost, !host.authToken.isEmpty else { return }
        let targetMacId = host.macId

        let lanHttp = await WsTransport.probeLanBase(
            for: host,
            discover: { [weak self] in
                guard let self else { return [] }
                return await self.discoverLanHosts(timeout: 0.7)
            },
            onDiscoveredLanUrls: { [weak self] freshUrls in
                self?.updateHostMetadata(macId: targetMacId, macName: nil, tlsSha: nil, lanUrls: freshUrls)
            }
        )
        guard !Task.isCancelled, activeMacId == targetMacId else { return }

        let hwId = PairingClient.computeHardwareId()
        var devInfo: [String: Any] = [
            "platform": "ios",
            "device_name": effectiveDeviceName,
            "device_model": PairingClient.deviceModelString(),
            "client_type": "native",
            "roots": storageHandler.listRootsEntries()
        ]
        if !hwId.isEmpty {
            devInfo["hardware_id"] = hwId
        }

        let handler = storageHandler
        let callbacks = WsTransport.ConnectionCallbacks(
            isStillActiveHost: { [weak self] id in
                self?.activeMacId == id
            },
            isPaired: { [weak self] in
                self?.isPaired ?? false
            },
            onLanBaseChanged: { [weak self] base in
                self?.activeLanHttpBase = base
            },
            onStatusChanged: { [weak self] status in
                self?.statusText = status
            },
            onAuthOk: { [weak self] mode, lanUrl, rawObj in
                guard let self else { return }
                self.isConnected = true
                self.transportMode = mode
                let authTlsSha = PairingClient.resolvedTlsShaForAuthMetadata(
                    existing: self.savedHosts.first(where: { $0.macId == targetMacId })?.tlsCertSha256,
                    incoming: rawObj["tls_cert_sha256"] as? String,
                    transportMode: mode
                )
                self.updateHostMetadata(
                    macId: targetMacId,
                    macName: rawObj["mac_name"] as? String,
                    tlsSha: authTlsSha
                )
                if let nestedRo = (rawObj["access_policy"] as? [String: Any])?["readonly"] as? Bool {
                    self.updateHostReadOnly(macId: targetMacId, readonly: nestedRo)
                } else if let ro = rawObj["readonly"] as? Bool {
                    self.updateHostReadOnly(macId: targetMacId, readonly: ro)
                }
                if mode == "lan" {
                    self.statusText = (lanUrl?.hasPrefix("https://") == true)
                        ? "Connected via Encrypted LAN"
                        : "Connected via LAN / Hotspot"
                } else {
                    self.statusText = "Connected via Encrypted Relay"
                }
                Task { [weak self] in
                    await self?.pullInitialClipboard()
                }
            },
            onUnauthorized: { [weak self] reason in
                self?.removeHostOnRemoteUnlink(macId: targetMacId, reason: reason)
            },
            onHandleRpcRequest: { method, params in
                try await Task.detached(priority: .userInitiated) {
                    try handler.handle(method: method, params: params)
                }.value
            },
            onClipboardChanged: { [weak self] params in
                guard let self else { return }
                let entryDict = (params["entry"] as? [String: Any]) ?? params
                if let item = self.parseClipboardEntry(entryDict) {
                    self.applyRemoteClipboardEntry(item)
                }
            },
            onAccessChanged: { [weak self] policy in
                self?.updateHostReadOnly(macId: targetMacId, readonly: policy.readonly)
            },
            onDisconnected: { [weak self] in
                guard let self else { return }
                self.isConnected = false
                self.transportMode = "offline"
                self.activeLanHttpBase = nil
                if self.isPaired {
                    self.statusText = "Disconnected — reconnecting…"
                } else if !self.statusText.hasPrefix("Disconnected") {
                    self.statusText = "Disconnected"
                }
            }
        )

        await wsTransport.connectOnce(
            host: host,
            lanHttp: lanHttp,
            sharedKey: sharedKey,
            deviceInfo: devInfo,
            wsSessionForLan: { [weak self, rejectAllTlsSession] lan, tlsPin in
                guard let self else { return rejectAllTlsSession }
                if lan.lowercased().hasPrefix("https://") {
                    let normPin = PinnedTLSDelegate.normalizeSha256(tlsPin)
                    guard !normPin.isEmpty else { return self.rejectAllTlsSession }
                    return self.pinnedSession(for: normPin)
                }
                return URLSession.shared
            },
            callbacks: callbacks
        )
    }

    func callMac(method: String, params: [String: Any] = [:]) async throws -> [String: Any] {
        try await wsTransport.callMac(method: method, params: params, sharedKey: sharedKey)
    }

    // MARK: - Transfers & Streams

    func lanFileDownloadURL(vpath: String, download: Bool = false) -> URL? {
        StreamTransfer.lanFileDownloadURL(
            lanHttpBase: activeLanHttpBase,
            vpath: vpath,
            download: download
        )
    }

    func mintMediaToken(vpath: String, ttlSeconds: Int = 300) async throws -> String {
        try await StreamTransfer.mintMediaToken(
            lanHttpBase: activeLanHttpBase,
            authToken: currentAuthToken,
            vpath: vpath,
            side: "mac",
            peerId: nil,
            ttlSeconds: ttlSeconds,
            sessionForUrl: { lanSession(for: $0) }
        )
    }

    func resolveMediaStreamURL(vpath: String) async throws -> URL? {
        guard activeLanHttpBase != nil, !currentAuthToken.isEmpty else {
            return nil
        }
        let mediaToken = try await mintMediaToken(vpath: vpath)
        return StreamTransfer.lanMediaStreamURL(
            lanHttpBase: activeLanHttpBase,
            vpath: vpath,
            mediaToken: mediaToken,
            download: false
        )
    }

    func fetchThumbnailData(vpath: String) async -> Data? {
        await StreamTransfer.fetchThumbnailData(
            lanHttpBase: activeLanHttpBase,
            authToken: currentAuthToken,
            vpath: vpath,
            sessionForUrl: { lanSession(for: $0) },
            callMac: { method, params in try await self.callMac(method: method, params: params) }
        )
    }

    func downloadMacFileToTemp(vpath: String, fileName: String) async throws -> URL {
        try await StreamTransfer.downloadMacFileToTemp(
            vpath: vpath,
            fileName: fileName,
            lanHttpBase: activeLanHttpBase,
            authToken: currentAuthToken,
            sessionForUrl: { lanSession(for: $0) },
            callMac: { method, params in try await self.callMac(method: method, params: params) }
        )
    }

    func uploadDataToMac(data: Data, destDirVpath: String, fileName: String) async throws {
        try await StreamTransfer.uploadDataToMac(
            data: data,
            destDirVpath: destDirVpath,
            fileName: fileName,
            lanHttpBase: activeLanHttpBase,
            authToken: currentAuthToken,
            sessionForUrl: { lanSession(for: $0) },
            callMac: { method, params in try await self.callMac(method: method, params: params) }
        )
    }

    func uploadFileToMac(localURL: URL, destDirVpath: String, fileName: String) async throws {
        try await StreamTransfer.uploadFileToMac(
            localURL: localURL,
            destDirVpath: destDirVpath,
            fileName: fileName,
            lanHttpBase: activeLanHttpBase,
            authToken: currentAuthToken,
            sessionForUrl: { lanSession(for: $0) },
            callMac: { method, params in try await self.callMac(method: method, params: params) }
        )
    }

    // MARK: - Clipboard

    private func parseClipboardEntry(_ dict: [String: Any]) -> ClipboardEntryItem? {
        let rawId = (dict["id"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let id = rawId.isEmpty ? UUID().uuidString : rawId
        let text = (dict["text"] as? String) ?? ""
        if text.count > NoBordersLimits.maxClipboardTextChars {
            return nil
        }
        let imageB64 = (dict["image_b64"] as? String) ?? (dict["imageB64"] as? String)
        if let b64 = imageB64, !b64.isEmpty {
            guard let decoded = Data(base64Encoded: b64),
                  decoded.count <= NoBordersLimits.maxClipboardImageBytes else {
                return nil
            }
        }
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
        if autoClipboardSync {
            if item.isImage, let data = item.imageData, let img = UIImage(data: data) {
                lastSyncedClipboardImageHash = Self.sha256Hex(of: data)
                UIPasteboard.general.image = img
                lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
            } else if !item.text.isEmpty {
                lastSyncedClipboard = item.text
                UIPasteboard.general.string = item.text
                lastHandledPasteboardChangeCount = UIPasteboard.general.changeCount
            }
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
            let targetSize = CGSize(
                width: max(1, (orig.width * scale).rounded()),
                height: max(1, (orig.height * scale).rounded())
            )
            let fmt = UIGraphicsImageRendererFormat()
            fmt.scale = 1.0
            rendered = UIGraphicsImageRenderer(size: targetSize, format: fmt).image { _ in
                image.draw(in: CGRect(origin: .zero, size: targetSize))
            }
        } else {
            rendered = image
        }
        if let png = rendered.pngData(), png.count <= NoBordersLimits.maxClipboardImageBytes {
            return (png, "image/png")
        }
        for quality in [CGFloat(0.85), 0.7, 0.5, 0.3] {
            if let jpeg = rendered.jpegData(compressionQuality: quality),
               jpeg.count <= NoBordersLimits.maxClipboardImageBytes {
                return (jpeg, "image/jpeg")
            }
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
        guard isConnected, autoClipboardSync else { return }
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
                    _ = await pushClipboardImageData(encoded.data, mime: encoded.mime)
                }
            }
        } else if let text = cleanedText, !text.isEmpty, text.count <= NoBordersLimits.maxClipboardTextChars {
            if text != lastSyncedClipboard {
                _ = await pushClipboard(text)
            }
        }
    }

    @discardableResult
    func pushClipboard(_ text: String) async -> Bool {
        guard isConnected,
              !text.isEmpty,
              text.count <= NoBordersLimits.maxClipboardTextChars else {
            return false
        }
        do {
            try await wsTransport.sendRpcFrame([
                "type": "notify",
                "method": "clipboard.changed",
                "params": [
                    "kind": "text",
                    "text": text
                ]
            ], sharedKey: sharedKey)
            lastSyncedClipboard = text
            let entry = ClipboardEntryItem(id: UUID().uuidString, text: text, kind: "text", imageB64: nil)
            insertClipboardHistory(entry)
            return true
        } catch {
            return false
        }
    }

    @discardableResult
    func pushClipboardImage(_ image: UIImage) async -> Bool {
        guard let encoded = Self.encodeClipboardImage(image) else { return false }
        return await pushClipboardImageData(encoded.data, mime: encoded.mime)
    }

    @discardableResult
    private func pushClipboardImageData(_ data: Data, mime: String) async -> Bool {
        guard isConnected,
              !data.isEmpty,
              data.count <= NoBordersLimits.maxClipboardImageBytes else {
            return false
        }
        let hash = Self.sha256Hex(of: data)
        let b64 = data.base64EncodedString()
        do {
            try await wsTransport.sendRpcFrame([
                "type": "notify",
                "method": "clipboard.changed",
                "params": [
                    "kind": "image",
                    "text": "[Image]",
                    "image_b64": b64,
                    "mime": mime
                ]
            ], sharedKey: sharedKey)
            lastSyncedClipboardImageHash = hash
            let entry = ClipboardEntryItem(id: UUID().uuidString, text: "[Image]", kind: "image", imageB64: b64)
            insertClipboardHistory(entry)
            return true
        } catch {
            return false
        }
    }

    // MARK: - App Update Notifier

    var currentAppVersion: String {
        AppUpdater.currentAppVersion
    }

    nonisolated static func isNewerVersion(current: String, candidate: String) -> Bool {
        AppUpdater.isNewerVersion(current: current, candidate: candidate)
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
            let info = try await AppUpdater.fetchLatestAppUpdateInfo(userAgent: "NoBorders-iOS/\(currentAppVersion)")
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
                        AppUpdater.postUpdateAvailableNotification(latestVersion: cleanLatest, currentVersion: current)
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

    // MARK: - Diagnostics

    func buildDebugInfoBundle() async -> String {
        let buildNumber = (Bundle.main.infoDictionary?["CFBundleVersion"] as? String) ?? ""
        let lanOrigin: String = {
            guard let base = activeLanHttpBase, let comps = URLComponents(string: base),
                  let scheme = comps.scheme, let host = comps.host else {
                return "none"
            }
            let portStr = comps.port.map { ":\($0)" } ?? ""
            return "\(scheme)://\(host)\(portStr)"
        }()

        let redactedHosts: [[String: Any]] = savedHosts.map { host in
            [
                "mac_id": host.macId,
                "mac_name": host.macName,
                "readonly": host.readonly,
                "has_shared_key": host.sharedKeyData != nil && !(host.sharedKeyData?.isEmpty ?? true),
                "has_tls_pin": !PinnedTLSDelegate.normalizeSha256(host.tlsCertSha256).isEmpty,
                "lan_url_count": host.lanUrls.count,
                "has_relay_url": !host.relayUrl.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ]
        }

        var bundle: [String: Any] = [
            "generated_at": ISO8601DateFormatter().string(from: Date()),
            "app_version": currentAppVersion,
            "build_version": buildNumber,
            "platform": "ios",
            "os_version": "\(UIDevice.current.systemName) \(UIDevice.current.systemVersion)",
            "device_model": PairingClient.deviceModelString(),
            "device_name": effectiveDeviceName,
            "connection": [
                "is_paired": isPaired,
                "is_connected": isConnected,
                "status_text": statusText,
                "transport_mode": transportMode,
                "active_lan_origin": lanOrigin,
                "active_mac_id": activeMacId,
                "readonly": isReadOnly
            ],
            "permissions": permissionStatuses,
            "saved_hosts": redactedHosts
        ]

        if isConnected, let base = activeLanHttpBase, !currentAuthToken.isEmpty,
           let diagUrl = URL(string: base + "/api/diagnostics") {
            var req = URLRequest(url: diagUrl)
            req.timeoutInterval = 4
            req.setValue("Bearer \(currentAuthToken)", forHTTPHeaderField: "Authorization")
            do {
                let (data, resp) = try await lanSession(for: diagUrl).data(for: req)
                if let http = resp as? HTTPURLResponse, http.statusCode == 200,
                   let json = try JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    bundle["hub_diagnostics"] = HubDiagnosticsRedactor.redact(json)
                } else if let http = resp as? HTTPURLResponse {
                    bundle["hub_diagnostics_status"] = http.statusCode
                }
            } catch {
                bundle["hub_diagnostics_error"] = error.localizedDescription
            }
        }

        if let data = try? JSONSerialization.data(withJSONObject: bundle, options: [.prettyPrinted, .sortedKeys]),
           let text = String(data: data, encoding: .utf8) {
            return text
        }
        return "NoBorders iOS v\(currentAppVersion) | \(statusText) | transport=\(transportMode)"
    }
}
