import CryptoKit
import XCTest
@testable import NoBorders

final class CryptoManagerTests: XCTestCase {
    func testSpkiBase64Format() throws {
        let priv = P256.KeyAgreement.PrivateKey()
        let spkiB64 = CryptoManager.spkiBase64(for: priv)
        let spkiData = try XCTUnwrap(Data(base64Encoded: spkiB64))
        XCTAssertEqual(spkiData.count, 91)
        XCTAssertEqual(spkiData.suffix(65), priv.publicKey.x963Representation)
    }

    func testStaticEcdhSharedKeySymmetryAndRawFormat() throws {
        let alice = P256.KeyAgreement.PrivateKey()
        let bob = P256.KeyAgreement.PrivateKey()

        let aliceSpki = CryptoManager.spkiBase64(for: alice)
        let bobRawB64 = bob.publicKey.x963Representation.base64EncodedString()

        let keyA = try CryptoManager.deriveSharedKey(privateKey: alice, peerSpkiBase64: bobRawB64)
        let keyB = try CryptoManager.deriveSharedKey(privateKey: bob, peerSpkiBase64: aliceSpki)

        XCTAssertEqual(
            keyA.withUnsafeBytes { Data($0) },
            keyB.withUnsafeBytes { Data($0) }
        )

        XCTAssertThrowsError(try CryptoManager.deriveSharedKey(privateKey: alice, peerSpkiBase64: "not-valid-base64!"))
        XCTAssertThrowsError(try CryptoManager.deriveSharedKey(privateKey: alice, peerSpkiBase64: Data([1, 2, 3]).base64EncodedString()))
    }

    func testE2eeV1EnvelopeRoundtripAndTamper() throws {
        let alice = P256.KeyAgreement.PrivateKey()
        let bob = P256.KeyAgreement.PrivateKey()
        let key = try CryptoManager.deriveSharedKey(
            privateKey: alice,
            peerSpkiBase64: CryptoManager.spkiBase64(for: bob)
        )

        let payload: [String: Any] = ["type": "req", "id": "r1", "method": "fs.list", "params": ["path": "home"]]
        let env = try CryptoManager.encryptEnvelope(key: key, payload: payload)
        XCTAssertEqual(env["e2ee"] as? Int, 1)

        let decrypted = try CryptoManager.decryptEnvelope(key: key, envelope: env)
        XCTAssertEqual(decrypted["type"] as? String, "req")
        XCTAssertEqual(decrypted["method"] as? String, "fs.list")

        var tampered = env
        let origCt = try XCTUnwrap(Data(base64Encoded: try XCTUnwrap(env["ct"] as? String)))
        var modCt = origCt
        modCt[0] ^= 0xFF
        tampered["ct"] = modCt.base64EncodedString()
        XCTAssertThrowsError(try CryptoManager.decryptEnvelope(key: key, envelope: tampered))

        XCTAssertThrowsError(try CryptoManager.decryptEnvelope(key: key, envelope: ["type": "req"]))
        var wrongVer = env
        wrongVer["e2ee"] = 2
        XCTAssertThrowsError(try CryptoManager.decryptEnvelope(key: key, envelope: wrongVer))
    }

