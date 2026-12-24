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
}
