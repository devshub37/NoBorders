import Foundation
import CryptoKit
import Security

enum CryptoManager {
    private static let hkdfSalt = Data("noborders-salt-v1".utf8)
    private static let hkdfInfo = Data("noborders-e2ee-v1".utf8)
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

    static func keychainSet(account: String, data: Data) {
        let baseQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: keychainService,
            kSecAttrAccount as String: account
        ]
        SecItemDelete(baseQuery as CFDictionary)
        var addQuery = baseQuery
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(addQuery as CFDictionary, nil)
    }

    static func loadOrCreatePrivateKey() -> P256.KeyAgreement.PrivateKey {
        let account = "noborders.ecdh.priv.x963"
        if let kcData = keychainGet(account: account),
           let loaded = try? P256.KeyAgreement.PrivateKey(x963Representation: kcData) {
            return loaded
        }
        if let data = UserDefaults.standard.data(forKey: account),
           let loaded = try? P256.KeyAgreement.PrivateKey(x963Representation: data) {
            keychainSet(account: account, data: data)
            return loaded
        }
        let fresh = P256.KeyAgreement.PrivateKey()
        let rep = fresh.x963Representation
        keychainSet(account: account, data: rep)
        UserDefaults.standard.set(rep, forKey: account)
        return fresh
    }

    static func spkiBase64(for priv: P256.KeyAgreement.PrivateKey) -> String {
        let spki = p256SpkiPrefix + priv.publicKey.x963Representation
        return spki.base64EncodedString()
    }

    static func deriveSharedKey(privateKey: P256.KeyAgreement.PrivateKey, peerSpkiBase64: String) throws -> SymmetricKey {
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
        let peerPub = try P256.KeyAgreement.PublicKey(x963Representation: x963)
        let secret = try privateKey.sharedSecretFromKeyAgreement(with: peerPub)
        return secret.hkdfDerivedSymmetricKey(
            using: SHA256.self,
            salt: hkdfSalt,
            sharedInfo: hkdfInfo,
            outputByteCount: 32
        )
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
        guard let nonceB64 = envelope["nonce"] as? String,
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
}
