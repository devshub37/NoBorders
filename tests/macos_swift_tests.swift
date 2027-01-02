import CryptoKit
import Darwin
import Foundation

private enum TestFailure: Error, CustomStringConvertible {
    case assertion(String)

    var description: String {
        switch self {
        case .assertion(let msg):
            return msg
        }
    }
}

private var passedTests = 0

private func expect(_ condition: @autoclosure () -> Bool, _ message: String, line: Int = #line) throws {
    if !condition() {
        throw TestFailure.assertion("Line \(line): \(message)")
    }
}

private func expectEqual<T: Equatable>(_ actual: T, _ expected: T, _ message: String, line: Int = #line) throws {
    if actual != expected {
        throw TestFailure.assertion("Line \(line): \(message) (actual=\(actual), expected=\(expected))")
    }
}

private func runTest(_ name: String, _ block: () throws -> Void) throws {
    try block()
    passedTests += 1
    print("PASS: \(name)")
}

private func testDeviceAccessPolicy() throws {
    try runTest("DeviceAccessPolicy defaults and precedence") {
        let nilPolicy = DeviceAccessPolicy.from(dict: nil)
        try expect(nilPolicy.readonly, "nil dict should default to readonly=true")
        try expect(nilPolicy.isUnrestricted, "nil dict should default to unrestricted")
        try expect(nilPolicy.allowedRoots == nil, "nil dict allowedRoots should be nil")
        try expect(nilPolicy.allowedPaths == nil, "nil dict allowedPaths should be nil")
        try expect(nilPolicy.deniedPaths.isEmpty, "nil dict deniedPaths should be empty")

        let emptyPolicy = DeviceAccessPolicy.from(dict: [:])
        try expect(emptyPolicy.readonly, "empty dict should default to readonly=true")

        let nestedTrueOverLegacyFalse = DeviceAccessPolicy.from(dict: [
            "readonly": false,
            "allowed_roots": ["legacy"],
            "access_policy": [
                "readonly": true,
                "allowed_roots": ["docs"],
                "denied_paths": ["docs/secret"],
            ],
        ])
        try expect(nestedTrueOverLegacyFalse.readonly, "nested access_policy.readonly=true must override legacy top-level readonly=false")
        try expectEqual(nestedTrueOverLegacyFalse.allowedRoots, ["docs"], "nested allowed_roots should take precedence")
        try expectEqual(nestedTrueOverLegacyFalse.deniedPaths, ["docs/secret"], "nested denied_paths should take precedence")

        let nestedFalseOverLegacyTrue = DeviceAccessPolicy.from(dict: [
            "readonly": true,
            "access_policy": [
                "readonly": false,
            ],
        ])
        try expect(!nestedFalseOverLegacyTrue.readonly, "nested access_policy.readonly=false must override legacy top-level readonly=true")

        let nestedDefaultOverLegacy = DeviceAccessPolicy.from(dict: [
            "readonly": false,
            "default_access_policy": [
                "readonly": true,
                "allowed_paths": ["photos/2025"],
            ],
        ])
        try expect(nestedDefaultOverLegacy.readonly, "nested default_access_policy must take precedence over legacy top-level")
        try expectEqual(nestedDefaultOverLegacy.allowedPaths, ["photos/2025"], "nested default_access_policy.allowed_paths should be used")

        let legacyFallback = DeviceAccessPolicy.from(dict: [
            "readonly": false,
            "allowed_roots": ["media"],
            "denied_paths": ["media/private"],
        ])
        try expect(!legacyFallback.readonly, "top-level readonly should be used when nested policy is absent")
        try expectEqual(legacyFallback.allowedRoots, ["media"], "top-level allowed_roots fallback")
        try expectEqual(legacyFallback.deniedPaths, ["media/private"], "top-level denied_paths fallback")
    }

    try runTest("DeviceAccessPolicy toggle, isPathAllowed, and request payload") {
        let allRoots = ["docs", "photos"]
        let base = DeviceAccessPolicy()
        try expect(base.isPathAllowed(""), "empty path is allowed")
        try expect(base.isPathAllowed("/docs/file.txt/"), "all paths allowed when unrestricted")

        // Block a subfolder under unrestricted policy
        let subBlocked = base.toggle(vpath: "docs/private", isRoot: false, allRootIds: allRoots, currentlyAllowed: true)
        try expect(!subBlocked.isPathAllowed("docs/private"), "blocked subfolder should be denied")
        try expect(!subBlocked.isPathAllowed("docs/private/tax.pdf"), "descendant of blocked subfolder should be denied")
        try expect(subBlocked.isPathAllowed("docs/public/readme.md"), "sibling folder should remain allowed")
        try expect(subBlocked.hasDeniedDescendant(under: "docs"), "docs should report denied descendant")

        // Re-allow the subfolder
        let subRestored = subBlocked.toggle(vpath: "docs/private", isRoot: false, allRootIds: allRoots, currentlyAllowed: false)
        try expect(subRestored.isPathAllowed("docs/private/tax.pdf"), "re-allowed subfolder should allow descendant")
        try expect(subRestored.deniedPaths.isEmpty, "re-allowing subfolder should clear deniedPaths")

        // Block entire root "photos"
        let rootBlocked = base.toggle(vpath: "photos", isRoot: true, allRootIds: allRoots, currentlyAllowed: true)
        try expectEqual(rootBlocked.allowedRoots, ["docs"], "blocking photos should keep only docs in allowedRoots")
        try expect(rootBlocked.isPathAllowed("docs/a.txt"), "docs remains allowed")
        try expect(!rootBlocked.isPathAllowed("photos/a.jpg"), "photos is blocked")

        // Allow specific subfolder under blocked root
        let whitelistSub = rootBlocked.toggle(vpath: "photos/shared", isRoot: false, allRootIds: allRoots, currentlyAllowed: false)
        try expect(whitelistSub.isPathAllowed("photos/shared/pic.jpg"), "whitelisted subfolder under blocked root should be allowed")
        try expect(!whitelistSub.isPathAllowed("photos/other/pic.jpg"), "non-whitelisted sibling under blocked root remains blocked")
        try expect(whitelistSub.hasAllowedDescendant(under: "photos"), "photos should report allowed descendant")

        // Re-allow root -> simplifies back to unrestricted
        let rootRestored = whitelistSub.toggle(vpath: "photos", isRoot: true, allRootIds: allRoots, currentlyAllowed: false)
        try expect(rootRestored.isUnrestricted, "re-allowing all roots with empty deniedPaths should simplify to unrestricted")

        // Request payload formatting & round-trip
        let body = subBlocked.toPeerAccessRequestBody(readonlyOverride: false)
        try expectEqual(body["readonly"] as? Bool, false, "override readonly should apply at top-level")
        let nested = body["access_policy"] as? [String: Any]
        try expect(nested != nil, "request body must include nested access_policy")
        try expectEqual(nested?["readonly"] as? Bool, false, "override readonly should apply in nested access_policy")
        try expect(nested?["allowed_roots"] is NSNull, "nil allowedRoots serializes as NSNull")
        let roundTripped = DeviceAccessPolicy.from(dict: body)
        try expectEqual(roundTripped.readonly, false, "round-tripped readonly")
        try expectEqual(roundTripped.deniedPaths, ["docs/private"], "round-tripped deniedPaths")

        let defaultBody = base.toDefaultAccessRequestBody(applyToExisting: true)
        try expectEqual(defaultBody["apply_to_existing"] as? Bool, true, "apply_to_existing should be set")
        try expect(defaultBody["default_access_policy"] is [String: Any], "default_access_policy must be present")
    }
}

