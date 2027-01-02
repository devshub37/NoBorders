package com.noborders.app.network

import android.content.Context
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Environment
import android.util.Base64
import com.noborders.app.storage.StorageRpcException
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import okio.BufferedSink
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.OutputStream
import java.io.RandomAccessFile

internal class StreamTransfer(
    private val context: Context,
    transferPrefs: SharedPreferences,
    private val storageHandler: StorageRpcHandler,
    private val pairingClient: PairingClient,
    private val scope: CoroutineScope,
    private val activeLanHttpBaseProvider: () -> String?,
    private val callMacFn: suspend (method: String, params: JSONObject) -> JSONObject
) {
    companion object {
        private const val CHUNK_SIZE = 524_288
        private const val SLIDING_CONCURRENCY = 2
        private const val STREAM_PUSH_CONCURRENCY = 6
        private const val STREAM_BUFFER_BYTES = 262_144
    }

    private val streamPushSemaphore = Semaphore(STREAM_PUSH_CONCURRENCY)

    private val previewCacheHelper = PreviewCacheHelper(
        context = context,
        pairingClient = pairingClient,
        activeLanHttpBaseProvider = activeLanHttpBaseProvider,
        callMacFn = callMacFn,
        downloadToPartFn = { vpath, partFile, expectedSize, onProgress ->
            downloadMacFileToPart(vpath, partFile, expectedSize, onProgress)
        }
    )

    private val mediaProxyServer = MediaProxyServer(
        context = context,
        pairingClient = pairingClient,
        callMacFn = callMacFn,
        acquireSessionFn = { vpath, fileName, size, mtime, mime ->
            acquireMediaStreamSession(vpath, fileName, size, mtime, mime)
        },
        releaseSessionFn = { session -> releaseMediaStreamSession(session) }
    )

    private val treeUploadHelper = TreeUploadHelper(
        context = context,
        transferPrefs = transferPrefs,
        pairingClient = pairingClient,
        scope = scope,
        waitForLanBaseFn = { timeoutMs -> waitForLanBase(timeoutMs) },
        callMacFn = callMacFn
    )

    private val mediaStreamManager by lazy {
        RemoteMediaStreamManager(
            cacheRootDir = context.cacheDir,
            remoteSource = object : RemoteByteSource {
                override fun isLanAvailable(): Boolean =
                    !activeLanHttpBaseProvider().isNullOrBlank() &&
                        !pairingClient.activeHost()?.authToken.isNullOrBlank()

                override suspend fun stat(vpath: String): RemoteMediaStat {
                    val res = callMacFn("fs.stat", JSONObject().put("path", vpath))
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
                    val lanBase = activeLanHttpBaseProvider()?.trimEnd('/')
                        ?: throw IllegalStateException("LAN transport unavailable")
                    val token = pairingClient.activeHost()?.authToken?.takeIf { it.isNotBlank() }
                        ?: throw IllegalStateException("Missing auth token")
                    val req = Request.Builder()
                        .url("$lanBase/api/mac/fs/download?path=${Uri.encode(vpath)}")
                        .header("Authorization", "Bearer $token")
                        .header("Range", "bytes=$startOffset-$endInclusive")
                        .build()
                    val call = pairingClient.pinnedClientForCurrentHost().newCall(req)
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
                    val res = callMacFn(
                        "fs.read_chunk",
                        JSONObject().put("path", vpath).put("offset", offset).put("length", length)
                    )
                    return Base64.decode(res.getString("data_b64"), Base64.DEFAULT)
                }
            },
            localPreviewLookup = { vpath, fileName, expectedSize ->
                previewCacheHelper.findCachedPreviewFile(vpath, fileName, expectedSize)
            }
        )
    }

    fun clearCaches() {
        previewCacheHelper.clearThumbnails()
        mediaStreamManager.clearAll()
    }

    fun shutdown() {
        mediaProxyServer.shutdown()
        clearCaches()
    }

    /**
     * Mints a short-lived scoped media token via POST /api/media/token for any URL-only consumer
     * so full Bearer auth tokens are never embedded in query strings.
     */
    suspend fun mintMediaToken(
        vpath: String,
        side: String = "mac",
        peerId: String? = null,
        ttlSeconds: Int = 300
    ): String? = withContext(Dispatchers.IO) {
        val lanBase = activeLanHttpBaseProvider()?.trimEnd('/') ?: return@withContext null
        val token = pairingClient.activeHost()?.authToken?.takeIf { it.isNotBlank() } ?: return@withContext null
        runCatching {
            val payload = JSONObject()
                .put("side", side)
                .put("path", vpath)
                .put("ttl_seconds", ttlSeconds)
            if (!peerId.isNullOrBlank()) {
                payload.put("peer_id", peerId)
            }
            val req = Request.Builder()
                .url("$lanBase/api/media/token")
                .header("Authorization", "Bearer $token")
                .post(payload.toString().toRequestBody("application/json".toMediaType()))
                .build()
            pairingClient.pinnedClientForCurrentHost().newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) return@use null
                val body = JSONObject(resp.body?.string() ?: "{}")
                body.optCleanString("media_token", "").ifBlank { null }
            }
        }.getOrNull()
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
                            val res = callMacFn(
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

    fun handleStreamPush(params: JSONObject): JSONObject {
        val streamId = params.optString("stream_id", "").trim()
        val vpath = params.optString("path", "").trim()
        val start = params.optLong("start", -1L)
        val end = params.optLong("end", -1L)
        if (streamId.isEmpty() || vpath.isEmpty() || start < 0L || end < start) {
            throw StorageRpcException("bad_request", 400, "Invalid stream_push params")
        }
        val lanBase = activeLanHttpBaseProvider()?.trimEnd('/')
        val token = pairingClient.activeHost()?.authToken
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
        val httpClient = pairingClient.pinnedClientForCurrentHost()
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
            val base = activeLanHttpBaseProvider()?.trimEnd('/')
            if (!base.isNullOrBlank() && !pairingClient.activeHost()?.authToken.isNullOrBlank()) {
                return base
            }
            if (System.currentTimeMillis() >= deadline) return null
            delay(300L)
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
            val token = pairingClient.activeHost()?.authToken ?: break
            attempt++
            try {
                val httpClient = pairingClient.pinnedClientForCurrentHost()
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
                                callMacFn("fs.stat", JSONObject().put("path", vpath)).optLong("size", -1L)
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
            val stat = callMacFn("fs.stat", JSONObject().put("path", vpath))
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

    suspend fun fetchThumbnailBitmap(vpath: String, maxSize: Int = 240): Bitmap? =
        previewCacheHelper.fetchThumbnailBitmap(vpath, maxSize)

    suspend fun cacheMacFileForPreview(
        vpath: String,
        fileName: String,
        expectedSize: Long = -1L,
        onProgress: (Long, Long) -> Unit = { _, _ -> }
    ): Result<File> = previewCacheHelper.cacheMacFileForPreview(vpath, fileName, expectedSize, onProgress)

    fun acquireMediaStreamSession(
        vpath: String,
        fileName: String,
        size: Long,
        mtime: Double,
        mime: String
    ): MediaStreamBlockSession {
        val macId = pairingClient.activeHost()?.macId.orEmpty()
        return mediaStreamManager.acquireSession(macId, vpath, fileName, size, mtime, mime)
    }

    fun releaseMediaStreamSession(session: MediaStreamBlockSession) {
        mediaStreamManager.releaseSession(session)
    }

    suspend fun resolveDocumentStreamingUrl(uri: Uri): Pair<String, String>? =
        mediaProxyServer.resolveDocumentStreamingUrl(uri)

    suspend fun getStreamingMediaUrl(
        vpath: String,
        fileName: String,
        size: Long,
        mime: String,
        mtime: Double = 0.0
    ): String = mediaProxyServer.getStreamingMediaUrl(vpath, fileName, size, mime, mtime)

    suspend fun uploadLocalFileToMac(
        file: File,
        fileName: String,
        targetMacDir: String
    ): Result<String> = treeUploadHelper.uploadLocalFileToMac(file, fileName, targetMacDir)

    suspend fun uploadUriToMac(
        uri: Uri,
        targetMacDir: String,
        relativePath: String? = null
    ): Result<String> = treeUploadHelper.uploadUriToMac(uri, targetMacDir, relativePath)

    suspend fun uploadFolderToMac(
        treeUri: Uri,
        targetMacDir: String,
        onProgress: (Int, Int, String) -> Unit = { _, _, _ -> }
    ): Result<Int> = treeUploadHelper.uploadFolderToMac(treeUri, targetMacDir, onProgress)
}
