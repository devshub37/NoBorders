package com.noborders.app.network

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.util.Base64
import android.util.LruCache
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.Request
import org.json.JSONObject
import java.io.File
import java.security.MessageDigest

internal class PreviewCacheHelper(
    private val context: Context,
    private val pairingClient: PairingClient,
    private val activeLanHttpBaseProvider: () -> String?,
    private val callMacFn: suspend (method: String, params: JSONObject) -> JSONObject,
    private val downloadToPartFn: suspend (
        vpath: String,
        partFile: File,
        expectedSize: Long,
        onProgress: (Long, Long) -> Unit
    ) -> Unit
) {
    private val thumbCache = LruCache<String, Bitmap>(96)

    fun clearThumbnails() {
        thumbCache.evictAll()
    }

    suspend fun fetchThumbnailBitmap(vpath: String, maxSize: Int = 240): Bitmap? = withContext(Dispatchers.IO) {
        val macId = pairingClient.activeHost()?.macId.orEmpty()
        val key = "$macId:$maxSize:$vpath"
        thumbCache.get(key)?.let { return@withContext it }
        try {
            val lanBase = activeLanHttpBaseProvider()
            val token = pairingClient.activeHost()?.authToken
            val bytes = if (!lanBase.isNullOrBlank() && !token.isNullOrBlank() && maxSize <= 360) {
                val req = Request.Builder()
                    .url("${lanBase.trimEnd('/')}/api/mac/fs/thumbnail?path=${Uri.encode(vpath)}")
                    .header("Authorization", "Bearer $token")
                    .build()
                pairingClient.pinnedClientForCurrentHost().newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) resp.body?.bytes() else null
                }
            } else null

            val finalBytes = bytes ?: run {
                val res = callMacFn(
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

            val hashInput = "${pairingClient.activeHost()?.macId.orEmpty()}:$vpath"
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
            downloadToPartFn(vpath, part, expectedSize, onProgress)
            if (target.exists()) target.delete()
            if (!part.renameTo(target)) {
                part.copyTo(target, overwrite = true)
                part.delete()
            }
            target
        }
    }

    fun findCachedPreviewFile(vpath: String, fileName: String, expectedSize: Long): File? {
        if (expectedSize <= 0L) return null
        return runCatching {
            val previewRoot = File(context.cacheDir, "preview")
            val hashInput = "${pairingClient.activeHost()?.macId.orEmpty()}:$vpath"
            val hashBytes = MessageDigest.getInstance("SHA-256").digest(hashInput.toByteArray(Charsets.UTF_8))
            val folderKey = hashBytes.take(8).joinToString("") { "%02x".format(it) }
            val safeName = fileName.replace('/', '_').replace('\\', '_').ifBlank { "file.bin" }
            val target = File(File(previewRoot, folderKey), safeName)
            target.takeIf { it.isFile && it.length() == expectedSize }
        }.getOrNull()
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
}