private func testAppSettings() throws {
    try runTest("AppSettings JSON decode defaults and encode roundtrip") {
        let emptyDecoded = try JSONDecoder().decode(AppSettings.self, from: Data("{}".utf8))
        try expect(emptyDecoded.autoMountFinder == true, "autoMountFinder must default to true")
        try expect(emptyDecoded.allowPermanentDelete == false, "allowPermanentDelete must default to false")
        try expectEqual(emptyDecoded.relayUrl, "", "relayUrl default")
        try expectEqual(emptyDecoded.publicRelayUrl, "", "publicRelayUrl default")
        try expectEqual(emptyDecoded.deviceName, "", "deviceName default")
        try expect(emptyDecoded.customRoots.isEmpty, "customRoots default")
        try expect(emptyDecoded.recentlyUsedOptions.isEmpty, "recentlyUsedOptions default")

        let partialJson = #"{"relay_url":"https://relay.test","allow_permanent_delete":true}"#
        let partialDecoded = try JSONDecoder().decode(AppSettings.self, from: Data(partialJson.utf8))
        try expectEqual(partialDecoded.relayUrl, "https://relay.test", "partial relayUrl")
        try expect(partialDecoded.autoMountFinder == true, "omitted auto_mount_finder keeps true default")
        try expect(partialDecoded.allowPermanentDelete == true, "explicit allow_permanent_delete=true")

        var custom = AppSettings()
        custom.relayUrl = "https://relay.example.com"
        custom.publicRelayUrl = "https://public.example.com"
        custom.deviceName = "Studio Mac"
        custom.autoMountFinder = false
        custom.allowPermanentDelete = true
        custom.customRoots = [SavedRoot(id: "work", name: "Work", path: "/Users/me/Work")]
        custom.recentlyUsedOptions = ["speed", "tracks"]

        let encoded = try JSONEncoder().encode(custom)
        let rawObj = try JSONSerialization.jsonObject(with: encoded) as? [String: Any]
        try expectEqual(rawObj?["auto_mount_finder"] as? Bool, false, "snake_case auto_mount_finder key")
        try expectEqual(rawObj?["allow_permanent_delete"] as? Bool, true, "snake_case allow_permanent_delete key")
        try expectEqual(rawObj?["device_name"] as? String, "Studio Mac", "snake_case device_name key")

        let roundTripped = try JSONDecoder().decode(AppSettings.self, from: encoded)
        try expectEqual(roundTripped, custom, "AppSettings encode/decode round-trip")
    }
}

