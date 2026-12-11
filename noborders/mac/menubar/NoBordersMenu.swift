import AppKit
import Foundation

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private let hubPort: String
    private var refreshTimer: Timer?
    private var statusLineItem: NSMenuItem!
    private var pinItem: NSMenuItem!
    private var phonesSubmenu: NSMenu!

    init(port: String) {
        self.hubPort = port
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "NB"

        let menu = NSMenu()
        statusLineItem = NSMenuItem(title: "NoBorders Hub: Checking…", action: nil, keyEquivalent: "")
        statusLineItem.isEnabled = false
        menu.addItem(statusLineItem)

        pinItem = NSMenuItem(title: "PIN: ------", action: #selector(copyPin), keyEquivalent: "")
        menu.addItem(pinItem)
        menu.addItem(NSMenuItem.separator())

        let openDash = NSMenuItem(title: "Open NoBorders Dashboard", action: #selector(openDashboard), keyEquivalent: "o")
        openDash.target = self
        menu.addItem(openDash)

        let phonesMenuItem = NSMenuItem(title: "Phone Drives (Finder)", action: nil, keyEquivalent: "")
        phonesSubmenu = NSMenu()
        phonesMenuItem.submenu = phonesSubmenu
        menu.addItem(phonesMenuItem)

        menu.addItem(NSMenuItem.separator())
        let quitItem = NSMenuItem(title: "Quit Menu Bar Helper", action: #selector(quitApp), keyEquivalent: "q")
        quitItem.target = self
        menu.addItem(quitItem)

        statusItem.menu = menu
        refreshStatus()
        refreshTimer = Timer.scheduledTimer(withTimeInterval: 4.0, repeats: true) { [weak self] _ in
            self?.refreshStatus()
        }
    }

    @objc private func openDashboard() {
        if let url = URL(string: "http://127.0.0.1:\(hubPort)") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func copyPin() {
        let parts = pinItem.title.split(separator: " ")
        if let code = parts.last {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(String(code), forType: .string)
        }
    }

    @objc private func mountPhone(_ sender: NSMenuItem) {
        guard let peerId = sender.representedObject as? String,
              let bootUrl = URL(string: "http://127.0.0.1:\(hubPort)/api/local/bootstrap"),
              let mountUrl = URL(string: "http://127.0.0.1:\(hubPort)/api/finder/mount") else { return }

        Task {
            do {
                let (bootData, _) = try await URLSession.shared.data(from: bootUrl)
                guard let bootJson = try JSONSerialization.jsonObject(with: bootData) as? [String: Any],
                      let token = bootJson["token"] as? String else { return }
                var req = URLRequest(url: mountUrl)
                req.httpMethod = "POST"
                req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
                req.setValue("application/json", forHTTPHeaderField: "Content-Type")
                req.httpBody = try JSONSerialization.data(withJSONObject: ["device_id": peerId, "open": true])
                _ = try await URLSession.shared.data(for: req)
            } catch {}
        }
    }

    @objc private func quitApp() {
        NSApplication.shared.terminate(nil)
    }

    private func refreshStatus() {
        guard let bootUrl = URL(string: "http://127.0.0.1:\(hubPort)/api/local/bootstrap") else { return }
        Task {
            do {
                let (bootData, _) = try await URLSession.shared.data(from: bootUrl)
                guard let bootJson = try JSONSerialization.jsonObject(with: bootData) as? [String: Any],
                      let token = bootJson["token"] as? String else { return }

                var netReq = URLRequest(url: URL(string: "http://127.0.0.1:\(hubPort)/api/network/status")!)
                netReq.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
                let (netData, _) = try await URLSession.shared.data(for: netReq)
                let netJson = try JSONSerialization.jsonObject(with: netData) as? [String: Any]

                var peersReq = URLRequest(url: URL(string: "http://127.0.0.1:\(hubPort)/api/peers")!)
                peersReq.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
                let (peersData, _) = try await URLSession.shared.data(for: peersReq)
                let peersJson = try JSONSerialization.jsonObject(with: peersData) as? [String: Any]
                let peers = (peersJson?["peers"] as? [[String: Any]]) ?? []
                let online = peers.filter { ($0["connected"] as? Bool) == true }

                await MainActor.run {
                    let relayOk = (netJson?["relay_connected"] as? Bool) ?? false
                    self.statusLineItem.title = "Hub Online · \(online.count) phone(s)" + (relayOk ? " · Relay" : " · LAN")
                    if let pairing = netJson?["pairing"] as? [String: Any], let pin = pairing["pin"] as? String {
                        self.pinItem.title = "PIN (click to copy): \(pin)"
                        self.pinItem.target = self
                    }
                    self.phonesSubmenu.removeAllItems()
                    if online.isEmpty {
                        let empty = NSMenuItem(title: "No phone connected", action: nil, keyEquivalent: "")
                        empty.isEnabled = false
                        self.phonesSubmenu.addItem(empty)
                    } else {
                        for p in online {
                            let name = (p["name"] as? String) ?? "Phone"
                            let pid = (p["peer_id"] as? String) ?? ""
                            let mounted = (p["finder_mounted"] as? Bool) ?? false
                            let label = mounted ? "Open \(name) in Finder" : "Mount \(name) in Finder"
                            let item = NSMenuItem(title: label, action: #selector(self.mountPhone(_:)), keyEquivalent: "")
                            item.target = self
                            item.representedObject = pid
                            self.phonesSubmenu.addItem(item)
                        }
                    }
                }
            } catch {
                await MainActor.run {
                    self.statusLineItem.title = "NoBorders Hub Offline (start noborders-mac)"
                }
            }
        }
    }
}

let port = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "8765"
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate(port: port)
app.delegate = delegate
app.run()
