import Foundation
import CryptoKit
import Security

enum CryptoManager {
    private static let hkdfSalt = Data("noborders-salt-v1".utf8)
    private static let hkdfInfo = Data("noborders-e2ee-v1".utf8)
    private static let sessionV2Salt = Data("noborders-session-v2".utf8)
    private static let keychainService = "com.noborders.ios.identity"
    private static let p256SpkiPrefix = Data([
        0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2A, 0x86,
        0x48, 0xCE, 0x3D, 0x02, 0x01, 0x06, 0x08, 0x2A,
        0x86, 0x48, 0xCE, 0x3D, 0x03, 0x01, 0x07, 0x03,
        0x42, 0x00
    ])

    static func keychainGet(account: String) -> Data? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else { return nil }
        return data
    }

    @discardableResult
    static func keychainSet(account: String, data: Data) -> Bool {
        let baseQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(baseQuery as CFDictionary)
        var addQuery = baseQuery
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    static func keychainDelete(account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(query as CFDictionary)
    }

    static func loadOrCreatePrivateKey() -> P256.KeyAgreement.PrivateKey {
        let account = "noborders.ecdh.priv.x963"
        let defaults = UserDefaults.standard
        if let kcData = keychainGet(account: account),
           let loaded = try? P256.KeyAgreement.PrivateKey(x963Representation: kcData) {
            if defaults.object(forKey: account) != nil {
                defaults.removeObject(forKey: account)
            }
            return loaded
        }
        if let data = defaults.data(forKey: account),
           let loaded = try? P256.KeyAgreement.PrivateKey(x963Representation: data) {
            if keychainSet(account: account, data: data) {
                defaults.removeObject(forKey: account)
            }
            return loaded
        }
        let fresh = P256.KeyAgreement.PrivateKey()
        let rep = fresh.x963Representation
        keychainSet(account: account, data: rep)
        defaults.removeObject(forKey: account)
        return fresh
    }

    static func spkiBase64(for priv: P256.KeyAgreement.PrivateKey) -> String {
        let spki = p256SpkiPrefix + priv.publicKey.x963Representation
        return spki.base64EncodedString()
    }

    static func generateEphemeralKeyPair() -> (privateKey: P256.KeyAgreement.PrivateKey, spkiBase64: String) {
        let priv = P256.KeyAgreement.PrivateKey()
        return (priv, spkiBase64(for: priv))
    }

    static func parsePeerPublicKey(_ peerSpkiBase64: String) throws -> P256.KeyAgreement.PublicKey {
        guard let raw = Data(base64Encoded: peerSpkiBase64) else {
            throw NSError(domain: "NoBordersCrypto", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid SPKI base64"])
        }
        let x963: Data
        if raw.count == 91 && raw.starts(with: p256SpkiPrefix) {
            x963 = raw.subdata(in: p256SpkiPrefix.count..<raw.count)
        } else if raw.count == 65 && raw.first == 0x04 {
            x963 = raw
        } else {
            throw NSError(domain: "NoBordersCrypto", code: 2, userInfo: [NSLocalizedDescriptionKey: "Unsupported P-256 key format"])
        }
        return try P256.KeyAgreement.PublicKey(x963Representation: x963)
    }

    static func deriveSharedKey(privateKey: P256.KeyAgreement.PrivateKey, peerSpkiBase64: String) throws -> SymmetricKey {
        let peerPub = try parsePeerPublicKey(peerSpkiBase64)
        let secret = try privateKey.sharedSecretFromKeyAgreement(with: peerPub)
        return secret.hkdfDerivedSymmetricKey(
            using: SHA256.self,
            salt: hkdfSalt,
            sharedInfo: hkdfInfo,
            outputByteCount: 32
        )
    }

    static func deriveSessionKey(
        staticSharedKey: SymmetricKey,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey,
        peerEphemeralPublicB64: String,
        macId: String,
        peerId: String
    ) throws -> SymmetricKey {
        let peerEphPub = try parsePeerPublicKey(peerEphemeralPublicB64)
        let ephSecret = try ephemeralPrivateKey.sharedSecretFromKeyAgreement(with: peerEphPub)
        var ikmData = staticSharedKey.withUnsafeBytes { Data($0) }
        ephSecret.withUnsafeBytes { ikmData.append(contentsOf: $0) }
        let ikm = SymmetricKey(data: ikmData)
        let info = Data("noborders-e2ee-v2:\(macId):\(peerId)".utf8)
        return HKDF<SHA256>.deriveKey(
            inputKeyMaterial: ikm,
            salt: sessionV2Salt,
            info: info,
            outputByteCount: 32
        )
    }

    static func signPop(message: String, privateKey: P256.KeyAgreement.PrivateKey) throws -> String {
        let signingKey = try P256.Signing.PrivateKey(x963Representation: privateKey.x963Representation)
        let sig = try signingKey.signature(for: Data(message.utf8))
        return sig.derRepresentation.base64EncodedString()
    }

    static func signPop(message: String) throws -> String {
        try signPop(message: message, privateKey: loadOrCreatePrivateKey())
    }

    static func encryptEnvelope(key: SymmetricKey, payload: [String: Any]) throws -> [String: Any] {
        let raw = try JSONSerialization.data(withJSONObject: payload, options: [])
        let sealed = try AES.GCM.seal(raw, using: key)
        let ctAndTag = sealed.ciphertext + sealed.tag
        return [
            "e2ee": 1,
            "nonce": Data(sealed.nonce).base64EncodedString(),
            "ct": ctAndTag.base64EncodedString()
        ]
    }

    static func decryptEnvelope(key: SymmetricKey, envelope: [String: Any]) throws -> [String: Any] {
        guard !(envelope["e2ee"] is Bool),
              (envelope["e2ee"] as? Int) == 1,
              let nonceB64 = envelope["nonce"] as? String,
              let ctB64 = envelope["ct"] as? String,
              let nonceData = Data(base64Encoded: nonceB64),
              let ctAndTag = Data(base64Encoded: ctB64),
              ctAndTag.count >= 16 else {
            throw NSError(domain: "NoBordersCrypto", code: 3, userInfo: [NSLocalizedDescriptionKey: "Invalid E2EE envelope"])
        }
        let nonce = try AES.GCM.Nonce(data: nonceData)
        let ct = ctAndTag.prefix(ctAndTag.count - 16)
        let tag = ctAndTag.suffix(16)
        let box = try AES.GCM.SealedBox(nonce: nonce, ciphertext: ct, tag: tag)
        let plain = try AES.GCM.open(box, using: key)
        guard let obj = try JSONSerialization.jsonObject(with: plain) as? [String: Any] else {
            throw NSError(domain: "NoBordersCrypto", code: 4, userInfo: [NSLocalizedDescriptionKey: "Expected JSON dictionary"])
        }
        return obj
    }

    static func encryptEnvelopeV2(
        key: SymmetricKey,
        payload: [String: Any],
        direction: String,
        seq: Int
    ) throws -> [String: Any] {
        guard seq >= 1 else {
            throw NSError(domain: "NoBordersCrypto", code: 5, userInfo: [NSLocalizedDescriptionKey: "E2EE v2 sequence must be >= 1"])
        }
        let raw = try JSONSerialization.data(withJSONObject: payload, options: [])
        let aad = Data("noborders-rpc-v2:\(direction):\(seq)".utf8)
        let sealed = try AES.GCM.seal(raw, using: key, authenticating: aad)
        let ctAndTag = sealed.ciphertext + sealed.tag
        return [
            "e2ee": 2,
            "seq": seq,
            "nonce": Data(sealed.nonce).base64EncodedString(),
            "ct": ctAndTag.base64EncodedString()
        ]
    }

    static func decryptEnvelopeV2(
        key: SymmetricKey,
        envelope: [String: Any],
        direction: String,
        expectedMinSeq: Int = 1
    ) throws -> (payload: [String: Any], seq: Int) {
        guard !(envelope["e2ee"] is Bool),
              (envelope["e2ee"] as? Int) == 2,
              !(envelope["seq"] is Bool),
              let seq = envelope["seq"] as? Int,
              seq >= expectedMinSeq,
              let nonceB64 = envelope["nonce"] as? String,
              let ctB64 = envelope["ct"] as? String,
              let nonceData = Data(base64Encoded: nonceB64),
              let ctAndTag = Data(base64Encoded: ctB64),
              ctAndTag.count >= 16 else {
            throw NSError(domain: "NoBordersCrypto", code: 6, userInfo: [NSLocalizedDescriptionKey: "Invalid or replayed E2EE v2 envelope"])
        }
        let aad = Data("noborders-rpc-v2:\(direction):\(seq)".utf8)
        let nonce = try AES.GCM.Nonce(data: nonceData)
        let ct = ctAndTag.prefix(ctAndTag.count - 16)
        let tag = ctAndTag.suffix(16)
        let box = try AES.GCM.SealedBox(nonce: nonce, ciphertext: ct, tag: tag)
        let plain = try AES.GCM.open(box, using: key, authenticating: aad)
        guard let obj = try JSONSerialization.jsonObject(with: plain) as? [String: Any] else {
            throw NSError(domain: "NoBordersCrypto", code: 4, userInfo: [NSLocalizedDescriptionKey: "Expected JSON dictionary"])
        }
        return (obj, seq)
    }
}
