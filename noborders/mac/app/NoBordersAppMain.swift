import AppKit
import Combine
import Darwin
import Foundation
import SwiftUI
import UserNotifications

@MainActor
final class NoBordersAppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, UNUserNotificationCenterDelegate {
    private let client = NoBordersHubClient()
    private let uiState = NoBordersUIState()
    private lazy var mediaPlayerController = NoBordersMediaPlayerWindowController(client: client)
    private var mainWindow: NSWindow?
    private var statusItem: NSStatusItem!
    private var statusLineItem: NSMenuItem!
    private var pinItem: NSMenuItem!
    private var autoOpenItem: NSMenuItem!
    private var launchLoginItem: NSMenuItem!
    private var phonesSubmenu: NSMenu!
    private var updateNoticeItem: NSMenuItem!
    private var checkUpdatesItem: NSMenuItem!
    private var cancellables = Set<AnyCancellable>()
    private var signalSources: [DispatchSourceSignal] = []
    private let startInBackground: Bool

    init(startInBackground: Bool) {
        self.startInBackground = startInBackground
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        if terminateIfAnotherInstanceExists() {
            return
        }

        setupMenuBar()
        setupObservers()
        setupSignalHandlers()
        if Bundle.main.bundleIdentifier != nil && Bundle.main.bundleURL.pathExtension == "app" {
            UNUserNotificationCenter.current().delegate = self
        }
        client.start()

        if !startInBackground {
            showMainWindow()
        } else {
            NSApp.setActivationPolicy(.accessory)
        }
    }

    private func terminateIfAnotherInstanceExists() -> Bool {
        guard let bundleId = Bundle.main.bundleIdentifier else { return false }
        let others = NSRunningApplication.runningApplications(withBundleIdentifier: bundleId)
            .filter { $0.processIdentifier != ProcessInfo.processInfo.processIdentifier }
        if let existing = others.first {
            existing.activate(options: [.activateAllWindows, .activateIgnoringOtherApps])
            NSApp.terminate(nil)
            return true
        }
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        client.checkForUpdatesIfStale()
        return true
    }

    func applicationDidBecomeActive(_ notification: Notification) {
        client.checkForUpdatesIfStale()
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification
    ) async -> UNNotificationPresentationOptions {
        return [.banner, .sound]
    }

