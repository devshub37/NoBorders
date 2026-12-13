package com.noborders.app.network

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaScannerConnection
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.util.Base64
import android.util.LruCache
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.storage.StorageRpcException
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.NetworkInterface
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.Locale
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicLong
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSession
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager

data class SavedHost(
    val macId: String,
    val macName: String,
    val authToken: String,
    val sharedKeyB64: String? = null,
    val tlsCertSha256: String = "",
    val lanUrls: List<String> = emptyList(),
    val relayUrl: String = "",
    val readonly: Boolean = false
)

data class ClipboardItem(
    val text: String,
    val kind: String = "text",
    val imageB64: String? = null
)

data class ConnectionState(
    val paired: Boolean = false,
    val connected: Boolean = false,
    val transport: String = "disconnected",
    val macName: String = "",
    val macId: String = "",
    val statusText: String = "Not paired",
    val readonly: Boolean = false
)

private data class TreeUploadFile(
    val uri: Uri,
    val relativePath: String,
    val displayName: String,
    val size: Long
)

class HybridConnectionManager private constructor(private val context: Context) {
    companion object {
        private const val KEY_SAVED_HOSTS = "saved_hosts_json"
        private const val KEY_ACTIVE_MAC_ID = "active_mac_id"
        private const val KEY_DEVICE_ID = "device_id"
        private const val CHUNK_SIZE = 1_048_576
        private const val SLIDING_CONCURRENCY = 6

        @Volatile private var instance: HybridConnectionManager? = null
        fun get(context: Context): HybridConnectionManager =
            instance ?: synchronized(this) {
                instance ?: HybridConnectionManager(context.applicationContext).also { instance = it }
            }
    }

    private val prefs = context.getSharedPreferences("noborders_pairing", Context.MODE_PRIVATE)
    private val transferPrefs = context.getSharedPreferences("noborders_transfers", Context.MODE_PRIVATE)
    private val keyPair = CryptoManager.loadOrCreateKeyPair(context)
    private val storageHandler = StorageRpcHandler(context)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val hostLock = Any()

    private val client = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .writeTimeout(15, TimeUnit.SECONDS)
        .pingInterval(12, TimeUnit.SECONDS)
        .build()

    private val transferClient = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .build()

    @Volatile private var cachedPinnedTransfer: Pair<String, OkHttpClient>? = null
    @Volatile private var cachedPinnedWs: Pair<String, OkHttpClient>? = null

    private val pendingRpc = ConcurrentHashMap<String, CompletableDeferred<JSONObject>>()
    private val thumbCache = LruCache<String, Bitmap>(96)
    private val clipImageCache = LruCache<String, Bitmap>(24)
    private var mediaProxyServer: ServerSocket? = null
    private var mediaProxyPort: Int = 0
    private val mediaProxyExecutor = Executors.newCachedThreadPool()
    private val mediaProxyLock = Any()
    private val wakeSignal = Channel<Unit>(Channel.CONFLATED)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private val connectionGen = AtomicLong(0L)
    @Volatile private var activeConnectDone: CompletableDeferred<Unit>? = null
    @Volatile private var activeLanHttpBase: String? = null
    @Volatile private var lastRemoteClipText: String = ""
    @Volatile private var lastPushedClipText: String = ""
    private var ws: WebSocket? = null
    private var loopJob: Job? = null
    private var sharedKey: ByteArray? = null

    private val _savedHosts = MutableStateFlow<List<SavedHost>>(emptyList())
    val savedHosts: StateFlow<List<SavedHost>> = _savedHosts

    private val _state = MutableStateFlow(ConnectionState())
    val state: StateFlow<ConnectionState> = _state

    private val _clipboardHistory = MutableStateFlow<List<ClipboardItem>>(emptyList())
    val clipboardHistory: StateFlow<List<ClipboardItem>> = _clipboardHistory

    init {
        loadAndMigrateHosts()
        _state.value = loadInitialState()
    }

    private fun JSONObject.optCleanString(key: String, fallback: String = ""): String {
        if (!has(key) || isNull(key)) return fallback
        val v = optString(key, fallback)
        return if (v == "null") fallback else v
    }

    private fun normalizeCertSha256(raw: String?): String =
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

    private fun buildPinnedClient(tlsCertSha256: String, baseClient: OkHttpClient = client): OkHttpClient {
        val expected = normalizeCertSha256(tlsCertSha256)
        if (expected.isBlank()) return baseClient

        val trustManager = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) {}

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