    func testDeriveSessionKeySymmetryAndDomainSeparation() throws {
        let staticAlice = P256.KeyAgreement.PrivateKey()
        let staticBob = P256.KeyAgreement.PrivateKey()
        let staticKey = try CryptoManager.deriveSharedKey(
            privateKey: staticAlice,
            peerSpkiBase64: CryptoManager.spkiBase64(for: staticBob)
        )

        let ephPhone = CryptoManager.generateEphemeralKeyPair()
        let ephHub = CryptoManager.generateEphemeralKeyPair()

        let phoneSession = try CryptoManager.deriveSessionKey(
            staticSharedKey: staticKey,
            ephemeralPrivateKey: ephPhone.privateKey,
            peerEphemeralPublicB64: ephHub.spkiBase64,
            macId: "mac-123",
            peerId: "peer-456"
        )
        let hubSession = try CryptoManager.deriveSessionKey(
            staticSharedKey: staticKey,
            ephemeralPrivateKey: ephHub.privateKey,
            peerEphemeralPublicB64: ephPhone.spkiBase64,
            macId: "mac-123",
            peerId: "peer-456"
        )

        XCTAssertEqual(
            phoneSession.withUnsafeBytes { Data($0) },
            hubSession.withUnsafeBytes { Data($0) }
        )

        let otherMacSession = try CryptoManager.deriveSessionKey(
            staticSharedKey: staticKey,
            ephemeralPrivateKey: ephPhone.privateKey,
            peerEphemeralPublicB64: ephHub.spkiBase64,
            macId: "mac-999",
            peerId: "peer-456"
        )
        XCTAssertNotEqual(
            phoneSession.withUnsafeBytes { Data($0) },
            otherMacSession.withUnsafeBytes { Data($0) }
        )
    }

    func testE2eeV2EnvelopeAadAndReplayRejection() throws {
        let key = SymmetricKey(size: .bits256)
        let payload: [String: Any] = ["type": "notify", "method": "clipboard.changed", "params": ["text": "hello"]]

        let env = try CryptoManager.encryptEnvelopeV2(key: key, payload: payload, direction: "p2h", seq: 1)
        XCTAssertEqual(env["e2ee"] as? Int, 2)
        XCTAssertEqual(env["seq"] as? Int, 1)

        let opened = try CryptoManager.decryptEnvelopeV2(key: key, envelope: env, direction: "p2h", expectedMinSeq: 1)
        XCTAssertEqual(opened.seq, 1)
        XCTAssertEqual(opened.payload["method"] as? String, "clipboard.changed")

        // Wrong direction AAD must fail
        XCTAssertThrowsError(
            try CryptoManager.decryptEnvelopeV2(key: key, envelope: env, direction: "h2p", expectedMinSeq: 1)
        )

        // Replayed / lower seq must fail
        XCTAssertThrowsError(
            try CryptoManager.decryptEnvelopeV2(key: key, envelope: env, direction: "p2h", expectedMinSeq: 2)
        )

        // Tampered seq must fail AAD verification
        var tamperedSeq = env
        tamperedSeq["seq"] = 2
        XCTAssertThrowsError(
            try CryptoManager.decryptEnvelopeV2(key: key, envelope: tamperedSeq, direction: "p2h", expectedMinSeq: 1)
        )

        // Plaintext and boolean traps must fail
        XCTAssertThrowsError(
            try CryptoManager.decryptEnvelopeV2(key: key, envelope: ["type": "req"], direction: "p2h", expectedMinSeq: 1)
        )
        var boolSeq = env
        boolSeq["seq"] = true
        XCTAssertThrowsError(
            try CryptoManager.decryptEnvelopeV2(key: key, envelope: boolSeq, direction: "p2h", expectedMinSeq: 1)
        )
    }

    func testSignPopProducesVerifiableDerSignature() throws {
        let priv = P256.KeyAgreement.PrivateKey()
        let msg = "noborders-pair-pop-v1:123456:\(CryptoManager.spkiBase64(for: priv)):1700000000"
        let sigB64 = try CryptoManager.signPop(message: msg, privateKey: priv)
        let sigData = try XCTUnwrap(Data(base64Encoded: sigB64))
        let signature = try P256.Signing.ECDSASignature(derRepresentation: sigData)
        let pub = try P256.Signing.PublicKey(x963Representation: priv.publicKey.x963Representation)

        XCTAssertTrue(pub.isValidSignature(signature, for: Data(msg.utf8)))
        XCTAssertFalse(pub.isValidSignature(signature, for: Data((msg + "x").utf8)))
    }
}
