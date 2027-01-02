package com.noborders.app.network

import android.content.Context
import android.graphics.Bitmap
import android.net.Uri
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.storage.AccessPolicy
import com.noborders.app.storage.NoBordersDocumentsProvider
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit

data class SavedHost(
    val macId: String,
    val macName: String,
    val authToken: String,
    val sharedKeyB64: String? = null,
    val tlsCertSha256: String = "",
    val lanUrls: List<String> = emptyList(),
    val relayUrl: String = "",
    val readonly: Boolean = true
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
    val readonly: Boolean = true
)

class HybridConnectionManager private constructor(private val context: Context) {
    companion object {
        const val EXTRA_OPEN_UPDATE_PROMPT = AppUpdater.EXTRA_OPEN_UPDATE_PROMPT

        internal fun parseSemverParts(raw: String): Pair<List<Int>, String> =
            AppUpdater.parseSemverParts(raw)

        internal fun isNewerVersion(current: String, candidate: String): Boolean =
            AppUpdater.isNewerVersion(current, candidate)

        internal fun shouldNotifyUpdate(
            latestVersion: String,
            skippedVersion: String?,
            lastNotifiedVersion: String?
        ): Boolean = AppUpdater.shouldNotifyUpdate(latestVersion, skippedVersion, lastNotifiedVersion)

        internal fun isSigningDigestCompatible(
            installedDigests: Set<String>,
            candidateDigests: Set<String>
        ): Boolean = AppUpdater.isSigningDigestCompatible(installedDigests, candidateDigests)

        internal fun shouldSurfaceUpdateDialog(
            latestVersion: String,
            force: Boolean,
            skippedVersion: String?,
            dismissedPromptVersion: String?
        ): Boolean = AppUpdater.shouldSurfaceUpdateDialog(latestVersion, force, skippedVersion, dismissedPromptVersion)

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

    private val pairingClient = PairingClient(
        context = context,
        prefs = prefs,
        keyPair = keyPair,
        storageHandler = storageHandler,
        baseClient = client,
        transferClient = transferClient
    )

    private val wsTransport = WsTransport(
        context = context,
        client = client,
        pairingClient = pairingClient,
        storageHandler = storageHandler,
        scope = scope
    )

    private val streamTransfer = StreamTransfer(
        context = context,
        transferPrefs = transferPrefs,
        storageHandler = storageHandler,
        pairingClient = pairingClient,
        scope = scope,
        activeLanHttpBaseProvider = { wsTransport.activeLanHttpBase },
        callMacFn = { method, params -> wsTransport.callMac(method, params) }
    )

    private val appUpdater = AppUpdater(
        context = context,
        prefs = prefs,
        updateCheckClient = updateCheckClient,
        transferClient = transferClient,
        pinnedClientProvider = { pairingClient.pinnedClientForCurrentHost() },
        activeLanHttpBaseProvider = { wsTransport.activeLanHttpBase },
        savedHostsProvider = { pairingClient.savedHosts.value },
        activeAuthTokenProvider = { pairingClient.activeHost()?.authToken },
        scope = scope
    )

    val savedHosts: StateFlow<List<SavedHost>> = pairingClient.savedHosts
    val state: StateFlow<ConnectionState> = wsTransport.state
    val clipboardHistory: StateFlow<List<ClipboardItem>> = wsTransport.clipboardHistory
    val updateState: StateFlow<AppUpdateState> = appUpdater.updateState

    init {
        wsTransport.streamPushHandler = { params -> streamTransfer.handleStreamPush(params) }
        wsTransport.onCacheReset = { streamTransfer.clearCaches() }

        scope.launch {
            state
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
                runCatching { appUpdater.checkForAppUpdate(force = false) }
                delay(AppUpdater.UPDATE_POLL_INTERVAL_MS)
            }
        }
    }

