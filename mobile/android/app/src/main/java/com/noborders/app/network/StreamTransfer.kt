package com.noborders.app.network

import android.content.Context
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaScannerConnection
import android.net.Uri
import android.os.Environment
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.util.Base64
import android.util.LruCache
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
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.io.RandomAccessFile
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Locale
import java.util.concurrent.Executors

private data class TreeUploadFile(
    val uri: Uri,
    val relativePath: String,
    val displayName: String,
    val size: Long
)

internal class StreamTransfer(
    private val context: Context,
    private val transferPrefs: SharedPreferences,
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
    private val thumbCache = LruCache<String, Bitmap>(96)
    private var mediaProxyServer: ServerSocket? = null
    private var mediaProxyPort: Int = 0
    private val mediaProxyExecutor = Executors.newCachedThreadPool()
    private val mediaProxyLock = Any()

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
                findCachedPreviewFile(vpath, fileName, expectedSize)
            }
        )
    }

    fun clearCaches() {
        thumbCache.evictAll()
        mediaStreamManager.clearAll()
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
            val hashInput = "${pairingClient.activeHost()?.macId.orEmpty()}:$vpath"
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
        val macId = pairingClient.activeHost()?.macId.orEmpty()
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
        val active = pairingClient.activeHost() ?: return@withContext null
        if (macId != active.macId) return@withContext null
        val stat = runCatching { callMacFn("fs.stat", JSONObject().put("path", vpath)) }.getOrNull()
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
            val res = callMacFn("fs.list", JSONObject().put("path", ""))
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
            val token = pairingClient.activeHost()?.authToken ?: break
            lanAttempt++
            try {
                val httpClient = pairingClient.pinnedClientForCurrentHost()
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
        val macId = pairingClient.activeHost()?.macId.orEmpty()
        val transferKey = "$macId|$dstPath|$knownSize"

        var resumeOffset = 0L
        if (knownSize > 0L) {
            val remotePartSize = try {
                callMacFn("fs.stat", JSONObject().put("path", partPath)).optLong("size", 0L)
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
            callMacFn(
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
            callMacFn("fs.move", JSONObject().put("src", partPath).put("dst", dstPath).put("overwrite", true))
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
                        callMacFn(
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
                    callMacFn(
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
                                    callMacFn(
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
            callMacFn("fs.move", JSONObject().put("src", partPath).put("dst", dstPath).put("overwrite", true))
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
                    callMacFn("fs.mkdir", JSONObject().put("path", "$destFolder/$dirRel").put("exist_ok", true))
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
}
