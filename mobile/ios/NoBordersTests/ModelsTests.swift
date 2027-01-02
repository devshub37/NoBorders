import Foundation
import XCTest
@testable import NoBorders

final class ModelsTests: XCTestCase {
    func testCanonicalAccessPolicyParsesNestedAndDefaultsToReadOnly() {
        let empty = CanonicalAccessPolicy.parse(from: nil)
        XCTAssertTrue(empty.readonly)
        XCTAssertNil(empty.allowedRoots)
        XCTAssertNil(empty.allowedPaths)
        XCTAssertEqual(empty.deniedPaths, [])

        let nestedPayload: [String: Any] = [
            "readonly": true,
            "access_policy": [
                "readonly": false,
                "allowed_roots": ["home", "desktop"],
                "allowed_paths": NSNull(),
                "denied_paths": ["home/.ssh"]
            ]
        ]
        let parsed = CanonicalAccessPolicy.parse(from: nestedPayload)
        XCTAssertFalse(parsed.readonly)
        XCTAssertEqual(parsed.allowedRoots, ["home", "desktop"])
        XCTAssertNil(parsed.allowedPaths)
        XCTAssertEqual(parsed.deniedPaths, ["home/.ssh"])

        let requestDict = parsed.toCanonicalRequestPayload()
        XCTAssertEqual(requestDict["readonly"] as? Bool, false)
        XCTAssertNotNil(requestDict["access_policy"] as? [String: Any])
    }

    func testSavedHostCodableRoundtrip() throws {
        let host = SavedHost(
            macId: "mac-abc",
            macName: "Studio Mac",
            authToken: "secret-tok",
            sharedKeyData: Data([1, 2, 3, 4]),
            tlsCertSha256: "abcdef01",
            lanUrls: ["https://192.168.1.10:8766"],
            relayUrl: "https://relay.example.com",
            readonly: false
        )
        XCTAssertEqual(host.id, "mac-abc")
        let encoded = try JSONEncoder().encode(host)
        let decoded = try JSONDecoder().decode(SavedHost.self, from: encoded)
        XCTAssertEqual(decoded, host)
    }

    func testClipboardEntryItemImageDetection() {
        let textOnly = ClipboardEntryItem(id: "1", text: "hello", kind: "text", imageB64: nil)
        XCTAssertFalse(textOnly.isImage)
        XCTAssertNil(textOnly.imageData)

        let b64 = Data([0x89, 0x50, 0x4E, 0x47]).base64EncodedString()
        let imgItem = ClipboardEntryItem(id: "2", text: "[Image]", kind: "image", imageB64: b64)
        XCTAssertTrue(imgItem.isImage)
        XCTAssertEqual(imgItem.imageData, Data([0x89, 0x50, 0x4E, 0x47]))
    }

    func testParseQrPayloadLanRelayAndFpParam() throws {
        let lanTarget = try PairingClient.parseQrPayload(
            "https://192.168.1.50:8766/?pair_token=pt123&fp=DEADBEEF"
        )
        XCTAssertEqual(lanTarget.pairToken, "pt123")
        XCTAssertEqual(lanTarget.macUrls, ["https://192.168.1.50:8766"])
        XCTAssertEqual(lanTarget.initialTlsSha256, "DEADBEEF")
        XCTAssertNil(lanTarget.relayUrl)

        let relayTarget = try PairingClient.parseQrPayload(
            "https://relay.noborders.app/r/mac42?pair_token=pt999&pin=654321&tls_cert_sha256=CAFEBABE"
        )
        XCTAssertEqual(relayTarget.relayUrl, "https://relay.noborders.app")
        XCTAssertEqual(relayTarget.macId, "mac42")
        XCTAssertEqual(relayTarget.pairToken, "pt999")
        XCTAssertEqual(relayTarget.pin, "654321")
        XCTAssertEqual(relayTarget.initialTlsSha256, "CAFEBABE")

        let jsonTarget = try PairingClient.parseQrPayload(
            #"{"mac_id":"m1","pin":"112233","lan_urls":["https://10.0.0.2:8766"],"fp":"010203"}"#
        )
        XCTAssertEqual(jsonTarget.macId, "m1")
        XCTAssertEqual(jsonTarget.pin, "112233")
        XCTAssertEqual(jsonTarget.initialTlsSha256, "010203")

        XCTAssertThrowsError(try PairingClient.parseQrPayload("   "))
    }

