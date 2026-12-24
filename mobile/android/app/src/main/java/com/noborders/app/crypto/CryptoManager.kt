package com.noborders.app.crypto

import android.content.Context
import org.json.JSONObject
import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.PrivateKey
import java.security.PublicKey
import java.security.SecureRandom
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.security.spec.PKCS8EncodedKeySpec
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyAgreement
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

object CryptoManager {
    private val HKDF_SALT = "noborders-salt-v1".toByteArray(Charsets.UTF_8)
    private val HKDF_INFO = "noborders-e2ee-v1".toByteArray(Charsets.UTF_8)
    private val HKDF_SESSION_V2_SALT = "noborders-session-v2".toByteArray(Charsets.UTF_8)
    private val P256_SPKI_PREFIX = byteArrayOf(
        0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86.toByte(), 0x48, 0xce.toByte(), 0x3d, 0x02, 0x01,
        0x06, 0x08, 0x2a, 0x86.toByte(), 0x48, 0xce.toByte(), 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00
    )
    private val rng = SecureRandom()

    private fun b64Encode(bytes: ByteArray): String =
        Base64.getEncoder().encodeToString(bytes)

    private fun b64Decode(encoded: String): ByteArray =
        Base64.getMimeDecoder().decode(encoded.trim())

    fun loadOrCreateKeyPair(context: Context): KeyPair {
        val prefs = context.getSharedPreferences("noborders_identity", Context.MODE_PRIVATE)
        val privB64 = prefs.getString("ecdh_priv", null)
        val pubB64 = prefs.getString("ecdh_pub", null)
        val kf = KeyFactory.getInstance("EC")
        if (privB64 != null && pubB64 != null) {
            val priv = kf.generatePrivate(PKCS8EncodedKeySpec(b64Decode(privB64)))
            val pub = kf.generatePublic(X509EncodedKeySpec(b64Decode(pubB64)))
            return KeyPair(pub, priv)
        }
        val kp = generateEphemeralKeyPair()
        prefs.edit()
            .putString("ecdh_priv", b64Encode(kp.private.encoded))
            .putString("ecdh_pub", b64Encode(kp.public.encoded))
            .apply()
        return kp
    }

    fun generateEphemeralKeyPair(): KeyPair {
        val kpg = KeyPairGenerator.getInstance("EC")
        kpg.initialize(ECGenParameterSpec("secp256r1"))
        return kpg.generateKeyPair()
    }

    fun spkiBase64(keyPair: KeyPair): String = b64Encode(keyPair.public.encoded)