        return baseClient.newBuilder()
            .sslSocketFactory(sslContext.socketFactory, trustManager)
            .hostnameVerifier(hostnameVerifier)
            .build()
    }

    fun pinnedClientForCurrentHost(): OkHttpClient {
        val sha = normalizeCertSha256(activeHost()?.tlsCertSha256)
        if (sha.isBlank()) return transferClient
        val cached = cachedPinnedTransfer
        if (cached != null && cached.first == sha) return cached.second
        return buildPinnedClient(sha, transferClient).also { cachedPinnedTransfer = sha to it }
    }

    private fun pinnedWsClientForSha(shaRaw: String): OkHttpClient {
        val sha = normalizeCertSha256(shaRaw)
        if (sha.isBlank()) return client
        val cached = cachedPinnedWs
        if (cached != null && cached.first == sha) return cached.second
        return buildPinnedClient(sha, client).also { cachedPinnedWs = sha to it }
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
                    readonly = obj.optBoolean("readonly", false)
                )
            )
        }
        return list
    }

    private fun persistHostsLocked(hosts: List<SavedHost>, activeMacId: String) {
        val resolvedActive = when {
            hosts.isEmpty() -> ""
            hosts.any { it.macId == activeMacId } -> activeMacId
            else -> hosts.first().macId
        }
        val active = hosts.firstOrNull { it.macId == resolvedActive }
        val ed = prefs.edit()
            .putString(KEY_SAVED_HOSTS, serializeHosts(hosts))
            .putString(KEY_ACTIVE_MAC_ID, resolvedActive)
        if (active != null) {
            ed.putString("auth_token", active.authToken)
                .putString("mac_id", active.macId)
                .putString("mac_name", active.macName)
                .putString("shared_key_b64", active.sharedKeyB64)
                .putString("tls_cert_sha256", active.tlsCertSha256)
                .putString("lan_urls", JSONArray(active.lanUrls).toString())
                .putString("relay_url", active.relayUrl)
                .putBoolean("readonly", active.readonly)
        } else {
            ed.remove("auth_token")
                .remove("mac_id")
                .remove("mac_name")
                .remove("shared_key_b64")
                .remove("tls_cert_sha256")
                .remove("lan_urls")
                .remove("relay_url")
                .remove("readonly")
        }
        ed.apply()
        _savedHosts.value = hosts
    }

    private fun loadAndMigrateHosts() {
        synchronized(hostLock) {
            val hosts = if (prefs.contains(KEY_SAVED_HOSTS)) {
                runCatching { parseHosts(prefs.getString(KEY_SAVED_HOSTS, "[]") ?: "[]") }
                    .getOrDefault(emptyList())
            } else {
                val legacyToken = prefs.getString("auth_token", null)?.trim()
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
                            sharedKeyB64 = prefs.getString("shared_key_b64", null)?.ifBlank { null },
                            tlsCertSha256 = normalizeCertSha256(prefs.getString("tls_cert_sha256", "")),
                            lanUrls = urls,
                            relayUrl = prefs.getString("relay_url", "")?.trim()?.trimEnd('/') ?: "",
                            readonly = prefs.getBoolean("readonly", false)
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

    private fun activeHost(): SavedHost? {
        synchronized(hostLock) {
            val hosts = _savedHosts.value
            if (hosts.isEmpty()) return null
            val activeId = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""
            return hosts.firstOrNull { it.macId == activeId } ?: hosts.firstOrNull()
        }
    }

    fun isPaired(): Boolean = activeHost() != null

    private fun loadInitialState(statusOverride: String? = null): ConnectionState {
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

    private fun updateHostMetadata(
        macId: String,
        macName: String? = null,
        readonly: Boolean? = null,
        tlsCertSha256: String? = null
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
                    cachedPinnedTransfer = null
                    cachedPinnedWs = null
                }
                if (activeId == macId) {
                    val cur = _state.value
                    _state.value = cur.copy(
                        macName = macName?.takeIf { it.isNotBlank() } ?: cur.macName,
                        readonly = readonly ?: cur.readonly
                    )
                }
            }
        }
    }

    suspend fun pairWithQrUrl(qrText: String): Result<Unit> = withContext(Dispatchers.IO) {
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
                val tlsSha = obj.optCleanString("tls_cert_sha256", "").ifBlank { null }
                completePair(
                    pin = pin.ifBlank { null },
                    pairToken = token.ifBlank { null },
                    macUrl = lanList.firstOrNull(),
                    relayUrl = relay,
                    macId = macId,
                    lanUrls = lanList,
                    expectedTlsCertSha256 = tlsSha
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
                        expectedTlsCertSha256 = tlsSha
                    )
                } else {
                    completePair(
                        pin = null,
                        pairToken = pairToken,
                        macUrl = base,
                        relayUrl = null,
                        macId = null,
                        expectedTlsCertSha256 = tlsSha
                    )
                }
            }
        }
    }

    suspend fun pairWithPin(
        pin: String,
        macUrl: String?,
        relayUrl: String?,
        macId: String?
    ): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            completePair(pin = pin.trim(), pairToken = null, macUrl = macUrl, relayUrl = relayUrl, macId = macId)
        }
    }

    private suspend fun completePair(
        pin: String?,
        pairToken: String?,
        macUrl: String?,
        relayUrl: String?,
        macId: String?,
        lanUrls: List<String> = emptyList(),
        expectedTlsCertSha256: String? = null
    ) {
        val deviceId = prefs.getString(KEY_DEVICE_ID, null)
            ?: UUID.randomUUID().toString().replace("-", "").take(16).also {
                prefs.edit().putString(KEY_DEVICE_ID, it).apply()
            }
        val bodyJson = JSONObject()
            .put("device_id", deviceId)
            .put("device_name", Build.MODEL ?: "Android Phone")
            .put("platform", "android")
            .put("ecdh_public_b64", CryptoManager.spkiBase64(keyPair))
        if (!pin.isNullOrBlank()) bodyJson.put("pin", pin)
        if (!pairToken.isNullOrBlank()) bodyJson.put("pair_token", pairToken)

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
            val httpClient = if (base.startsWith("https://") && expectedSha.isNotBlank()) {
                pinnedWsClientForSha(expectedSha)
            } else {
                client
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
                client.newCall(req).execute().use { resp ->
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
        val peerObj = data.optJSONObject("peer")
        val readonly = if (data.has("readonly")) {
            data.optBoolean("readonly", false)
        } else {
            peerObj?.optBoolean("readonly", false) ?: false
        }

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

        val oldWs: WebSocket?
        synchronized(hostLock) {
            val updated = _savedHosts.value.filterNot { it.macId == pairedMacId } + newHost
            persistHostsLocked(updated, pairedMacId)
            connectionGen.incrementAndGet()
            oldWs = ws
            ws = null
            sharedKey = null
            activeLanHttpBase = null
        }

        cachedPinnedTransfer = null
        cachedPinnedWs = null
        thumbCache.evictAll()
        failPendingRpc("Re-paired")
        activeConnectDone?.complete(Unit)
        try {
            oldWs?.close(1000, "Re-paired")
        } catch (_: Exception) {}
        _state.value = loadInitialState()
        start()
    }

    private fun failPendingRpc(reason: String) {
        val keys = pendingRpc.keys.toList()
        for (k in keys) {
            pendingRpc.remove(k)?.completeExceptionally(IllegalStateException(reason))
        }
    }

    private fun handleRemoteUnlink(targetMacId: String, reason: String) {
        val oldWs: WebSocket?
        val hasRemaining: Boolean
        synchronized(hostLock) {
            val currentActive = activeHost()?.macId
            val remaining = _savedHosts.value.filterNot { it.macId == targetMacId }
            val nextActive = if (currentActive == targetMacId) {
                remaining.firstOrNull()?.macId ?: ""
            } else {
                currentActive ?: remaining.firstOrNull()?.macId ?: ""
            }
            persistHostsLocked(remaining, nextActive)
            hasRemaining = remaining.isNotEmpty()
            if (currentActive == targetMacId || !hasRemaining) {
                connectionGen.incrementAndGet()
                oldWs = ws
                ws = null
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
            }
        }

        if (oldWs != null) {
            try {
                oldWs.close(4003, "Unlinked")
            } catch (_: Exception) {}
        }

        if (!hasRemaining) {
            failPendingRpc(reason)
            activeConnectDone?.complete(Unit)
            unregisterNetworkObserver()
            loopJob?.cancel()
            loopJob = null
            cachedPinnedTransfer = null
            cachedPinnedWs = null
            thumbCache.evictAll()
            _state.value = ConnectionState(
                paired = false,
                connected = false,
                transport = "disconnected",
                macName = "",
                macId = "",
                statusText = reason,
                readonly = false
            )
        } else if (oldWs != null) {
            failPendingRpc(reason)
            activeConnectDone?.complete(Unit)
            cachedPinnedTransfer = null
            cachedPinnedWs = null
            thumbCache.evictAll()
            _state.value = loadInitialState("Switched device — connecting…")
            start()
        }
    }

    fun switchHost(macId: String) {
        val target: SavedHost
        val alreadyActive: Boolean
        val oldWs: WebSocket?
        synchronized(hostLock) {
            val found = _savedHosts.value.firstOrNull { it.macId == macId } ?: return
            target = found
            val curActiveId = prefs.getString(KEY_ACTIVE_MAC_ID, "") ?: ""
            alreadyActive = curActiveId == macId
            if (!alreadyActive) {
                persistHostsLocked(_savedHosts.value, macId)
                connectionGen.incrementAndGet()
                oldWs = ws
                ws = null
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
            }
        }

        if (alreadyActive) {
            if (!_state.value.connected) {
                start()
            }
            return
        }

        cachedPinnedTransfer = null
        cachedPinnedWs = null
        thumbCache.evictAll()
        failPendingRpc("Switched device")
        activeConnectDone?.complete(Unit)
        try {
            oldWs?.close(1000, "Switched device")
        } catch (_: Exception) {}
        _state.value = ConnectionState(
            paired = true,
            connected = false,
            transport = "disconnected",
            macName = target.macName,
            macId = target.macId,
            statusText = "Connecting to ${target.macName}…",
            readonly = target.readonly
        )
        start()
    }

    fun unpair(macId: String? = null) {
        val targetId: String
        val wasActive: Boolean
        val oldWs: WebSocket?
        val oldKey: ByteArray?
        val hasRemaining: Boolean

        synchronized(hostLock) {
            val active = activeHost()
            targetId = macId ?: active?.macId ?: return
            wasActive = active?.macId == targetId
            val remaining = _savedHosts.value.filterNot { it.macId == targetId }
            val nextActive = if (wasActive) {
                remaining.firstOrNull()?.macId ?: ""
            } else {
                active?.macId ?: remaining.firstOrNull()?.macId ?: ""
            }
            persistHostsLocked(remaining, nextActive)
            hasRemaining = remaining.isNotEmpty()
            if (wasActive || !hasRemaining) {
                connectionGen.incrementAndGet()
                oldWs = ws
                oldKey = sharedKey
                ws = null
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
                oldKey = null
            }
        }

        if (!wasActive && hasRemaining) {
            return
        }

        failPendingRpc("Disconnected")
        activeConnectDone?.complete(Unit)
        cachedPinnedTransfer = null
        cachedPinnedWs = null
        thumbCache.evictAll()

        if (!hasRemaining) {
            unregisterNetworkObserver()
            loopJob?.cancel()
            loopJob = null
            _state.value = ConnectionState(
                paired = false,
                connected = false,
                transport = "disconnected",
                macName = "",
                macId = "",
                statusText = "Disconnected",
                readonly = false
            )
        } else {
            _state.value = loadInitialState("Connecting…")
            start()
        }

        if (oldWs != null) {
            scope.launch {
                try {
                    val notify = JSONObject()
                        .put("type", "notify")
                        .put("method", "peer.unlinked")
                        .put("params", JSONObject().put("reason", "Unlinked by phone"))
                    val wire = oldKey?.let { CryptoManager.encryptEnvelope(it, notify) } ?: notify
                    oldWs.send(wire.toString())
                } catch (_: Exception) {}
                try {
                    oldWs.close(4003, "Unlinked by phone")
                } catch (_: Exception) {}
            }
        }
    }

    fun start() {
        if (!isPaired()) return
        registerNetworkObserver()
        if (loopJob?.isActive == true) {
            wakeSignal.trySend(Unit)
            return
        }
        loopJob = scope.launch {
            while (isActive && isPaired()) {
                try {
                    connectOnce()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {}
                if (!isPaired()) break
                withTimeoutOrNull(2200L) {
                    wakeSignal.receive()
                }
            }
        }
    }

    fun stop() {
        connectionGen.incrementAndGet()
        unregisterNetworkObserver()
        activeLanHttpBase = null
        activeConnectDone?.complete(Unit)
        loopJob?.cancel()
        loopJob = null
        ws?.close(1000, "Stopped")
        ws = null
    }

    private fun registerNetworkObserver() {
        if (networkCallback != null) return
        try {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    wakeSignal.trySend(Unit)
                    val caps = cm.getNetworkCapabilities(network)
                    if (_state.value.connected && _state.value.transport == "relay" &&
                        caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
                    ) {
                        val host = activeHost() ?: return
                        scope.launch {
                            if (probeLanEndpoint(host) != null) {
                                ws?.close(1000, "Switching to direct Wi-Fi")
                            }
                        }
                    }
                }

                override fun onLost(network: Network) {
                    wakeSignal.trySend(Unit)
                }

                override fun onCapabilitiesChanged(network: Network, networkCapabilities: NetworkCapabilities) {
                    wakeSignal.trySend(Unit)
                }
            }
            cm.registerDefaultNetworkCallback(cb)
            networkCallback = cb
        } catch (_: Exception) {
        }
    }

    private fun unregisterNetworkObserver() {
        val cb = networkCallback ?: return
        networkCallback = null
        try {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
            cm?.unregisterNetworkCallback(cb)
        } catch (_: Exception) {
        }
    }

    private suspend fun discoverLanMacUrls(targetMacId: String = ""): List<String> {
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

    private fun toWsBase(httpUrl: String): String = when {
        httpUrl.startsWith("https://") -> "wss://" + httpUrl.removePrefix("https://")
        httpUrl.startsWith("http://") -> "ws://" + httpUrl.removePrefix("http://")
        else -> httpUrl
    }.trimEnd('/')

    private suspend fun probeLanEndpoint(host: SavedHost): Pair<String, String>? {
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

            val httpProbeClient = client.newBuilder()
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

    private suspend fun connectOnce() {
        val host = activeHost() ?: return
        val gen = connectionGen.incrementAndGet()
        sharedKey = host.sharedKeyB64?.let { Base64.decode(it, Base64.DEFAULT) }

        val lanMatch = probeLanEndpoint(host)
        if (connectionGen.get() != gen) return

        val mode: String
        val targetWs = if (lanMatch != null) {
            mode = "lan"
            lanMatch.second
        } else if (host.relayUrl.isNotBlank() && host.macId.isNotBlank()) {
            mode = "relay"
            "${toWsBase(host.relayUrl)}/ws/peer/${host.macId}"
        } else {
            activeLanHttpBase = null
            _state.value = _state.value.copy(
                paired = true,
                connected = false,
                transport = "offline",
                macName = host.macName,
                macId = host.macId,
                readonly = host.readonly,
                statusText = "Disconnected — host unreachable"
            )
            return
        }

        val done = CompletableDeferred<Unit>()
        activeConnectDone = done
        var authenticated = false

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (connectionGen.get() != gen) {
                    try {
                        webSocket.close(1000, "Superseded")
                    } catch (_: Exception) {}
                    done.complete(Unit)
                    return
                }
                ws = webSocket
                val auth = JSONObject()
                    .put("type", "peer_auth")
                    .put("token", host.authToken)
                    .put("e2ee", sharedKey != null)
                    .put("device_info", JSONObject().put("platform", "android").put("roots", storageHandler.listRootsEntries()))
                webSocket.send(auth.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                scope.launch {
                    if (connectionGen.get() != gen) return@launch
                    val raw = runCatching { JSONObject(text) }.getOrNull() ?: return@launch
                    if (!authenticated) {
                        if (raw.optString("type") == "peer_auth_ok") {
                            authenticated = true
                            activeLanHttpBase = if (mode == "lan") lanMatch?.first else null
                            val resolvedName = raw.optCleanString("mac_name", host.macName.ifBlank { "Device" })
                            val resolvedReadonly = if (raw.has("readonly")) {
                                raw.optBoolean("readonly", host.readonly)
                            } else {
                                host.readonly
                            }
                            val authOkSha = normalizeCertSha256(raw.optCleanString("tls_cert_sha256", ""))
                            val nextSha = if (authOkSha.isNotBlank() && (host.tlsCertSha256.isBlank() || mode == "relay")) {
                                authOkSha
                            } else {
                                null
                            }
                            updateHostMetadata(
                                host.macId,
                                macName = resolvedName,
                                readonly = resolvedReadonly,
                                tlsCertSha256 = nextSha
                            )
                            if (connectionGen.get() == gen) {
                                _state.value = _state.value.copy(
                                    paired = true,
                                    connected = true,
                                    transport = mode,
                                    macId = host.macId,
                                    macName = resolvedName,
                                    readonly = resolvedReadonly,
                                    statusText = if (mode == "lan") "Connected via LAN / Hotspot (Direct)" else "Connected via Encrypted Relay"
                                )
                            }
                        } else if (raw.optString("type") == "peer_auth_error" && raw.optString("error") == "unauthorized") {
                            handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                            done.complete(Unit)
                        } else {
                            webSocket.close(4003, "Auth rejected")
                        }
                        return@launch
                    }

                    val msg = if (raw.optInt("e2ee", 0) == 1 && sharedKey != null) {
                        CryptoManager.decryptEnvelope(sharedKey!!, raw)
                    } else {
                        raw
                    }

                    when (msg.optString("type")) {
                        "res" -> {
                            val id = msg.optString("id")
                            pendingRpc.remove(id)?.complete(msg)
                        }
                        "req" -> {
                            val id = msg.getString("id")
                            val method = msg.getString("method")
                            val params = msg.optJSONObject("params") ?: JSONObject()
                            val resp = try {
                                val res = storageHandler.handle(method, params)
                                JSONObject().put("type", "res").put("id", id).put("result", res)
                            } catch (e: StorageRpcException) {
                                JSONObject().put("type", "res").put("id", id).put(
                                    "error",
                                    JSONObject().put("code", e.code).put("status", e.status).put("message", e.message)
                                )
                            } catch (e: Exception) {
                                JSONObject().put("type", "res").put("id", id).put(
                                    "error",
                                    JSONObject().put("code", "internal_error").put("status", 500).put("message", e.message ?: "Error")
                                )
                            }
                            sendRpcFrame(webSocket, resp)
                        }
                        "notify" -> {
                            when (msg.optString("method")) {
                                "clipboard.changed" -> {
                                    val paramsObj = msg.optJSONObject("params")
                                    val entry = paramsObj?.optJSONObject("entry") ?: paramsObj
                                    if (entry != null) {
                                        val kind = entry.optCleanString("kind", "text").ifBlank { "text" }
                                        val clipText = entry.optCleanString("text", "")
                                        val imgB64 = entry.optCleanString("image_b64", "")
                                            .ifBlank { entry.optCleanString("data_b64", "") }
                                            .ifBlank { null }
                                        if (kind == "image" && !imgB64.isNullOrBlank()) {
                                            applyRemoteClipboardImage(clipText, imgB64)
                                        } else if (clipText.isNotEmpty()) {
                                            applyAndroidClipboard(clipText)
                                        }
                                    }
                                }
                                "peer.access_changed" -> {
                                    val ro = msg.optJSONObject("params")?.optBoolean("readonly", false) ?: false
                                    updateHostMetadata(host.macId, readonly = ro)
                                }
                                "peer.unlinked" -> {
                                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                                    done.complete(Unit)
                                }
                            }
                        }
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (code == 4003 || reason.contains("Unlinked", ignoreCase = true) || reason.contains("Invalid token", ignoreCase = true)) {
                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                } else if (isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc("Connection closed")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (code == 4003 || reason.contains("Unlinked", ignoreCase = true) || reason.contains("Invalid token", ignoreCase = true)) {
                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                } else if (isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc("Connection closed")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc(t.message ?: "Connection lost")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }
        }

        val wsClient = if (mode == "lan" && targetWs.startsWith("wss://") && host.tlsCertSha256.isNotBlank()) {
            pinnedWsClientForSha(host.tlsCertSha256)
        } else {
            client
        }
        wsClient.newWebSocket(Request.Builder().url(targetWs).build(), listener)
        try {
            done.await()
        } finally {
            if (activeConnectDone === done) {
                activeConnectDone = null
            }
        }
    }

    private fun sendRpcFrame(socket: WebSocket, payload: JSONObject) {
        val wire = sharedKey?.let { CryptoManager.encryptEnvelope(it, payload) } ?: payload
        socket.send(wire.toString())
    }

    suspend fun callMac(method: String, params: JSONObject = JSONObject()): JSONObject {
        val socket = ws ?: throw IllegalStateException("Not connected to device")
        val id = UUID.randomUUID().toString().take(12)
        val def = CompletableDeferred<JSONObject>()
        pendingRpc[id] = def
        sendRpcFrame(socket, JSONObject().put("type", "req").put("id", id).put("method", method).put("params", params))
        val res = withTimeout(30_000) { def.await() }
        if (res.has("error")) {
            throw IllegalStateException(res.getJSONObject("error").optString("message", "RPC error"))
        }
        return res.optJSONObject("result") ?: JSONObject()
    }

    private suspend fun streamMacRangeToOutputStream(
        vpath: String,
        startOffset: Long,
        endInclusive: Long,
        out: OutputStream,
        chunkSize: Int = CHUNK_SIZE,
        concurrency: Int = SLIDING_CONCURRENCY,
        onBytesWritten: (Long) -> Unit = {}
    ) {
        if (endInclusive < startOffset) return
        val window = maxOf(1, concurrency)
        val channel = Channel<Deferred<ByteArray>>(capacity = window - 1)
        coroutineScope {
            val producer = launch {
                try {
                    var cur = startOffset
                    while (cur <= endInclusive) {
                        currentCoroutineContext().ensureActive()
                        val len = minOf(chunkSize.toLong(), endInclusive - cur + 1L).toInt()
                        val off = cur
                        val def = async(Dispatchers.IO) {
                            val res = callMac(
                                "fs.read_chunk",
                                JSONObject().put("path", vpath).put("offset", off).put("length", len)
                            )
                            Base64.decode(res.getString("data_b64"), Base64.DEFAULT)
                        }
                        channel.send(def)
                        cur += len
                    }
                } finally {
                    channel.close()
                }
            }
            try {
                var written = 0L
                for (def in channel) {
                    currentCoroutineContext().ensureActive()
                    val chunk = def.await()
                    if (chunk.isEmpty()) break
                    out.write(chunk)
                    written += chunk.size
                    onBytesWritten(written)
                }
                out.flush()
            } finally {
                producer.cancel()
            }
        }
    }

    private fun parseTotalFromContentRange(header: String?): Long? {
        if (header.isNullOrBlank()) return null
        val slash = header.lastIndexOf('/')
        if (slash < 0) return null
        return header.substring(slash + 1).trim().toLongOrNull()
    }

    private suspend fun downloadMacFileToPart(
        vpath: String,
        partFile: File,
        expectedSize: Long,
        onProgress: (Long, Long) -> Unit = { _, _ -> }
    ) {
        partFile.parentFile?.mkdirs()
        val lanBase = activeLanHttpBase
        val token = activeHost()?.authToken

        if (!lanBase.isNullOrBlank() && !token.isNullOrBlank()) {
            try {
                val httpClient = pinnedClientForCurrentHost()
                var attempt = 0
                while (attempt < 2) {
                    attempt++
                    val existingLen = if (partFile.exists()) partFile.length() else 0L
                    val reqBuilder = Request.Builder()
                        .url("${lanBase.trimEnd('/')}/api/mac/fs/download?path=${Uri.encode(vpath)}")
                        .header("Authorization", "Bearer $token")
                    if (existingLen > 0L) {
                        reqBuilder.header("Range", "bytes=$existingLen-")
                    }
                    var shouldRetryFresh = false
                    httpClient.newCall(reqBuilder.build()).execute().use { resp ->
                        if (resp.code == 416) {
                            val rangeTotal = parseTotalFromContentRange(resp.header("Content-Range"))
                                ?: runCatching {
                                    callMac("fs.stat", JSONObject().put("path", vpath)).optLong("size", -1L)
                                }.getOrNull()?.takeIf { it >= 0L }
                            if (rangeTotal != null && existingLen == rangeTotal) {
                                onProgress(rangeTotal, rangeTotal)
                                return
                            }
                            partFile.delete()
                            shouldRetryFresh = true
                            return@use
                        }
                        if (resp.isSuccessful) {
                            val body = resp.body ?: throw IllegalStateException("Empty body")
                            val append = resp.code == 206 && existingLen > 0L
                            val startOffset = if (append) existingLen else 0L
                            val total = if (resp.code == 206) {
                                parseTotalFromContentRange(resp.header("Content-Range"))
                                    ?: body.contentLength().takeIf { it > 0 }?.let { startOffset + it }
                                    ?: expectedSize.coerceAtLeast(0L)
                            } else {
                                body.contentLength().takeIf { it > 0 } ?: expectedSize.coerceAtLeast(0L)
                            }
                            FileOutputStream(partFile, append).use { fos ->
                                val buf = ByteArray(262144)
                                var copied = startOffset
                                body.byteStream().use { ins ->
                                    while (true) {
                                        currentCoroutineContext().ensureActive()
                                        val n = ins.read(buf)
                                        if (n <= 0) break
                                        fos.write(buf, 0, n)
                                        copied += n
                                        onProgress(copied, total)
                                    }
                                }
                                fos.flush()
                            }
                            return
                        }
                    }
                    if (!shouldRetryFresh) {
                        break
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                // Fall through to resumable E2EE WebSocket RPC sliding-window fallback
            }
        }

        var resumeOffset = if (partFile.exists()) partFile.length() else 0L
        val remoteTotal = if (expectedSize >= 0L && resumeOffset == 0L) {
            expectedSize
        } else {
            val stat = callMac("fs.stat", JSONObject().put("path", vpath))
            stat.optLong("size", expectedSize.coerceAtLeast(0L)).coerceAtLeast(0L)
        }
        if (resumeOffset > remoteTotal) {
            partFile.delete()
            resumeOffset = 0L
        }
        if (remoteTotal == 0L) {
            FileOutputStream(partFile, false).use { it.flush() }
            onProgress(0L, 0L)
            return
        }
        if (resumeOffset == remoteTotal) {
            onProgress(remoteTotal, remoteTotal)
            return
        }

        FileOutputStream(partFile, resumeOffset > 0L).use { fos ->
            streamMacRangeToOutputStream(
                vpath = vpath,
                startOffset = resumeOffset,
                endInclusive = remoteTotal - 1L,
                out = fos
            ) { writtenDelta ->
                onProgress(resumeOffset + writtenDelta, remoteTotal)
            }
        }
    }

    suspend fun downloadMacFileToPhone(vpath: String, fileName: String): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            val dlDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NoBorders")
            dlDir.mkdirs()
            val outFile = File(dlDir, fileName)
            val partFile = File(dlDir, "$fileName.noborders.part")
            downloadMacFileToPart(vpath, partFile, -1L)
            if (outFile.exists()) outFile.delete()
            if (!partFile.renameTo(outFile)) {
                partFile.copyTo(outFile, overwrite = true)
                partFile.delete()
            }
            MediaScannerConnection.scanFile(context, arrayOf(outFile.absolutePath), null, null)
            outFile
        }
    }

    suspend fun fetchThumbnailBitmap(vpath: String, maxSize: Int = 240): Bitmap? = withContext(Dispatchers.IO) {
        val macId = activeHost()?.macId.orEmpty()
        val key = "$macId:$maxSize:$vpath"
        thumbCache.get(key)?.let { return@withContext it }
        try {
            val lanBase = activeLanHttpBase
            val token = activeHost()?.authToken
            val bytes = if (!lanBase.isNullOrBlank() && !token.isNullOrBlank() && maxSize <= 360) {
                val req = Request.Builder()
                    .url("${lanBase.trimEnd('/')}/api/mac/fs/thumbnail?path=${Uri.encode(vpath)}")
                    .header("Authorization", "Bearer $token")
                    .build()
                pinnedClientForCurrentHost().newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) resp.body?.bytes() else null
                }
            } else null

            val finalBytes = bytes ?: run {
                val res = callMac(
                    "fs.thumbnail",
                    JSONObject().put("path", vpath).put("max_size", maxSize)
                )
                Base64.decode(res.getString("data_b64"), Base64.DEFAULT)
            }

            val bmp = BitmapFactory.decodeByteArray(finalBytes, 0, finalBytes.size)
            if (bmp != null) {
                thumbCache.put(key, bmp)
            }
            bmp
        } catch (_: Exception) {
            null
        }
    }

    suspend fun cacheMacFileForPreview(
        vpath: String,
        fileName: String,
        expectedSize: Long = -1L,
        onProgress: (Long, Long) -> Unit = { _, _ -> }
    ): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            val previewRoot = File(context.cacheDir, "preview")
            previewRoot.mkdirs()
            prunePreviewCacheIfNeeded(previewRoot, maxBytes = 250L * 1024L * 1024L)

            val hashInput = "${activeHost()?.macId.orEmpty()}:$vpath"
            val hashBytes = MessageDigest.getInstance("SHA-256").digest(hashInput.toByteArray(Charsets.UTF_8))
            val folderKey = hashBytes.take(8).joinToString("") { "%02x".format(it) }
            val safeName = fileName.replace('/', '_').replace('\\', '_').ifBlank { "file.bin" }
            val itemDir = File(previewRoot, folderKey)
            itemDir.mkdirs()
            val target = File(itemDir, safeName)

            if (target.exists() && expectedSize >= 0 && target.length() == expectedSize) {
                onProgress(expectedSize, expectedSize)
                return@runCatching target
            }

            val part = File(itemDir, "$safeName.noborders.part")
            downloadMacFileToPart(vpath, part, expectedSize, onProgress)
            if (target.exists()) target.delete()
            if (!part.renameTo(target)) {
                part.copyTo(target, overwrite = true)
                part.delete()
            }
            target
        }
    }

    private fun prunePreviewCacheIfNeeded(root: File, maxBytes: Long) {
        try {
            val files = root.walkTopDown().filter { it.isFile }.toList()
            var total = files.sumOf { it.length() }
            if (total <= maxBytes) return
            for (f in files.sortedBy { it.lastModified() }) {
                if (total <= maxBytes * 3 / 4) break
                val sz = f.length()
                if (f.delete()) total -= sz
            }
        } catch (_: Exception) {}
    }

    suspend fun getStreamingMediaUrl(vpath: String, fileName: String, size: Long, mime: String): String =
        withContext(Dispatchers.IO) {
            val port = ensureMediaProxyPort()
            val safeName = Uri.encode(fileName.ifBlank { "media.bin" })
            "http://127.0.0.1:$port/media/$safeName?path=${Uri.encode(vpath)}&size=$size&mime=${Uri.encode(mime)}"
        }

    private fun ensureMediaProxyPort(): Int {
        synchronized(mediaProxyLock) {
            val existing = mediaProxyServer
            if (existing != null && !existing.isClosed && mediaProxyPort > 0) {
                return mediaProxyPort
            }
            val server = ServerSocket(0, 32, InetAddress.getByName("127.0.0.1"))
            mediaProxyServer = server
            mediaProxyPort = server.localPort
            Thread({
                while (!server.isClosed) {
                    try {
                        val clientSock = server.accept()
                        mediaProxyExecutor.execute { handleMediaProxyClient(clientSock) }
                    } catch (_: Exception) {
                        if (server.isClosed) break
                    }
                }
            }, "noborders-media-proxy").apply { isDaemon = true }.start()
            return mediaProxyPort
        }
    }

    private fun handleMediaProxyClient(socket: Socket) {
        socket.use { sock ->
            try {
                sock.soTimeout = 15_000
                val ins = BufferedInputStream(sock.getInputStream())
                val headerBytes = ByteArray(16384)
                var headerLen = 0
                while (headerLen < headerBytes.size) {
                    val b = ins.read()
                    if (b == -1) break
                    headerBytes[headerLen++] = b.toByte()
                    if (headerLen >= 4 &&
                        headerBytes[headerLen - 4] == '\r'.code.toByte() &&
                        headerBytes[headerLen - 3] == '\n'.code.toByte() &&
                        headerBytes[headerLen - 2] == '\r'.code.toByte() &&
                        headerBytes[headerLen - 1] == '\n'.code.toByte()
                    ) {
                        break
                    }
                }
                if (headerLen == 0) return

                val headerText = String(headerBytes, 0, headerLen, Charsets.US_ASCII)
                val lines = headerText.split("\r\n").filter { it.isNotEmpty() }
                if (lines.isEmpty()) return

                val reqParts = lines[0].split(' ')
                if (reqParts.size < 2) return
                val method = reqParts[0].uppercase(Locale.ROOT)
                val target = reqParts[1]

                val parsedUri = Uri.parse("http://127.0.0.1$target")
                val vpath = parsedUri.getQueryParameter("path")
                if (vpath.isNullOrBlank()) {
                    sock.getOutputStream().write("HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n".toByteArray())
                    return
                }
                var totalSize = parsedUri.getQueryParameter("size")?.toLongOrNull() ?: -1L
                var mime = parsedUri.getQueryParameter("mime")?.takeIf { it.isNotBlank() } ?: "application/octet-stream"
                if (totalSize < 0) {
                    val stat = runBlocking { callMac("fs.stat", JSONObject().put("path", vpath)) }
                    totalSize = stat.optLong("size", 0L)
                    if (mime == "application/octet-stream") {
                        mime = stat.optString("mime", mime)
                    }
                }

                var rangeHeader: String? = null
                for (line in lines.drop(1)) {
                    val idx = line.indexOf(':')
                    if (idx > 0 && line.substring(0, idx).trim().equals("Range", ignoreCase = true)) {
                        rangeHeader = line.substring(idx + 1).trim()
                        break
                    }
                }

                var start = 0L
                var end = if (totalSize > 0) totalSize - 1 else 0L
                var isPartial = false

                if (!rangeHeader.isNullOrBlank() && rangeHeader.startsWith("bytes=") && totalSize > 0) {
                    val spec = rangeHeader.removePrefix("bytes=").substringBefore(',').trim()
                    val dash = spec.indexOf('-')
                    if (dash >= 0) {
                        val sPart = spec.substring(0, dash).trim()
                        val ePart = spec.substring(dash + 1).trim()
                        if (sPart.isEmpty() && ePart.isNotEmpty()) {
                            val suffixLen = ePart.toLongOrNull() ?: 0L
                            start = (totalSize - suffixLen).coerceAtLeast(0L)
                            end = totalSize - 1
                        } else {
                            start = sPart.toLongOrNull() ?: 0L
                            end = if (ePart.isNotEmpty()) (ePart.toLongOrNull() ?: (totalSize - 1)) else (totalSize - 1)
                        }
                        if (start >= totalSize || start < 0 || end < start) {
                            sock.getOutputStream().write(
                                "HTTP/1.1 416 Range Not Satisfiable\r\nContent-Range: bytes */$totalSize\r\nConnection: close\r\n\r\n".toByteArray()
                            )
                            return
                        }
                        end = end.coerceAtMost(totalSize - 1)
                        isPartial = true
                    }
                }

                val contentLen = if (totalSize > 0) (end - start + 1) else 0L
                val statusLine = if (isPartial) "HTTP/1.1 206 Partial Content" else "HTTP/1.1 200 OK"
                val hdr = buildString {
                    append(statusLine).append("\r\n")
                    append("Content-Type: ").append(mime).append("\r\n")
                    append("Accept-Ranges: bytes\r\n")
                    if (isPartial) {
                        append("Content-Range: bytes ").append(start).append('-').append(end).append('/').append(totalSize).append("\r\n")
                    }
                    append("Content-Length: ").append(contentLen).append("\r\n")
                    append("Connection: close\r\n\r\n")
                }

                val out = sock.getOutputStream()
                out.write(hdr.toByteArray(Charsets.US_ASCII))
                if (method == "HEAD" || contentLen <= 0L) {
                    out.flush()
                    return
                }

                val lanBase = activeLanHttpBase
                val token = activeHost()?.authToken
                var streamedViaHttp = false
                if (!lanBase.isNullOrBlank() && !token.isNullOrBlank()) {
                    try {
                        val req = Request.Builder()
                            .url("${lanBase.trimEnd('/')}/api/mac/fs/download?path=${Uri.encode(vpath)}")
                            .header("Authorization", "Bearer $token")
                            .header("Range", "bytes=$start-$end")
                            .build()
                        pinnedClientForCurrentHost().newCall(req).execute().use { resp ->
                            if (resp.code == 206 || (resp.code == 200 && start == 0L)) {
                                val body = resp.body
                                if (body != null) {
                                    val buf = ByteArray(262144)
                                    body.byteStream().use { bodyStream ->
                                        while (true) {
                                            val n = bodyStream.read(buf)
                                            if (n <= 0) break
                                            out.write(buf, 0, n)
                                        }
                                    }
                                    out.flush()
                                    streamedViaHttp = true
                                }
                            }
                        }
                    } catch (_: Exception) {
                    }
                }

                if (!streamedViaHttp) {
                    runBlocking {
                        streamMacRangeToOutputStream(vpath, start, end, out)
                    }
                }
            } catch (_: Exception) {
                // Socket close / seek abort from media player is expected
            }
        }
    }

    private fun readChunkUpTo(ins: InputStream, targetBytes: Int): ByteArray {
        val buf = ByteArray(targetBytes)
        var totalRead = 0
        while (totalRead < targetBytes) {
            val n = ins.read(buf, totalRead, targetBytes - totalRead)
            if (n <= 0) break
            totalRead += n
        }
        return if (totalRead == targetBytes) buf else buf.copyOf(totalRead)
    }

    private fun skipFully(ins: InputStream, bytesToSkip: Long) {
        var remaining = bytesToSkip
        val skipBuf = ByteArray(65536)
        while (remaining > 0L) {
            val skipped = ins.skip(remaining)
            if (skipped > 0L) {
                remaining -= skipped
            } else {
                val r = ins.read(skipBuf, 0, minOf(skipBuf.size.toLong(), remaining).toInt())
                if (r <= 0) break
                remaining -= r
            }
        }
    }

    private suspend fun uploadSingleFile(
        uri: Uri,
        displayName: String,
        knownSizeInput: Long,
        targetMacDir: String,
        relativePath: String?
    ): String {
        var knownSize = knownSizeInput
        if (knownSize < 0L) {
            try {
                context.contentResolver.openAssetFileDescriptor(uri, "r")?.use { afd ->
                    if (afd.length >= 0L) knownSize = afd.length
                }
            } catch (_: Exception) {}
        }

        val rawRel = relativePath?.takeIf { it.isNotBlank() } ?: displayName
        val cleanParts = rawRel.replace('\\', '/').split('/').filter { it.isNotBlank() && it != "." && it != ".." }
        val safeBaseName = cleanParts.lastOrNull() ?: displayName.replace('/', '_').replace('\\', '_').ifBlank {
            "upload_${System.currentTimeMillis()}"
        }
        val rel = if (cleanParts.isEmpty()) safeBaseName else cleanParts.joinToString("/")
        val destFolder = targetMacDir.ifEmpty { "downloads" }

        val lanBase = activeLanHttpBase
        val token = activeHost()?.authToken
        if (!lanBase.isNullOrBlank() && !token.isNullOrBlank()) {
            try {
                val streamingBody = object : RequestBody() {
                    override fun contentType() = "application/octet-stream".toMediaType()
                    override fun contentLength(): Long = knownSize
                    override fun writeTo(sink: BufferedSink) {
                        val buf = ByteArray(262144)
                        context.contentResolver.openInputStream(uri)?.use { ins ->
                            while (true) {
                                val n = ins.read(buf)
                                if (n <= 0) break
                                sink.write(buf, 0, n)
                            }
                        } ?: throw IllegalStateException("Cannot read selected file")
                    }
                }
                val multipartBuilder = MultipartBody.Builder().setType(MultipartBody.FORM)
                if (rel != safeBaseName) {
                    multipartBuilder.addFormDataPart("relpath", rel)
                }
                multipartBuilder.addFormDataPart("file", safeBaseName, streamingBody)
                val req = Request.Builder()
                    .url("${lanBase.trimEnd('/')}/api/mac/fs/upload?dir=${Uri.encode(destFolder)}")
                    .header("Authorization", "Bearer $token")
                    .post(multipartBuilder.build())
                    .build()
                pinnedClientForCurrentHost().newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        return rel
                    }
                    if (resp.code == 403) {
                        val errMsg = runCatching {
                            JSONObject(resp.body?.string() ?: "{}").optString("message")
                        }.getOrNull()?.takeIf { it.isNotBlank() } ?: "Upload forbidden (view-only)"
                        throw IllegalStateException(errMsg)
                    }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: IllegalStateException) {
                if (e.message?.contains("view-only", ignoreCase = true) == true ||
                    e.message?.contains("forbidden", ignoreCase = true) == true
                ) {
                    throw e
                }
                // Fall through to resumable WS RPC chunked upload
            } catch (_: Exception) {
                // Fall through to resumable WS RPC chunked upload
            }
        }

        val dstPath = "$destFolder/$rel"
        val parentVp = dstPath.substringBeforeLast('/', "")
        val partPath = if (parentVp.isEmpty()) {
            ".$safeBaseName.noborders.part"
        } else {
            "$parentVp/.$safeBaseName.noborders.part"
        }
        val macId = activeHost()?.macId.orEmpty()
        val transferKey = "$macId|$dstPath|$knownSize"

        var resumeOffset = 0L
        if (knownSize > 0L) {
            val remotePartSize = try {
                callMac("fs.stat", JSONObject().put("path", partPath)).optLong("size", 0L)
            } catch (_: Exception) {
                0L
            }
            if (remotePartSize > 0L && remotePartSize <= knownSize) {
                val savedSafe = transferPrefs.getLong(transferKey, -1L)
                resumeOffset = if (savedSafe >= 0L) {
                    minOf(remotePartSize, savedSafe)
                } else {
                    (remotePartSize - SLIDING_CONCURRENCY.toLong() * CHUNK_SIZE.toLong()).coerceAtLeast(0L)
                }
            }
        }

        if (knownSize == 0L) {
            callMac(
                "fs.write_chunk",
                JSONObject()
                    .put("path", dstPath)
                    .put("offset", 0L)
                    .put("truncate", true)
                    .put("eof", true)
                    .put("total_size", 0L)
                    .put("data_b64", "")
            )
            transferPrefs.edit().remove(transferKey).apply()
            return rel
        }

        if (knownSize > 0L && resumeOffset == knownSize) {
            callMac("fs.move", JSONObject().put("src", partPath).put("dst", dstPath).put("overwrite", true))
            transferPrefs.edit().remove(transferKey).apply()
            return rel
        }

        var confirmedOffset = resumeOffset
        var completed = false
        try {
            context.contentResolver.openInputStream(uri)?.use { ins ->
                if (resumeOffset > 0L) {
                    skipFully(ins, resumeOffset)
                }

                var offset = resumeOffset
                if (resumeOffset == 0L) {
                    val firstChunk = readChunkUpTo(ins, CHUNK_SIZE)
                    if (firstChunk.isEmpty()) {
                        callMac(
                            "fs.write_chunk",
                            JSONObject()
                                .put("path", dstPath)
                                .put("offset", 0L)
                                .put("truncate", true)
                                .put("eof", true)
                                .put("total_size", 0L)
                                .put("data_b64", "")
                        )
                        completed = true
                        transferPrefs.edit().remove(transferKey).apply()
                        return rel
                    }
                    val firstEnd = firstChunk.size.toLong()
                    callMac(
                        "fs.write_chunk",
                        JSONObject()
                            .put("path", partPath)
                            .put("offset", 0L)
                            .put("truncate", true)
                            .put("eof", knownSize >= 0L && firstEnd >= knownSize)
                            .put("total_size", if (knownSize >= 0L) knownSize else firstEnd)
                            .put("data_b64", Base64.encodeToString(firstChunk, Base64.NO_WRAP))
                    )
                    offset = firstEnd
                    confirmedOffset = firstEnd
                }

                val channel = Channel<Deferred<Long>>(capacity = SLIDING_CONCURRENCY - 1)
                coroutineScope {
                    val producer = launch(Dispatchers.IO) {
                        try {
                            while (true) {
                                currentCoroutineContext().ensureActive()
                                val chunk = readChunkUpTo(ins, CHUNK_SIZE)
                                if (chunk.isEmpty()) break
                                val off = offset
                                val endOff = off + chunk.size
                                offset = endOff
                                val isEof = knownSize >= 0L && endOff >= knownSize
                                val def = async(Dispatchers.IO) {
                                    callMac(
                                        "fs.write_chunk",
                                        JSONObject()
                                            .put("path", partPath)
                                            .put("offset", off)
                                            .put("truncate", false)
                                            .put("eof", isEof)
                                            .put("total_size", if (knownSize >= 0L) knownSize else endOff)
                                            .put("data_b64", Base64.encodeToString(chunk, Base64.NO_WRAP))
                                    )
                                    endOff
                                }
                                channel.send(def)
                            }
                        } finally {
                            channel.close()
                        }
                    }

                    try {
                        var lastSavedCheckpoint = confirmedOffset
                        for (def in channel) {
                            currentCoroutineContext().ensureActive()
                            confirmedOffset = def.await()
                            if (knownSize > 0L && confirmedOffset - lastSavedCheckpoint >= 4L * CHUNK_SIZE) {
                                transferPrefs.edit().putLong(transferKey, confirmedOffset).apply()
                                lastSavedCheckpoint = confirmedOffset
                            }
                        }
                    } finally {
                        producer.cancel()
                    }
                }
            } ?: throw IllegalStateException("Cannot read selected file")

            if (knownSize > 0L && confirmedOffset < knownSize) {
                throw IllegalStateException("Upload incomplete ($confirmedOffset / $knownSize bytes)")
            }
            callMac("fs.move", JSONObject().put("src", partPath).put("dst", dstPath).put("overwrite", true))
            completed = true
            transferPrefs.edit().remove(transferKey).apply()
            return rel
        } finally {
            if (!completed && knownSize > 0L && confirmedOffset > 0L) {
                transferPrefs.edit().putLong(transferKey, confirmedOffset).apply()
            }
        }
    }

    suspend fun uploadUriToMac(
        uri: Uri,
        targetMacDir: String,
        relativePath: String? = null
    ): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            var fileName = "upload_${System.currentTimeMillis()}"
            var knownSize = -1L
            context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && cursor.moveToFirst()) {
                    cursor.getString(idx)?.takeIf { it.isNotBlank() }?.let { fileName = it }
                }
                val szIdx = cursor.getColumnIndex(OpenableColumns.SIZE)
                if (szIdx >= 0 && !cursor.isNull(szIdx)) {
                    knownSize = cursor.getLong(szIdx)
                }
            }
            uploadSingleFile(uri, fileName, knownSize, targetMacDir, relativePath)
        }
    }

    suspend fun uploadFolderToMac(
        treeUri: Uri,
        targetMacDir: String,
        onProgress: (Int, Int, String) -> Unit = { _, _, _ -> }
    ): Result<Int> = withContext(Dispatchers.IO) {
        runCatching {
            val rootDocId = DocumentsContract.getTreeDocumentId(treeUri)
            var rootFolderName = "UploadedFolder"
            val rootDocUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, rootDocId)
            context.contentResolver.query(
                rootDocUri,
                arrayOf(DocumentsContract.Document.COLUMN_DISPLAY_NAME),
                null,
                null,
                null
            )?.use { c ->
                val idx = c.getColumnIndex(DocumentsContract.Document.COLUMN_DISPLAY_NAME)
                if (idx >= 0 && c.moveToFirst()) {
                    c.getString(idx)?.trim()?.takeIf { it.isNotEmpty() }?.let {
                        rootFolderName = it.replace('/', '_').replace('\\', '_')
                    }
                }
            }

            val files = mutableListOf<TreeUploadFile>()
            val emptyDirs = mutableListOf<String>()
            val queue = ArrayDeque<Pair<String, String>>()
            queue.addLast(rootDocId to rootFolderName)

            val projection = arrayOf(
                DocumentsContract.Document.COLUMN_DOCUMENT_ID,
                DocumentsContract.Document.COLUMN_DISPLAY_NAME,
                DocumentsContract.Document.COLUMN_MIME_TYPE,
                DocumentsContract.Document.COLUMN_SIZE
            )

            while (queue.isNotEmpty()) {
                currentCoroutineContext().ensureActive()
                val (parentId, relPrefix) = queue.removeFirst()
                val childrenUri = DocumentsContract.buildChildDocumentsUriUsingTree(treeUri, parentId)
                var hasChild = false
                context.contentResolver.query(childrenUri, projection, null, null, null)?.use { cursor ->
                    val idIdx = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_DOCUMENT_ID)
                    val nameIdx = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_DISPLAY_NAME)
                    val mimeIdx = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_MIME_TYPE)
                    val sizeIdx = cursor.getColumnIndex(DocumentsContract.Document.COLUMN_SIZE)
                    while (cursor.moveToNext()) {
                        hasChild = true
                        val cid = if (idIdx >= 0) cursor.getString(idIdx) else null
                        val cname = if (nameIdx >= 0) cursor.getString(nameIdx) else null
                        val cmime = if (mimeIdx >= 0) cursor.getString(mimeIdx) else ""
                        val csize = if (sizeIdx >= 0 && !cursor.isNull(sizeIdx)) cursor.getLong(sizeIdx) else -1L
                        if (cid.isNullOrBlank() || cname.isNullOrBlank()) continue
                        val safeName = cname.replace('/', '_').replace('\\', '_')
                        val childRel = "$relPrefix/$safeName"
                        if (cmime == DocumentsContract.Document.MIME_TYPE_DIR) {
                            queue.addLast(cid to childRel)
                        } else {
                            val fileUri = DocumentsContract.buildDocumentUriUsingTree(treeUri, cid)
                            files.add(TreeUploadFile(fileUri, childRel, safeName, csize))
                        }
                    }
                }
                if (!hasChild) {
                    emptyDirs.add(relPrefix)
                }
            }

            val destFolder = targetMacDir.ifEmpty { "downloads" }
            for (dirRel in emptyDirs) {
                currentCoroutineContext().ensureActive()
                runCatching {
                    callMac("fs.mkdir", JSONObject().put("path", "$destFolder/$dirRel").put("exist_ok", true))
                }
            }

            var uploadedCount = 0
            val totalFiles = files.size
            for ((idx, item) in files.withIndex()) {
                currentCoroutineContext().ensureActive()
                onProgress(idx, totalFiles, item.displayName)
                uploadSingleFile(item.uri, item.displayName, item.size, destFolder, item.relativePath)
                uploadedCount++
                onProgress(idx + 1, totalFiles, item.displayName)
            }
            uploadedCount
        }
    }

    fun pushClipboard(text: String) {
        val socket = ws ?: return
        lastPushedClipText = text
        val entry = ClipboardItem(text = text, kind = "text", imageB64 = null)
        _clipboardHistory.value = (listOf(entry) + _clipboardHistory.value.filterNot {
            it.kind == "text" && it.text == text
        }).take(20)
        scope.launch {
            try {
                sendRpcFrame(
                    socket,
                    JSONObject()
                        .put("type", "notify")
                        .put("method", "clipboard.changed")
                        .put("params", JSONObject().put("text", text).put("kind", "text"))
                )
            } catch (_: Exception) {}
        }
    }

    fun pushClipboardIfNew(text: String) {
        val clean = text.trim()
        if (clean.isEmpty() || clean.length > 500_000) return
        if (clean == lastRemoteClipText || clean == lastPushedClipText) return
        pushClipboard(clean)
    }

    suspend fun pushClipboardImageUri(uri: Uri): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val socket = ws ?: throw IllegalStateException("Not connected to device")
            var label = "Image"
            context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && cursor.moveToFirst()) {
                    cursor.getString(idx)?.takeIf { it.isNotBlank() }?.let { label = it }
                }
            }

            val boundsOpts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            context.contentResolver.openInputStream(uri)?.use { ins ->
                BitmapFactory.decodeStream(ins, null, boundsOpts)
            } ?: throw IllegalStateException("Cannot open selected image")

            var sample = 1
            val maxDim = maxOf(boundsOpts.outWidth, boundsOpts.outHeight)
            while (maxDim > 0 && maxDim / sample > 1600 * 2) {
                sample *= 2
            }

            val decoded = context.contentResolver.openInputStream(uri)?.use { ins ->
                BitmapFactory.decodeStream(ins, null, BitmapFactory.Options().apply { inSampleSize = sample })
            } ?: throw IllegalStateException("Cannot decode selected image")

            val scale = minOf(1600f / decoded.width, 1600f / decoded.height, 1f)
            val scaled = if (scale < 1f) {
                Bitmap.createScaledBitmap(
                    decoded,
                    (decoded.width * scale).toInt().coerceAtLeast(1),
                    (decoded.height * scale).toInt().coerceAtLeast(1),
                    true
                )
            } else {
                decoded
            }

            val out = ByteArrayOutputStream()
            val usePng = scaled.hasAlpha()
            var mime = if (usePng) "image/png" else "image/jpeg"
            scaled.compress(if (usePng) Bitmap.CompressFormat.PNG else Bitmap.CompressFormat.JPEG, 88, out)
            if (out.size() > 1_500_000) {
                out.reset()
                mime = "image/jpeg"
                scaled.compress(Bitmap.CompressFormat.JPEG, 80, out)
            }
            if (out.size() > 1_500_000) {
                out.reset()
                scaled.compress(Bitmap.CompressFormat.JPEG, 65, out)
            }
            val bytes = out.toByteArray()
            if (scaled !== decoded) decoded.recycle()
            scaled.recycle()

            val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
            val item = ClipboardItem(text = label, kind = "image", imageB64 = b64)
            _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
                it.kind == "image" && it.imageB64 == b64
            }).take(20)

            sendRpcFrame(
                socket,
                JSONObject()
                    .put("type", "notify")
                    .put("method", "clipboard.changed")
                    .put(
                        "params",
                        JSONObject()
                            .put("kind", "image")
                            .put("text", label)
                            .put("image_b64", b64)
                            .put("mime", mime)
                    )
            )
        }
    }

    fun decodeClipboardBitmap(imageB64: String): Bitmap? {
        if (imageB64.isBlank()) return null
        val cacheKey = imageB64.take(64) + ":" + imageB64.length
        clipImageCache.get(cacheKey)?.let { return it }
        return try {
            val bytes = Base64.decode(imageB64, Base64.DEFAULT)
            val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
            var sample = 1
            val maxDim = maxOf(opts.outWidth, opts.outHeight)
            while (maxDim > 0 && maxDim / sample > 1200) {
                sample *= 2
            }
            val bmp = BitmapFactory.decodeByteArray(
                bytes,
                0,
                bytes.size,
                BitmapFactory.Options().apply { inSampleSize = sample }
            )
            if (bmp != null) {
                clipImageCache.put(cacheKey, bmp)
            }
            bmp
        } catch (_: Exception) {
            null
        }
    }

    suspend fun saveClipboardImageToPhone(item: ClipboardItem): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            val b64 = item.imageB64?.takeIf { it.isNotBlank() }
                ?: throw IllegalStateException("No image data")
            val bytes = Base64.decode(b64, Base64.DEFAULT)
            val ext = when {
                bytes.size >= 4 &&
                    bytes[0] == 0x89.toByte() &&
                    bytes[1] == 0x50.toByte() &&
                    bytes[2] == 0x4E.toByte() &&
                    bytes[3] == 0x47.toByte() -> "png"
                bytes.size >= 4 &&
                    bytes[0] == 'G'.code.toByte() &&
                    bytes[1] == 'I'.code.toByte() &&
                    bytes[2] == 'F'.code.toByte() -> "gif"
                bytes.size >= 12 &&
                    bytes[0] == 'R'.code.toByte() &&
                    bytes[1] == 'I'.code.toByte() &&
                    bytes[8] == 'W'.code.toByte() &&
                    bytes[9] == 'E'.code.toByte() -> "webp"
                else -> "jpg"
            }
            val dlDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NoBorders")
            dlDir.mkdirs()
            val outFile = File(dlDir, "clipboard_${System.currentTimeMillis()}.$ext")
            FileOutputStream(outFile).use { fos ->
                fos.write(bytes)
                fos.flush()
            }
            MediaScannerConnection.scanFile(context, arrayOf(outFile.absolutePath), null, null)
            outFile
        }
    }

    private fun applyRemoteClipboardImage(label: String, imageB64: String) {
        val item = ClipboardItem(
            text = label.ifBlank { "Shared Image" },
            kind = "image",
            imageB64 = imageB64
        )
        _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
            it.kind == "image" && it.imageB64 == imageB64
        }).take(20)
    }

    private fun applyAndroidClipboard(text: String) {
        lastRemoteClipText = text.trim()
        val item = ClipboardItem(text = text, kind = "text", imageB64 = null)
        _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
            it.kind == "text" && it.text == text
        }).take(20)
        Handler(Looper.getMainLooper()).post {
            try {
                val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("NoBorders", text))
            } catch (_: Exception) {}
        }
    }
}