    func testMergeDuplicateHostsByMacIdAndTlsSha() {
        let h1 = SavedHost(
            macId: "m1",
            macName: "Mac",
            authToken: "t1",
            sharedKeyData: Data([9]),
            tlsCertSha256: "AA:BB:CC",
            lanUrls: ["http://192.168.1.2:8765"],
            relayUrl: "https://r.example",
            readonly: true
        )
        let h2 = SavedHost(
            macId: "m1",
            macName: "Mac Studio",
            authToken: "t2",
            sharedKeyData: nil,
            tlsCertSha256: "aabbcc",
            lanUrls: ["https://192.168.1.2:8766"],
            relayUrl: "",
            readonly: false
        )
        let merged = PairingClient.mergeDuplicateHosts([h1, h2])
        XCTAssertEqual(merged.count, 1)
        XCTAssertEqual(merged[0].macName, "Mac Studio")
        XCTAssertEqual(merged[0].sharedKeyData, Data([9]))
        XCTAssertEqual(merged[0].relayUrl, "https://r.example")
        XCTAssertEqual(merged[0].lanUrls, ["https://192.168.1.2:8766", "http://192.168.1.2:8765"])
    }

    func testMediaCoreAndSubtitleParsing() {
        XCTAssertTrue(NBiOSMediaCore.isMediaFile("movie.mkv"))
        XCTAssertTrue(NBiOSMediaCore.isAudioFile("track.flac"))
        XCTAssertFalse(NBiOSMediaCore.isMediaFile("notes.txt"))
        XCTAssertEqual(NBiOSMediaCore.millisToString(3_661_000), "1:01:01")
        XCTAssertTrue(NBiOSMediaCore.shouldResume(savedMs: 12_000, durationMs: 60_000))
        XCTAssertFalse(NBiOSMediaCore.shouldResume(savedMs: 2_000, durationMs: 60_000))
        XCTAssertEqual(NBiOSMediaCore.parseJumpToTimeMs(hours: "0", minutes: "2", seconds: "30"), 150_000)

        let srt = """
        1
        00:00:01,000 --> 00:00:03,500
        <i>Hello</i> World

        2
        00:00:05,000 --> 00:00:07,000
        Second line
        """
        let cues = NBiOSMediaCore.parseSubtitles(srt)
        XCTAssertEqual(cues.count, 2)
        XCTAssertEqual(cues[0].text, "Hello World")
        XCTAssertEqual(NBiOSMediaCore.activeCue(in: cues, atMs: 2_000, delayUs: 0)?.text, "Hello World")
        XCTAssertNil(NBiOSMediaCore.activeCue(in: cues, atMs: 4_000, delayUs: 0))
    }

    func testStreamTransferUrlsNeverEmbedRawBearerToken() throws {
        let dlUrl = try XCTUnwrap(
            StreamTransfer.lanFileDownloadURL(
                lanHttpBase: "https://192.168.1.5:8766",
                vpath: "home/clip.mp4",
                download: false
            )
        )
        XCTAssertFalse(dlUrl.absoluteString.contains("token="))

        let mediaUrl = try XCTUnwrap(
            StreamTransfer.lanMediaStreamURL(
                lanHttpBase: "https://192.168.1.5:8766",
                vpath: "home/clip.mp4",
                mediaToken: "m1.abc.def",
                download: false
            )
        )
        XCTAssertTrue(mediaUrl.absoluteString.contains("media_token=m1.abc.def"))
        XCTAssertFalse(mediaUrl.absoluteString.contains("&token="))
        XCTAssertFalse(mediaUrl.absoluteString.contains("?token="))
    }

