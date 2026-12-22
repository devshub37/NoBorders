package com.noborders.app.network

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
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
import android.provider.Settings
import android.util.Base64
import android.util.LruCache
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.storage.AccessPolicy
import com.noborders.app.storage.NoBordersDocumentsProvider
import com.noborders.app.storage.StorageRpcException
import com.noborders.app.storage.StorageRpcHandler
import com.noborders.app.ui.MainActivity
import kotlinx.coroutines.*
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import okhttp3.*
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.io.RandomAccessFile
import java.lang.ref.WeakReference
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

data class AppUpdateState(
    val currentVersion: String,
    val currentVersionCode: Long,
    val checking: Boolean = false,
    val updateAvailable: Boolean = false,
    val latestVersion: String? = null,
    val latestVersionCode: Long? = null,
    val downloadUrl: String? = null,
    val sha256: String? = null,
    val releaseNotesUrl: String? = null,
    val downloading: Boolean = false,
    val progress: Float = 0f,
    val readyApkPath: String? = null,
    val skippedVersion: String? = null,
    val promptPending: Boolean = false,
    val statusMessage: String? = null,
    val errorMessage: String? = null
)

private data class ParsedAppUpdate(
    val latestVersion: String,
    val latestVersionCode: Long?,
    val downloadUrl: String?,
    val sha256: String?,
    val releaseNotesUrl: String?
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
        private const val KEY_DEVICE_NAME = "custom_device_name"
        private const val KEY_RECENT_OPTIONS = "recent_options_json"
        private const val KEY_DID_PROMPT_PERMS = "did_prompt_initial_permissions_v1"
        private const val CHUNK_SIZE = 524_288
        private const val SLIDING_CONCURRENCY = 2
        private const val CHUNK_RPC_CONCURRENCY = 2
        private const val STREAM_PUSH_CONCURRENCY = 6
        private const val STREAM_BUFFER_BYTES = 262_144
        private const val WS_MAX_BUFFERED_BYTES = 4L * 1024L * 1024L
        private const val WS_BACKPRESSURE_TIMEOUT_MS = 60_000L
        private const val RPC_TIMEOUT_MS = 60_000L
        private const val UPDATE_MANIFEST_URL =
            "https://github.com/devshub37/NoBorders/releases/latest/download/noborders-release.json"
        private const val UPDATE_RELEASES_API_URL =
            "https://api.github.com/repos/devshub37/NoBorders/releases/latest"
        private const val UPDATE_CACHE_DIR = "updates"
        private const val UPDATE_APK_FILENAME = "NoBorders-update.apk"
        const val EXTRA_OPEN_UPDATE_PROMPT = "noborders_open_update_prompt"
        private const val KEY_LAST_NOTIFIED_UPDATE_VER = "last_notified_update_version"
        private const val KEY_DISMISSED_UPDATE_PROMPT_VER = "dismissed_update_prompt_version"
        private const val KEY_SKIPPED_UPDATE_VER = "skipped_update_version"
        private const val KEY_LAST_UPDATE_CHECK_MS = "last_update_check_ms"
        private const val UPDATE_POLL_INTERVAL_MS = 15L * 60L * 1000L
        private const val UPDATE_FOREGROUND_STALE_MS = 5L * 60L * 1000L
        private const val UPDATE_CHANNEL_ID = "noborders_updates"
        private const val UPDATE_NOTIFICATION_ID = 4202

        internal fun parseSemverParts(raw: String): Pair<List<Int>, String> {
            val cleaned = raw.trim().removePrefix("v").removePrefix("V").trim()
            if (cleaned.isEmpty()) return listOf(0, 0, 0) to ""
            val dashIdx = cleaned.indexOf('-')
            val core = if (dashIdx >= 0) cleaned.substring(0, dashIdx) else cleaned
            val pre = if (dashIdx >= 0) cleaned.substring(dashIdx + 1).trim().lowercase(Locale.ROOT) else ""
            val numRegex = Regex("^(\\d+)")
            val nums = core.split('.').map { seg ->
                numRegex.find(seg.trim())?.groupValues?.get(1)?.toIntOrNull() ?: 0
            }.toMutableList()
            while (nums.size < 3) nums.add(0)
            return nums to pre
        }

        internal fun isNewerVersion(current: String, candidate: String): Boolean {
            val cleanCand = candidate.trim().removePrefix("v").removePrefix("V").trim()
            if (cleanCand.isEmpty()) return false
            val (curNums, curPre) = parseSemverParts(current)
            val (candNums, candPre) = parseSemverParts(cleanCand)
            val count = maxOf(curNums.size, candNums.size)
            for (i in 0 until count) {
                val curPart = curNums.getOrElse(i) { 0 }
                val candPart = candNums.getOrElse(i) { 0 }
                if (candPart != curPart) {
                    return candPart > curPart
                }
            }
            if (curPre.isNotEmpty() && candPre.isEmpty()) return true
            if (curPre.isEmpty() && candPre.isNotEmpty()) return false
            return candPre > curPre
        }

        internal fun shouldNotifyUpdate(
            latestVersion: String,
            skippedVersion: String?,
            lastNotifiedVersion: String?
        ): Boolean {
            val clean = latestVersion.trim()
            if (clean.isEmpty()) return false
            if (!skippedVersion.isNullOrBlank() && skippedVersion.trim().equals(clean, ignoreCase = true)) {
                return false
            }
            if (!lastNotifiedVersion.isNullOrBlank() && lastNotifiedVersion.trim().equals(clean, ignoreCase = true)) {
                return false
            }
            return true
        }

        internal fun isSigningDigestCompatible(
            installedDigests: Set<String>,
            candidateDigests: Set<String>
        ): Boolean {
            if (installedDigests.isEmpty() || candidateDigests.isEmpty()) return true
            val normInstalled = installedDigests.map { it.trim().replace(":", "").lowercase(Locale.ROOT) }.toSet()
            val normCandidate = candidateDigests.map { it.trim().replace(":", "").lowercase(Locale.ROOT) }.toSet()
            return normInstalled.intersect(normCandidate).isNotEmpty()
        }

        internal fun shouldSurfaceUpdateDialog(
            latestVersion: String,
            force: Boolean,
            skippedVersion: String?,
            dismissedPromptVersion: String?
        ): Boolean {
            val clean = latestVersion.trim()
            if (clean.isEmpty()) return false
            if (force) return true
            if (!skippedVersion.isNullOrBlank() && skippedVersion.trim().equals(clean, ignoreCase = true)) {
                return false
            }
            if (!dismissedPromptVersion.isNullOrBlank() && dismissedPromptVersion.trim().equals(clean, ignoreCase = true)) {
                return false
            }
            return true
        }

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

    fun getDefaultAccessPolicy(): AccessPolicy = storageHandler.getDefaultPolicy()
    fun setDefaultAccessPolicy(policy: AccessPolicy) {
        storageHandler.setDefaultPolicy(policy)
        recordRecentOption("Default File Access")
    }
    fun getHostAccessPolicy(macId: String): AccessPolicy = storageHandler.getHostPolicy(macId)
    fun setHostAccessPolicy(macId: String, policy: AccessPolicy) {
        storageHandler.setHostPolicy(macId, policy)
        recordRecentOption("Device File Access")
    }
    fun listShareableEntries(vpath: String): List<Triple<String, String, Boolean>> = storageHandler.listDirUnfiltered(vpath)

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

    private fun computeHardwareId(): String {
        return try {
            val aid = Settings.Secure.getString(context.contentResolver, Settings.Secure.ANDROID_ID).orEmpty().trim()
            if (aid.isBlank() || aid == "9774d56d682e549c") return ""
            val digest = MessageDigest.getInstance("SHA-256").digest("android:$aid".toByteArray(Charsets.UTF_8))
            digest.take(16).joinToString("") { "%02x".format(it) }
        } catch (_: Exception) {
            ""
        }
    }

    private fun getDeviceModel(): String {
        val mfr = (Build.MANUFACTURER ?: "").trim()
        val mdl = (Build.MODEL ?: "Android").trim()
        return if (mfr.isNotEmpty() && !mdl.startsWith(mfr, ignoreCase = true)) "$mfr $mdl" else mdl
    }

    private fun mergeDuplicateHosts(hosts: List<SavedHost>): List<SavedHost> {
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
                val mergedUrls = (h.lanUrls + prev.lanUrls).map { it.trim().trimEnd('/') }.filter { it.isNotBlank() }.distinct()
                out[matchIdx] = h.copy(
                    macName = h.macName.ifBlank { prev.macName },
                    tlsCertSha256 = h.tlsCertSha256.ifBlank { prev.tlsCertSha256 },
                    lanUrls = mergedUrls,
                    relayUrl = h.relayUrl.ifBlank { prev.relayUrl },
                    sharedKeyB64 = h.sharedKeyB64 ?: prev.sharedKeyB64
                )
            }
        }
        return out
    }
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val hostLock = Any()

    private val client = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .writeTimeout(45, TimeUnit.SECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private val transferClient = OkHttpClient.Builder()
        .connectTimeout(6, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .writeTimeout(120, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private val updateCheckClient = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(15, TimeUnit.SECONDS)
        .build()

    private val updateCheckMutex = Mutex()

    @Volatile private var cachedPinnedTransfer: Pair<String, OkHttpClient>? = null
    @Volatile private var cachedPinnedWs: Pair<String, OkHttpClient>? = null

    private val pendingRpc = ConcurrentHashMap<String, CompletableDeferred<JSONObject>>()
    private val wsSendMutex = Mutex()
    private val chunkRpcSemaphore = Semaphore(CHUNK_RPC_CONCURRENCY)
    private val streamPushSemaphore = Semaphore(STREAM_PUSH_CONCURRENCY)
    private val thumbCache = LruCache<String, Bitmap>(96)
    private val clipImageCache = LruCache<String, Bitmap>(24)
    private val mediaStreamManager by lazy {
        RemoteMediaStreamManager(
            cacheRootDir = context.cacheDir,
            remoteSource = object : RemoteByteSource {
                override fun isLanAvailable(): Boolean =
                    !activeLanHttpBase.isNullOrBlank() && !activeHost()?.authToken.isNullOrBlank()

                override suspend fun stat(vpath: String): RemoteMediaStat {
                    val res = callMac("fs.stat", JSONObject().put("path", vpath))
                    return RemoteMediaStat(
                        size = res.optLong("size", 0L),
                        mtime = res.optDouble("mtime", 0.0),
                        mime = res.optCleanString("mime", "application/octet-stream").ifBlank { "application/octet-stream" }
                    )
                }

                override suspend fun streamLanRange(
                    vpath: String,
                    startOffset: Long,
                    endInclusive: Long,
                    blockSize: Int,
                    onBlock: suspend (blockIndex: Int, data: ByteArray) -> Unit
                ) {
                    val lanBase = activeLanHttpBase?.trimEnd('/')
                        ?: throw IllegalStateException("LAN transport unavailable")
                    val token = activeHost()?.authToken?.takeIf { it.isNotBlank() }
                        ?: throw IllegalStateException("Missing auth token")
                    val req = Request.Builder()
                        .url("$lanBase/api/mac/fs/download?path=${Uri.encode(vpath)}")
                        .header("Authorization", "Bearer $token")
                        .header("Range", "bytes=$startOffset-$endInclusive")
                        .build()
                    val call = pinnedClientForCurrentHost().newCall(req)
                    val cancelHandle = currentCoroutineContext()[Job]?.invokeOnCompletion { cause ->
                        if (cause != null) call.cancel()
                    }
                    try {
                        call.execute().use { resp ->
                            if (resp.code != 206 && !(resp.code == 200 && startOffset == 0L)) {
                                throw IllegalStateException("HTTP ${resp.code} on LAN range")
                            }
                            val body = resp.body ?: throw IllegalStateException("Empty LAN stream body")
                            val totalExpected = (endInclusive - startOffset + 1L).coerceAtLeast(0L)
                            var bytesFed = 0L
                            var curBlockIdx = (startOffset / blockSize.toLong()).toInt()
                            var blockBuf = ByteArray(blockSize)
                            var blockFill = 0
                            val readBuf = ByteArray(65536)
                            body.byteStream().use { ins ->
                                while (bytesFed < totalExpected) {
                                    currentCoroutineContext().ensureActive()
                                    val toRead = minOf(readBuf.size.toLong(), totalExpected - bytesFed).toInt()
                                    val n = ins.read(readBuf, 0, toRead)
                                    if (n <= 0) break
                                    var srcOff = 0
                                    var rem = n
                                    while (rem > 0) {
                                        val space = blockSize - blockFill
                                        val copy = minOf(space, rem)
                                        System.arraycopy(readBuf, srcOff, blockBuf, blockFill, copy)
                                        blockFill += copy
                                        srcOff += copy
                                        rem -= copy
                                        bytesFed += copy
                                        if (blockFill == blockSize) {
                                            onBlock(curBlockIdx++, blockBuf)
                                            blockBuf = ByteArray(blockSize)
                                            blockFill = 0
                                        }
                                    }
                                }
                            }
                            if (bytesFed < totalExpected) {
                                throw IllegalStateException("Truncated LAN stream ($bytesFed / $totalExpected)")
                            }
                            if (blockFill > 0) {
                                onBlock(curBlockIdx, blockBuf.copyOf(blockFill))
                            }
                        }
                    } finally {
                        cancelHandle?.dispose()
                    }
                }

                override suspend fun readRelayChunk(vpath: String, offset: Long, length: Int): ByteArray {
                    val res = callMac(
                        "fs.read_chunk",
                        JSONObject().put("path", vpath).put("offset", offset).put("length", length)
                    )
                    return Base64.decode(res.getString("data_b64"), Base64.DEFAULT)
                }
            },
            localPreviewLookup = { vpath, fileName, expectedSize ->
                findCachedPreviewFile(vpath, fileName, expectedSize)
            }
        )
    }
    private var mediaProxyServer: ServerSocket? = null
    private var mediaProxyPort: Int = 0
    private val mediaProxyExecutor = Executors.newCachedThreadPool()
    private val mediaProxyLock = Any()
    private val wakeSignal = Channel<Unit>(Channel.CONFLATED)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var wifiNetworkCallback: ConnectivityManager.NetworkCallback? = null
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

    private val _updateState = MutableStateFlow(createInitialUpdateState())
    val updateState: StateFlow<AppUpdateState> = _updateState

    init {
        loadAndMigrateHosts()
        _state.value = loadInitialState()
        scope.launch {
            _state
                .distinctUntilChanged { a, b ->
                    a.paired == b.paired &&
                        a.connected == b.connected &&
                        a.macId == b.macId &&
                        a.macName == b.macName &&
                        a.readonly == b.readonly &&
                        a.transport == b.transport
                }
                .collect {
                    NoBordersDocumentsProvider.notifyRootsChanged(context)
                }
        }
        scope.launch {
            delay(2000L)
            while (isActive) {
                runCatching { checkForAppUpdate(force = false) }
                delay(UPDATE_POLL_INTERVAL_MS)
            }
        }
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
        val deduped = mergeDuplicateHosts(hosts)
        val resolvedActive = when {
            deduped.isEmpty() -> ""
            deduped.any { it.macId == activeMacId } -> activeMacId
            else -> deduped.first().macId
        }
        val active = deduped.firstOrNull { it.macId == resolvedActive }
        storageHandler.setActiveHost(active?.macId)
        val ed = prefs.edit()
            .putString(KEY_SAVED_HOSTS, serializeHosts(deduped))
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
        _savedHosts.value = deduped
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

    internal fun activeHost(): SavedHost? {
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
        val hwId = computeHardwareId()
        val bodyJson = JSONObject()
            .put("device_id", deviceId)
            .put("device_name", getDeviceName())
            .put("platform", "android")
            .put("device_model", getDeviceModel())
            .put("client_type", "native")
            .put("ecdh_public_b64", CryptoManager.spkiBase64(keyPair))
        if (hwId.isNotBlank()) bodyJson.put("hardware_id", hwId)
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
            val updated = mergeDuplicateHosts(
                _savedHosts.value.filterNot {
                    it.macId == pairedMacId ||
                        (tlsCertSha256.isNotBlank() && it.tlsCertSha256.equals(tlsCertSha256, ignoreCase = true))
                } + newHost
            )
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
        mediaStreamManager.clearAll()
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
            mediaStreamManager.clearAll()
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
            mediaStreamManager.clearAll()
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
        mediaStreamManager.clearAll()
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
        mediaStreamManager.clearAll()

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
        if (wifiNetworkCallback == null) {
            try {
                val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
                val wifiReq = android.net.NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build()
                val wcb = object : ConnectivityManager.NetworkCallback() {
                    override fun onAvailable(network: Network) {
                        wakeSignal.trySend(Unit)
                    }
                    override fun onLost(network: Network) {
                        wakeSignal.trySend(Unit)
                    }
                }
                cm.registerNetworkCallback(wifiReq, wcb)
                wifiNetworkCallback = wcb
            } catch (_: Exception) {
            }
        }
    }

    private fun unregisterNetworkObserver() {
        val cb = networkCallback
        networkCallback = null
        val wcb = wifiNetworkCallback
        wifiNetworkCallback = null
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        if (cb != null) {
            try { cm?.unregisterNetworkCallback(cb) } catch (_: Exception) {}
        }
        if (wcb != null) {
            try { cm?.unregisterNetworkCallback(wcb) } catch (_: Exception) {}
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
        val authDone = CompletableDeferred<Unit>()
        activeConnectDone = done
        var authenticated = false

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (connectionGen.get() != gen) {
                    try {
                        webSocket.close(1000, "Superseded")
                    } catch (_: Exception) {}
                    authDone.complete(Unit)
                    done.complete(Unit)
                    return
                }
                ws = webSocket
                val hwId = computeHardwareId()
                val devInfo = JSONObject()
                    .put("platform", "android")
                    .put("device_name", getDeviceName())
                    .put("device_model", getDeviceModel())
                    .put("client_type", "native")
                    .put("binary_stream", true)
                    .put("roots", storageHandler.listRootsEntries())
                if (hwId.isNotBlank()) devInfo.put("hardware_id", hwId)
                val auth = JSONObject()
                    .put("type", "peer_auth")
                    .put("token", host.authToken)
                    .put("e2ee", sharedKey != null)
                    .put("device_info", devInfo)
                if (!webSocket.send(auth.toString())) {
                    if (ws === webSocket) ws = null
                    authDone.complete(Unit)
                    done.complete(Unit)
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                scope.launch {
                    if (connectionGen.get() != gen) return@launch
                    val raw = runCatching { JSONObject(text) }.getOrNull() ?: return@launch
                    if (!authenticated) {
                        if (raw.optString("type") == "peer_auth_ok") {
                            authenticated = true
                            authDone.complete(Unit)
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
                            authDone.complete(Unit)
                            handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                            done.complete(Unit)
                        } else {
                            authDone.complete(Unit)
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
                            val isChunkMethod = method == "fs.read_chunk" || method == "fs.write_chunk"
                            val dispatch: suspend () -> Unit = {
                                val resp = try {
                                    val res = if (method == "fs.stream_push") {
                                        handleStreamPush(params)
                                    } else {
                                        storageHandler.handle(method, params)
                                    }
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
                                runCatching { sendRpcFrame(webSocket, resp) }
                            }
                            if (isChunkMethod) {
                                chunkRpcSemaphore.withPermit { dispatch() }
                            } else {
                                dispatch()
                            }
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
                authDone.complete(Unit)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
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
                authDone.complete(Unit)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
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
                authDone.complete(Unit)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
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
        val socketRef = wsClient.newWebSocket(Request.Builder().url(targetWs).build(), listener)
        val authTimeoutJob = scope.launch {
            delay(10_000L)
            if (!authDone.isCompleted && connectionGen.get() == gen) {
                if (ws === socketRef) ws = null
                runCatching { socketRef.cancel() }
                done.complete(Unit)
            }
        }
        try {
            done.await()
        } finally {
            authTimeoutJob.cancel()
            if (activeConnectDone === done) {
                activeConnectDone = null
            }
        }
    }

    private suspend fun sendRpcFrame(socket: WebSocket, payload: JSONObject) {
        val wire = sharedKey?.let { CryptoManager.encryptEnvelope(it, payload) } ?: payload
        val serialized = wire.toString()
        if (serialized.length > 65_536) {
            val deadline = System.currentTimeMillis() + WS_BACKPRESSURE_TIMEOUT_MS
            while (socket.queueSize() > WS_MAX_BUFFERED_BYTES) {
                currentCoroutineContext().ensureActive()
                if (ws !== socket) {
                    throw IOException("WebSocket closed")
                }
                if (System.currentTimeMillis() >= deadline) {
                    throw IOException("WebSocket send queue stalled")
                }
                delay(10L)
            }
        }
        wsSendMutex.withLock {
            if (ws !== socket) {
                throw IOException("WebSocket closed")
            }
            if (!socket.send(serialized)) {
                throw IOException("WebSocket send rejected")
            }
        }
    }

    suspend fun callMac(method: String, params: JSONObject = JSONObject()): JSONObject {
        val socket = ws ?: throw IllegalStateException("Not connected to device")
        val id = UUID.randomUUID().toString().take(12)
        val def = CompletableDeferred<JSONObject>()
        pendingRpc[id] = def
        val res = try {
            sendRpcFrame(socket, JSONObject().put("type", "req").put("id", id).put("method", method).put("params", params))
            withTimeout(RPC_TIMEOUT_MS) { def.await() }
        } finally {
            pendingRpc.remove(id)
        }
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

    private fun handleStreamPush(params: JSONObject): JSONObject {
        val streamId = params.optString("stream_id", "").trim()
        val vpath = params.optString("path", "").trim()
        val start = params.optLong("start", -1L)
        val end = params.optLong("end", -1L)
        if (streamId.isEmpty() || vpath.isEmpty() || start < 0L || end < start) {
            throw StorageRpcException("bad_request", 400, "Invalid stream_push params")
        }
        val lanBase = activeLanHttpBase?.trimEnd('/')
        val token = activeHost()?.authToken
        if (lanBase.isNullOrBlank() || token.isNullOrBlank()) {
            return JSONObject().put("ok", false).put("reason", "lan_unavailable")
        }
        val file = storageHandler.resolveReadableFile(vpath)
        val fileLen = file.length()
        if (start >= fileLen) {
            throw StorageRpcException("bad_request", 400, "Start offset past EOF")
        }
        val safeEnd = minOf(end, fileLen - 1L)
        val totalBytes = safeEnd - start + 1L
        val httpClient = pinnedClientForCurrentHost()
        scope.launch(Dispatchers.IO) {
            streamPushSemaphore.withPermit {
                runCatching {
                    val body = object : RequestBody() {
                        override fun contentType() = "application/octet-stream".toMediaType()
                        override fun contentLength(): Long = totalBytes
                        override fun isOneShot(): Boolean = true
                        override fun writeTo(sink: BufferedSink) {
                            val buf = ByteArray(STREAM_BUFFER_BYTES)
                            RandomAccessFile(file, "r").use { raf ->
                                raf.seek(start)
                                var remaining = totalBytes
                                while (remaining > 0L) {
                                    val want = minOf(buf.size.toLong(), remaining).toInt()
                                    val n = raf.read(buf, 0, want)
                                    if (n <= 0) break
                                    sink.write(buf, 0, n)
                                    remaining -= n.toLong()
                                }
                            }
                        }
                    }
                    val req = Request.Builder()
                        .url("$lanBase/api/stream/${Uri.encode(streamId)}")
                        .header("Authorization", "Bearer $token")
                        .post(body)
                        .build()
                    httpClient.newCall(req).execute().use { /* consume response & return conn to pool */ }
                }
            }
        }
        return JSONObject().put("ok", true).put("bytes", totalBytes)
    }

    private suspend fun waitForLanBase(timeoutMs: Long = 20_000L): String? {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (true) {
            val base = activeLanHttpBase?.trimEnd('/')
            if (!base.isNullOrBlank() && !activeHost()?.authToken.isNullOrBlank()) {
                return base
            }
            if (System.currentTimeMillis() >= deadline) return null
            delay(300L)
        }
    }

    private fun queryResumableUploadOffset(
        httpClient: OkHttpClient,
        lanBase: String,
        token: String,
        destFolder: String,
        rel: String,
        knownSize: Long
    ): Long {
        if (knownSize < 0L) return 0L
        return try {
            val url = "$lanBase/api/mac/fs/upload/status?dir=${Uri.encode(destFolder)}&name=${Uri.encode(rel)}&size=$knownSize"
            val req = Request.Builder()
                .url(url)
                .header("Authorization", "Bearer $token")
                .get()
                .build()
            httpClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return 0L
                val j = JSONObject(resp.body?.string() ?: "{}")
                j.optLong("offset", 0L).coerceIn(0L, knownSize)
            }
        } catch (_: Exception) {
            0L
        }
    }

    private suspend fun downloadMacFileToPart(
        vpath: String,
        partFile: File,
        expectedSize: Long,
        onProgress: (Long, Long) -> Unit = { _, _ -> }
    ) {
        partFile.parentFile?.mkdirs()
        var attempt = 0
        val maxLanAttempts = 8
        while (attempt < maxLanAttempts) {
            val lanBase = waitForLanBase(if (attempt == 0) 2_000L else 15_000L) ?: break
            val token = activeHost()?.authToken ?: break
            attempt++
            try {
                val httpClient = pinnedClientForCurrentHost()
                val existingLen = if (partFile.exists()) partFile.length() else 0L
                val reqBuilder = Request.Builder()
                    .url("$lanBase/api/mac/fs/download?path=${Uri.encode(vpath)}")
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
                            val buf = ByteArray(STREAM_BUFFER_BYTES)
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
                        if (total <= 0L || partFile.length() >= total) {
                            return
                        }
                        throw IOException("Incomplete download (${partFile.length()} / $total)")
                    }
                }
                if (!shouldRetryFresh) {
                    delay(minOf(3_000L, 400L * attempt))
                }
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                if (attempt >= maxLanAttempts) break
                delay(minOf(3_000L, 400L * attempt))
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

    private fun findCachedPreviewFile(vpath: String, fileName: String, expectedSize: Long): File? {
        if (expectedSize <= 0L) return null
        return runCatching {
            val previewRoot = File(context.cacheDir, "preview")
            val hashInput = "${activeHost()?.macId.orEmpty()}:$vpath"
            val hashBytes = MessageDigest.getInstance("SHA-256").digest(hashInput.toByteArray(Charsets.UTF_8))
            val folderKey = hashBytes.take(8).joinToString("") { "%02x".format(it) }
            val safeName = fileName.replace('/', '_').replace('\\', '_').ifBlank { "file.bin" }
            val target = File(File(previewRoot, folderKey), safeName)
            target.takeIf { it.isFile && it.length() == expectedSize }
        }.getOrNull()
    }

    fun acquireMediaStreamSession(
        vpath: String,
        fileName: String,
        size: Long,
        mtime: Double,
        mime: String
    ): MediaStreamBlockSession {
        val macId = activeHost()?.macId.orEmpty()
        return mediaStreamManager.acquireSession(macId, vpath, fileName, size, mtime, mime)
    }

    fun releaseMediaStreamSession(session: MediaStreamBlockSession) {
        mediaStreamManager.releaseSession(session)
    }

    suspend fun resolveDocumentStreamingUrl(uri: Uri): Pair<String, String>? = withContext(Dispatchers.IO) {
        if (uri.authority != "${context.packageName}.documents") return@withContext null
        val docId = runCatching { DocumentsContract.getDocumentId(uri) }.getOrNull() ?: return@withContext null
        val sep = docId.indexOf(':')
        if (sep <= 0) return@withContext null
        val macId = docId.substring(0, sep).trim()
        val vpath = docId.substring(sep + 1).replace('\\', '/').trim().trim('/')
        if (vpath.isEmpty()) return@withContext null
        val active = activeHost() ?: return@withContext null
        if (macId != active.macId) return@withContext null
        val stat = runCatching { callMac("fs.stat", JSONObject().put("path", vpath)) }.getOrNull()
        val name = stat?.optCleanString("name", "")?.ifBlank { vpath.substringAfterLast('/') }
            ?: vpath.substringAfterLast('/')
        val size = stat?.optLong("size", -1L) ?: -1L
        val mtime = stat?.optDouble("mtime", 0.0) ?: 0.0
        val mime = stat?.optCleanString("mime", "application/octet-stream")
            ?.ifBlank { "application/octet-stream" } ?: "application/octet-stream"
        val streamUrl = getStreamingMediaUrl(vpath = vpath, fileName = name, size = size, mime = mime, mtime = mtime)
        streamUrl to name
    }

    suspend fun getStreamingMediaUrl(
        vpath: String,
        fileName: String,
        size: Long,
        mime: String,
        mtime: Double = 0.0
    ): String =
        withContext(Dispatchers.IO) {
            val port = ensureMediaProxyPort()
            val safeName = Uri.encode(fileName.ifBlank { "media.bin" })
            "http://127.0.0.1:$port/media/$safeName?path=${Uri.encode(vpath)}&size=$size&mtime=$mtime&mime=${Uri.encode(mime)}"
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
            var session: MediaStreamBlockSession? = null
            try {
                sock.soTimeout = 45_000
                sock.sendBufferSize = 262_144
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
                val fileName = parsedUri.lastPathSegment ?: vpath.substringAfterLast('/', "media.bin")
                val requestedSize = parsedUri.getQueryParameter("size")?.toLongOrNull() ?: -1L
                val mtime = parsedUri.getQueryParameter("mtime")?.toDoubleOrNull() ?: 0.0
                var mime = parsedUri.getQueryParameter("mime")?.takeIf { it.isNotBlank() } ?: "application/octet-stream"

                session = acquireMediaStreamSession(vpath, fileName, requestedSize, mtime, mime)
                val totalSize = session.ensureSizeBlocking()
                if (mime == "application/octet-stream" && session.mime.isNotBlank()) {
                    mime = session.mime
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

                val buf = ByteArray(131072)
                var pos = start
                while (pos <= end) {
                    val toRead = minOf(buf.size.toLong(), end - pos + 1L).toInt()
                    val n = session.readBlocking(pos, buf, 0, toRead)
                    if (n <= 0) break
                    out.write(buf, 0, n)
                    pos += n
                }
                out.flush()
            } catch (_: Exception) {
                // Socket close / seek abort from external media player is expected
            } finally {
                session?.let { releaseMediaStreamSession(it) }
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

    private suspend fun resolveUploadTargetDir(targetMacDir: String): String {
        val trimmed = targetMacDir.trim().trim('/')
        if (trimmed.isNotEmpty()) return trimmed
        return try {
            val res = callMac("fs.list", JSONObject().put("path", ""))
            val arr = res.optJSONArray("entries")
            var downloadsRoot: String? = null
            var firstWritableRoot: String? = null
            var firstRoot: String? = null
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val obj = arr.optJSONObject(i) ?: continue
                    val p = obj.optString("path", "").trim().trim('/')
                    if (p.isEmpty()) continue
                    if (firstRoot == null) firstRoot = p
                    val ro = obj.optBoolean("readonly", false)
                    if (!ro && firstWritableRoot == null) firstWritableRoot = p
                    if (!ro && p.equals("downloads", ignoreCase = true)) {
                        downloadsRoot = p
                        break
                    }
                }
            }
            downloadsRoot ?: firstWritableRoot ?: firstRoot ?: "downloads"
        } catch (_: Exception) {
            "downloads"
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
        val destFolder = resolveUploadTargetDir(targetMacDir)

        val maxLanAttempts = 8
        var lanAttempt = 0
        while (lanAttempt < maxLanAttempts) {
            val lanBase = waitForLanBase(if (lanAttempt == 0) 2_000L else 15_000L) ?: break
            val token = activeHost()?.authToken ?: break
            lanAttempt++
            try {
                val httpClient = pinnedClientForCurrentHost()
                val startOffset = if (knownSize >= 0L) {
                    queryResumableUploadOffset(httpClient, lanBase, token, destFolder, rel, knownSize)
                } else {
                    0L
                }
                val expectedBodyLen = if (knownSize >= 0L) (knownSize - startOffset).coerceAtLeast(0L) else -1L
                val streamingBody = object : RequestBody() {
                    override fun contentType() = "application/octet-stream".toMediaType()
                    override fun contentLength(): Long = expectedBodyLen
                    override fun isOneShot(): Boolean = true
                    override fun writeTo(sink: BufferedSink) {
                        if (expectedBodyLen == 0L) return
                        val buf = ByteArray(STREAM_BUFFER_BYTES)
                        context.contentResolver.openInputStream(uri)?.use { ins ->
                            if (startOffset > 0L) {
                                skipFully(ins, startOffset)
                            }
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
                val resumableQuery = if (knownSize >= 0L) {
                    "&resumable=1&start_offset=$startOffset&total_size=$knownSize"
                } else {
                    ""
                }
                val req = Request.Builder()
                    .url("$lanBase/api/mac/fs/upload?dir=${Uri.encode(destFolder)}$resumableQuery")
                    .header("Authorization", "Bearer $token")
                    .post(multipartBuilder.build())
                    .build()
                var retryAfterConflict = false
                httpClient.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        return rel
                    }
                    if (resp.code == 403) {
                        val errMsg = runCatching {
                            JSONObject(resp.body?.string() ?: "{}").optString("message")
                        }.getOrNull()?.takeIf { it.isNotBlank() } ?: "Upload forbidden (view-only)"
                        throw IllegalStateException(errMsg)
                    }
                    if (resp.code == 409) {
                        retryAfterConflict = true
                    }
                }
                if (!retryAfterConflict) {
                    delay(minOf(3_000L, 400L * lanAttempt))
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: IllegalStateException) {
                if (e.message?.contains("view-only", ignoreCase = true) == true ||
                    e.message?.contains("forbidden", ignoreCase = true) == true
                ) {
                    throw e
                }
                if (lanAttempt >= maxLanAttempts) break
                delay(minOf(3_000L, 400L * lanAttempt))
            } catch (_: Exception) {
                if (lanAttempt >= maxLanAttempts) break
                delay(minOf(3_000L, 400L * lanAttempt))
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

    suspend fun uploadLocalFileToMac(
        file: File,
        fileName: String,
        targetMacDir: String
    ): Result<String> = scope.async(Dispatchers.IO) {
        runCatching {
            val size = if (file.exists()) file.length() else -1L
            uploadSingleFile(Uri.fromFile(file), fileName, size, targetMacDir, null)
        }
    }.await()

    suspend fun uploadUriToMac(
        uri: Uri,
        targetMacDir: String,
        relativePath: String? = null
    ): Result<String> = scope.async(Dispatchers.IO) {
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
    }.await()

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

    private fun readCurrentAppVersion(): Pair<String, Long> {
        return try {
            val pm = context.packageManager
            val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                pm.getPackageInfo(context.packageName, PackageManager.PackageInfoFlags.of(0L))
            } else {
                @Suppress("DEPRECATION")
                pm.getPackageInfo(context.packageName, 0)
            }
            val verName = info.versionName
                ?.trim()
                ?.removePrefix("v")
                ?.removePrefix("V")
                ?.takeIf { it.isNotBlank() }
                ?: "0.3.0"
            val verCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                info.longVersionCode
            } else {
                @Suppress("DEPRECATION")
                info.versionCode.toLong()
            }
            verName to verCode
        } catch (_: Exception) {
            "0.3.0" to 300L
        }
    }

    private fun createInitialUpdateState(): AppUpdateState {
        val (ver, code) = readCurrentAppVersion()
        val skipped = prefs.getString(KEY_SKIPPED_UPDATE_VER, null)?.trim()?.ifBlank { null }
        return AppUpdateState(
            currentVersion = ver,
            currentVersionCode = code,
            skippedVersion = skipped
        )
    }

    fun checkForAppUpdateIfStale(minIntervalMs: Long = UPDATE_FOREGROUND_STALE_MS) {
        val now = System.currentTimeMillis()
        val lastMs = prefs.getLong(KEY_LAST_UPDATE_CHECK_MS, 0L)
        if (now - lastMs < minIntervalMs) return
        scope.launch {
            runCatching { checkForAppUpdate(force = false) }
        }
    }

    fun openUpdatePrompt() {
        val cur = _updateState.value
        if (cur.updateAvailable && !cur.latestVersion.isNullOrBlank()) {
            _updateState.value = cur.copy(promptPending = true)
        }
    }

    fun dismissUpdatePrompt(skipVersion: Boolean = false) {
        val cur = _updateState.value
        val latest = cur.latestVersion?.trim()?.ifBlank { null }
        val ed = prefs.edit()
        var nextSkipped = cur.skippedVersion
        if (latest != null) {
            ed.putString(KEY_DISMISSED_UPDATE_PROMPT_VER, latest)
            if (skipVersion) {
                ed.putString(KEY_SKIPPED_UPDATE_VER, latest)
                nextSkipped = latest
                cancelUpdateNotification()
            }
        }
        ed.apply()
        _updateState.value = cur.copy(
            skippedVersion = nextSkipped,
            promptPending = false
        )
    }

    private fun cancelUpdateNotification() {
        runCatching {
            val nm = context.getSystemService(NotificationManager::class.java)
            nm?.cancel(UPDATE_NOTIFICATION_ID)
        }
    }

    private fun postUpdateAvailableNotification(latestVersion: String, currentVersion: String) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) return
        }
        val nm = context.getSystemService(NotificationManager::class.java) ?: return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                UPDATE_CHANNEL_ID,
                "App Updates",
                NotificationManager.IMPORTANCE_DEFAULT
            ).apply {
                description = "Alerts when a new version of NoBorders is released"
            }
            nm.createNotificationChannel(channel)
        }
        val openIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
            putExtra(EXTRA_OPEN_UPDATE_PROMPT, true)
        }
        val openPi = PendingIntent.getActivity(
            context,
            UPDATE_NOTIFICATION_ID,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )
        val notification = Notification.Builder(context, UPDATE_CHANNEL_ID)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("NoBorders v$latestVersion available")
            .setContentText("Installed: v$currentVersion. Tap to choose whether to update.")
            .setStyle(
                Notification.BigTextStyle().bigText(
                    "NoBorders v$latestVersion has been published (installed: v$currentVersion). Tap to update now or dismiss."
                )
            )
            .setAutoCancel(true)
            .setContentIntent(openPi)
            .build()
        nm.notify(UPDATE_NOTIFICATION_ID, notification)
    }

    private fun isLocalOrPrivateHost(host: String): Boolean {
        val clean = host.trim().lowercase(Locale.ROOT).trim('[', ']')
        if (clean == "localhost" || clean == "127.0.0.1" || clean == "::1" || clean.endsWith(".local")) {
            return true
        }
        val parts = clean.split('.')
        if (parts.size == 4) {
            val octets = parts.map { it.toIntOrNull() ?: return false }
            if (octets.any { it !in 0..255 }) return false
            val a = octets[0]
            val b = octets[1]
            return a == 10 ||
                (a == 172 && b in 16..31) ||
                (a == 192 && b == 168) ||
                (a == 169 && b == 254) ||
                a == 127
        }
        return false
    }

    private fun isSameHttpOrigin(urlA: String, urlB: String): Boolean {
        val a = urlA.trim().toHttpUrlOrNull() ?: return false
        val b = urlB.trim().toHttpUrlOrNull() ?: return false
        return a.scheme.equals(b.scheme, ignoreCase = true) &&
            a.host.equals(b.host, ignoreCase = true) &&
            a.port == b.port
    }

    private fun isValidUpdateDownloadUrl(rawUrl: String): Boolean {
        val httpUrl = rawUrl.trim().toHttpUrlOrNull() ?: return false
        if (httpUrl.scheme.equals("https", ignoreCase = true) && httpUrl.host.isNotBlank()) {
            return true
        }
        if (httpUrl.scheme.equals("http", ignoreCase = true) &&
            httpUrl.encodedPath == "/download/NoBorders.apk"
        ) {
            val activeLan = activeLanHttpBase?.trimEnd('/')
            val matchesActive = !activeLan.isNullOrBlank() && isSameHttpOrigin(rawUrl, activeLan)
            val matchesSavedLan = _savedHosts.value.any { host ->
                host.lanUrls.any { isSameHttpOrigin(rawUrl, it) }
            }
            return matchesActive || matchesSavedLan || isLocalOrPrivateHost(httpUrl.host)
        }
        return false
    }

    private fun isNewerVersion(current: String, candidate: String): Boolean =
        Companion.isNewerVersion(current, candidate)

    private fun extractAssetFields(
        assetObj: JSONObject?,
        lanBase: String? = null
    ): Triple<String?, String?, Long?> {
        if (assetObj == null) return Triple(null, null, null)
        val rawUrl = assetObj.optCleanString("url").trim().ifBlank { null }
        val resolvedUrl = when {
            rawUrl == null -> null
            rawUrl.startsWith("/") && !lanBase.isNullOrBlank() -> "${lanBase.trimEnd('/')}$rawUrl"
            else -> rawUrl
        }
        val validUrl = resolvedUrl?.takeIf { isValidUpdateDownloadUrl(it) }
        val sha = assetObj.optCleanString("sha256").trim().lowercase(Locale.ROOT).ifBlank { null }
        val vc = if (assetObj.has("version_code") && !assetObj.isNull("version_code")) {
            assetObj.optLong("version_code", -1L).takeIf { it > 0L }
        } else {
            null
        }
        return Triple(validUrl, sha, vc)
    }

    private fun parseManifestUpdate(body: String): ParsedAppUpdate? {
        val root = JSONObject(body)
        val version = root.optCleanString("version")
            .ifBlank { root.optCleanString("tag") }
            .trim()
            .removePrefix("v")
            .removePrefix("V")
        if (version.isBlank()) return null
        val notesUrl = root.optCleanString("release_notes_url").ifBlank { null }
        val androidAsset = root.optJSONObject("assets")?.optJSONObject("android")
        val (url, sha, vc) = extractAssetFields(androidAsset)
        return ParsedAppUpdate(version, vc, url, sha, notesUrl)
    }

    private fun parseGitHubReleaseUpdate(body: String): ParsedAppUpdate? {
        val root = JSONObject(body)
        val version = root.optCleanString("tag_name")
            .trim()
            .removePrefix("v")
            .removePrefix("V")
        if (version.isBlank()) return null
        val notesUrl = root.optCleanString("html_url").ifBlank { null }
        val assets = root.optJSONArray("assets")
        var matched: JSONObject? = null
        if (assets != null) {
            for (i in 0 until assets.length()) {
                val item = assets.optJSONObject(i) ?: continue
                val name = item.optCleanString("name")
                if (name == "NoBorders.apk") {
                    matched = item
                    break
                }
                if (matched == null && name.equals("NoBorders.apk", ignoreCase = true)) {
                    matched = item
                }
            }
        }
        val rawUrl = matched?.optCleanString("browser_download_url")?.trim()?.ifBlank { null }
        val validUrl = rawUrl?.takeIf { isValidUpdateDownloadUrl(it) }
        val digest = matched?.optCleanString("digest")?.trim().orEmpty()
        val sha = if (digest.startsWith("sha256:", ignoreCase = true)) {
            digest.substringAfter(':').trim().lowercase(Locale.ROOT).ifBlank { null }
        } else {
            null
        }
        return ParsedAppUpdate(version, null, validUrl, sha, notesUrl)
    }

    private fun parseLanHostUpdate(body: String, lanBase: String): ParsedAppUpdate? {
        val root = JSONObject(body)
        val version = root.optCleanString("latest_version")
            .ifBlank { root.optCleanString("version") }
            .trim()
            .removePrefix("v")
            .removePrefix("V")
        if (version.isBlank()) return null
        val notesUrl = root.optCleanString("release_notes_url").ifBlank { null }
        val androidAsset = root.optJSONObject("asset")
            ?: root.optJSONObject("assets")?.optJSONObject("android")
        val (url, sha, vc) = extractAssetFields(androidAsset, lanBase)
        return ParsedAppUpdate(version, vc, url, sha, notesUrl)
    }

    private fun fetchUpdatePayload(
        httpClient: OkHttpClient,
        url: String,
        headers: Map<String, String> = emptyMap()
    ): String {
        val builder = Request.Builder().url(url)
        for ((k, v) in headers) {
            builder.header(k, v)
        }
        httpClient.newCall(builder.build()).execute().use { resp ->
            val bodyStr = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw IllegalStateException("HTTP ${resp.code}")
            }
            if (bodyStr.isBlank()) {
                throw IllegalStateException("Empty response")
            }
            return bodyStr
        }
    }

    private fun fileSha256Hex(file: File): String? {
        return try {
            val digest = MessageDigest.getInstance("SHA-256")
            file.inputStream().use { ins ->
                val buf = ByteArray(65536)
                while (true) {
                    val n = ins.read(buf)
                    if (n <= 0) break
                    digest.update(buf, 0, n)
                }
            }
            digest.digest().joinToString("") { "%02x".format(it) }
        } catch (_: Exception) {
            null
        }
    }

    fun refreshInstallPermissionState() {
        val st = _updateState.value
        val readyPath = st.readyApkPath ?: return
        val readyFile = File(readyPath)
        if (!readyFile.isFile || readyFile.length() <= 0L) {
            _updateState.value = st.copy(readyApkPath = null, progress = 0f)
            return
        }
        val canInstall = Build.VERSION.SDK_INT < Build.VERSION_CODES.O ||
            context.packageManager.canRequestPackageInstalls()
        if (canInstall && st.statusMessage == "Allow app installs in Settings, then tap Install") {
            val verLabel = st.latestVersion?.let { "v$it " } ?: ""
            _updateState.value = st.copy(
                statusMessage = "Update ${verLabel}ready to install",
                errorMessage = null
            )
        }
    }

    suspend fun checkForAppUpdate(force: Boolean = false) = withContext(Dispatchers.IO) {
        if (_updateState.value.downloading) return@withContext
        updateCheckMutex.withLock {
            if (_updateState.value.downloading) return@withContext
            val (curVer, curCode) = readCurrentAppVersion()
            _updateState.value = _updateState.value.copy(
                currentVersion = curVer,
                currentVersionCode = curCode,
                checking = true,
                errorMessage = null,
                statusMessage = if (force) "Checking for updates…" else _updateState.value.statusMessage
            )

            var parsed: ParsedAppUpdate? = null
            var lastError: String? = null
            val baseHeaders = mapOf("User-Agent" to "NoBorders/$curVer (Android)")

            try {
                val manifestBody = fetchUpdatePayload(updateCheckClient, UPDATE_MANIFEST_URL, baseHeaders)
                parsed = parseManifestUpdate(manifestBody)
                    ?: throw IllegalStateException("Invalid release manifest")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                lastError = e.message ?: "Manifest check failed"
            }

            if (parsed == null) {
                try {
                    val apiHeaders = baseHeaders + ("Accept" to "application/vnd.github+json")
                    val apiBody = fetchUpdatePayload(updateCheckClient, UPDATE_RELEASES_API_URL, apiHeaders)
                    parsed = parseGitHubReleaseUpdate(apiBody)
                        ?: throw IllegalStateException("Invalid GitHub release payload")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    lastError = e.message ?: lastError ?: "Release check failed"
                }
            }

            if (parsed == null) {
                val lanBase = activeLanHttpBase?.trimEnd('/')
                val token = activeHost()?.authToken
                if (!lanBase.isNullOrBlank() && !token.isNullOrBlank()) {
                    try {
                        val forceFlag = if (force) "&force=1" else ""
                        val lanCheckUrl =
                            "$lanBase/api/app/update/check?platform=android&current_version=${Uri.encode(curVer)}$forceFlag"
                        val lanHeaders = baseHeaders + ("Authorization" to "Bearer $token")
                        val lanBody = fetchUpdatePayload(pinnedClientForCurrentHost(), lanCheckUrl, lanHeaders)
                        parsed = parseLanHostUpdate(lanBody, lanBase)
                            ?: throw IllegalStateException("Invalid host update payload")
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        lastError = e.message ?: lastError ?: "Host update check failed"
                    }
                }
            }

            if (parsed == null) {
                val prev = _updateState.value
                _updateState.value = prev.copy(
                    currentVersion = curVer,
                    currentVersionCode = curCode,
                    checking = false,
                    statusMessage = if (force) null else prev.statusMessage,
                    errorMessage = if (force) "Unable to check for updates (${lastError ?: "offline"})" else null
                )
                return@withContext
            }

            prefs.edit().putLong(KEY_LAST_UPDATE_CHECK_MS, System.currentTimeMillis()).apply()

            val versionCodeNewer = parsed.latestVersionCode != null && parsed.latestVersionCode > curCode
            val semverNewer = isNewerVersion(curVer, parsed.latestVersion)
            val versionIsNewer = versionCodeNewer || semverNewer
            val hasDownload = !parsed.downloadUrl.isNullOrBlank()
            val updateAvailable = versionIsNewer && hasDownload
            val cleanLatest = parsed.latestVersion.trim()

            var skippedVer = prefs.getString(KEY_SKIPPED_UPDATE_VER, null)?.trim()?.ifBlank { null }
            var dismissedVer = prefs.getString(KEY_DISMISSED_UPDATE_PROMPT_VER, null)?.trim()?.ifBlank { null }
            val lastNotifiedVer = prefs.getString(KEY_LAST_NOTIFIED_UPDATE_VER, null)?.trim()?.ifBlank { null }

            val updatesDir = File(context.cacheDir, UPDATE_CACHE_DIR)
            val cachedApk = File(updatesDir, UPDATE_APK_FILENAME)
            var readyPath: String? = null

            if (!updateAvailable) {
                runCatching {
                    cachedApk.delete()
                    File(updatesDir, "$UPDATE_APK_FILENAME.part").delete()
                }
                if (!versionIsNewer) {
                    cancelUpdateNotification()
                }
            } else {
                val prev = _updateState.value
                val sameTarget = prev.readyApkPath == cachedApk.absolutePath &&
                    prev.downloadUrl == parsed.downloadUrl &&
                    prev.latestVersion == parsed.latestVersion
                if (sameTarget && cachedApk.isFile && cachedApk.length() > 0L) {
                    val expectedSha = parsed.sha256
                    val shaMatches = expectedSha.isNullOrBlank() ||
                        fileSha256Hex(cachedApk)?.equals(expectedSha, ignoreCase = true) == true
                    if (shaMatches) {
                        readyPath = cachedApk.absolutePath
                    }
                }
                if (force) {
                    val ed = prefs.edit()
                    if (skippedVer.equals(cleanLatest, ignoreCase = true)) {
                        ed.remove(KEY_SKIPPED_UPDATE_VER)
                        skippedVer = null
                    }
                    if (dismissedVer.equals(cleanLatest, ignoreCase = true)) {
                        ed.remove(KEY_DISMISSED_UPDATE_PROMPT_VER)
                        dismissedVer = null
                    }
                    ed.apply()
                }
                if (shouldNotifyUpdate(cleanLatest, skippedVer, lastNotifiedVer)) {
                    postUpdateAvailableNotification(cleanLatest, curVer)
                    prefs.edit().putString(KEY_LAST_NOTIFIED_UPDATE_VER, cleanLatest).apply()
                }
            }

            val shouldPrompt = updateAvailable && shouldSurfaceUpdateDialog(
                latestVersion = cleanLatest,
                force = force,
                skippedVersion = skippedVer,
                dismissedPromptVersion = dismissedVer
            )

            val status = when {
                readyPath != null -> "Update v${parsed.latestVersion} ready to install"
                updateAvailable -> "Update v${parsed.latestVersion} available"
                versionIsNewer && !hasDownload -> "v${parsed.latestVersion} released — APK not attached yet"
                force -> "You're on the latest version (v$curVer)"
                else -> null
            }

            _updateState.value = AppUpdateState(
                currentVersion = curVer,
                currentVersionCode = curCode,
                checking = false,
                updateAvailable = updateAvailable,
                latestVersion = parsed.latestVersion,
                latestVersionCode = parsed.latestVersionCode,
                downloadUrl = parsed.downloadUrl,
                sha256 = parsed.sha256,
                releaseNotesUrl = parsed.releaseNotesUrl,
                downloading = false,
                progress = if (readyPath != null) 1f else 0f,
                readyApkPath = readyPath,
                skippedVersion = skippedVer,
                promptPending = shouldPrompt,
                statusMessage = status,
                errorMessage = null
            )
        }
    }

    suspend fun downloadAndInstallUpdate(activityContext: Context) = withContext(Dispatchers.IO) {
        val current = _updateState.value
        if (current.downloading) return@withContext

        val existingReady = current.readyApkPath?.let(::File)?.takeIf { it.isFile && it.length() > 0L }
        if (existingReady != null) {
            val expectedSha = current.sha256?.trim()?.lowercase(Locale.ROOT).orEmpty()
            val shaValid = expectedSha.isEmpty() ||
                fileSha256Hex(existingReady)?.equals(expectedSha, ignoreCase = true) == true
            if (shaValid) {
                val weakAct = WeakReference(activityContext)
                withContext(Dispatchers.Main) {
                    installDownloadedApk(weakAct.get() ?: context)
                }
                return@withContext
            } else {
                existingReady.delete()
                _updateState.value = _updateState.value.copy(readyApkPath = null, progress = 0f)
            }
        }

        val url = current.downloadUrl?.trim().orEmpty()
        if (url.isBlank() || !isValidUpdateDownloadUrl(url)) {
            _updateState.value = _updateState.value.copy(
                downloading = false,
                progress = 0f,
                errorMessage = "Invalid or missing APK download URL"
            )
            return@withContext
        }

        val updatesDir = File(context.cacheDir, UPDATE_CACHE_DIR).apply { mkdirs() }
        val partFile = File(updatesDir, "$UPDATE_APK_FILENAME.part")
        val finalFile = File(updatesDir, UPDATE_APK_FILENAME)
        partFile.delete()

        val weakAct = WeakReference(activityContext)
        _updateState.value = _updateState.value.copy(
            downloading = true,
            progress = 0f,
            readyApkPath = null,
            statusMessage = "Downloading v${current.latestVersion ?: "update"}…",
            errorMessage = null
        )

        try {
            val lanBase = activeLanHttpBase?.trimEnd('/')
            val token = activeHost()?.authToken
            val isActiveLan = !lanBase.isNullOrBlank() && isSameHttpOrigin(url, lanBase)
            val httpClient = if (isActiveLan && url.startsWith("https://", ignoreCase = true)) {
                pinnedClientForCurrentHost()
            } else {
                transferClient
            }
            val reqBuilder = Request.Builder()
                .url(url)
                .header("User-Agent", "NoBorders/${current.currentVersion} (Android)")
            if (isActiveLan && !token.isNullOrBlank()) {
                reqBuilder.header("Authorization", "Bearer $token")
            }

            val digest = MessageDigest.getInstance("SHA-256")
            httpClient.newCall(reqBuilder.build()).execute().use { resp ->
                if (!resp.isSuccessful) {
                    throw IllegalStateException("Download failed (HTTP ${resp.code})")
                }
                val body = resp.body ?: throw IllegalStateException("Empty APK response")
                val totalBytes = body.contentLength()
                var downloaded = 0L
                var lastPct = -1

                FileOutputStream(partFile).use { fos ->
                    val buf = ByteArray(65536)
                    body.byteStream().use { ins ->
                        while (true) {
                            currentCoroutineContext().ensureActive()
                            val n = ins.read(buf)
                            if (n <= 0) break
                            fos.write(buf, 0, n)
                            digest.update(buf, 0, n)
                            downloaded += n
                            if (totalBytes > 0L) {
                                val frac = (downloaded.toFloat() / totalBytes.toFloat()).coerceIn(0f, 1f)
                                val pct = (frac * 100f).toInt()
                                if (pct != lastPct) {
                                    lastPct = pct
                                    _updateState.value = _updateState.value.copy(progress = frac)
                                }
                            }
                        }
                    }
                    fos.flush()
                }
                if (downloaded <= 0L) {
                    throw IllegalStateException("Downloaded APK is empty")
                }
            }

            val expectedSha = current.sha256?.trim()?.lowercase(Locale.ROOT).orEmpty()
            if (expectedSha.isNotEmpty()) {
                val actualSha = digest.digest().joinToString("") { "%02x".format(it) }
                if (!actualSha.equals(expectedSha, ignoreCase = true)) {
                    partFile.delete()
                    throw IllegalStateException("APK SHA-256 verification failed")
                }
            }

            if (finalFile.exists()) finalFile.delete()
            if (!partFile.renameTo(finalFile)) {
                partFile.copyTo(finalFile, overwrite = true)
                partFile.delete()
            }

            _updateState.value = _updateState.value.copy(
                downloading = false,
                progress = 1f,
                readyApkPath = finalFile.absolutePath,
                statusMessage = "Update downloaded",
                errorMessage = null
            )

            withContext(Dispatchers.Main) {
                installDownloadedApk(weakAct.get() ?: context)
            }
        } catch (e: CancellationException) {
            partFile.delete()
            _updateState.value = _updateState.value.copy(
                downloading = false,
                progress = 0f,
                statusMessage = null
            )
            throw e
        } catch (e: Exception) {
            partFile.delete()
            _updateState.value = _updateState.value.copy(
                downloading = false,
                progress = 0f,
                statusMessage = null,
                errorMessage = e.message ?: "Update download failed"
            )
        }
    }

    @Suppress("DEPRECATION")
    private fun extractCertDigests(pkgInfo: android.content.pm.PackageInfo?): Set<String> {
        if (pkgInfo == null) return emptySet()
        val sigs = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            val info = pkgInfo.signingInfo ?: return emptySet()
            if (info.hasMultipleSigners()) info.apkContentsSigners else info.signingCertificateHistory
        } else {
            pkgInfo.signatures
        } ?: return emptySet()
        return sigs.mapNotNull { sig ->
            runCatching {
                MessageDigest.getInstance("SHA-256")
                    .digest(sig.toByteArray())
                    .joinToString("") { "%02x".format(it) }
            }.getOrNull()
        }.toSet()
    }

    @Suppress("DEPRECATION")
    private fun hasCompatibleApkSignature(apkFile: File): Boolean {
        return runCatching {
            val pm = context.packageManager
            val flags = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                PackageManager.GET_SIGNING_CERTIFICATES
            } else {
                PackageManager.GET_SIGNATURES
            }
            val installedInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                pm.getPackageInfo(context.packageName, PackageManager.PackageInfoFlags.of(flags.toLong()))
            } else {
                pm.getPackageInfo(context.packageName, flags)
            }
            val archiveInfo = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                pm.getPackageArchiveInfo(apkFile.absolutePath, PackageManager.PackageInfoFlags.of(flags.toLong()))
            } else {
                pm.getPackageArchiveInfo(apkFile.absolutePath, flags)
            }
            isSigningDigestCompatible(
                extractCertDigests(installedInfo),
                extractCertDigests(archiveInfo)
            )
        }.getOrDefault(true)
    }

    fun installDownloadedApk(context: Context) {
        val st = _updateState.value
        val apkFile = st.readyApkPath?.let(::File)?.takeIf { it.isFile && it.length() > 0L }
            ?: File(this.context.cacheDir, "$UPDATE_CACHE_DIR/$UPDATE_APK_FILENAME")
                .takeIf { it.isFile && it.length() > 0L }
        if (apkFile == null) {
            _updateState.value = st.copy(
                readyApkPath = null,
                progress = 0f,
                errorMessage = "Downloaded APK not found — tap Update to download again"
            )
            return
        }

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            !context.packageManager.canRequestPackageInstalls()
        ) {
            _updateState.value = st.copy(
                readyApkPath = apkFile.absolutePath,
                statusMessage = "Allow app installs in Settings, then tap Install",
                errorMessage = null
            )
            val settingsIntent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")
            ).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            try {
                context.startActivity(settingsIntent)
            } catch (_: Exception) {
                try {
                    context.startActivity(
                        Intent(Settings.ACTION_SECURITY_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    )
                } catch (_: Exception) {
                    _updateState.value = _updateState.value.copy(
                        errorMessage = "Open Settings to allow unknown app installs for NoBorders"
                    )
                }
            }
            return
        }

        if (!hasCompatibleApkSignature(apkFile)) {
            val verLabel = st.latestVersion?.takeIf { it.isNotBlank() }?.let { "v$it" } ?: "the latest version"
            _updateState.value = st.copy(
                readyApkPath = null,
                statusMessage = null,
                errorMessage = "Installed app uses a different signing key. Uninstall NoBorders once, then install $verLabel from noborders-beta.vercel.app so future updates install smoothly."
            )
            return
        }

        try {
            val uri = FileProvider.getUriForFile(
                this.context,
                "${this.context.packageName}.fileprovider",
                apkFile
            )
            val installIntent = Intent(Intent.ACTION_VIEW)
                .setDataAndType(uri, "application/vnd.android.package-archive")
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(installIntent)
            _updateState.value = st.copy(
                readyApkPath = apkFile.absolutePath,
                statusMessage = "Installer opened — confirm Update to finish",
                errorMessage = null
            )
        } catch (e: Exception) {
            _updateState.value = st.copy(
                errorMessage = "Unable to launch APK installer: ${e.message ?: "unknown error"}"
            )
        }
    }
}
