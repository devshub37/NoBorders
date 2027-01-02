package com.noborders.app.network

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import com.noborders.app.ui.MainActivity
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.lang.ref.WeakReference
import java.security.MessageDigest
import java.util.Locale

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

internal class AppUpdater(
    private val context: Context,
    private val prefs: SharedPreferences,
    private val updateCheckClient: OkHttpClient,
    private val transferClient: OkHttpClient,
    private val pinnedClientProvider: () -> OkHttpClient,
    private val activeLanHttpBaseProvider: () -> String?,
    private val savedHostsProvider: () -> List<SavedHost>,
    private val activeAuthTokenProvider: () -> String?,
    private val scope: CoroutineScope
) {
    companion object {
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
        const val UPDATE_POLL_INTERVAL_MS = 15L * 60L * 1000L
        const val UPDATE_FOREGROUND_STALE_MS = 5L * 60L * 1000L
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
            val normInstalled = installedDigests
                .map { it.trim().replace(":", "").lowercase(Locale.ROOT) }
                .filter { it.isNotEmpty() }
                .toSet()
            val normCandidate = candidateDigests
                .map { it.trim().replace(":", "").lowercase(Locale.ROOT) }
                .filter { it.isNotEmpty() }
                .toSet()
            if (normInstalled.isEmpty() || normCandidate.isEmpty()) return false
            return normInstalled.intersect(normCandidate).isNotEmpty()
        }

        internal fun isValidSha256Hex(sha256: String?): Boolean {
            val clean = sha256?.trim()?.lowercase(Locale.ROOT).orEmpty()
            return clean.length == 64 && clean.all { it in '0'..'9' || it in 'a'..'f' }
        }

        internal val ANDROID_ABI_ASSET_FILENAMES = mapOf(
            "arm64-v8a" to "NoBorders-arm64-v8a.apk",
            "armeabi-v7a" to "NoBorders-armeabi-v7a.apk"
        )

        internal fun selectPreferredAbi(
            supportedAbis: List<String>,
            availableAbis: Set<String>
        ): String? {
            val normalizedAvailable = availableAbis
                .map { it.trim().lowercase(Locale.ROOT) }
                .filter { it.isNotEmpty() }
                .toSet()
            for (abi in supportedAbis) {
                val norm = abi.trim().lowercase(Locale.ROOT)
                if (norm in normalizedAvailable) return norm
            }
            return null
        }

        internal fun pickAndroidAsset(
            universal: Triple<String?, String?, Long?>,
            abiCandidates: Map<String, Triple<String?, String?, Long?>>,
            supportedAbis: List<String>
        ): Triple<String?, String?, Long?> {
            val preferredAbi = selectPreferredAbi(supportedAbis, abiCandidates.keys) ?: return universal
            val normalizedMap = abiCandidates.entries.associate { (k, v) ->
                k.trim().lowercase(Locale.ROOT) to v
            }
            val abiAsset = normalizedMap[preferredAbi] ?: return universal
            val (abiUrl, abiSha, abiVc) = abiAsset
            val (_, uniSha, uniVc) = universal
            if (abiUrl.isNullOrBlank()) return universal
            if (isValidSha256Hex(uniSha) && !isValidSha256Hex(abiSha)) return universal
            return Triple(abiUrl, abiSha, abiVc ?: uniVc)
        }

        internal fun isAllowedOfficialHttpsHost(host: String): Boolean {
            val clean = host.trim().lowercase(Locale.ROOT)
            if (clean.isEmpty()) return false
            return clean == "github.com" ||
                clean == "api.github.com" ||
                clean.endsWith(".githubusercontent.com") ||
                clean == "noborders-beta.vercel.app" ||
                clean == "noborders.app" ||
                clean.endsWith(".noborders.app")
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
    }

    private val updateCheckMutex = Mutex()
    private val _updateState = MutableStateFlow(createInitialUpdateState())
    val updateState: StateFlow<AppUpdateState> = _updateState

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
                ?: "0.6.9"
            val verCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                info.longVersionCode
            } else {
                @Suppress("DEPRECATION")
                info.versionCode.toLong()
            }
            verName to verCode
        } catch (_: Exception) {
            "0.6.9" to 609L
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
        val channel = NotificationChannel(
            UPDATE_CHANNEL_ID,
            "App Updates",
            NotificationManager.IMPORTANCE_DEFAULT
        ).apply {
            description = "Alerts when a new version of NoBorders is released"
        }
        nm.createNotificationChannel(channel)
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

    internal fun isValidUpdateDownloadUrl(rawUrl: String): Boolean {
        val httpUrl = rawUrl.trim().toHttpUrlOrNull() ?: return false
        val activeLan = activeLanHttpBaseProvider()?.trimEnd('/')
        val matchesActive = !activeLan.isNullOrBlank() && isSameHttpOrigin(rawUrl, activeLan)
        val matchesSavedLan = savedHostsProvider().any { host ->
            host.lanUrls.any { isSameHttpOrigin(rawUrl, it) }
        }
        val isKnownLanOrigin = matchesActive || matchesSavedLan

        if (httpUrl.scheme.equals("https", ignoreCase = true) && httpUrl.host.isNotBlank()) {
            return isAllowedOfficialHttpsHost(httpUrl.host) ||
                (isKnownLanOrigin && isLocalOrPrivateHost(httpUrl.host))
        }
        if (httpUrl.scheme.equals("http", ignoreCase = true) &&
            httpUrl.encodedPath.startsWith("/download/NoBorders") &&
            httpUrl.encodedPath.endsWith(".apk", ignoreCase = true)
        ) {
            return isKnownLanOrigin && isLocalOrPrivateHost(httpUrl.host)
        }
        return false
    }

    private fun pruneStaleUpdateFiles(updatesDir: File, keepFile: File? = null) {
        runCatching {
            if (!updatesDir.isDirectory) return
            val now = System.currentTimeMillis()
            val maxAgeMs = 24L * 60L * 60L * 1000L
            for (f in updatesDir.listFiles().orEmpty()) {
                if (!f.isFile) continue
                if (keepFile != null && f.absolutePath == keepFile.absolutePath) continue
                val isPart = f.name.endsWith(".part")
                val isOld = now - f.lastModified() > maxAgeMs
                if (isPart || isOld || f.name != UPDATE_APK_FILENAME) {
                    f.delete()
                }
            }
        }
    }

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

    private fun extractAndroidAssetFields(
        assetObj: JSONObject?,
        lanBase: String? = null,
        supportedAbis: List<String> = Build.SUPPORTED_ABIS?.toList().orEmpty()
    ): Triple<String?, String?, Long?> {
        val universal = extractAssetFields(assetObj, lanBase)
        val abisObj = assetObj?.optJSONObject("abis") ?: return universal
        val abiCandidates = mutableMapOf<String, Triple<String?, String?, Long?>>()
        val keys = abisObj.keys()
        while (keys.hasNext()) {
            val key = keys.next()
            val obj = abisObj.optJSONObject(key) ?: continue
            abiCandidates[key] = extractAssetFields(obj, lanBase)
        }
        return pickAndroidAsset(universal, abiCandidates, supportedAbis)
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
        val (url, sha, vc) = extractAndroidAssetFields(androidAsset)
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
        val abiMatched = mutableMapOf<String, JSONObject>()
        if (assets != null) {
            for (i in 0 until assets.length()) {
                val item = assets.optJSONObject(i) ?: continue
                val name = item.optCleanString("name")
                if (name == "NoBorders.apk") {
                    matched = item
                } else if (matched == null && name.equals("NoBorders.apk", ignoreCase = true)) {
                    matched = item
                }
                for ((abiKey, abiFname) in ANDROID_ABI_ASSET_FILENAMES) {
                    if (name == abiFname || (abiKey !in abiMatched && name.equals(abiFname, ignoreCase = true))) {
                        abiMatched[abiKey] = item
                    }
                }
            }
        }
        fun ghAssetTriple(obj: JSONObject?): Triple<String?, String?, Long?> {
            val rawUrl = obj?.optCleanString("browser_download_url")?.trim()?.ifBlank { null }
            val validUrl = rawUrl?.takeIf { isValidUpdateDownloadUrl(it) }
            val digest = obj?.optCleanString("digest")?.trim().orEmpty()
            val sha = if (digest.startsWith("sha256:", ignoreCase = true)) {
                digest.substringAfter(':').trim().lowercase(Locale.ROOT).ifBlank { null }
            } else {
                null
            }
            return Triple(validUrl, sha, null)
        }
        val universal = ghAssetTriple(matched)
        val abiCandidates = abiMatched.mapValues { (_, obj) -> ghAssetTriple(obj) }
        val (validUrl, sha, _) = pickAndroidAsset(
            universal,
            abiCandidates,
            Build.SUPPORTED_ABIS?.toList().orEmpty()
        )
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
        val (url, sha, vc) = extractAndroidAssetFields(androidAsset, lanBase)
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
        val canInstall = context.packageManager.canRequestPackageInstalls()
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
                val lanBase = activeLanHttpBaseProvider()?.trimEnd('/')
                val token = activeAuthTokenProvider()
                if (!lanBase.isNullOrBlank() && !token.isNullOrBlank()) {
                    try {
                        val forceFlag = if (force) "&force=1" else ""
                        val lanCheckUrl =
                            "$lanBase/api/app/update/check?platform=android&current_version=${Uri.encode(curVer)}$forceFlag"
                        val lanHeaders = baseHeaders + ("Authorization" to "Bearer $token")
                        val lanBody = fetchUpdatePayload(pinnedClientProvider(), lanCheckUrl, lanHeaders)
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
                pruneStaleUpdateFiles(updatesDir, keepFile = null)
                runCatching { cachedApk.delete() }
                if (!versionIsNewer) {
                    cancelUpdateNotification()
                }
            } else {
                pruneStaleUpdateFiles(updatesDir, keepFile = cachedApk)
                val prev = _updateState.value
                val sameTarget = prev.readyApkPath == cachedApk.absolutePath &&
                    prev.downloadUrl == parsed.downloadUrl &&
                    prev.latestVersion == parsed.latestVersion
                if (sameTarget && cachedApk.isFile && cachedApk.length() > 0L) {
                    val expectedSha = parsed.sha256
                    val shaMatches = isValidSha256Hex(expectedSha) &&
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
        val expectedSha = current.sha256?.trim()?.lowercase(Locale.ROOT).orEmpty()
        if (!isValidSha256Hex(expectedSha)) {
            existingReady?.delete()
            _updateState.value = _updateState.value.copy(
                downloading = false,
                progress = 0f,
                readyApkPath = null,
                errorMessage = "Missing or invalid APK SHA-256 verification digest"
            )
            return@withContext
        }

        if (existingReady != null) {
            val shaValid = fileSha256Hex(existingReady)?.equals(expectedSha, ignoreCase = true) == true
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
        pruneStaleUpdateFiles(updatesDir, keepFile = null)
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
            val lanBase = activeLanHttpBaseProvider()?.trimEnd('/')
            val token = activeAuthTokenProvider()
            val isActiveLan = !lanBase.isNullOrBlank() && isSameHttpOrigin(url, lanBase)
            val httpClient = if (isActiveLan && url.startsWith("https://", ignoreCase = true)) {
                pinnedClientProvider()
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

            val actualSha = digest.digest().joinToString("") { "%02x".format(it) }
            if (!actualSha.equals(expectedSha, ignoreCase = true)) {
                partFile.delete()
                throw IllegalStateException("APK SHA-256 verification failed")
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
        }.getOrDefault(false)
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

        if (!context.packageManager.canRequestPackageInstalls()) {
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