    func testHubDiagnosticsRedactorMasksSensitiveKeysRecursively() throws {
        let input: [String: Any] = [
            "mac_name": "Studio Mac",
            "transport_mode": "lan",
            "auth_token": "tok-123",
            "pin": "654321",
            "nested": [
                "shared_key_b64": "YWJj",
                "client_secret": "s3cr3t",
                "ecdh_priv": "priv-key",
                "port": 8766
            ],
            "peers": [
                ["peer_id": "p1", "access_token": "secret-tok", "readonly": true]
            ]
        ]

        let redacted = try XCTUnwrap(HubDiagnosticsRedactor.redact(input) as? [String: Any])
        XCTAssertEqual(redacted["mac_name"] as? String, "Studio Mac")
        XCTAssertEqual(redacted["transport_mode"] as? String, "lan")
        XCTAssertEqual(redacted["auth_token"] as? String, "<redacted>")
        XCTAssertEqual(redacted["pin"] as? String, "<redacted>")

        let nested = try XCTUnwrap(redacted["nested"] as? [String: Any])
        XCTAssertEqual(nested["shared_key_b64"] as? String, "<redacted>")
        XCTAssertEqual(nested["client_secret"] as? String, "<redacted>")
        XCTAssertEqual(nested["ecdh_priv"] as? String, "<redacted>")
        XCTAssertEqual(nested["port"] as? Int, 8766)

        let peers = try XCTUnwrap(redacted["peers"] as? [[String: Any]])
        XCTAssertEqual(peers.first?["peer_id"] as? String, "p1")
        XCTAssertEqual(peers.first?["access_token"] as? String, "<redacted>")
        XCTAssertEqual(peers.first?["readonly"] as? Bool, true)
    }

    func testReconcileActiveMacIdAfterDuplicateMerge() {
        let oldHost = SavedHost(
            macId: "old-id",
            macName: "Mac",
            authToken: "tok-a",
            sharedKeyData: Data([1]),
            tlsCertSha256: "AA:BB:CC",
            lanUrls: ["http://10.0.0.2:8765"],
            relayUrl: "",
            readonly: true
        )
        let newHost = SavedHost(
            macId: "new-id",
            macName: "Mac Studio",
            authToken: "tok-b",
            sharedKeyData: Data([2]),
            tlsCertSha256: "aabbcc",
            lanUrls: ["https://10.0.0.2:8766"],
            relayUrl: "",
            readonly: false
        )
        let merged = PairingClient.mergeDuplicateHosts([oldHost, newHost])
        XCTAssertEqual(merged.count, 1)
        XCTAssertEqual(merged[0].macId, "new-id")
        XCTAssertTrue(merged[0].readonly)

        let reconciled = PairingClient.reconcileActiveMacId(
            currentActiveId: "old-id",
            previousHosts: [oldHost, newHost],
            mergedHosts: merged
        )
        XCTAssertEqual(reconciled, "new-id")

        let legacyFallback = PairingClient.reconcileActiveMacId(
            currentActiveId: "gone-id",
            previousHosts: [],
            mergedHosts: merged,
            fallbackTlsSha256: "AA:BB:CC"
        )
        XCTAssertEqual(legacyFallback, "new-id")
        XCTAssertNil(PairingClient.reconcileActiveMacId(currentActiveId: "x", previousHosts: [], mergedHosts: []))
    }

    func testDeterministicSha256ResumeKey() throws {
        let url1 = try XCTUnwrap(URL(string: "https://192.168.1.5:8766/api/mac/fs/download?path=movies%2Fa.mp4&media_token=tok1"))
        let url2 = try XCTUnwrap(URL(string: "https://192.168.1.5:8766/api/mac/fs/download?path=movies%2Fa.mp4&media_token=tok2"))
        let e1 = NBiOSMediaEntry(url: url1, title: "a.mp4", fileExtension: "mp4", isAudio: false, tlsCertSha256: "aa", vpath: "movies/a.mp4")
        let e2 = NBiOSMediaEntry(url: url2, title: "a.mp4", fileExtension: "mp4", isAudio: false, tlsCertSha256: "aa", vpath: "movies/a.mp4")
        let e3 = NBiOSMediaEntry(url: url2, title: "b.mp4", fileExtension: "mp4", isAudio: false, tlsCertSha256: "aa", vpath: "movies/b.mp4")

        let k1 = NBiOSMediaCore.resumeKey(for: e1)
        let k2 = NBiOSMediaCore.resumeKey(for: e2)
        let k3 = NBiOSMediaCore.resumeKey(for: e3)

        XCTAssertEqual(k1, k2)
        XCTAssertNotEqual(k1, k3)
        XCTAssertTrue(k1.hasPrefix("nb.ios.resume."))
        XCTAssertEqual(k1.count, "nb.ios.resume.".count + 64)
    }

