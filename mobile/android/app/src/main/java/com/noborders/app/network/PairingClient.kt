package com.noborders.app.network

import android.content.Context
import android.content.SharedPreferences
import android.os.Build
import android.util.Base64
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.crypto.SecurePrefs
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.Job
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.NetworkInterface
import java.security.KeyPair
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.Locale
import java.util.UUID
import java.util.concurrent.TimeUnit
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSession
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager
import android.net.Uri

internal fun JSONObject.optCleanString(key: String, fallback: String = ""): String {
    if (!has(key) || isNull(key)) return fallback
    val v = optString(key, fallback)
    return if (v == "null") fallback else v
}

internal object AccessPolicyCodec {
    /**
     * Reads `readonly` from canonical nested `access_policy` first, falling back to
     * top-level `readonly` only when `access_policy` is absent, defaulting to `true` (View Only).
     */
    fun parseReadonly(obj: JSONObject?, defaultValue: Boolean = true): Boolean {
        if (obj == null) return defaultValue
        val nested = obj.optJSONObject("access_policy")
        if (nested != null && nested.has("readonly") && !nested.isNull("readonly")) {
            return nested.optBoolean("readonly", defaultValue)
        }
        val peerNested = obj.optJSONObject("peer")?.optJSONObject("access_policy")
        if (peerNested != null && peerNested.has("readonly") && !peerNested.isNull("readonly")) {
            return peerNested.optBoolean("readonly", defaultValue)
        }
        if (obj.has("readonly") && !obj.isNull("readonly")) {
            return obj.optBoolean("readonly", defaultValue)
        }
        val peerObj = obj.optJSONObject("peer")
        if (peerObj != null && peerObj.has("readonly") && !peerObj.isNull("readonly")) {
            return peerObj.optBoolean("readonly", defaultValue)
        }
        return defaultValue
    }
}

