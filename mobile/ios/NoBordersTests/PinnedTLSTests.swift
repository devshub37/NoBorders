import CryptoKit
import Foundation
import Security
import XCTest
@testable import NoBorders

private final class DummyAuthChallengeSender: NSObject, URLAuthenticationChallengeSender {
    func use(_ credential: URLCredential, for challenge: URLAuthenticationChallenge) {}
    func continueWithoutCredential(for challenge: URLAuthenticationChallenge) {}
    func cancel(_ challenge: URLAuthenticationChallenge) {}
}

private final class MockTLSProtectionSpace: URLProtectionSpace, @unchecked Sendable {
    private let mockTrust: SecTrust?
    private let mockMethod: String

    init(method: String, trust: SecTrust?) {
        self.mockMethod = method
        self.mockTrust = trust
        super.init(
            host: "127.0.0.1",
            port: 8766,
            protocol: "https",
            realm: nil,
            authenticationMethod: method
        )
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override var authenticationMethod: String { mockMethod }
    override var serverTrust: SecTrust? { mockTrust }
}

private final class MockTLSChallenge: URLAuthenticationChallenge, @unchecked Sendable {
    init(space: URLProtectionSpace) {
        super.init(
            protectionSpace: space,
            proposedCredential: nil,
            previousFailureCount: 0,
            failureResponse: nil,
            error: nil,
            sender: DummyAuthChallengeSender()
        )
    }

    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }
}

final class PinnedTLSTests: XCTestCase {
    private static let testCertDerB64 = "MIIBHjCBxaADAgECAgEBMAoGCCqGSM49BAMCMBkxFzAVBgNVBAMMDm5vYm9yZGVycy50ZXN0MB4XDTI2MTIyMzA3MDUxM1oXDTM2MTIyMTA3MDUxM1owGTEXMBUGA1UEAwwObm9ib3JkZXJzLnRlc3QwWTATBgcqhkjOPQIBBggqhkjOPQMBBwNCAASy7L2N6UVf8G3AERv1fmp4+v/DjBZV974w4yMuc+8aMZaTuYaNClnkS0jISyhWOUFikkrnxunMcmc9Bc4a/pwgMAoGCCqGSM49BAMCA0gAMEUCIQDGz3AEUU5D2mCwzP7Sm1d38Yf2JS4wxJxIBjhv1U0QhgIga0sgSbtMSnMZS/i1cA3GxXxMJzJv+MH2mzyjCQjML4M="
    private static let testCertSha256 = "d3b4e65d079e2718c78f9721f3349a9592d3117104e46895f88ed725a70ddf53"

    private func makeTestTrust() throws -> SecTrust {
        let der = try XCTUnwrap(Data(base64Encoded: Self.testCertDerB64))
        let cert = try XCTUnwrap(SecCertificateCreateWithData(nil, der as CFData))
        var trust: SecTrust?
        let status = SecTrustCreateWithCertificates(cert, SecPolicyCreateBasicX509(), &trust)
        XCTAssertEqual(status, errSecSuccess)
        return try XCTUnwrap(trust)
    }

    func testNormalizeSha256() {
        XCTAssertEqual(
            PinnedTLSDelegate.normalizeSha256("  AA:BB:cc:01\n"),
            "aabbcc01"
        )
        XCTAssertEqual(PinnedTLSDelegate.normalizeSha256(nil), "")
        XCTAssertEqual(PinnedTLSDelegate.normalizeSha256(""), "")
    }

    func testDelegateNormalizesExpectedFingerprint() {
        let del = PinnedTLSDelegate(expectedSha256Hex: "D3:B4:E6:5D:07:9E:27:18")
        XCTAssertEqual(del.expectedSha256Hex, "d3b4e65d079e2718")
    }

    func testVerifyServerTrustMatchesAndRejects() throws {
        let trust = try makeTestTrust()
        let space = MockTLSProtectionSpace(method: NSURLAuthenticationMethodServerTrust, trust: trust)
        let challenge = MockTLSChallenge(space: space)

        let upperColonPin = stride(from: 0, to: Self.testCertSha256.count, by: 2).map { offset -> String in
            let start = Self.testCertSha256.index(Self.testCertSha256.startIndex, offsetBy: offset)
            let end = Self.testCertSha256.index(start, offsetBy: 2)
            return Self.testCertSha256[start..<end].uppercased()
        }.joined(separator: ":")

        let exp = expectation(description: "verifyServerTrust off main thread")
        var results: (
            match: (URLSession.AuthChallengeDisposition, URLCredential?),
            mismatch: (URLSession.AuthChallengeDisposition, URLCredential?),
            empty: (URLSession.AuthChallengeDisposition, URLCredential?)
        )?

        DispatchQueue.global(qos: .userInitiated).async {
            let match = PinnedTLSDelegate.verifyServerTrust(challenge, expectedSha256Hex: upperColonPin)
            let mismatch = PinnedTLSDelegate.verifyServerTrust(
                challenge,
                expectedSha256Hex: String(repeating: "0", count: 64)
            )
            let empty = PinnedTLSDelegate.verifyServerTrust(challenge, expectedSha256Hex: "")
            results = (match, mismatch, empty)
            exp.fulfill()
        }

        wait(for: [exp], timeout: 5.0)
        let unwrapped = try XCTUnwrap(results)
        XCTAssertEqual(unwrapped.match.0, .useCredential)
        XCTAssertNotNil(unwrapped.match.1)
        XCTAssertEqual(unwrapped.mismatch.0, .cancelAuthenticationChallenge)
        XCTAssertNil(unwrapped.mismatch.1)
        XCTAssertEqual(unwrapped.empty.0, .cancelAuthenticationChallenge)
        XCTAssertNil(unwrapped.empty.1)
    }

    func testNonServerTrustChallengeUsesDefaultHandling() {
        let space = MockTLSProtectionSpace(method: NSURLAuthenticationMethodHTTPBasic, trust: nil)
        let challenge = MockTLSChallenge(space: space)
        let (disp, cred) = PinnedTLSDelegate.verifyServerTrust(challenge, expectedSha256Hex: Self.testCertSha256)
        XCTAssertEqual(disp, .performDefaultHandling)
        XCTAssertNil(cred)
    }

    func testRewriteToCustomScheme() throws {
        let httpsUrl = try XCTUnwrap(URL(string: "https://192.168.1.42:8766/api/mac/fs/download?path=home%2Fvideo.mp4&media_token=m1.abc"))
        let rewritten = try XCTUnwrap(PinnedTLSAssetLoader.rewriteToCustomScheme(httpsUrl))
        XCTAssertEqual(rewritten.scheme, PinnedTLSAssetLoader.customScheme)
        XCTAssertEqual(rewritten.host, "192.168.1.42")
        XCTAssertEqual(rewritten.port, 8766)
        XCTAssertTrue(rewritten.absoluteString.contains("media_token=m1.abc"))

        let httpUrl = try XCTUnwrap(URL(string: "http://192.168.1.42:8765/api/mac/fs/download"))
        XCTAssertNil(PinnedTLSAssetLoader.rewriteToCustomScheme(httpUrl))
    }
}