private func testHubApiClientHelpers() throws {
    try runTest("HubApiClient.isNewerVersion") {
        try expect(HubApiClient.isNewerVersion(current: "0.6.3", candidate: "0.6.4"), "patch bump")
        try expect(HubApiClient.isNewerVersion(current: "0.6.3", candidate: "v0.7.0"), "minor bump with v prefix")
        try expect(HubApiClient.isNewerVersion(current: "v0.6.3", candidate: "V1.0.0"), "major bump with V prefix")
        try expect(HubApiClient.isNewerVersion(current: "1.0", candidate: "1.0.1"), "short current version")
        try expect(!HubApiClient.isNewerVersion(current: "0.6.3", candidate: "0.6.3"), "equal versions")
        try expect(!HubApiClient.isNewerVersion(current: "1.0.0", candidate: "1.0"), "equivalent 1.0.0 vs 1.0")
        try expect(!HubApiClient.isNewerVersion(current: "0.6.4", candidate: "0.6.3"), "downgrade")
        try expect(HubApiClient.isNewerVersion(current: "0.7.0-rc1", candidate: "0.7.0"), "release over pre-release")
        try expect(
            !HubApiClient.isNewerVersion(current: "0.7.0", candidate: "0.7.0-rc1"),
            "pre-release over release"
        )
        try expect(HubApiClient.isNewerVersion(current: "0.7.0-alpha", candidate: "0.7.0-beta"), "pre-release ordering")
    }

    try runTest("HubApiClient.isSafeExternalNotesURL") {
        let validUrls = [
            "https://noborders.app/releases/0.6.7",
            "https://github.com/devshub37/NoBorders/releases/tag/v0.6.7",
        ]
        for raw in validUrls {
            guard let u = URL(string: raw) else {
                throw TestFailure.assertion("Invalid test URL: \(raw)")
            }
            try expect(HubApiClient.isSafeExternalNotesURL(u), "https URL should be allowed: \(raw)")
        }

        let invalidUrls = [
            "http://noborders.app/releases/0.6.7",
            "file:///Applications/NoBorders.app",
            "javascript:alert(1)",
            "https://",
        ]
        for raw in invalidUrls {
            if let u = URL(string: raw) {
                try expect(!HubApiClient.isSafeExternalNotesURL(u), "unsafe notes URL must be rejected: \(raw)")
            }
        }
    }

    try runTest("HubApiClient.validateUpdateURL") {
        let httpsUrl = try HubApiClient.validateUpdateURL(" https://noborders.app/release.json ")
        try expectEqual(httpsUrl.scheme, "https", "https allowed")

        let loopbackIp = try HubApiClient.validateUpdateURL("http://127.0.0.1:8765/release.json")
        try expectEqual(loopbackIp.host, "127.0.0.1", "127.0.0.1 http allowed")

        let loopbackName = try HubApiClient.validateUpdateURL("http://localhost:8080/NoBorders.zip")
        try expectEqual(loopbackName.host, "localhost", "localhost http allowed")

        let loopbackV6 = try HubApiClient.validateUpdateURL("http://[::1]:8080/NoBorders.zip")
        try expect(loopbackV6.host != nil, "::1 http allowed")

        let invalidInputs = [
            "",
            "not a url",
            "http://example.com/NoBorders.zip",
            "http://192.168.1.50/NoBorders.zip",
            "ftp://example.com/NoBorders.zip",
            "file:///tmp/NoBorders.zip",
            "https://",
        ]
        for bad in invalidInputs {
            var threw = false
            do {
                _ = try HubApiClient.validateUpdateURL(bad)
            } catch {
                threw = true
            }
            try expect(threw, "validateUpdateURL must reject: \(bad)")
        }
    }

    try runTest("HubApiClient.parseReleaseManifest and parseGitHubRelease") {
        let manifestJson = """
        {
          "version": "v0.6.4",
          "release_notes_url": "https://noborders.app/releases/0.6.4",
          "assets": {
            "macos": {
              "url": "https://noborders.app/downloads/NoBorders-macOS.zip",
              "sha256": " ABCDEF0123456789 "
            }
          }
        }
        """
        let manifest = HubApiClient.parseReleaseManifest(data: Data(manifestJson.utf8))
        try expect(manifest != nil, "valid manifest should parse")
        try expectEqual(manifest?.version, "0.6.4", "manifest strips v prefix")
        try expectEqual(manifest?.releaseNotesUrl, "https://noborders.app/releases/0.6.4", "manifest notes URL")
        try expectEqual(manifest?.macAssetUrl, "https://noborders.app/downloads/NoBorders-macOS.zip", "manifest mac URL")
        try expectEqual(manifest?.macAssetSha256, "abcdef0123456789", "manifest sha256 normalized lowercase")

        try expect(HubApiClient.parseReleaseManifest(data: Data("{}".utf8)) == nil, "missing version returns nil")
        try expect(HubApiClient.parseReleaseManifest(data: Data("not-json".utf8)) == nil, "invalid JSON returns nil")

        let ghJson = """
        {
          "tag_name": "v0.7.0",
          "html_url": "https://github.com/org/repo/releases/tag/v0.7.0",
          "assets": [
            {
              "name": "NoBorders-Windows.zip",
              "browser_download_url": "https://github.com/org/repo/releases/download/v0.7.0/NoBorders-Windows.zip"
            },
            {
              "name": "NoBorders-macOS.zip",
              "browser_download_url": "https://github.com/org/repo/releases/download/v0.7.0/NoBorders-macOS.zip",
              "digest": "sha256:DEADBEEF1234"
            }
          ]
        }
        """
        let gh = HubApiClient.parseGitHubRelease(data: Data(ghJson.utf8))
        try expect(gh != nil, "valid GitHub release should parse")
        try expectEqual(gh?.version, "0.7.0", "GitHub tag strips v prefix")
        try expectEqual(gh?.releaseNotesUrl, "https://github.com/org/repo/releases/tag/v0.7.0", "GitHub html_url")
        try expectEqual(gh?.macAssetUrl, "https://github.com/org/repo/releases/download/v0.7.0/NoBorders-macOS.zip", "GitHub mac asset URL")
        try expectEqual(gh?.macAssetSha256, "deadbeef1234", "GitHub sha256 digest stripped & lowercased")

        let ghNoAssetJson = #"{"tag_name":"0.7.1","assets":[]}"#
        let ghNoAsset = HubApiClient.parseGitHubRelease(data: Data(ghNoAssetJson.utf8))
        try expectEqual(ghNoAsset?.version, "0.7.1", "GitHub release without mac asset still parses version")
        try expect(ghNoAsset?.macAssetUrl == nil, "missing mac asset gives nil URL")
        try expect(HubApiClient.parseGitHubRelease(data: Data("{}".utf8)) == nil, "missing tag_name returns nil")
    }

    try runTest("HubApiClient.sha256Hex, resolveUpdateTargetURL, and writeUpdaterScript") {
        let fm = FileManager.default
        let tmpDir = fm.temporaryDirectory.appendingPathComponent("nb_swift_tests_\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: tmpDir, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: tmpDir) }

        // sha256Hex on empty, short, and multi-chunk (>256 KiB) files
        let emptyFile = tmpDir.appendingPathComponent("empty.bin")
        try Data().write(to: emptyFile)
        try expectEqual(
            try HubApiClient.sha256Hex(of: emptyFile),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "empty sha256"
        )

        let abcFile = tmpDir.appendingPathComponent("abc.bin")
        try Data("abc".utf8).write(to: abcFile)
        try expectEqual(
            try HubApiClient.sha256Hex(of: abcFile),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "abc sha256"
        )

        let bigData = Data(repeating: 0x41, count: 600_000)
        let bigFile = tmpDir.appendingPathComponent("big.bin")
        try bigData.write(to: bigFile)
        let expectedBigHex = SHA256.hash(data: bigData).map { String(format: "%02x", $0) }.joined()
        try expectEqual(try HubApiClient.sha256Hex(of: bigFile), expectedBigHex, "multi-chunk sha256")

        // resolveUpdateTargetURL
        let fallback = URL(fileURLWithPath: "/Applications/NoBorders.app", isDirectory: true)
        let translocated = URL(fileURLWithPath: "/private/var/folders/xx/AppTranslocation/1234/d/NoBorders.app", isDirectory: true)
        let resolvedNoOrig = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: translocated,
            isTranslocated: true,
            originalURL: nil,
            isReadOnly: { _ in false },
            fileExists: { _ in true },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedNoOrig, fallback, "translocated with nil originalURL falls back to /Applications/NoBorders.app")

        let writableOriginal = URL(fileURLWithPath: "/Users/test/Apps/NoBorders.app", isDirectory: true)
        let resolvedWithOrig = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: translocated,
            isTranslocated: true,
            originalURL: writableOriginal,
            isReadOnly: { _ in false },
            fileExists: { $0 == writableOriginal.path },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedWithOrig, writableOriginal.standardizedFileURL, "translocated with writable existing originalURL uses originalURL")

        let resolvedReadOnlyOrig = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: translocated,
            isTranslocated: true,
            originalURL: writableOriginal,
            isReadOnly: { _ in true },
            fileExists: { _ in true },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedReadOnlyOrig, fallback, "translocated with read-only originalURL falls back")

        let dmgURL = URL(fileURLWithPath: "/Volumes/NoBorders/NoBorders.app", isDirectory: true)
        let resolvedDMG = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: dmgURL,
            isTranslocated: false,
            originalURL: nil,
            isReadOnly: { $0.path.hasPrefix("/Volumes/NoBorders") },
            fileExists: { _ in true },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedDMG, fallback, "read-only volume falls back to /Applications/NoBorders.app")

        let tmpAppURL = URL(fileURLWithPath: "/tmp/NoBorders.app", isDirectory: true)
        let resolvedTmp = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: tmpAppURL,
            isTranslocated: false,
            originalURL: nil,
            isReadOnly: { _ in false },
            fileExists: { _ in true },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedTmp, fallback, "/tmp bundle falls back to /Applications/NoBorders.app")

        let normalURL = URL(fileURLWithPath: "/Users/test/Desktop/NoBorders.app", isDirectory: true)
        let resolvedNormal = HubApiClient.resolveUpdateTargetURL(
            launchedBundleURL: normalURL,
            isTranslocated: false,
            originalURL: nil,
            isReadOnly: { _ in false },
            fileExists: { _ in true },
            fallbackAppURL: fallback
        )
        try expectEqual(resolvedNormal, normalURL.standardizedFileURL, "normal writable app path is preserved")

        // writeUpdaterScript quoting and executable permissions
        let updatesDir = tmpDir.appendingPathComponent("updates 'dir'", isDirectory: true)
        let stagedDir = updatesDir.appendingPathComponent("staged 'app'", isDirectory: true)
        let stagedApp = stagedDir.appendingPathComponent("NoBorders.app", isDirectory: true)
        let targetParent = tmpDir.appendingPathComponent("target 'apps'", isDirectory: true)
        let targetApp = targetParent.appendingPathComponent("NoBorders 'Target'.app", isDirectory: true)
        let zipURL = updatesDir.appendingPathComponent("NoBorders 'macOS'.zip")
        try fm.createDirectory(at: stagedApp, withIntermediateDirectories: true)
        try fm.createDirectory(at: targetParent, withIntermediateDirectories: true)
        try Data("zip".utf8).write(to: zipURL)

        let zipSha = String(repeating: "a", count: 64)
        let scriptURL = try HubApiClient.writeUpdaterScript(
            updatesDir: updatesDir,
            stagedAppURL: stagedApp,
            stagedDir: stagedDir,
            zipURL: zipURL,
            targetAppURL: targetApp,
            launchedAppURL: targetApp,
            parentPid: 999_999,
            expectedZipSha256: zipSha
        )
        try expect(fm.fileExists(atPath: scriptURL.path), "updater script must exist")
        let attrs = try fm.attributesOfItem(atPath: scriptURL.path)
        let perms = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
        try expect((perms & 0o777) == 0o700, "updater script must have 0700 perms (perms=\(String(perms, radix: 8)))")

        let scriptText = try String(contentsOf: scriptURL, encoding: .utf8)
        let expectedQuotedTarget = HubApiClient.shellQuote(targetApp.path)
        try expect(scriptText.contains("TARGET_APP=\(expectedQuotedTarget)"), "target path must be safely shell-quoted")
        try expect(scriptText.contains("STAGED_APP=\(HubApiClient.shellQuote(stagedApp.path))"), "staged path must be safely shell-quoted")
        try expect(scriptText.contains("EXPECTED_ZIP_SHA256=\(HubApiClient.shellQuote(zipSha))"), "expected ZIP sha256 embedded")
        try expect(scriptText.contains("shasum -a 256"), "updater script must re-verify ZIP sha256")
        try expect(scriptText.contains("codesign --verify --deep --strict"), "updater script must verify codesign")
        try HubApiClient.runSyncProcess(executable: "/bin/sh", arguments: ["-n", scriptURL.path])
    }
}