    fun getDefaultAccessPolicy(): AccessPolicy = storageHandler.getDefaultPolicy()
    fun setDefaultAccessPolicy(policy: AccessPolicy) {
        storageHandler.setDefaultPolicy(policy)
        pairingClient.recordRecentOption("Default File Access")
    }

    fun getHostAccessPolicy(macId: String): AccessPolicy = storageHandler.getHostPolicy(macId)
    fun setHostAccessPolicy(macId: String, policy: AccessPolicy) {
        storageHandler.setHostPolicy(macId, policy)
        pairingClient.recordRecentOption("Device File Access")
    }

    fun listShareableEntries(vpath: String): List<Triple<String, String, Boolean>> =
        storageHandler.listDirUnfiltered(vpath)

    fun getDeviceName(): String = pairingClient.getDeviceName()
    fun setDeviceName(name: String) = pairingClient.setDeviceName(name)
    fun isAutoClipboardSyncEnabled(): Boolean = pairingClient.isAutoClipboardSyncEnabled()
    fun setAutoClipboardSyncEnabled(enabled: Boolean) {
        pairingClient.setAutoClipboardSyncEnabled(enabled)
    }
    fun getRecentOptions(): List<String> = pairingClient.getRecentOptions()
    fun recordRecentOption(label: String) = pairingClient.recordRecentOption(label)
    fun shouldPromptInitialPermissions(): Boolean = pairingClient.shouldPromptInitialPermissions()
    fun markInitialPermissionsPrompted() = pairingClient.markInitialPermissionsPrompted()

    fun pinnedClientForCurrentHost(): OkHttpClient = pairingClient.pinnedClientForCurrentHost()
    internal fun activeHost(): SavedHost? = pairingClient.activeHost()
    fun isPaired(): Boolean = pairingClient.isPaired()

    suspend fun pairWithQrUrl(qrText: String): Result<Unit> =
        pairingClient.pairWithQrUrl(qrText) { host -> wsTransport.onHostPaired(host) }

    suspend fun pairWithPin(
        pin: String,
        macUrl: String?,
        relayUrl: String?,
        macId: String?
    ): Result<Unit> = pairingClient.pairWithPin(pin, macUrl, relayUrl, macId) { host ->
        wsTransport.onHostPaired(host)
    }

    fun switchHost(macId: String) = wsTransport.switchHost(macId)
    fun unpair(macId: String? = null) = wsTransport.unpair(macId)
    fun start() = wsTransport.start()
    fun stop() {
        wsTransport.stop()
        streamTransfer.shutdown()
    }

    suspend fun callMac(method: String, params: JSONObject = JSONObject()): JSONObject =
        wsTransport.callMac(method, params)

    suspend fun downloadMacFileToPhone(vpath: String, fileName: String): Result<File> =
        streamTransfer.downloadMacFileToPhone(vpath, fileName)

    suspend fun fetchThumbnailBitmap(vpath: String, maxSize: Int = 240): Bitmap? =
        streamTransfer.fetchThumbnailBitmap(vpath, maxSize)

    suspend fun cacheMacFileForPreview(
        vpath: String,
        fileName: String,
        expectedSize: Long = -1L,
        onProgress: (Long, Long) -> Unit = { _, _ -> }
    ): Result<File> = streamTransfer.cacheMacFileForPreview(vpath, fileName, expectedSize, onProgress)

    fun acquireMediaStreamSession(
        vpath: String,
        fileName: String,
        size: Long,
        mtime: Double,
        mime: String
    ): MediaStreamBlockSession = streamTransfer.acquireMediaStreamSession(vpath, fileName, size, mtime, mime)

    fun releaseMediaStreamSession(session: MediaStreamBlockSession) =
        streamTransfer.releaseMediaStreamSession(session)

    suspend fun resolveDocumentStreamingUrl(uri: Uri): Pair<String, String>? =
        streamTransfer.resolveDocumentStreamingUrl(uri)