    func testExternalURLValidatorAndRemoteFileEntryAndLimits() {
        XCTAssertNotNil(ExternalURLValidator.safeHttpsURL(from: "https://github.com/devshub37/NoBorders/releases"))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: "http://example.com/notes"))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: "javascript:alert(1)"))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: "file:///etc/passwd"))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: "https://"))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: "   "))
        XCTAssertNil(ExternalURLValidator.safeHttpsURL(from: nil))

        XCTAssertEqual(NoBordersLimits.maxClipboardTextChars, 2_000_000)
        XCTAssertEqual(NoBordersLimits.maxClipboardImageBytes, 1_500_000)
        XCTAssertEqual(NoBordersLimits.maxReadTextBytes, 5 * 1024 * 1024)

        let entry = RemoteFileEntry(dict: [
            "name": "photo.png",
            "path": "home/photo.png",
            "is_dir": false,
            "size": 4096,
            "mime": "image/png",
            "has_thumb": true,
            "editable": false,
            "readonly": true,
            "is_root": false
        ])
        XCTAssertEqual(entry?.id, "home/photo.png")
        XCTAssertEqual(entry?.size, 4096)
        XCTAssertEqual(entry?.hasThumb, true)
        XCTAssertNil(RemoteFileEntry(dict: [:]))
    }

    func testResolvedTlsShaForAuthMetadataIgnoresRelayAndDoesNotOverwriteExistingPin() {
        XCTAssertNil(
            PairingClient.resolvedTlsShaForAuthMetadata(
                existing: nil,
                incoming: "AA:BB:CC",
                transportMode: "relay"
            )
        )
        XCTAssertNil(
            PairingClient.resolvedTlsShaForAuthMetadata(
                existing: "aa:bb:cc",
                incoming: "dd:ee:ff",
                transportMode: "lan"
            )
        )
        XCTAssertEqual(
            PairingClient.resolvedTlsShaForAuthMetadata(
                existing: nil,
                incoming: "AA:BB:CC",
                transportMode: "lan"
            ),
            "aabbcc"
        )
        XCTAssertNil(
            PairingClient.resolvedTlsShaForAuthMetadata(
                existing: "   ",
                incoming: "   ",
                transportMode: "lan"
            )
        )
    }

    func testUploadViaRpcResumableRejectsShortReadBeforeMove() async throws {
        var calledMethods: [String] = []
        do {
            try await StreamTransfer.uploadViaRpcResumable(
                totalSize: 100,
                destDirVpath: "home/docs",
                fileName: "sample.bin",
                callMac: { method, _ in
                    calledMethods.append(method)
                    if method == "fs.stat" {
                        throw NSError(domain: "NoBorders", code: 404, userInfo: nil)
                    }
                    return [:]
                },
                readChunk: { offset, _ in
                    offset == 0 ? Data([1, 2, 3]) : Data()
                }
            )
            XCTFail("Expected short read to throw before fs.move")
        } catch {
            XCTAssertFalse(calledMethods.contains("fs.move"))
            XCTAssertTrue(calledMethods.contains("fs.write_chunk"))
        }

        var okMethods: [String] = []
        try await StreamTransfer.uploadViaRpcResumable(
            totalSize: 4,
            destDirVpath: "home/docs",
            fileName: "ok.bin",
            callMac: { method, _ in
                okMethods.append(method)
                if method == "fs.stat" {
                    throw NSError(domain: "NoBorders", code: 404, userInfo: nil)
                }
                return [:]
            },
            readChunk: { offset, len in
                let payload = Data([10, 20, 30, 40])
                let start = Int(offset)
                let end = min(start + len, payload.count)
                return payload.subdata(in: start..<end)
            }
        )
        XCTAssertEqual(okMethods.last, "fs.move")
    }
}