private func testMediaPlayerCore() throws {
    try runTest("NBMediaPlayerCore file detection, time formatting, and speed curve") {
        // Video detection
        try expect(NBMediaPlayerCore.isVideoFile("movie.mp4"), "mp4 is video")
        try expect(NBMediaPlayerCore.isVideoFile("clip.MKV"), "MKV case-insensitive is video")
        try expect(NBMediaPlayerCore.isVideoFile("stream.webm"), "webm is video")
        try expect(NBMediaPlayerCore.isVideoFile("unknown.bin", mime: "video/x-matroska"), "video MIME detected")
        try expect(!NBMediaPlayerCore.isVideoFile("song.mp3"), "mp3 is not video")

        // Audio detection
        try expect(NBMediaPlayerCore.isAudioFile("song.mp3"), "mp3 is audio")
        try expect(NBMediaPlayerCore.isAudioFile("lossless.FLAC"), "FLAC case-insensitive is audio")
        try expect(NBMediaPlayerCore.isAudioFile("voice.m4a"), "m4a is audio")
        try expect(NBMediaPlayerCore.isAudioFile("blob.dat", mime: "audio/aac"), "audio MIME detected")
        try expect(!NBMediaPlayerCore.isAudioFile("movie.mp4"), "mp4 is not audio")

        // Media detection
        try expect(NBMediaPlayerCore.isMediaFile("movie.mov"), "mov is media")
        try expect(NBMediaPlayerCore.isMediaFile("audio.opus"), "opus is media")
        try expect(!NBMediaPlayerCore.isMediaFile("readme.txt"), "txt is not media")
        try expect(!NBMediaPlayerCore.isMediaFile("subs.srt"), "srt is not media")

        // Subtitle detection
        try expect(NBMediaPlayerCore.isSubtitleFile("captions.srt"), "srt is subtitle")
        try expect(NBMediaPlayerCore.isSubtitleFile("captions.VTT"), "VTT case-insensitive is subtitle")
        try expect(!NBMediaPlayerCore.isSubtitleFile("movie.mp4"), "mp4 is not subtitle")

        // millisToString
        try expectEqual(NBMediaPlayerCore.millisToString(0), "00:00", "0ms")
        try expectEqual(NBMediaPlayerCore.millisToString(65_000), "01:05", "65000ms")
        try expectEqual(NBMediaPlayerCore.millisToString(3_661_000), "1:01:01", "1h1m1s")
        try expectEqual(NBMediaPlayerCore.millisToString(-5_000), "-00:05", "negative millis")
        try expectEqual(NBMediaPlayerCore.millisToString(5_000, text: true), "5s", "text seconds")
        try expectEqual(NBMediaPlayerCore.millisToString(120_000, text: true), "2min", "text minutes")
        try expectEqual(NBMediaPlayerCore.millisToString(3_720_000, text: true), "1h2min", "text hours")

        // speedProgressToRate
        try expect(abs(NBMediaPlayerCore.speedProgressToRate(-10) - 0.25) < 0.0001, "clamped min speed 0.25")
        try expect(abs(NBMediaPlayerCore.speedProgressToRate(0) - 0.25) < 0.0001, "progress 0 -> 0.25x")
        try expect(abs(NBMediaPlayerCore.speedProgressToRate(100) - 1.0) < 0.0001, "progress 100 -> 1.0x")
        try expect(abs(NBMediaPlayerCore.speedProgressToRate(200) - 8.0) < 0.0001, "progress 200 -> 8.0x")
        try expect(abs(NBMediaPlayerCore.speedProgressToRate(250) - 8.0) < 0.0001, "clamped max speed 8.0")
        try expectEqual(NBMediaPlayerCore.rateToSpeedProgress(1.0), 100, "1.0x -> progress 100")
        try expectEqual(NBMediaPlayerCore.rateToSpeedProgress(0.25), 0, "0.25x -> progress 0")
        try expectEqual(NBMediaPlayerCore.rateToSpeedProgress(8.0), 200, "8.0x -> progress 200")

        // Deterministic CryptoKit SHA-256 resumeKey
        let rk1 = NBMediaPlayerCore.resumeKey(for: "mac:shared/movie.mkv")
        let rk2 = NBMediaPlayerCore.resumeKey(for: "mac:shared/movie.mkv")
        let rkOther = NBMediaPlayerCore.resumeKey(for: "mac:shared/other.mkv")
        try expectEqual(rk1, rk2, "resumeKey must be deterministic across calls")
        try expect(rk1 != rkOther, "distinct media sources produce distinct resumeKeys")
        try expect(rk1.hasPrefix("nb.player.resume."), "resumeKey prefix")
        let hexPart = String(rk1.dropFirst("nb.player.resume.".count))
        try expectEqual(hexPart.count, 64, "SHA-256 resumeKey hex length")
        try expect(HubApiClient.isValidSha256Hex(hexPart), "resumeKey suffix must be lowercase 64-hex")

        // computeDelayStepUs across 0 from negative and positive delays
        let step: Int64 = 50_000
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: -50_000, deltaUs: step), 0, "-50ms + 50ms -> 0")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 0, deltaUs: step), 50_000, "0 + 50ms -> 50ms")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 50_000, deltaUs: -step), 0, "50ms - 50ms -> 0")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 0, deltaUs: -step), -50_000, "0 - 50ms -> -50ms")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: -25_000, deltaUs: step), 0, "-25ms + 50ms snaps to 0")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 25_000, deltaUs: -step), 0, "25ms - 50ms snaps to 0")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 25_000, deltaUs: step), 50_000, "25ms + 50ms snaps to 50ms")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: -25_000, deltaUs: -step), -50_000, "-25ms - 50ms snaps to -50ms")
        try expectEqual(NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: 12_345, deltaUs: 0), 12_345, "zero delta no-op")
        try expectEqual(
            NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: Int64.min, deltaUs: -1),
            Int64.min,
            "Int64.min with deltaUs=-1 saturates safely without trapping"
        )
        try expectEqual(
            NBMediaPlayerCore.computeDelayStepUs(currentDelayUs: Int64.min, deltaUs: -50_000),
            Int64.min,
            "Int64.min with deltaUs=-50_000 saturates safely without trapping"
        )
    }
}

