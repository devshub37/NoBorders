package com.noborders.app.crypto

import android.content.SharedPreferences
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import javax.crypto.KeyGenerator

internal class InMemorySharedPreferences : SharedPreferences {
    private val data = LinkedHashMap<String, Any?>()

    override fun getAll(): MutableMap<String, *> = LinkedHashMap(data)
    override fun getString(key: String?, defValue: String?): String? =
        (data[key] as? String) ?: defValue

    @Suppress("UNCHECKED_CAST")
    override fun getStringSet(key: String?, defValues: MutableSet<String>?): MutableSet<String>? =
        (data[key] as? MutableSet<String>) ?: defValues

    override fun getInt(key: String?, defValue: Int): Int = (data[key] as? Int) ?: defValue
    override fun getLong(key: String?, defValue: Long): Long = (data[key] as? Long) ?: defValue
    override fun getFloat(key: String?, defValue: Float): Float = (data[key] as? Float) ?: defValue
    override fun getBoolean(key: String?, defValue: Boolean): Boolean = (data[key] as? Boolean) ?: defValue
    override fun contains(key: String?): Boolean = data.containsKey(key)

    override fun edit(): SharedPreferences.Editor = object : SharedPreferences.Editor {
        private val pending = LinkedHashMap<String, Any?>()
        private val removals = HashSet<String>()
        private var clearAll = false

        override fun putString(key: String?, value: String?): SharedPreferences.Editor = apply {
            if (key != null) {
                if (value == null) removals.add(key) else pending[key] = value
            }
        }

        override fun putStringSet(key: String?, values: MutableSet<String>?): SharedPreferences.Editor = apply {
            if (key != null) {
                if (values == null) removals.add(key) else pending[key] = HashSet(values)
            }
        }

        override fun putInt(key: String?, value: Int): SharedPreferences.Editor = apply {
            if (key != null) pending[key] = value
        }

        override fun putLong(key: String?, value: Long): SharedPreferences.Editor = apply {
            if (key != null) pending[key] = value
        }

        override fun putFloat(key: String?, value: Float): SharedPreferences.Editor = apply {
            if (key != null) pending[key] = value
        }

        override fun putBoolean(key: String?, value: Boolean): SharedPreferences.Editor = apply {
            if (key != null) pending[key] = value
        }

        override fun remove(key: String?): SharedPreferences.Editor = apply {
            if (key != null) removals.add(key)
        }

        override fun clear(): SharedPreferences.Editor = apply { clearAll = true }

        override fun commit(): Boolean {
            apply()
            return true
        }

        override fun apply() {
            if (clearAll) data.clear()
            for (r in removals) data.remove(r)
            for ((k, v) in pending) data[k] = v
        }
    }

    override fun registerOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) {}
    override fun unregisterOnSharedPreferenceChangeListener(listener: SharedPreferences.OnSharedPreferenceChangeListener?) {}
}

class SecurePrefsTest {

    private fun testAesKey() = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()

    @Test
    fun encryptsAtRestAndMigratesLegacyPlaintextTransparently() {
        val backing = InMemorySharedPreferences()
        val legacy = InMemorySharedPreferences()
        val secretKey = testAesKey()

        legacy.edit()
            .putString("auth_token", "tok-super-secret-123")
            .putString("shared_key_b64", "AAAAbbbbCCCCdddd")
            .apply()

        val sp = SecurePrefs.forTesting(backing, legacy, secretKey)
        assertTrue(sp.contains("auth_token"))

        // First read migrates from legacy to encrypted backing and scrubs legacy plaintext
        assertEquals("tok-super-secret-123", sp.getString("auth_token"))
        assertFalse("Legacy plaintext should be scrubbed", legacy.contains("auth_token"))
        val rawStored = backing.getString("auth_token", null)!!
        assertTrue(rawStored.startsWith("enc:v1:"))
        assertFalse(rawStored.contains("tok-super-secret-123"))

        // Direct putString encrypts and scrubs any legacy entry
        sp.putString("shared_key_b64", "NEW_KEY_B64")
        assertFalse(legacy.contains("shared_key_b64"))
        assertEquals("NEW_KEY_B64", sp.getString("shared_key_b64"))

        // Removing deletes from both
        sp.remove("auth_token")
        assertNull(sp.getString("auth_token"))
        assertFalse(sp.contains("auth_token"))
    }

    @Test
    fun rejectsTamperedCiphertextAndCrossKeyAadSubstitution() {
        val backing = InMemorySharedPreferences()
        val keyA = testAesKey()
        val keyB = testAesKey()

        val spA = SecurePrefs.forTesting(backing, null, keyA)
        spA.putString("ecdh_priv", "private-key-material")
        val cipherForPriv = backing.getString("ecdh_priv", null)!!

        // Substituting ciphertext into another preference key fails GCM AAD verification
        backing.edit().putString("auth_token", cipherForPriv).apply()
        assertNull(spA.getString("auth_token"))

        // Reading with a different key fails decryption
        val spB = SecurePrefs.forTesting(backing, null, keyB)
        assertNull(spB.getString("ecdh_priv"))
    }

    @Test
    fun roundTripsEmptyString() {
        val backing = InMemorySharedPreferences()
        val legacy = InMemorySharedPreferences()
        val secretKey = testAesKey()

        val sp = SecurePrefs.forTesting(backing, legacy, secretKey)
        sp.putString("empty_val", "")
        val rawStored = backing.getString("empty_val", null)!!
        assertTrue(rawStored.startsWith("enc:v1:"))
        assertEquals("", sp.getString("empty_val"))

        legacy.edit().putString("legacy_empty", "").apply()
        assertEquals("", sp.getString("legacy_empty"))
        assertFalse(legacy.contains("legacy_empty"))
    }
}