    suspend fun getStreamingMediaUrl(
        vpath: String,
        fileName: String,
        size: Long,
        mime: String,
        mtime: Double = 0.0
    ): String = streamTransfer.getStreamingMediaUrl(vpath, fileName, size, mime, mtime)

    suspend fun mintMediaToken(
        vpath: String,
        side: String = "mac",
        peerId: String? = null,
        ttlSeconds: Int = 300
    ): String? = streamTransfer.mintMediaToken(vpath, side, peerId, ttlSeconds)

    suspend fun buildRedactedDebugInfo(
        hasAllFilesPerm: Boolean,
        batteryOk: Boolean,
        notifOk: Boolean,
        cameraOk: Boolean
    ): String = withContext(Dispatchers.IO) {
        val st = wsTransport.state.value
        val upd = appUpdater.updateState.value
        val defaultPol = storageHandler.getDefaultPolicy()
        val hosts = pairingClient.savedHosts.value

        val root = JSONObject()
            .put("platform", "android")
            .put("app_version", upd.currentVersion)
            .put("app_version_code", upd.currentVersionCode)
            .put(
                "device",
                JSONObject()
                    .put("name", pairingClient.getDeviceName())
                    .put("model", pairingClient.getDeviceModel())
                    .put("android_release", android.os.Build.VERSION.RELEASE ?: "")
                    .put("sdk_int", android.os.Build.VERSION.SDK_INT)
            )
            .put(
                "connection",
                JSONObject()
                    .put("paired", st.paired)
                    .put("connected", st.connected)
                    .put("transport", st.transport)
                    .put("status", st.statusText)
                    .put("active_mac_id", st.macId)
                    .put("active_mac_name", st.macName)
                    .put("readonly", st.readonly)
            )
            .put(
                "permissions",
                JSONObject()
                    .put("all_files", hasAllFilesPerm)
                    .put("battery_unrestricted", batteryOk)
                    .put("notifications", notifOk)
                    .put("camera", cameraOk)
            )
            .put(
                "default_access_policy",
                JSONObject()
                    .put("readonly", defaultPol.readonly)
                    .put("allowed_roots_count", defaultPol.allowedRoots?.size ?: 0)
                    .put("allowed_paths_count", defaultPol.allowedPaths?.size ?: 0)
                    .put("denied_paths_count", defaultPol.deniedPaths.size)
            )

        val hostArr = JSONArray()
        for (h in hosts) {
            hostArr.put(
                JSONObject()
                    .put("mac_id", h.macId)
                    .put("mac_name", h.macName)
                    .put("readonly", h.readonly)
                    .put("lan_urls", JSONArray(h.lanUrls))
                    .put("relay_url", h.relayUrl)
                    .put("has_tls_pin", h.tlsCertSha256.isNotBlank())
                    .put("tls_pin_prefix", h.tlsCertSha256.take(12))
                    .put("has_shared_key", !h.sharedKeyB64.isNullOrBlank())
            )
        }
        root.put("saved_hosts", hostArr)

        val hubDiag = fetchHubDiagnosticsIfConnected()
        if (hubDiag != null) {
            root.put("hub_diagnostics", hubDiag)
        }

        root.toString(2)
    }

