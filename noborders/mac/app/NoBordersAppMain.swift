import AppKit
import Combine
import SwiftUI

@MainActor
final class NoBordersAppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    private let client = NoBordersHubClient()
    private let uiState = NoBordersUIState()
    private var mainWindow: NSWindow?
    private var statusItem: NSStatusItem!
    private var statusLineItem: NSMenuItem!
    private var pinItem: NSMenuItem!
    private var autoOpenItem: NSMenuItem!
    private var launchLoginItem: NSMenuItem!
    private var phonesSubmenu: NSMenu!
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
        return true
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
            let rootView = NoBordersMainView(client: client, ui: uiState)
            let hosting = NSHostingView(rootView: rootView)
            let win = NSWindow(
                contentRect: NSRect(x: 0, y: 0, width: 840, height: 610),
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

        let openDrives = NSMenuItem(title: "Open Drives Folder in Finder", action: #selector(openDrivesFolder), keyEquivalent: "f")
        openDrives.target = self
        menu.addItem(openDrives)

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

    @objc private func quitApp() {
        NSApp.terminate(nil)
    }
}

@main
enum NoBordersLauncher {
    @MainActor
    static func main() {
        let args = CommandLine.arguments
        let startBg = args.contains("--background")
        let app = NSApplication.shared
        let delegate = NoBordersAppDelegate(startInBackground: startBg)
        app.delegate = delegate
        app.run()
    }
}
