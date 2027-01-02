import AppKit
import Foundation
@preconcurrency import UserNotifications

extension NoBordersHubClient {
    func postUpdateAvailableNotification(latestVersion: String) {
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

    func scheduleBackgroundUpdateCheck() {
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
            guard let expectedSha, HubApiClient.isValidSha256Hex(expectedSha) else {
                throw HubApiClient.updaterError("Missing or invalid SHA-256 checksum for macOS update")
            }
            let assetURL = try HubApiClient.validateUpdateURL(assetUrlStr)
            let fm = FileManager.default
            try fm.createDirectory(at: updatesDir, withIntermediateDirectories: true)

            _ = try await api.downloadUpdateZip(from: assetURL, to: zipPartURL) { [weak self] pct in
                Task { @MainActor in
                    self?.updateProgress = pct
                }
            }

            updateStatusText = "Verifying SHA-256…"
            let actualSha = try await Task.detached(priority: .userInitiated) {
                try HubApiClient.sha256Hex(of: zipPartURL)
            }.value
            guard actualSha == expectedSha else {
                try? fm.removeItem(at: zipPartURL)
                throw HubApiClient.updaterError("SHA-256 mismatch (expected \(expectedSha.prefix(12))…, got \(actualSha.prefix(12))…)")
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
                try HubApiClient.runSyncProcess(
                    executable: "/usr/bin/codesign",
                    arguments: ["--verify", "--deep", "--strict", foundApp.path]
                )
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
                parentPid: ProcessInfo.processInfo.processIdentifier,
                expectedZipSha256: expectedSha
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