    private fun fetchHubDiagnosticsIfConnected(): Any? {
        if (!wsTransport.state.value.connected) return null
        val host = pairingClient.activeHost() ?: return null
        val token = host.authToken.takeIf { it.isNotBlank() } ?: return null
        val lanBase = wsTransport.activeLanHttpBase?.trimEnd('/')
        val diagUrl: String
        val diagClient: OkHttpClient
        if (!lanBase.isNullOrBlank()) {
            diagUrl = "$lanBase/api/diagnostics"
            diagClient = pairingClient.pinnedClientForCurrentHost()
        } else if (host.relayUrl.isNotBlank() && host.macId.isNotBlank()) {
            diagUrl = "${host.relayUrl.trimEnd('/')}/r/${host.macId}/api/diagnostics"
            diagClient = client
        } else {
            return null
        }

        return runCatching {
            val shortClient = diagClient.newBuilder()
                .callTimeout(2500, TimeUnit.MILLISECONDS)
                .build()
            val req = Request.Builder()
                .url(diagUrl)
                .header("Authorization", "Bearer $token")
                .get()
                .build()
            shortClient.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val raw = resp.body?.string()?.trim().orEmpty()
                if (raw.isEmpty()) return@use null
                runCatching { redactJsonObject(JSONObject(raw)) }.getOrNull() ?: raw
            }
        }.getOrNull()
    }

    private fun redactJsonObject(obj: JSONObject): JSONObject {
        val out = JSONObject()
        val keys = obj.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val lower = k.lowercase()
            if (lower.contains("token") || lower.contains("shared_key") ||
                lower.contains("secret") || lower.contains("priv") || lower == "pin"
            ) {
                out.put(k, "<redacted>")
            } else {
                when (val v = obj.opt(k)) {
                    is JSONObject -> out.put(k, redactJsonObject(v))
                    is JSONArray -> out.put(k, redactJsonArray(v))
                    else -> out.put(k, v)
                }
            }
        }
        return out
    }

    private fun redactJsonArray(arr: JSONArray): JSONArray {
        val out = JSONArray()
        for (i in 0 until arr.length()) {
            when (val v = arr.opt(i)) {
                is JSONObject -> out.put(redactJsonObject(v))
                is JSONArray -> out.put(redactJsonArray(v))
                else -> out.put(v)
            }
        }
        return out
    }

    suspend fun uploadLocalFileToMac(
        file: File,
        fileName: String,
        targetMacDir: String
    ): Result<String> = streamTransfer.uploadLocalFileToMac(file, fileName, targetMacDir)

    suspend fun uploadUriToMac(
        uri: Uri,
        targetMacDir: String,
        relativePath: String? = null
    ): Result<String> = streamTransfer.uploadUriToMac(uri, targetMacDir, relativePath)

    suspend fun uploadFolderToMac(
        treeUri: Uri,
        targetMacDir: String,
        onProgress: (Int, Int, String) -> Unit = { _, _, _ -> }
    ): Result<Int> = streamTransfer.uploadFolderToMac(treeUri, targetMacDir, onProgress)

    fun pushClipboard(text: String): Boolean = wsTransport.pushClipboard(text)
    fun pushClipboardIfNew(text: String): Boolean = wsTransport.pushClipboardIfNew(text)
    suspend fun pushClipboardImageUri(uri: Uri): Result<Unit> = wsTransport.pushClipboardImageUri(uri)
    fun decodeClipboardBitmap(imageB64: String): Bitmap? = wsTransport.decodeClipboardBitmap(imageB64)
    suspend fun saveClipboardImageToPhone(item: ClipboardItem): Result<File> =
        wsTransport.saveClipboardImageToPhone(item)

    fun checkForAppUpdateIfStale(minIntervalMs: Long = AppUpdater.UPDATE_FOREGROUND_STALE_MS) =
        appUpdater.checkForAppUpdateIfStale(minIntervalMs)

    fun openUpdatePrompt() = appUpdater.openUpdatePrompt()
    fun dismissUpdatePrompt(skipVersion: Boolean = false) = appUpdater.dismissUpdatePrompt(skipVersion)
    fun refreshInstallPermissionState() = appUpdater.refreshInstallPermissionState()

    suspend fun checkForAppUpdate(force: Boolean = false) = appUpdater.checkForAppUpdate(force)
    suspend fun downloadAndInstallUpdate(activityContext: Context) = appUpdater.downloadAndInstallUpdate(activityContext)
    fun installDownloadedApk(context: Context) = appUpdater.installDownloadedApk(context)
}