internal class PairingClient(
    private val context: Context,
    private val prefs: SharedPreferences,
    private val keyPair: KeyPair,
    private val storageHandler: StorageRpcHandler,
    private val baseClient: OkHttpClient,
    private val transferClient: OkHttpClient,
    private val securePrefs: SecurePrefs = SecurePrefs.open(context, "noborders_pairing")
) {
    companion object {
        private const val KEY_SAVED_HOSTS = "saved_hosts_json"
        private const val KEY_ACTIVE_MAC_ID = "active_mac_id"
        private const val KEY_DEVICE_ID = "device_id"
        private const val KEY_INSTALL_HW_ID = "install_hw_id"
        private const val KEY_DEVICE_NAME = "custom_device_name"
        private const val KEY_RECENT_OPTIONS = "recent_options_json"
        private const val KEY_DID_PROMPT_PERMS = "did_prompt_initial_permissions_v1"
        private const val KEY_AUTO_CLIPBOARD_SYNC = "auto_clipboard_sync"
        private const val KEY_IS_PAIRED_FLAG = "is_paired_flag"
    }

    val hostLock = Any()

    private val _savedHosts = MutableStateFlow<List<SavedHost>>(emptyList())
    val savedHosts: StateFlow<List<SavedHost>> = _savedHosts

    @Volatile private var cachedPinnedTransfer: Pair<String, OkHttpClient>? = null
    @Volatile private var cachedPinnedWs: Pair<String, OkHttpClient>? = null

    init {
        loadAndMigrateHosts()
    }

    fun getOrCreateDeviceId(): String {
        return prefs.getString(KEY_DEVICE_ID, null)?.trim()?.takeIf { it.isNotBlank() }
            ?: UUID.randomUUID().toString().replace("-", "").take(16).also {
                prefs.edit().putString(KEY_DEVICE_ID, it).apply()
            }
    }

    fun getDeviceName(): String {
        return prefs.getString(KEY_DEVICE_NAME, null)?.trim()?.takeIf { it.isNotBlank() }
            ?: (Build.MODEL ?: "Android Phone")
    }

    fun setDeviceName(name: String) {
        val clean = name.trim()
        prefs.edit().putString(KEY_DEVICE_NAME, clean).apply()
        if (clean.isNotBlank()) recordRecentOption("Device Name")
    }

    fun getRecentOptions(): List<String> {
        return runCatching {
            val arr = JSONArray(prefs.getString(KEY_RECENT_OPTIONS, "[]") ?: "[]")
            (0 until arr.length()).mapNotNull { arr.optString(it).takeIf(String::isNotBlank) }.take(8)
        }.getOrDefault(emptyList())
    }

    fun recordRecentOption(label: String) {
        val clean = label.trim()
        if (clean.isEmpty()) return
        val next = (listOf(clean) + getRecentOptions().filterNot { it == clean }).take(8)
        prefs.edit().putString(KEY_RECENT_OPTIONS, JSONArray(next).toString()).apply()
    }

    fun shouldPromptInitialPermissions(): Boolean = !prefs.getBoolean(KEY_DID_PROMPT_PERMS, false)

    fun markInitialPermissionsPrompted() {
        prefs.edit().putBoolean(KEY_DID_PROMPT_PERMS, true).apply()
    }

    fun isAutoClipboardSyncEnabled(): Boolean =
        prefs.getBoolean(KEY_AUTO_CLIPBOARD_SYNC, true)

    fun setAutoClipboardSyncEnabled(enabled: Boolean) {
        prefs.edit().putBoolean(KEY_AUTO_CLIPBOARD_SYNC, enabled).apply()
        recordRecentOption("Auto Clipboard Sync")
    }

    fun computeHardwareId(): String {
        val existing = securePrefs.getString(KEY_INSTALL_HW_ID, null)?.trim()?.takeIf { it.isNotBlank() }
        if (existing != null) return existing
        val generated = UUID.randomUUID().toString().replace("-", "").lowercase(Locale.ROOT)
        securePrefs.putString(KEY_INSTALL_HW_ID, generated)
        return generated
    }

    fun getDeviceModel(): String {
        val mfr = (Build.MANUFACTURER ?: "").trim()
        val mdl = (Build.MODEL ?: "Android").trim()
        return if (mfr.isNotEmpty() && !mdl.startsWith(mfr, ignoreCase = true)) "$mfr $mdl" else mdl
    }

    fun normalizeCertSha256(raw: String?): String =
        raw?.trim()?.replace(":", "")?.lowercase(Locale.ROOT).orEmpty()

    private fun certDerSha256Hex(cert: X509Certificate): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(cert.encoded)
        return digest.joinToString("") { "%02x".format(it) }
    }

    private fun verifySessionLeafCert(session: SSLSession?, expectedHex: String): Boolean {
        if (session == null || expectedHex.isBlank()) return false
        return try {
            val leaf = session.peerCertificates.firstOrNull() as? X509Certificate ?: return false
            certDerSha256Hex(leaf).equals(expectedHex, ignoreCase = true)
        } catch (_: Exception) {
            false
        }
    }

    private fun buildPinnedClient(tlsCertSha256: String, clientTemplate: OkHttpClient): OkHttpClient {
        val expected = normalizeCertSha256(tlsCertSha256)
        if (expected.isBlank()) return clientTemplate

        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                throw CertificateException("Client certificate authentication is not supported")
            }

            override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
                val leaf = chain?.firstOrNull()
                    ?: throw CertificateException("Empty server certificate chain")
                val actual = certDerSha256Hex(leaf)
                if (!actual.equals(expected, ignoreCase = true)) {
                    throw CertificateException("TLS certificate pin mismatch")
                }
            }

            override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
        }

        val sslContext = SSLContext.getInstance("TLS").apply {
            init(null, arrayOf<TrustManager>(trustManager), null)
        }
        val hostnameVerifier = HostnameVerifier { _, session ->
            verifySessionLeafCert(session, expected)
        }

        return clientTemplate.newBuilder()
            .sslSocketFactory(sslContext.socketFactory, trustManager)
            .hostnameVerifier(hostnameVerifier)
            .build()
    }

    fun invalidatePinnedClients() {
        cachedPinnedTransfer = null
        cachedPinnedWs = null
    }

    fun pinnedClientForCurrentHost(): OkHttpClient {
        val sha = normalizeCertSha256(activeHost()?.tlsCertSha256)
        if (sha.isBlank()) return transferClient
        val cached = cachedPinnedTransfer
        if (cached != null && cached.first == sha) return cached.second
        return buildPinnedClient(sha, transferClient).also { cachedPinnedTransfer = sha to it }
    }

    fun pinnedWsClientForSha(shaRaw: String): OkHttpClient {
        val sha = normalizeCertSha256(shaRaw)
        if (sha.isBlank()) throw CertificateException("Missing TLS certificate pin")
        val cached = cachedPinnedWs
        if (cached != null && cached.first == sha) return cached.second
        return buildPinnedClient(sha, baseClient).also { cachedPinnedWs = sha to it }
    }

    fun mergeDuplicateHosts(hosts: List<SavedHost>): List<SavedHost> {
        val out = mutableListOf<SavedHost>()
        for (h in hosts) {
            val matchIdx = out.indexOfFirst { existing ->
                existing.macId == h.macId ||
                    (existing.tlsCertSha256.isNotBlank() && h.tlsCertSha256.isNotBlank() &&
                        existing.tlsCertSha256.equals(h.tlsCertSha256, ignoreCase = true))
            }
            if (matchIdx < 0) {
                out.add(h)
            } else {
                val prev = out[matchIdx]
                val mergedUrls = (h.lanUrls + prev.lanUrls)
                    .map { it.trim().trimEnd('/') }
                    .filter { it.isNotBlank() }
                    .distinct()
                out[matchIdx] = h.copy(
                    macName = h.macName.ifBlank { prev.macName },
                    tlsCertSha256 = h.tlsCertSha256.ifBlank { prev.tlsCertSha256 },
                    lanUrls = mergedUrls,
                    relayUrl = h.relayUrl.ifBlank { prev.relayUrl },
                    sharedKeyB64 = h.sharedKeyB64 ?: prev.sharedKeyB64,
                    readonly = h.readonly || prev.readonly
                )
            }
        }
        return out
    }

    private fun serializeHosts(hosts: List<SavedHost>): String {
        val arr = JSONArray()
        for (h in hosts) {
            val obj = JSONObject()
                .put("mac_id", h.macId)
                .put("mac_name", h.macName)
                .put("auth_token", h.authToken)
                .put("tls_cert_sha256", h.tlsCertSha256)
                .put("lan_urls", JSONArray(h.lanUrls))
                .put("relay_url", h.relayUrl)
                .put("access_policy", JSONObject().put("readonly", h.readonly))
                .put("readonly", h.readonly)
            if (!h.sharedKeyB64.isNullOrBlank()) {
                obj.put("shared_key_b64", h.sharedKeyB64)
            }
            arr.put(obj)
        }
        return arr.toString()
    }

    private fun parseHosts(rawJson: String): List<SavedHost> {
        val list = mutableListOf<SavedHost>()
        val arr = JSONArray(rawJson)
        for (i in 0 until arr.length()) {
            val obj = arr.optJSONObject(i) ?: continue
            val macId = obj.optString("mac_id", "").trim()
            val authToken = obj.optString("auth_token", "").trim()
            if (macId.isEmpty() || authToken.isEmpty()) continue
            val lanArr = obj.optJSONArray("lan_urls") ?: JSONArray()
            val urls = mutableListOf<String>()
            for (j in 0 until lanArr.length()) {
                val u = lanArr.optString(j, "").trim().trimEnd('/')
                if (u.isNotEmpty() && u !in urls) urls.add(u)
            }
            list.add(
                SavedHost(
                    macId = macId,
                    macName = obj.optCleanString("mac_name", "Device").ifBlank { "Device" },
                    authToken = authToken,
                    sharedKeyB64 = obj.optCleanString("shared_key_b64", "").ifBlank { null },
                    tlsCertSha256 = normalizeCertSha256(obj.optCleanString("tls_cert_sha256", "")),
                    lanUrls = urls,
                    relayUrl = obj.optCleanString("relay_url", "").trim().trimEnd('/'),
                    readonly = AccessPolicyCodec.parseReadonly(obj, defaultValue = true)
                )
            )
        }
        return list
    }

    fun persistHostsLocked(hosts: List<SavedHost>, activeMacId: String) {
        val deduped = mergeDuplicateHosts(hosts)
        val resolvedActive = when {
            deduped.isEmpty() -> ""
            deduped.any { it.macId == activeMacId } -> activeMacId
            else -> deduped.first().macId
        }
        val active = deduped.firstOrNull { it.macId == resolvedActive }
        storageHandler.setActiveHost(active?.macId)
        securePrefs.putString(KEY_SAVED_HOSTS, serializeHosts(deduped))
        val ed = prefs.edit()
            .remove(KEY_SAVED_HOSTS)
            .remove("auth_token")
            .remove("shared_key_b64")
            .putBoolean(KEY_IS_PAIRED_FLAG, active != null)
            .putString(KEY_ACTIVE_MAC_ID, resolvedActive)
        if (active != null) {
            securePrefs.putString("auth_token", active.authToken)
            if (!active.sharedKeyB64.isNullOrBlank()) {
                securePrefs.putString("shared_key_b64", active.sharedKeyB64)
            } else {
                securePrefs.remove("shared_key_b64")
            }
            ed.putString("mac_id", active.macId)
                .putString("mac_name", active.macName)
                .putString("tls_cert_sha256", active.tlsCertSha256)
                .putString("lan_urls", JSONArray(active.lanUrls).toString())
                .putString("relay_url", active.relayUrl)
                .putBoolean("readonly", active.readonly)
        } else {
            securePrefs.remove("auth_token")
            securePrefs.remove("shared_key_b64")
            ed.remove("mac_id")
                .remove("mac_name")
                .remove("tls_cert_sha256")
                .remove("lan_urls")
                .remove("relay_url")
                .remove("readonly")
        }
        ed.apply()
        _savedHosts.value = deduped
    }

    private fun loadAndMigrateHosts() {
        synchronized(hostLock) {
            val hosts = if (securePrefs.contains(KEY_SAVED_HOSTS)) {
                runCatching { parseHosts(securePrefs.getString(KEY_SAVED_HOSTS, "[]") ?: "[]") }
                    .getOrDefault(emptyList())
            } else {
                val legacyToken = securePrefs.getString("auth_token", null)?.trim()
                val legacyMacId = prefs.getString("mac_id", null)?.trim()
                if (!legacyToken.isNullOrBlank() && !legacyMacId.isNullOrBlank()) {
                    val urls = mutableListOf<String>()
                    runCatching {
                        val arr = JSONArray(prefs.getString("lan_urls", "[]") ?: "[]")
                        for (i in 0 until arr.length()) {
                            val u = arr.optString(i, "").trim().trimEnd('/')
                            if (u.isNotEmpty() && u !in urls) urls.add(u)
                        }
                    }
                    listOf(
                        SavedHost(
                            macId = legacyMacId,
                            macName = prefs.getString("mac_name", "Device")?.ifBlank { "Device" } ?: "Device",
                            authToken = legacyToken,
                            sharedKeyB64 = securePrefs.getString("shared_key_b64", null)?.ifBlank { null },
                            tlsCertSha256 = normalizeCertSha256(prefs.getString("tls_cert_sha256", "")),
                            lanUrls = urls,
                            relayUrl = prefs.getString("relay_url", "")?.trim()?.trimEnd('/') ?: "",
                            readonly = prefs.getBoolean("readonly", true)
                        )
                    )
                } else {
                    emptyList()
                }
            }
            val activeId = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""
            persistHostsLocked(hosts, activeId)
        }
    }

    fun activeHost(): SavedHost? {
        synchronized(hostLock) {
            val hosts = _savedHosts.value
            if (hosts.isEmpty()) return null
            val activeId = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""
            return hosts.firstOrNull { it.macId == activeId } ?: hosts.firstOrNull()
        }
    }

    fun activeMacIdPref(): String = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""

    fun isPaired(): Boolean = activeHost() != null

    fun loadInitialState(statusOverride: String? = null): ConnectionState {
        val host = activeHost()
        return if (host != null) {
            ConnectionState(
                paired = true,
                macName = host.macName,
                macId = host.macId,
                statusText = statusOverride ?: "Paired — connecting…",
                readonly = host.readonly
            )
        } else {
            ConnectionState(statusText = statusOverride ?: "Not paired")
        }
    }

    fun updateHostMetadata(
        macId: String,
        macName: String? = null,
        readonly: Boolean? = null,
        tlsCertSha256: String? = null,
        onActiveUpdated: (macName: String?, readonly: Boolean?) -> Unit = { _, _ -> }
    ) {
        synchronized(hostLock) {
            val hosts = _savedHosts.value
            val cleanSha = tlsCertSha256?.let(::normalizeCertSha256)?.takeIf { it.isNotBlank() }
            var changed = false
            val updated = hosts.map { h ->
                if (h.macId == macId) {
                    val nextName = macName?.takeIf { it.isNotBlank() } ?: h.macName
                    val nextRo = readonly ?: h.readonly
                    val nextSha = cleanSha ?: h.tlsCertSha256
                    if (nextName != h.macName || nextRo != h.readonly || nextSha != h.tlsCertSha256) changed = true
                    h.copy(macName = nextName, readonly = nextRo, tlsCertSha256 = nextSha)
                } else {
                    h
                }
            }
            if (changed) {
                val activeId = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""
                persistHostsLocked(updated, activeId)
                if (cleanSha != null) {
                    invalidatePinnedClients()
                }
                if (activeId == macId) {
                    onActiveUpdated(macName, readonly)
                }
            }
        }
    }

    suspend fun pairWithQrUrl(
        qrText: String,
        onPaired: (SavedHost) -> Unit
    ): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val trimmed = qrText.trim()
            if (trimmed.startsWith("{")) {
                val obj = JSONObject(trimmed)
                val token = obj.optCleanString("pair_token", "")
                val pin = obj.optCleanString("pin", "")
                val lanArr = obj.optJSONArray("lan_urls")
                val lanList = mutableListOf<String>()
                if (lanArr != null) {
                    for (i in 0 until lanArr.length()) {
                        val u = lanArr.optString(i, "").trim().trimEnd('/')
                        if (u.isNotEmpty() && u !in lanList) lanList.add(u)
                    }
                }
                val relay = obj.optCleanString("relay_url", "").ifBlank { null }
                val macId = obj.optCleanString("mac_id", "").ifBlank { null }
                val tlsSha = obj.optCleanString("tls_cert_sha256", "")
                    .ifBlank { obj.optCleanString("fp", "") }
                    .ifBlank { null }
                completePair(
                    pin = pin.ifBlank { null },
                    pairToken = token.ifBlank { null },
                    macUrl = lanList.firstOrNull(),
                    relayUrl = relay,
                    macId = macId,
                    lanUrls = lanList,
                    expectedTlsCertSha256 = tlsSha,
                    onPaired = onPaired
                )
            } else {
                val uri = Uri.parse(trimmed)
                val pairToken = uri.getQueryParameter("pair_token")
                    ?: throw IllegalStateException("QR code has no pair_token")
                val base = "${uri.scheme}://${uri.authority}"
                val path = uri.path ?: ""
                val tlsSha = uri.getQueryParameter("tls_cert_sha256")?.ifBlank { null }
                    ?: uri.getQueryParameter("fp")?.ifBlank { null }
                if (path.startsWith("/r/")) {
                    val segs = path.trim('/').split('/')
                    val macId = segs.getOrNull(1)
                    completePair(
                        pin = null,
                        pairToken = pairToken,
                        macUrl = null,
                        relayUrl = base,
                        macId = macId,
                        expectedTlsCertSha256 = tlsSha,
                        onPaired = onPaired
                    )
                } else {
                    completePair(
                        pin = null,
                        pairToken = pairToken,
                        macUrl = base,
                        relayUrl = null,
                        macId = null,
                        expectedTlsCertSha256 = tlsSha,
                        onPaired = onPaired
                    )
                }
            }
        }
    }

    suspend fun pairWithPin(
        pin: String,
        macUrl: String?,
        relayUrl: String?,
        macId: String?,
        onPaired: (SavedHost) -> Unit
    ): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            completePair(
                pin = pin.trim(),
                pairToken = null,
                macUrl = macUrl,
                relayUrl = relayUrl,
                macId = macId,
                onPaired = onPaired
            )
        }
    }

    private suspend fun completePair(
        pin: String?,
        pairToken: String?,
        macUrl: String?,
        relayUrl: String?,
        macId: String?,
        lanUrls: List<String> = emptyList(),
        expectedTlsCertSha256: String? = null,
        onPaired: (SavedHost) -> Unit
    ) {
        val deviceId = getOrCreateDeviceId()
        val hwId = computeHardwareId()
        val pubB64 = CryptoManager.spkiBase64(keyPair)
        val cleanPin = pin?.trim()?.takeIf { it.isNotEmpty() }
        val cleanPairToken = pairToken?.trim()?.takeIf { it.isNotEmpty() }
        val pinOrPairToken = cleanPairToken ?: cleanPin.orEmpty()
        val popTs = System.currentTimeMillis() / 1000L
        val popMessage = "noborders-pair-pop-v1:$pinOrPairToken:$pubB64:$popTs"
        val popSigB64 = CryptoManager.signPop(keyPair.private, popMessage)

        val bodyJson = JSONObject()
            .put("device_id", deviceId)
            .put("device_name", getDeviceName())
            .put("platform", "android")
            .put("device_model", getDeviceModel())
            .put("client_type", "native")
            .put("ecdh_public_b64", pubB64)
            .put("pop_ts", popTs)
            .put("pop_sig_b64", popSigB64)
        if (hwId.isNotBlank()) bodyJson.put("hardware_id", hwId)
        if (!cleanPin.isNullOrBlank()) bodyJson.put("pin", cleanPin)
        if (!cleanPairToken.isNullOrBlank()) bodyJson.put("pair_token", cleanPairToken)

        val rawLanCandidates = mutableListOf<String>()
        macUrl?.trim()?.trimEnd('/')?.takeIf { it.isNotBlank() }?.let { rawLanCandidates.add(it) }
        for (u in lanUrls) {
            val clean = u.trim().trimEnd('/')
            if (clean.isNotBlank() && clean !in rawLanCandidates) rawLanCandidates.add(clean)
        }
        if (rawLanCandidates.isEmpty() && relayUrl.isNullOrBlank()) {
            rawLanCandidates.addAll(discoverLanMacUrls())
        }

        val expectedSha = normalizeCertSha256(expectedTlsCertSha256)
        val orderedLanCandidates = if (expectedSha.isNotBlank()) {
            rawLanCandidates.filter { it.startsWith("https://") } +
                rawLanCandidates.filterNot { it.startsWith("https://") }
        } else {
            rawLanCandidates
        }.distinct()

        var pairedResp: Pair<JSONObject, String?>? = null
        var lastConnError: Exception? = null

        for (base in orderedLanCandidates) {
            val endpoint = "$base/api/pair/complete"
            val httpClient = if (base.startsWith("https://", ignoreCase = true)) {
                if (expectedSha.isBlank()) {
                    lastConnError = CertificateException("Missing TLS certificate pin for HTTPS LAN endpoint")
                    continue
                }
                pinnedWsClientForSha(expectedSha)
            } else {
                baseClient
            }
            val req = Request.Builder()
                .url(endpoint)
                .post(bodyJson.toString().toRequestBody("application/json".toMediaType()))
                .build()
            try {
                httpClient.newCall(req).execute().use { resp ->
                    val text = resp.body?.string() ?: "{}"
                    val data = JSONObject(text)
                    if (!resp.isSuccessful) {
                        throw IllegalStateException(data.optString("message", "Pairing failed (${resp.code})"))
                    }
                    pairedResp = data to base
                }
                break
            } catch (e: IllegalStateException) {
                throw e
            } catch (e: Exception) {
                lastConnError = e
            }
        }

        if (pairedResp == null) {
            if (!relayUrl.isNullOrBlank() && !macId.isNullOrBlank()) {
                val relayBody = JSONObject(bodyJson.toString()).put("mac_id", macId.trim())
                val req = Request.Builder()
                    .url("${relayUrl.trim().trimEnd('/')}/api/relay/pair")
                    .post(relayBody.toString().toRequestBody("application/json".toMediaType()))
                    .build()
                baseClient.newCall(req).execute().use { resp ->
                    val text = resp.body?.string() ?: "{}"
                    val data = JSONObject(text)
                    if (!resp.isSuccessful) {
                        throw IllegalStateException(data.optString("message", "Pairing failed (${resp.code})"))
                    }
                    pairedResp = data to null
                }
            } else if (lastConnError != null) {
                throw lastConnError
            } else {
                throw IllegalStateException("Could not reach device on Wi-Fi/Hotspot. Enter Device URL or scan QR.")
            }
        }

        val (data, resolvedLanUrl) = pairedResp!!
        val macPub = data.optCleanString("mac_pub_b64", "")
        val sk = if (macPub.isNotEmpty()) CryptoManager.deriveSharedKey(keyPair.private, macPub) else null
        val lanArr = data.optJSONArray("lan_urls") ?: JSONArray()
        val finalLanList = mutableListOf<String>()
        if (!resolvedLanUrl.isNullOrBlank()) finalLanList.add(resolvedLanUrl)
        for (i in 0 until lanArr.length()) {
            val u = lanArr.optString(i, "").trim().trimEnd('/')
            if (u.isNotEmpty() && u !in finalLanList) finalLanList.add(u)
        }

        val pairedMacId = data.getString("mac_id").trim()
        val pairedMacName = data.optCleanString("mac_name", "Device").ifBlank { "Device" }
        val authToken = data.getString("auth_token")
        val tlsCertSha256 = normalizeCertSha256(
            data.optCleanString("tls_cert_sha256", "").ifBlank { expectedSha }
        )
        val effRelayUrl = data.optCleanString("relay_url", relayUrl ?: "").trim().trimEnd('/')
        val readonly = AccessPolicyCodec.parseReadonly(data, defaultValue = true)

        val newHost = SavedHost(
            macId = pairedMacId,
            macName = pairedMacName,
            authToken = authToken,
            sharedKeyB64 = sk?.let { Base64.encodeToString(it, Base64.NO_WRAP) },
            tlsCertSha256 = tlsCertSha256,
            lanUrls = finalLanList,
            relayUrl = effRelayUrl,
            readonly = readonly
        )

        onPaired(newHost)
    }

    suspend fun discoverLanMacUrls(targetMacId: String = ""): List<String> {
        val sock = try {
            DatagramSocket()
        } catch (_: Exception) {
            return emptyList()
        }
        val cancelHandle = currentCoroutineContext()[Job]?.invokeOnCompletion {
            try {
                sock.close()
            } catch (_: Exception) {}
        }
        return try {
            sock.use { s ->
                s.broadcast = true
                s.soTimeout = 700
                val payload = JSONObject().put("discover", "noborders-v1").toString().toByteArray()
                val targets = mutableSetOf(InetAddress.getByName("255.255.255.255"))
                try {
                    val ifaces = NetworkInterface.getNetworkInterfaces()
                    while (ifaces.hasMoreElements()) {
                        val ni = ifaces.nextElement()
                        if (!ni.isUp || ni.isLoopback) continue
                        for (ia in ni.interfaceAddresses) {
                            ia.broadcast?.let { targets.add(it) }
                        }
                    }
                } catch (_: Exception) {}
                for (addr in targets) {
                    try {
                        s.send(DatagramPacket(payload, payload.size, addr, 8767))
                    } catch (_: Exception) {}
                }

                val collected = mutableListOf<String>()
                val buf = ByteArray(4096)
                val deadline = System.currentTimeMillis() + 700L
                while (System.currentTimeMillis() <= deadline) {
                    val pkt = DatagramPacket(buf, buf.size)
                    try {
                        s.receive(pkt)
                    } catch (_: Exception) {
                        break
                    }
                    val info = runCatching {
                        JSONObject(String(pkt.data, 0, pkt.length, Charsets.UTF_8))
                    }.getOrNull() ?: continue
                    val devId = info.optString("device_id", "")
                    if (targetMacId.isNotBlank() && devId.isNotBlank() && devId != targetMacId) {
                        continue
                    }
                    val hostIp = pkt.address.hostAddress
                    val tlsPort = if (info.isNull("tls_port")) 0 else info.optInt("tls_port", 0)
                    val port = info.optInt("port", 8765)
                    if (tlsPort > 0) {
                        val u = "https://$hostIp:$tlsPort"
                        if (u !in collected) collected.add(u)
                    }
                    val lanArr = info.optJSONArray("lan_urls")
                    if (lanArr != null) {
                        for (i in 0 until lanArr.length()) {
                            val u = lanArr.optString(i, "").trim().trimEnd('/')
                            if (u.isNotEmpty() && u !in collected) collected.add(u)
                        }
                    }
                    val httpUrl = "http://$hostIp:$port"
                    if (httpUrl !in collected) collected.add(httpUrl)
                    break
                }
                collected
            }
        } catch (_: Exception) {
            emptyList()
        } finally {
            cancelHandle?.dispose()
        }
    }

    fun toWsBase(httpUrl: String): String = when {
        httpUrl.startsWith("https://") -> "wss://" + httpUrl.removePrefix("https://")
        httpUrl.startsWith("http://") -> "ws://" + httpUrl.removePrefix("http://")
        else -> httpUrl
    }.trimEnd('/')

    suspend fun probeLanEndpoint(host: SavedHost): Pair<String, String>? {
        val sha = normalizeCertSha256(host.tlsCertSha256)
        val savedClean = host.lanUrls.map { it.trim().trimEnd('/') }.filter { it.isNotEmpty() }.distinct()
        val savedHttps = savedClean.filter { it.startsWith("https://") }
        val savedHttp = savedClean.filter { it.startsWith("http://") }

        return coroutineScope {
            val udpDeferred = async(Dispatchers.IO) { discoverLanMacUrls(host.macId) }

            if (sha.isNotBlank()) {
                val httpsProbeClient = pinnedWsClientForSha(sha).newBuilder()
                    .callTimeout(1100, TimeUnit.MILLISECONDS)
                    .build()
                val savedHttpsDefs = savedHttps.map { base ->
                    async(Dispatchers.IO) {
                        if (isHealthyMacBase(httpsProbeClient, base, host.macId)) base else null
                    }
                }
                for (d in savedHttpsDefs) {
                    val okBase = d.await()
                    if (!okBase.isNullOrBlank()) {
                        udpDeferred.cancel()
                        return@coroutineScope okBase to "${toWsBase(okBase)}/ws/peer"
                    }
                }
                val udpUrls = udpDeferred.await()
                val udpHttps = udpUrls.map { it.trim().trimEnd('/') }
                    .filter { it.startsWith("https://") && it !in savedHttps }
                    .distinct()
                for (base in udpHttps) {
                    if (isHealthyMacBase(httpsProbeClient, base, host.macId)) {
                        return@coroutineScope base to "${toWsBase(base)}/ws/peer"
                    }
                }
            }

            val httpProbeClient = baseClient.newBuilder()
                .callTimeout(1100, TimeUnit.MILLISECONDS)
                .build()
            val savedHttpDefs = savedHttp.map { base ->
                async(Dispatchers.IO) {
                    if (isHealthyMacBase(httpProbeClient, base, host.macId)) base else null
                }
            }
            for (d in savedHttpDefs) {
                val okBase = d.await()
                if (!okBase.isNullOrBlank()) {
                    udpDeferred.cancel()
                    return@coroutineScope okBase to "${toWsBase(okBase)}/ws/peer"
                }
            }
            val udpUrls = udpDeferred.await()
            val udpHttp = udpUrls.map { it.trim().trimEnd('/') }
                .filter { it.startsWith("http://") && it !in savedHttp }
                .distinct()
            for (base in udpHttp) {
                if (isHealthyMacBase(httpProbeClient, base, host.macId)) {
                    return@coroutineScope base to "${toWsBase(base)}/ws/peer"
                }
            }
            null
        }
    }

    private fun isHealthyMacBase(probeClient: OkHttpClient, base: String, macId: String): Boolean {
        return try {
            val req = Request.Builder().url("${base.trimEnd('/')}/api/health").build()
            probeClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return false
                val j = JSONObject(resp.body?.string() ?: "{}")
                macId.isEmpty() || j.optString("device_id") == macId
            }
        } catch (_: Exception) {
            false
        }
    }
}
