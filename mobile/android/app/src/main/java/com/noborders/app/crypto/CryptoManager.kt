package com.noborders.app.crypto

import android.content.Context
import android.util.Base64
import org.json.JSONObject
import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.PrivateKey
import java.security.SecureRandom
import java.security.spec.ECGenParameterSpec
import java.security.spec.PKCS8EncodedKeySpec
import java.security.spec.X509EncodedKeySpec
import javax.crypto.Cipher
import javax.crypto.KeyAgreement
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

object CryptoManager {
    private val HKDF_SALT = "noborders-salt-v1".toByteArray(Charsets.UTF_8)
    private val HKDF_INFO = "noborders-e2ee-v1".toByteArray(Charsets.UTF_8)
    private val rng = SecureRandom()

    fun loadOrCreateKeyPair(context: Context): KeyPair {
        val prefs = context.getSharedPreferences("noborders_identity", Context.MODE_PRIVATE)
        val privB64 = prefs.getString("ecdh_priv", null)
        val pubB64 = prefs.getString("ecdh_pub", null)
        val kf = KeyFactory.getInstance("EC")
        if (privB64 != null && pubB64 != null) {
            val priv = kf.generatePrivate(PKCS8EncodedKeySpec(Base64.decode(privB64, Base64.NO_WRAP)))
            val pub = kf.generatePublic(X509EncodedKeySpec(Base64.decode(pubB64, Base64.NO_WRAP)))
            return KeyPair(pub, priv)
        }
        val kpg = KeyPairGenerator.getInstance("EC")
        kpg.initialize(ECGenParameterSpec("secp256r1"))
        val kp = kpg.generateKeyPair()
        prefs.edit()
            .putString("ecdh_priv", Base64.encodeToString(kp.private.encoded, Base64.NO_WRAP))
            .putString("ecdh_pub", Base64.encodeToString(kp.public.encoded, Base64.NO_WRAP))
            .apply()
        return kp
    }

    fun spkiBase64(keyPair: KeyPair): String =
        Base64.encodeToString(keyPair.public.encoded, Base64.NO_WRAP)

    fun deriveSharedKey(privateKey: PrivateKey, peerSpkiBase64: String): ByteArray {
        val peerBytes = Base64.decode(peerSpkiBase64, Base64.DEFAULT)
        val peerPub = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(peerBytes))
        val ka = KeyAgreement.getInstance("ECDH")
        ka.init(privateKey)
        ka.doPhase(peerPub, true)
        val sharedSecret = ka.generateSecret()

        val extractMac = Mac.getInstance("HmacSHA256")
        extractMac.init(SecretKeySpec(HKDF_SALT, "HmacSHA256"))
        val prk = extractMac.doFinal(sharedSecret)

        val expandMac = Mac.getInstance("HmacSHA256")
        expandMac.init(SecretKeySpec(prk, "HmacSHA256"))
        expandMac.update(HKDF_INFO)
        expandMac.update(0x01.toByte())
        return expandMac.doFinal()
    }

    fun encryptEnvelope(key: ByteArray, payload: JSONObject): JSONObject {
        val nonce = ByteArray(12).also { rng.nextBytes(it) }
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
        val ct = cipher.doFinal(payload.toString().toByteArray(Charsets.UTF_8))
        return JSONObject()
            .put("e2ee", 1)
            .put("nonce", Base64.encodeToString(nonce, Base64.NO_WRAP))
            .put("ct", Base64.encodeToString(ct, Base64.NO_WRAP))
    }

    fun decryptEnvelope(key: ByteArray, envelope: JSONObject): JSONObject {
        val nonce = Base64.decode(envelope.getString("nonce"), Base64.DEFAULT)
        val ct = Base64.decode(envelope.getString("ct"), Base64.DEFAULT)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, SecretKeySpec(key, "AES"), GCMParameterSpec(128, nonce))
        val plain = cipher.doFinal(ct)
        return JSONObject(String(plain, Charsets.UTF_8))
    }
}