    nonisolated func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse
    ) async {
        let userInfo = response.notification.request.content.userInfo
        let isUpdatePrompt = (userInfo["noborders_open_update_prompt"] as? Bool) == true
        await MainActor.run {
            self.showMainWindow()
            if isUpdatePrompt {
                if self.client.updateAvailable {
                    self.client.openUpdatePrompt()
                } else {
                    Task { await self.client.checkForUpdates(userInitiated: true) }
                }
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        client.stopManagedHubProcessSync()
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        NSApp.setActivationPolicy(.accessory)
        return false
    }

    @objc private func showMainWindow() {
        NSApp.setActivationPolicy(.regular)
        if mainWindow == nil {
            let rootView = NoBordersMainView(client: client, ui: uiState) { [weak self] in
                self?.mediaPlayerController.show()
            }
            let hosting = NSHostingView(rootView: rootView)
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 860, height: 620),
                styleMask: [.titled, .closable, .miniaturizable, .resizable],
                backing: .buffered,
                defer: false
            )
            win.title = "NoBorders"
            win.minSize = NSSize(width: 780, height: 560)
            win.isReleasedWhenClosed = false
            win.delegate = self
            win.contentView = hosting
            win.center()
            mainWindow = win
        }
        mainWindow?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    private func setupMenuBar() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        if let btn = statusItem.button {
            btn.title = "NB"
            btn.font = NSFont.monospacedSystemFont(ofSize: 12, weight: .bold)
            btn.toolTip = "NoBorders"
        }

        let menu = NSMenu()
        menu.autoenablesItems = false
        statusLineItem = NSMenuItem(title: "NoBorders Hub: Starting…", action: nil, keyEquivalent: "")
        statusLineItem.isEnabled = false
        menu.addItem(statusLineItem)

        pinItem = NSMenuItem(title: "PIN: ------", action: #selector(copyPin), keyEquivalent: "")
        pinItem.target = self
        menu.addItem(pinItem)
        menu.addItem(NSMenuItem.separator())

        let showWin = NSMenuItem(title: "Open Connect & QR Window", action: #selector(showMainWindow), keyEquivalent: "o")
        showWin.target = self
        menu.addItem(showWin)

        let settingsItem = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        settingsItem.target = self
        menu.addItem(settingsItem)

        let openDrives = NSMenuItem(title: "Open Drives Folder in Finder", action: #selector(openDrivesFolder), keyEquivalent: "f")
        openDrives.target = self
        menu.addItem(openDrives)

        let openPlayer = NSMenuItem(title: "Open Media Player", action: #selector(openMediaPlayer), keyEquivalent: "p")
        openPlayer.target = self
        menu.addItem(openPlayer)

        let phonesItem = NSMenuItem(title: "Phone Drives (Finder)", action: nil, keyEquivalent: "")
        phonesSubmenu = NSMenu()
        phonesItem.submenu = phonesSubmenu
        menu.addItem(phonesItem)

        menu.addItem(NSMenuItem.separator())

        autoOpenItem = NSMenuItem(title: "Auto-Open Finder on Connect", action: #selector(toggleAutoOpenFinder), keyEquivalent: "")
        autoOpenItem.target = self
        menu.addItem(autoOpenItem)

        launchLoginItem = NSMenuItem(title: "Launch at Login", action: #selector(toggleLaunchAtLogin), keyEquivalent: "")
        launchLoginItem.target = self
        menu.addItem(launchLoginItem)

        menu.addItem(NSMenuItem.separator())

        let webItem = NSMenuItem(title: "Open Web Workspace (Optional)", action: #selector(openWeb), keyEquivalent: "")
        webItem.target = self
        menu.addItem(webItem)

        let restartItem = NSMenuItem(title: "Restart Hub", action: #selector(restartHub), keyEquivalent: "")
        restartItem.target = self
        menu.addItem(restartItem)

        menu.addItem(NSMenuItem.separator())

        updateNoticeItem = NSMenuItem(title: "Update Available…", action: #selector(installUpdate), keyEquivalent: "")
        updateNoticeItem.target = self
        updateNoticeItem.isHidden = true
        menu.addItem(updateNoticeItem)

        checkUpdatesItem = NSMenuItem(title: "Check for Updates…", action: #selector(checkForUpdates), keyEquivalent: "")
        checkUpdatesItem.target = self
        menu.addItem(checkUpdatesItem)

        menu.addItem(NSMenuItem.separator())
        let quitItem = NSMenuItem(title: "Quit NoBorders", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
        updateMenuItems()
    }

    private func setupSignalHandlers() {
        for sig in [SIGTERM, SIGINT] {
            signal(sig, SIG_IGN)
            let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
            src.setEventHandler { [weak self] in
                self?.client.stopManagedHubProcessSync()
                NSApp.terminate(nil)
            }
            src.resume()
            signalSources.append(src)
        }
    }

    private func setupObservers() {
        client.objectWillChange
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in
                Task { @MainActor in
                    self?.updateMenuItems()
                }
            }
            .store(in: &cancellables)
    }

    private func updateMenuItems() {
        let online = client.peers.filter { $0.connected }
        if client.hubStarting {
            statusLineItem.title = "NoBorders Hub: Starting…"
        } else if !client.hubOnline {
            statusLineItem.title = "NoBorders Hub: Offline"
        } else {
            let mode = client.relayConnected ? "Relay" : "LAN"
            statusLineItem.title = "Hub Online · \(online.count) phone(s) · \(mode)"
        }

        let pin = client.pairing?.pin ?? "------"
        pinItem.title = "PIN (click to copy): \(pin)"

        autoOpenItem.state = client.autoMountFinder ? .on : .off
        launchLoginItem.state = client.launchAtLogin ? .on : .off

        phonesSubmenu.removeAllItems()
        if online.isEmpty {
            let empty = NSMenuItem(title: "No phone connected", action: nil, keyEquivalent: "")
            empty.isEnabled = false
            phonesSubmenu.addItem(empty)
        } else {
            for p in online {
                let label = p.finderMounted ? "Open \(p.name) in Finder" : "Mount \(p.name) in Finder"
                let item = NSMenuItem(title: label, action: #selector(openPhoneDrive(_:)), keyEquivalent: "")
                item.target = self
                item.representedObject = p.peerId
                phonesSubmenu.addItem(item)
            }
        }

        if let btn = statusItem.button {
            if client.updateAvailable, let latest = client.latestVersion {
                btn.toolTip = "NoBorders — Update v\(latest) available"
            } else {
                btn.toolTip = "NoBorders"
            }
        }

        if client.updateDownloading {
            let pct = Int(client.updateProgress * 100)
            let ver = client.latestVersion.map { "v\($0) " } ?? ""
            updateNoticeItem.title = client.updateProgress > 0
                ? "Installing Update \(ver)(\(pct)%)…"
                : "Installing Update \(ver)…"
            updateNoticeItem.isHidden = false
            updateNoticeItem.isEnabled = false
            checkUpdatesItem.title = "Check for Updates… (v\(client.currentAppVersion))"
            checkUpdatesItem.isEnabled = false
        } else if client.updateAvailable, let latest = client.latestVersion {
            updateNoticeItem.title = "Update Available: v\(latest) — Choose…"
            updateNoticeItem.isHidden = false
            updateNoticeItem.isEnabled = true
            checkUpdatesItem.title = client.updateChecking ? "Checking for Updates…" : "Check for Updates… (v\(client.currentAppVersion))"
            checkUpdatesItem.isEnabled = !client.updateChecking
        } else {
            updateNoticeItem.isHidden = true
            checkUpdatesItem.title = client.updateChecking ? "Checking for Updates…" : "Check for Updates… (v\(client.currentAppVersion))"
            checkUpdatesItem.isEnabled = !client.updateChecking
        }
    }

    @objc private func copyPin() {
        if let pin = client.pairing?.pin {
            client.copyToPasteboard(pin)
            client.showToast("PIN copied: \(pin)")
        }
    }

    @objc private func openDrivesFolder() {
        client.openDrivesFolderInFinder()
    }

    @objc private func openSettings() {
        showMainWindow()
        uiState.showingSettingsSheet = true
    }

    @objc private func openMediaPlayer() {
        NSApp.setActivationPolicy(.regular)
        mediaPlayerController.show()
    }

    @objc private func openPhoneDrive(_ sender: NSMenuItem) {
        guard let pid = sender.representedObject as? String else { return }
        Task { await client.openPeerInFinder(peerId: pid) }
    }

    @objc private func toggleAutoOpenFinder() {
        Task { await client.setAutoMountFinder(!client.autoMountFinder) }
    }

    @objc private func toggleLaunchAtLogin() {
        client.setLaunchAtLogin(!client.launchAtLogin)
    }

    @objc private func openWeb() {
        client.openWebWorkspace()
    }

    @objc private func restartHub() {
        Task { await client.restartHub() }
    }

    @objc private func checkForUpdates() {
        showMainWindow()
        Task { await client.checkForUpdates(userInitiated: true) }
    }

    @objc private func installUpdate() {
        showMainWindow()
        client.openUpdatePrompt()
    }

    @objc private func quitApp() {
        NSApp.terminate(nil)
    }
}

@main
enum NoBordersLauncher {
    @MainActor
    static func main() {
        let args = Array(CommandLine.arguments.dropFirst())
        if let smokeMode = parseSmokeMode(args: args) {
            runSmokeTest(outputPath: smokeMode.outputPath)
        }

        let startBg = args.contains("--background")
        let app = NSApplication.shared
        let delegate = NoBordersAppDelegate(startInBackground: startBg)
        app.delegate = delegate
        app.run()
    }

    private struct SmokeModeRequest {
        let outputPath: String?
    }

    private static func writeStderr(_ message: String) {
        let line = message.hasSuffix("\n") ? message : "\(message)\n"
        FileHandle.standardError.write(Data(line.utf8))
    }

    private static func failSmoke(_ message: String) -> Never {
        writeStderr("ERROR: \(message)")
        Darwin.exit(1)
    }

    private static func parseSmokeMode(args: [String]) -> SmokeModeRequest? {
        var idx = 0
        var hasSmokeTest = false
        var smokeOutPath: String? = nil

        while idx < args.count {
            let arg = args[idx]
            if arg == "--smoke-out" {
                guard idx + 1 < args.count else {
                    failSmoke("--smoke-out requires a file path argument")
                }
                let next = args[idx + 1].trimmingCharacters(in: .whitespacesAndNewlines)
                guard !next.isEmpty, !next.hasPrefix("--") else {
                    failSmoke("--smoke-out requires a non-empty file path argument")
                }
                smokeOutPath = args[idx + 1]
                idx += 2
                continue
            }
            if arg.hasPrefix("--smoke-out=") {
                let value = String(arg.dropFirst("--smoke-out=".count))
                let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !trimmed.isEmpty else {
                    failSmoke("--smoke-out requires a non-empty file path argument")
                }
                smokeOutPath = value
                idx += 1
                continue
            }
            if arg == "--smoke-test" {
                hasSmokeTest = true
            }
            idx += 1
        }

        if let smokeOutPath {
            return SmokeModeRequest(outputPath: smokeOutPath)
        }
        if hasSmokeTest {
            return SmokeModeRequest(outputPath: nil)
        }
        return nil
    }

    @MainActor
    private static func runSmokeTest(outputPath: String?) -> Never {
        do {
            let emptyDefaults = try JSONDecoder().decode(AppSettings.self, from: Data("{}".utf8))
            guard emptyDefaults.autoMountFinder == true, emptyDefaults.allowPermanentDelete == false else {
                failSmoke("AppSettings default decode validation failed")
            }

            var custom = AppSettings()
            custom.relayUrl = "https://relay.example.com"
            custom.publicRelayUrl = "https://public.example.com"
            custom.deviceName = "Test Mac"
            custom.autoMountFinder = false
            custom.allowPermanentDelete = true
            custom.customRoots = [SavedRoot(id: "r1", name: "Projects", path: "/Users/test/Projects")]
            custom.recentlyUsedOptions = ["play"]
            let encoded = try JSONEncoder().encode(custom)
            let decoded = try JSONDecoder().decode(AppSettings.self, from: encoded)
            guard decoded == custom else {
                failSmoke("AppSettings JSON roundtrip validation failed")
            }

            let defaultPolicy = DeviceAccessPolicy.from(dict: nil)
            let emptyPolicy = DeviceAccessPolicy.from(dict: [:])
            let nestedPolicy = DeviceAccessPolicy.from(dict: [
                "readonly": false,
                "access_policy": ["readonly": true],
            ])
            guard defaultPolicy.readonly, emptyPolicy.readonly, nestedPolicy.readonly else {
                failSmoke("DeviceAccessPolicy readonly default validation failed")
            }
            let toggled = defaultPolicy.toggle(
                vpath: "docs/private",
                isRoot: false,
                allRootIds: ["docs"],
                currentlyAllowed: true
            )
            guard defaultPolicy.isPathAllowed("docs/private/file.txt"),
                  !toggled.isPathAllowed("docs/private/file.txt") else {
                failSmoke("DeviceAccessPolicy path enforcement validation failed")
            }

            _ = try HubApiClient.validateUpdateURL("https://example.com/release.json")
            _ = try HubApiClient.validateUpdateURL("http://127.0.0.1:8765/release.json")
            var rejectedInsecure = false
            do {
                _ = try HubApiClient.validateUpdateURL("http://example.com/release.json")
            } catch {
                rejectedInsecure = true
            }
            var rejectedMalformed = false
            do {
                _ = try HubApiClient.validateUpdateURL("not a url")
            } catch {
                rejectedMalformed = true
            }
            guard rejectedInsecure,
                  rejectedMalformed,
                  HubApiClient.isNewerVersion(current: "0.6.3", candidate: "0.6.4"),
                  !HubApiClient.isNewerVersion(current: "0.6.3", candidate: "0.6.3") else {
                failSmoke("HubApiClient update URL / version guard validation failed")
            }

            guard NBMediaPlayerCore.isVideoFile("sample.mkv"),
                  NBMediaPlayerCore.isAudioFile("track.flac"),
                  NBMediaPlayerCore.isMediaFile("clip.mp4"),
                  !NBMediaPlayerCore.isMediaFile("notes.txt"),
                  NBMediaPlayerCore.isSubtitleFile("subtitles.srt"),
                  NBMediaPlayerCore.isSubtitleFile("subtitles.vtt"),
                  NBMediaPlayerCore.millisToString(65_000) == "01:05",
                  abs(NBMediaPlayerCore.speedProgressToRate(100) - 1.0) < 0.001 else {
                failSmoke("NBMediaPlayerCore validation failed")
            }

            let payload: [String: Any] = [
                "ok": true,
                "version": HubApiClient.currentAppVersion,
                "settings_roundtrip": true,
                "access_policy_default_readonly": true,
                "update_url_guard": true,
                "media_core_ok": true,
                "bundle_id": Bundle.main.bundleIdentifier ?? "",
            ]
            let jsonData = try JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys])
            guard let jsonText = String(data: jsonData, encoding: .utf8) else {
                failSmoke("Could not encode smoke test JSON as UTF-8")
            }
            let line = "OK \(jsonText)\n"

            if let outputPath {
                let outURL = URL(fileURLWithPath: outputPath)
                let parentDir = outURL.deletingLastPathComponent()
                if !parentDir.path.isEmpty {
                    try FileManager.default.createDirectory(at: parentDir, withIntermediateDirectories: true)
                }
                try line.write(to: outURL, atomically: true, encoding: .utf8)
            } else {
                FileHandle.standardOutput.write(Data(line.utf8))
            }
            Darwin.exit(0)
        } catch {
            failSmoke(error.localizedDescription)
        }
    }
}
