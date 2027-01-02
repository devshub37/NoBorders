package com.noborders.app.crypto

import android.content.Context
import android.content.SharedPreferences
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyStore
import java.security.SecureRandom
import java.util.Base64
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * AES-256-GCM backed preference wrapper using AndroidKeyStore, with transparent
 * one-way migration of existing plaintext entries from legacy SharedPreferences.
 */
internal class SecurePrefs internal constructor(
    private val backing: SharedPreferences,
    private val legacy: SharedPreferences?,
    private val keyProvider: () -> SecretKey
) {
    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "noborders_prefs_master_v1"
        private const val PREFIX = "enc:v1:"
        private const val IV_BYTES = 12
        private const val TAG_BITS = 128

        private val lock = Any()
        private val rng = SecureRandom()

        fun open(context: Context, legacyName: String): SecurePrefs {
            val appCtx = context.applicationContext
            val backing = appCtx.getSharedPreferences("${legacyName}_secure", Context.MODE_PRIVATE)
            val legacy = appCtx.getSharedPreferences(legacyName, Context.MODE_PRIVATE)
            return SecurePrefs(backing, legacy) { getOrCreateMasterKey() }
        }

        internal fun forTesting(
            backing: SharedPreferences,
            legacy: SharedPreferences?,
            secretKey: SecretKey
        ): SecurePrefs = SecurePrefs(backing, legacy) { secretKey }

        private fun getOrCreateMasterKey(): SecretKey {
            synchronized(lock) {
                val ks = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
                val existing = ks.getKey(KEY_ALIAS, null) as? SecretKey
                if (existing != null) return existing

                val kg = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, ANDROID_KEYSTORE)
                val spec = KeyGenParameterSpec.Builder(
                    KEY_ALIAS,
                    KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
                )
                    .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                    .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                    .setKeySize(256)
                    .setRandomizedEncryptionRequired(true)
                    .build()
                kg.init(spec)
                return kg.generateKey()
            }
        }

        internal fun encryptString(secretKey: SecretKey, key: String, plaintext: String): String {
            val aad = "noborders-pref-v1:$key".toByteArray(Charsets.UTF_8)
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            val iv = if (secretKey.javaClass.name.contains("AndroidKeyStore", ignoreCase = true)) {
                null
            } else {
                ByteArray(IV_BYTES).also { rng.nextBytes(it) }
            }
            if (iv != null) {
                cipher.init(Cipher.ENCRYPT_MODE, secretKey, GCMParameterSpec(TAG_BITS, iv))
            } else {
                cipher.init(Cipher.ENCRYPT_MODE, secretKey)
            }
            cipher.updateAAD(aad)
            val cipherBytes = cipher.doFinal(plaintext.toByteArray(Charsets.UTF_8))
            val actualIv = cipher.iv
            require(actualIv != null && actualIv.size == IV_BYTES) { "Invalid GCM IV length" }
            val combined = ByteArray(actualIv.size + cipherBytes.size)
            System.arraycopy(actualIv, 0, combined, 0, actualIv.size)
            System.arraycopy(cipherBytes, 0, combined, actualIv.size, cipherBytes.size)
            return PREFIX + Base64.getEncoder().encodeToString(combined)
        }

        internal fun decryptString(secretKey: SecretKey, key: String, encoded: String): String? {
            if (!encoded.startsWith(PREFIX)) return null
            return try {
                val combined = Base64.getDecoder().decode(encoded.removePrefix(PREFIX))
                if (combined.size < IV_BYTES + 16) return null
                val iv = combined.copyOfRange(0, IV_BYTES)
                val ct = combined.copyOfRange(IV_BYTES, combined.size)
                val aad = "noborders-pref-v1:$key".toByteArray(Charsets.UTF_8)
                val cipher = Cipher.getInstance("AES/GCM/NoPadding")
                cipher.init(Cipher.DECRYPT_MODE, secretKey, GCMParameterSpec(TAG_BITS, iv))
                cipher.updateAAD(aad)
                String(cipher.doFinal(ct), Charsets.UTF_8)
            } catch (_: Exception) {
                null
            }
        }
    }

    fun getString(key: String, defValue: String? = null): String? {
        synchronized(lock) {
            val stored = backing.getString(key, null)
            if (stored != null) {
                if (stored.startsWith(PREFIX)) {
                    val dec = decryptString(keyProvider(), key, stored)
                    if (dec != null) {
                        scrubLegacyKey(key)
                        return dec
                    }
                    // Corrupted or unrecoverable entry; fall through to check legacy if any
                } else {
                    // Legacy plaintext sitting in backing; upgrade in place
                    val enc = encryptString(keyProvider(), key, stored)
                    backing.edit().putString(key, enc).apply()
                    scrubLegacyKey(key)
                    return stored
                }
            }

            val legVal = legacy?.getString(key, null)
            if (legVal != null) {
                val enc = encryptString(keyProvider(), key, legVal)
                backing.edit().putString(key, enc).apply()
                scrubLegacyKey(key)
                return legVal
            }
            return defValue
        }
    }

    fun putString(key: String, value: String?) {
        synchronized(lock) {
            if (value == null) {
                backing.edit().remove(key).apply()
            } else {
                val enc = encryptString(keyProvider(), key, value)
                backing.edit().putString(key, enc).apply()
            }
            scrubLegacyKey(key)
        }
    }

    fun remove(key: String) {
        synchronized(lock) {
            backing.edit().remove(key).apply()
            scrubLegacyKey(key)
        }
    }

    fun contains(key: String): Boolean {
        synchronized(lock) {
            return backing.contains(key) || (legacy?.contains(key) == true)
        }
    }

    private fun scrubLegacyKey(key: String) {
        if (legacy != null && legacy.contains(key)) {
            legacy.edit().remove(key).apply()
        }
    }
}
