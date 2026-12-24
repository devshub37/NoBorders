package com.noborders.app.network

import android.content.Context
import android.content.SharedPreferences
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.util.Base64
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink
import org.json.JSONObject
import java.io.File
import java.io.InputStream

private data class TreeUploadFile(
    val uri: Uri,
    val relativePath: String,
    val displayName: String,
    val size: Long
)

internal class TreeUploadHelper(
    private val context: Context,
    private val transferPrefs: SharedPreferences,
    private val pairingClient: PairingClient,
    private val scope: CoroutineScope,
    private val waitForLanBaseFn: suspend (Long) -> String?,
    private val callMacFn: suspend (method: String, params: JSONObject) -> JSONObject
) {
    companion object {
        private const val CHUNK_SIZE = 524_288
        private const val SLIDING_CONCURRENCY = 2
        private const val STREAM_BUFFER_BYTES = 262_144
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
            val lanBase = waitForLanBaseFn(if (lanAttempt == 0) 2_000L else 15_000L) ?: break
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