    fun decodePeerPublicKey(peerPubB64: String): PublicKey {
        var raw = b64Decode(peerPubB64)
        if (raw.size == 65 && raw[0] == 0x04.toByte()) {
            raw = P256_SPKI_PREFIX + raw
        }
        return KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(raw))
    }

    private fun hkdfSha256SingleBlock(ikm: ByteArray, salt: ByteArray, info: ByteArray): ByteArray {
        val extractMac = Mac.getInstance("HmacSHA256")
        extractMac.init(SecretKeySpec(salt, "HmacSHA256"))
        val prk = extractMac.doFinal(ikm)

        val expandMac = Mac.getInstance("HmacSHA256")
        expandMac.init(SecretKeySpec(prk, "HmacSHA256"))
        expandMac.update(info)
        expandMac.update(0x01.toByte())
        return expandMac.doFinal()
    }

    private fun ecdhSecret(privateKey: PrivateKey, peerPubB64: String): ByteArray {
        val peerPub = decodePeerPublicKey(peerPubB64)
        val ka = KeyAgreement.getInstance("ECDH")
        ka.init(privateKey)
        ka.doPhase(peerPub, true)
        return ka.generateSecret()
    }

    fun deriveSharedKey(privateKey: PrivateKey, peerSpkiBase64: String): ByteArray {
        val sharedSecret = ecdhSecret(privateKey, peerSpkiBase64)
        return hkdfSha256SingleBlock(sharedSecret, HKDF_SALT, HKDF_INFO)
    }

    fun deriveSessionKey(
        staticSharedKey: ByteArray,
        ephPrivateKey: PrivateKey,
        peerEphPublicB64: String,
        macId: String,
        peerId: String
    ): ByteArray {
        require(staticSharedKey.size == 32) { "Static shared key must be 32 bytes" }
        val ephSecret = ecdhSecret(ephPrivateKey, peerEphPublicB64)
        val ikm = ByteArray(staticSharedKey.size + ephSecret.size)
        System.arraycopy(staticSharedKey, 0, ikm, 0, staticSharedKey.size)
        System.arraycopy(ephSecret, 0, ikm, staticSharedKey.size, ephSecret.size)
        val info = "noborders-e2ee-v2:$macId:$peerId".toByteArray(Charsets.UTF_8)
        return hkdfSha256SingleBlock(ikm, HKDF_SESSION_V2_SALT, info)
    }

    fun buildRpcV2Aad(dir: String, seq: Long): ByteArray =
        "noborders-rpc-v2:$dir:$seq".toByteArray(Charsets.UTF_8)

    fun encryptWithAad(
        key: ByteArray,
        plaintext: ByteArray,
        aad: ByteArray = ByteArray(0)
    ): Pair<ByteArray, ByteArray> {
        val nonce = ByteArray(12).also { rng.nextBytes(it) }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
        if (aad.isNotEmpty()) {
            cipher.updateAAD(aad)
        }
        val ct = cipher.doFinal(plaintext)
        return nonce to ct
    }

    fun decryptWithAad(
        key: ByteArray,
        nonce: ByteArray,
        ct: ByteArray,
        aad: ByteArray = ByteArray(0)
    ): ByteArray {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
        if (aad.isNotEmpty()) {
            cipher.updateAAD(aad)
        }
        return cipher.doFinal(ct)
    }

    fun encryptEnvelope(
        key: ByteArray,
        payload: JSONObject,
        aad: ByteArray = ByteArray(0)
    ): JSONObject {
        val (nonce, ct) = encryptWithAad(key, payload.toString().toByteArray(Charsets.UTF_8), aad)
        return JSONObject()
            .put("e2ee", 1)
            .put("nonce", b64Encode(nonce))
            .put("ct", b64Encode(ct))
    }

    fun decryptEnvelope(
        key: ByteArray,
        envelope: JSONObject,
        aad: ByteArray = ByteArray(0)
    ): JSONObject {
        val nonce = b64Decode(envelope.getString("nonce"))
        val ct = b64Decode(envelope.getString("ct"))
        val plain = decryptWithAad(key, nonce, ct, aad)
        return JSONObject(String(plain, Charsets.UTF_8))
    }

    fun encryptEnvelopeV2(
        key: ByteArray,
        payload: JSONObject,
        dir: String,
        seq: Long
    ): JSONObject {
        val aad = buildRpcV2Aad(dir, seq)
        val (nonce, ct) = encryptWithAad(key, payload.toString().toByteArray(Charsets.UTF_8), aad)
        return JSONObject()
            .put("e2ee", 2)
            .put("seq", seq)
            .put("nonce", b64Encode(nonce))
            .put("ct", b64Encode(ct))
    }

    fun decryptEnvelopeV2(
        key: ByteArray,
        envelope: JSONObject,
        dir: String,
        seq: Long
    ): JSONObject {
        require(envelope.optInt("e2ee", 0) == 2) { "Expected e2ee v2 envelope" }
        val aad = buildRpcV2Aad(dir, seq)
        val nonce = b64Decode(envelope.getString("nonce"))
        val ct = b64Decode(envelope.getString("ct"))
        val plain = decryptWithAad(key, nonce, ct, aad)
        return JSONObject(String(plain, Charsets.UTF_8))
    }

    fun signPop(privateKey: PrivateKey, message: String): String {
        val sig = Signature.getInstance("SHA256withECDSA")
        sig.initSign(privateKey, rng)
        sig.update(message.toByteArray(Charsets.UTF_8))
        return b64Encode(sig.sign())
    }

    fun signPop(keyPair: KeyPair, message: String): String = signPop(keyPair.private, message)

    fun verifyPop(pubB64: String, message: String, sigB64: String): Boolean {
        if (pubB64.isBlank() || sigB64.isBlank()) return false
        return try {
            val pub = decodePeerPublicKey(pubB64)
            val sig = Signature.getInstance("SHA256withECDSA")
            sig.initVerify(pub)
            sig.update(message.toByteArray(Charsets.UTF_8))
            sig.verify(b64Decode(sigB64))
        } catch (_: Exception) {
            false
        }
    }
}