private func testLaunchOverlayPolicyAndState() throws {
    try runTest("LaunchOverlayPolicy bounded duration, reduced motion, and smoke bypass") {
        let activePolicy = LaunchOverlayPolicy(
            durationMs: LaunchOverlayPolicy.defaultDurationMs,
            reduceMotion: false,
            isSmokeOrTestEnvironment: false
        )
        try expect(!activePolicy.shouldSkipAnimation, "normal launch should not skip animation")
        try expectEqual(activePolicy.effectiveDurationMs, 1900, "default effectiveDurationMs")
        try expect(activePolicy.effectiveDurationMs <= LaunchOverlayPolicy.maxDurationMs, "effectiveDurationMs must stay <= maxDurationMs")

        let clampedPolicy = LaunchOverlayPolicy(
            durationMs: 4200,
            reduceMotion: false,
            isSmokeOrTestEnvironment: false
        )
        try expectEqual(clampedPolicy.effectiveDurationMs, 2400, "over-budget duration must clamp to 2400ms")

        let zeroPolicy = LaunchOverlayPolicy(
            durationMs: 0,
            reduceMotion: false,
            isSmokeOrTestEnvironment: false
        )
        try expect(zeroPolicy.shouldSkipAnimation, "zero duration skips animation")
        try expectEqual(zeroPolicy.effectiveDurationMs, 0, "zero duration -> 0ms")

        let reducedPolicy = LaunchOverlayPolicy(
            durationMs: 620,
            reduceMotion: true,
            isSmokeOrTestEnvironment: false
        )
        try expect(reducedPolicy.shouldSkipAnimation, "reduceMotion must skip animation")
        try expectEqual(reducedPolicy.effectiveDurationMs, 0, "reduceMotion effectiveDurationMs must be 0")

        let smokePolicy = LaunchOverlayPolicy(
            durationMs: 620,
            reduceMotion: false,
            isSmokeOrTestEnvironment: true
        )
        try expect(smokePolicy.shouldSkipAnimation, "smoke/test environment must skip animation")
        try expect(
            LaunchOverlayPolicy.detectSmokeOrTestEnvironment(arguments: ["NoBorders", "--smoke-out", "/tmp/out.txt"], environment: [:]),
            "detects --smoke-out"
        )
        try expect(
            LaunchOverlayPolicy.detectSmokeOrTestEnvironment(arguments: ["NoBorders", "--smoke-test"], environment: [:]),
            "detects --smoke-test"
        )
        try expect(
            LaunchOverlayPolicy.detectSmokeOrTestEnvironment(arguments: ["NoBorders"], environment: ["XCTestConfigurationFilePath": "/tmp/test.xctestconfiguration"]),
            "detects XCTest environment"
        )
        try expect(
            !LaunchOverlayPolicy.detectSmokeOrTestEnvironment(arguments: ["NoBorders"], environment: [:]),
            "normal args/env do not trigger smoke bypass"
        )
        try expectEqual(LaunchOverlayPolicy.counterPercent(progress: -0.2), 0, "clamps negative counter")
        try expectEqual(LaunchOverlayPolicy.counterPercent(progress: 0.5), 50, "50% counter")
        try expectEqual(LaunchOverlayPolicy.counterPercent(progress: 1.5), 100, "clamps >100% counter")
    }

    try runTest("LaunchOverlayState lifecycle, dismiss, and completion transitions") {
        let reducedPolicy = LaunchOverlayPolicy(durationMs: 620, reduceMotion: true, isSmokeOrTestEnvironment: false)
        let skippedState = LaunchOverlayState(policy: reducedPolicy)
        try expectEqual(skippedState.phase, .completed, "reduced motion initializes directly as completed")
        try expect(!skippedState.isPresented, "reduced motion does not present overlay")
        try expect(!skippedState.blocksInteraction, "reduced motion never blocks interaction")
        try expect(skippedState.didSkip, "didSkip set on reduced motion")
        try expectEqual(skippedState.dismissReason, .reducedMotion, "dismissReason recorded as reducedMotion")
        try expectEqual(skippedState.progress, 1.0, "skipped progress starts at 1.0")

        let policy = LaunchOverlayPolicy(durationMs: 600, reduceMotion: false, isSmokeOrTestEnvironment: false)
        var state = LaunchOverlayState(policy: policy)
        try expectEqual(state.phase, .animating, "normal launch starts animating")
        try expect(state.isPresented, "animating overlay is presented")
        try expect(state.blocksInteraction, "animating overlay intercepts dismiss taps")
        try expect(!state.didSkip, "didSkip false")
        try expectEqual(state.progress, 0.0, "starts at 0.0")

        state.advance(toElapsedMs: 300, policy: policy)
        try expectEqual(state.phase, .animating, "midpoint stays animating")
        try expectEqual(state.progress, 0.5, "midpoint progress is 0.5")

        state.advance(toElapsedMs: 520, policy: policy)
        try expectEqual(state.phase, .dismissing, "late progress enters dismissing fade")
        try expect(state.isPresented, "still presented during fade-out")

        state.advance(toElapsedMs: 600, policy: policy)
        try expectEqual(state.phase, .completed, "reaching effectiveDurationMs completes")
        try expect(!state.isPresented, "completed overlay is removed")
        try expect(!state.blocksInteraction, "completed overlay does not block interaction")
        try expectEqual(state.dismissReason, .completed, "natural finish reason")
        try expectEqual(state.progress, 1.0, "final progress is 1.0")

        var clickDismissed = LaunchOverlayState(policy: policy)
        clickDismissed.advance(toElapsedMs: 150, policy: policy)
        clickDismissed.dismiss(reason: .userClick)
        try expectEqual(clickDismissed.phase, .completed, "click immediately completes")
        try expect(!clickDismissed.isPresented, "click removes overlay")
        try expectEqual(clickDismissed.dismissReason, .userClick, "click reason preserved")
        clickDismissed.dismiss(reason: .userKey)
        try expectEqual(clickDismissed.dismissReason, .userClick, "subsequent dismiss is idempotent")

        var keyDismissed = LaunchOverlayState(policy: policy)
        keyDismissed.dismiss(reason: .userKey)
        try expectEqual(keyDismissed.phase, .completed, "key immediately completes")
        try expectEqual(keyDismissed.dismissReason, .userKey, "key reason preserved")
    }
}

@main
enum MacOSSwiftTests {
    @MainActor
    static func main() {
        do {
            try testDeviceAccessPolicy()
            try testAppSettings()
            try testHubApiClientHelpers()
            try testMediaPlayerCore()
            try testLaunchOverlayPolicyAndState()
            print("ALL SWIFT TESTS PASSED (\(passedTests) suites)")
            Darwin.exit(0)
        } catch {
            let msg = "SWIFT TEST FAILED: \(error)\n"
            FileHandle.standardError.write(Data(msg.utf8))
            Darwin.exit(1)
        }
    }
}
