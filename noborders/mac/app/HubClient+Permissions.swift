import AppKit
import Foundation
@preconcurrency import UserNotifications

extension NoBordersHubClient {
    var isRunningAsAppBundle: Bool {
        Bundle.main.bundleIdentifier != nil && Bundle.main.bundleURL.pathExtension == "app"
    }

    func defaultPermissionTargets() -> [(id: String, name: String, path: String)] {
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
            Task {
                let center = UNUserNotificationCenter.current()
                let settings = await center.notificationSettings()
                if settings.authorizationStatus == .notDetermined {
                    _ = try? await center.requestAuthorization(options: [.alert, .sound])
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

    func refreshLaunchAgentIfNeeded(targetAppURL: URL) {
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

    // MARK: - Redacted Diagnostics Bundle

    private nonisolated static func redactLogText(_ raw: String) -> String {
        var out = raw
        let patterns = [
            "(?i)(bearer\\s+)[A-Za-z0-9._~+/-]+=*",
            "(?i)((?:auth_token|pair_token|media_token|relay_auth_token|shared_key|ecdh_private|token|pin)\\s*[:=]\\s*[\"']?)([^\\s\"',}&]+)",
            "(?i)([?&](?:token|pair_token|media_token|pin)=)([^&\\s]+)",
        ]
        for pattern in patterns {
            if let regex = try? NSRegularExpression(pattern: pattern) {
                let range = NSRange(out.startIndex..., in: out)
                out = regex.stringByReplacingMatches(in: out, options: [], range: range, withTemplate: "$1[REDACTED]")
            }
        }
        return out
    }

    private func readLocalLogTail(maxLines: Int = 80) -> [String] {
        let rotatedLog = stateDir.appendingPathComponent("logs/hub.log")
        let target = FileManager.default.fileExists(atPath: rotatedLog.path) ? rotatedLog : logURL
        guard let data = try? Data(contentsOf: target),
              let text = String(data: data, encoding: .utf8) else {
            return []
        }
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        let slice = lines.suffix(maxLines)
        return slice.map { Self.redactLogText($0) }
    }

    func buildDiagnosticsBundle() async -> String {
        let hubDiag = hubOnline ? await api.fetchDiagnostics() : nil

        let relayHost: String?
        if let rawRelay = relayUrl, let u = URL(string: rawRelay), let h = u.host, !h.isEmpty {
            relayHost = h
        } else {
            relayHost = nil
        }

        let peerSummaries: [[String: Any]] = peers.map { p in
            [
                "peer_id": p.peerId,
                "name": p.name,
                "platform": p.platform,
                "connected": p.connected,
                "transport": p.transport,
                "readonly": p.readonly,
                "finder_mounted": p.finderMounted,
            ]
        }

        let permSummaries: [[String: Any]] = folderPermissions.map { item in
            [
                "id": item.id,
                "name": item.name,
                "status": item.status,
            ]
        }

        var bundle: [String: Any] = [
            "app": "NoBorders-macOS",
            "version": currentAppVersion,
            "standalone_bundle": isStandaloneBundle,
            "os": ProcessInfo.processInfo.operatingSystemVersionString,
            "mac_id": macId,
            "mac_name": macName,
            "hub_online": hubOnline,
            "hub_starting": hubStarting,
            "attached_external_hub": attachedExternalHub,
            "hub_port": hubPort,
            "hub_error": hubError as Any,
            "relay_configured": !(relayUrl ?? "").isEmpty,
            "relay_host": relayHost as Any,
            "relay_connected": relayConnected,
            "auto_mount_finder": autoMountFinder,
            "allow_permanent_delete": allowPermanentDelete,
            "launch_at_login": launchAtLogin,
            "pairing_active": pairing != nil,
            "lan_url_count": lanUrls.count,
            "root_count": macRoots.count,
            "peers": peerSummaries,
            "folder_permissions": permSummaries,
        ]
        if let hubDiag {
            bundle["hub_diagnostics"] = hubDiag
        } else {
            bundle["local_log_tail"] = readLocalLogTail(maxLines: 80)
        }

        if let data = try? JSONSerialization.data(withJSONObject: bundle, options: [.prettyPrinted, .sortedKeys]),
           let str = String(data: data, encoding: .utf8) {
            return str
        }
        return "{\"app\":\"NoBorders-macOS\",\"version\":\"\(currentAppVersion)\",\"hub_online\":\(hubOnline)}"
    }

    func copyDebugInfo() async {
        recordRecentOption("debug_info")
        let report = await buildDiagnosticsBundle()
        copyToPasteboard(report)
        showToast("Copied redacted debug info")
    }
}
