package com.noborders.app.storage

import android.content.Context
import android.content.res.AssetFileDescriptor
import android.database.Cursor
import android.database.MatrixCursor
import android.graphics.Bitmap
import android.graphics.Point
import android.os.Bundle
import android.os.CancellationSignal
import android.os.Handler
import android.os.HandlerThread
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.os.ProxyFileDescriptorCallback
import android.os.storage.StorageManager
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.DocumentsContract.Root
import android.provider.DocumentsProvider
import android.system.ErrnoException
import android.system.OsConstants
import android.util.Log
import android.webkit.MimeTypeMap
import android.widget.Toast
import com.noborders.app.R
import com.noborders.app.network.HybridConnectionManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileNotFoundException
import java.io.FileOutputStream
import java.util.Locale
import java.util.UUID

internal data class ParsedDocId(
    val macId: String,
    val vpath: String
)

internal object SafDocumentHelper {
    private val mediaExtMimeFallbacks = mapOf(
        "mkv" to "video/x-matroska",
        "avi" to "video/x-msvideo",
        "mov" to "video/quicktime",
        "mp4" to "video/mp4",
        "m4v" to "video/mp4",
        "webm" to "video/webm",
        "ts" to "video/mp2t",
        "flv" to "video/x-flv",
        "3gp" to "video/3gpp",
        "mp3" to "audio/mpeg",
        "m4a" to "audio/mp4",
        "aac" to "audio/aac",
        "wav" to "audio/wav",
        "flac" to "audio/flac",
        "ogg" to "audio/ogg",
        "opus" to "audio/opus",
        "amr" to "audio/amr"
    )

    fun encodeDocId(macId: String, vpath: String): String {
        val cleanPath = sanitizeRelativePath(vpath)
        return "$macId:$cleanPath"
    }

    fun parseDocId(docId: String): ParsedDocId? {
        val sep = docId.indexOf(':')
        if (sep <= 0) return null
        val macId = docId.substring(0, sep).trim()
        if (macId.isEmpty()) return null
        val rawPath = docId.substring(sep + 1)
        val clean = sanitizeRelativePathOrNull(rawPath) ?: return null
        return ParsedDocId(macId = macId, vpath = clean)
    }

    fun sanitizeRelativePath(raw: String): String =
        sanitizeRelativePathOrNull(raw) ?: ""

    fun sanitizeRelativePathOrNull(raw: String): String? {
        val normalized = raw.replace('\\', '/').trim().trim('/')
        if (normalized.isEmpty()) return ""
        val parts = normalized.split('/')
        val safe = ArrayList<String>(parts.size)
        for (part in parts) {
            when {
                part.isEmpty() || part == "." -> continue
                part == ".." -> return null
                else -> safe.add(part)
            }
        }
        return safe.joinToString("/")
    }

    fun joinChildPath(parentVpath: String, childName: String): String? {
        val cleanName = childName.trim()
        if (cleanName.isEmpty() || cleanName == "." || cleanName == ".." || cleanName.contains('/') || cleanName.contains('\\')) {
            return null
        }
        val cleanParent = sanitizeRelativePathOrNull(parentVpath) ?: return null
        return if (cleanParent.isEmpty()) cleanName else "$cleanParent/$cleanName"
    }

    fun parentPathOf(vpath: String): String {
        val clean = sanitizeRelativePath(vpath)
        if (clean.isEmpty()) return ""
        val slash = clean.lastIndexOf('/')
        return if (slash < 0) "" else clean.substring(0, slash)
    }

    fun isChildOrDescendant(parentVpath: String, docVpath: String): Boolean {
        val p = sanitizeRelativePathOrNull(parentVpath) ?: return false
        val d = sanitizeRelativePathOrNull(docVpath) ?: return false
        if (d.isEmpty()) return false
        return if (p.isEmpty()) true else d.startsWith("$p/")
    }

    fun resolveMimeType(name: String, reportedMime: String, isDir: Boolean): String {
        if (isDir) return Document.MIME_TYPE_DIR
        val trimmed = reportedMime.trim().lowercase(Locale.ROOT)
        if (trimmed.isNotEmpty() && trimmed != "application/octet-stream" && trimmed != "null") {
            return trimmed
        }
        val ext = name.substringAfterLast('.', "").lowercase(Locale.ROOT)
        if (ext.isNotEmpty()) {
            mediaExtMimeFallbacks[ext]?.let { return it }
            runCatching {
                MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            }.getOrNull()?.takeIf { it.isNotBlank() }?.let { return it }
        }
        return "application/octet-stream"
    }

    enum class SafOpenMode {
        READ_ONLY,
        WRITE_TRUNCATE
    }

    fun validateOpenMode(mode: String): SafOpenMode {
        val clean = mode.trim().lowercase(Locale.ROOT)
        if (clean == "r") return SafOpenMode.READ_ONLY
        if (clean == "w" || clean == "wt") return SafOpenMode.WRITE_TRUNCATE
        throw UnsupportedOperationException(
            "Open mode '$mode' is not supported; only read ('r') and write-truncate ('w'/'wt') are supported"
        )
    }
}

/**
 * Exposes the currently paired NoBorders device inside Android's official Files app
 * and system file pickers (Storage Access Framework / DocumentsProvider).
 */
class NoBordersDocumentsProvider : DocumentsProvider() {

    companion object {
        const val AUTHORITY = "com.noborders.app.documents"
        private const val TAG = "NoBordersSAF"
        private const val RPC_TIMEOUT_MS = 12_000L
        private const val UPLOAD_TIMEOUT_MS = 120_000L

        private val DEFAULT_ROOT_PROJECTION = arrayOf(
            Root.COLUMN_ROOT_ID,
            Root.COLUMN_MIME_TYPES,
            Root.COLUMN_FLAGS,
            Root.COLUMN_ICON,
            Root.COLUMN_TITLE,
            Root.COLUMN_SUMMARY,
            Root.COLUMN_DOCUMENT_ID
        )

        private val DEFAULT_DOCUMENT_PROJECTION = arrayOf(
            Document.COLUMN_DOCUMENT_ID,
            Document.COLUMN_MIME_TYPE,
            Document.COLUMN_DISPLAY_NAME,
            Document.COLUMN_LAST_MODIFIED,
            Document.COLUMN_FLAGS,
            Document.COLUMN_SIZE
        )

        fun notifyRootsChanged(context: Context) {
            runCatching {
                val rootsUri = DocumentsContract.buildRootsUri(AUTHORITY)
                context.contentResolver.notifyChange(rootsUri, null)
            }
        }
    }

    private lateinit var manager: HybridConnectionManager
    private lateinit var storageManager: StorageManager
    private var proxyThread: HandlerThread? = null
    private var proxyHandler: Handler? = null

    override fun onCreate(): Boolean {
        val ctx = context ?: return false
        manager = HybridConnectionManager.get(ctx.applicationContext)
        if (manager.isPaired()) {
            runCatching { manager.start() }
        }
        storageManager = ctx.getSystemService(Context.STORAGE_SERVICE) as StorageManager
        val thread = HandlerThread("NoBordersSafProxy").apply { start() }
        proxyThread = thread
        proxyHandler = Handler(thread.looper)
        return true
    }

    override fun shutdown() {
        proxyThread?.quitSafely()
        proxyThread = null
        proxyHandler = null
        super.shutdown()
    }

    override fun queryRoots(projection: Array<out String>?): Cursor {
        val result = MatrixCursor(projection ?: DEFAULT_ROOT_PROJECTION)
        val active = manager.activeHost() ?: return result
        val connState = manager.state.value
        val displayTitle = active.macName.ifBlank { "NoBorders Device" }
        val summary = when {
            connState.connected && active.readonly -> "Connected · View Only"
            connState.connected && connState.transport == "relay" -> "Connected · Relay"
            connState.connected -> "Connected · Direct Wi-Fi"
            else -> "Disconnected — open NoBorders to reconnect"
        }
        var flags = Root.FLAG_SUPPORTS_SEARCH or Root.FLAG_SUPPORTS_IS_CHILD
        if (!active.readonly) {
            flags = flags or Root.FLAG_SUPPORTS_CREATE
        }
        result.newRow().apply {
            add(Root.COLUMN_ROOT_ID, active.macId)
            add(Root.COLUMN_DOCUMENT_ID, SafDocumentHelper.encodeDocId(active.macId, ""))
            add(Root.COLUMN_TITLE, displayTitle)
            add(Root.COLUMN_SUMMARY, summary)
            add(Root.COLUMN_FLAGS, flags)
            add(Root.COLUMN_ICON, R.drawable.ic_mac)
            add(Root.COLUMN_MIME_TYPES, "*/*")
        }
        return result
    }

    override fun queryDocument(documentId: String, projection: Array<out String>?): Cursor {
        val result = MatrixCursor(projection ?: DEFAULT_DOCUMENT_PROJECTION)
        val parsed = parseAndValidateDocId(documentId)
        val active = manager.activeHost()
            ?: throw FileNotFoundException("No paired device")

        if (parsed.vpath.isEmpty()) {
            appendRootRow(result, parsed.macId, active.macName.ifBlank { "NoBorders Device" }, active.readonly)
            return result
        }

        val entry = runBlocking {
            withTimeout(RPC_TIMEOUT_MS) {
                manager.callMac("fs.stat", JSONObject().put("path", parsed.vpath))
            }
        }
        appendEntryRow(result, parsed.macId, entry, active.readonly)
        return result
    }

    override fun queryChildDocuments(
        parentDocumentId: String,
        projection: Array<out String>?,
        sortOrder: String?
    ): Cursor {
        val result = object : MatrixCursor(projection ?: DEFAULT_DOCUMENT_PROJECTION) {
            private var extraBundle: Bundle = Bundle.EMPTY
            fun setExtraInfo(info: String) {
                extraBundle = Bundle().apply {
                    putString(DocumentsContract.EXTRA_INFO, info)
                }
            }
            override fun getExtras(): Bundle = extraBundle
        }
        val parsed = parseAndValidateDocId(parentDocumentId)
        val active = manager.activeHost()
        if (active == null) {
            result.setExtraInfo("Pair a device in NoBorders first.")
            return result
        }
        if (!manager.state.value.connected) {
            result.setExtraInfo("${active.macName.ifBlank { "Device" }} is disconnected. Open NoBorders to reconnect.")
            return result
        }

        try {
            val res = runBlocking {
                withTimeout(RPC_TIMEOUT_MS) {
                    manager.callMac(
                        "fs.list",
                        JSONObject().put("path", parsed.vpath).put("include_hidden", false)
                    )
                }
            }
            val arr = res.optJSONArray("entries")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val entry = arr.optJSONObject(i) ?: continue
                    appendEntryRow(result, parsed.macId, entry, active.readonly)
                }
            }
        } catch (e: Exception) {
            result.setExtraInfo(e.message ?: "Unable to read remote folder")
        }

        context?.contentResolver?.let { resolver ->
            result.setNotificationUri(
                resolver,
                DocumentsContract.buildChildDocumentsUri(AUTHORITY, parentDocumentId)
            )
        }
        return result
    }

    override fun querySearchDocuments(
        rootId: String,
        query: String,
        projection: Array<out String>?
    ): Cursor {
        val result = MatrixCursor(projection ?: DEFAULT_DOCUMENT_PROJECTION)
        val active = manager.activeHost() ?: return result
        if (active.macId != rootId || !manager.state.value.connected || query.isBlank()) {
            return result
        }
        try {
            val res = runBlocking {
                withTimeout(RPC_TIMEOUT_MS) {
                    manager.callMac(
                        "fs.search",
                        JSONObject().put("query", query.trim()).put("root", "").put("limit", 100)
                    )
                }
            }
            val arr = res.optJSONArray("entries")
            if (arr != null) {
                for (i in 0 until arr.length()) {
                    val entry = arr.optJSONObject(i) ?: continue
                    appendEntryRow(result, active.macId, entry, active.readonly)
                }
            }
        } catch (ce: CancellationException) {
            if (ce !is TimeoutCancellationException) throw ce
        } catch (_: Exception) {
        }
        return result
    }

    override fun isChildDocument(parentDocumentId: String, documentId: String): Boolean {
        val parent = SafDocumentHelper.parseDocId(parentDocumentId) ?: return false
        val child = SafDocumentHelper.parseDocId(documentId) ?: return false
        if (parent.macId != child.macId) return false
        return SafDocumentHelper.isChildOrDescendant(parent.vpath, child.vpath)
    }

    override fun getDocumentType(documentId: String): String {
        val parsed = parseAndValidateDocId(documentId)
        if (parsed.vpath.isEmpty()) return Document.MIME_TYPE_DIR
        val entry = try {
            runBlocking {
                withTimeout(RPC_TIMEOUT_MS) {
                    manager.callMac("fs.stat", JSONObject().put("path", parsed.vpath))
                }
            }
        } catch (ce: CancellationException) {
            if (ce !is TimeoutCancellationException) throw ce
            null
        } catch (_: Exception) {
            null
        } ?: return SafDocumentHelper.resolveMimeType(parsed.vpath.substringAfterLast('/'), "", false)
        return SafDocumentHelper.resolveMimeType(
            name = entry.optString("name", parsed.vpath.substringAfterLast('/')),
            reportedMime = entry.optString("mime", ""),
            isDir = entry.optBoolean("is_dir", false)
        )
    }

    override fun openDocument(
        documentId: String,
        mode: String,
        signal: CancellationSignal?
    ): ParcelFileDescriptor {
        val parsed = parseAndValidateDocId(documentId)
        if (parsed.vpath.isEmpty()) throw FileNotFoundException("Cannot open root directory")
        val active = manager.activeHost() ?: throw FileNotFoundException("No paired device")
        val openMode = SafDocumentHelper.validateOpenMode(mode)

        if (openMode == SafDocumentHelper.SafOpenMode.READ_ONLY) {
            val stat = try {
                runBlocking {
                    withTimeout(RPC_TIMEOUT_MS) {
                        manager.callMac("fs.stat", JSONObject().put("path", parsed.vpath))
                    }
                }
            } catch (e: Exception) {
                throw FileNotFoundException(e.message ?: "Unable to stat remote file")
            }
            if (stat.optBoolean("is_dir", false)) {
                throw FileNotFoundException("Cannot open directory")
            }
            val name = stat.optString("name", parsed.vpath.substringAfterLast('/'))
            val size = stat.optLong("size", 0L).coerceAtLeast(0L)
            val mtime = stat.optDouble("mtime", 0.0)
            val mime = SafDocumentHelper.resolveMimeType(name, stat.optString("mime", ""), false)
            val session = manager.acquireMediaStreamSession(parsed.vpath, name, size, mtime, mime)
            val handler = ensureProxyHandler()
            val callback = object : ProxyFileDescriptorCallback() {
                override fun onGetSize(): Long {
                    return try {
                        session.ensureSizeBlocking()
                    } catch (_: Exception) {
                        throw ErrnoException("onGetSize", OsConstants.EIO)
                    }
                }

                override fun onRead(offset: Long, size: Int, data: ByteArray): Int {
                    if (size <= 0) return 0
                    return try {
                        var totalRead = 0
                        while (totalRead < size) {
                            val n = session.readBlocking(offset + totalRead, data, totalRead, size - totalRead)
                            if (n <= 0) break
                            totalRead += n
                        }
                        totalRead
                    } catch (_: Exception) {
                        throw ErrnoException("onRead", OsConstants.EIO)
                    }
                }

                override fun onRelease() {
                    manager.releaseMediaStreamSession(session)
                }
            }
            return storageManager.openProxyFileDescriptor(
                ParcelFileDescriptor.parseMode("r"),
                callback,
                handler
            )
        }

        if (active.readonly) {
            throw SecurityException("View-only mode is enabled for ${active.macName}")
        }
        val ctx = context ?: throw FileNotFoundException("Provider unavailable")
        val stagingDir = File(ctx.cacheDir, "saf_uploads").apply { mkdirs() }
        val fileName = parsed.vpath.substringAfterLast('/').ifBlank { "file.bin" }
        val parentVpath = SafDocumentHelper.parentPathOf(parsed.vpath)
        val tempFile = File(stagingDir, "${UUID.randomUUID()}_$fileName")
        if (!tempFile.exists()) {
            tempFile.createNewFile()
        }
        val pfdMode = ParcelFileDescriptor.parseMode("wt")
        val handler = ensureProxyHandler()
        return ParcelFileDescriptor.open(tempFile, pfdMode, handler) { closeErr ->
            if (closeErr != null) {
                Log.w(TAG, "SAF write stream closed with error for ${parsed.vpath}", closeErr)
            }
            try {
                runBlocking {
                    withTimeout(UPLOAD_TIMEOUT_MS) {
                        manager.uploadLocalFileToMac(tempFile, fileName, parentVpath)
                            .getOrThrow()
                    }
                }
                notifyChildChanged(parsed.macId, parentVpath)
            } catch (ce: CancellationException) {
                Log.e(TAG, "SAF upload timed out or cancelled for ${parsed.vpath}", ce)
                notifySafUploadFailed(fileName, ce.message ?: "Upload timed out")
                if (ce !is TimeoutCancellationException) throw ce
            } catch (e: Exception) {
                Log.e(TAG, "SAF upload failed for ${parsed.vpath}", e)
                notifySafUploadFailed(fileName, e.message ?: "Upload failed")
            } finally {
                runCatching { tempFile.delete() }
            }
        }
    }

    override fun createDocument(
        parentDocumentId: String,
        mimeType: String,
        displayName: String
    ): String {
        val parent = parseAndValidateDocId(parentDocumentId)
        val active = requireWritableHost()
        val childVpath = SafDocumentHelper.joinChildPath(parent.vpath, displayName)
            ?: throw IllegalArgumentException("Invalid file name")

        if (mimeType == Document.MIME_TYPE_DIR) {
            runBlocking {
                withTimeout(RPC_TIMEOUT_MS) {
                    manager.callMac("fs.mkdir", JSONObject().put("path", childVpath).put("exist_ok", false))
                }
            }
        } else {
            runBlocking {
                withTimeout(RPC_TIMEOUT_MS) {
                    manager.callMac("fs.write_text", JSONObject().put("path", childVpath).put("text", ""))
                }
            }
        }
        notifyChildChanged(active.macId, parent.vpath)
        return SafDocumentHelper.encodeDocId(active.macId, childVpath)
    }

    override fun deleteDocument(documentId: String) {
        val parsed = parseAndValidateDocId(documentId)
        if (parsed.vpath.isEmpty()) throw SecurityException("Cannot delete root directory")
        val active = requireWritableHost()
        runBlocking {
            withTimeout(RPC_TIMEOUT_MS) {
                manager.callMac("fs.delete", JSONObject().put("path", parsed.vpath).put("to_trash", true))
            }
        }
        notifyChildChanged(active.macId, SafDocumentHelper.parentPathOf(parsed.vpath))
    }

    override fun renameDocument(documentId: String, displayName: String): String {
        val parsed = parseAndValidateDocId(documentId)
        if (parsed.vpath.isEmpty()) throw SecurityException("Cannot rename root directory")
        val active = requireWritableHost()
        val cleanName = displayName.trim()
        if (cleanName.isEmpty() || cleanName == "." || cleanName == ".." || cleanName.contains('/') || cleanName.contains('\\')) {
            throw IllegalArgumentException("Invalid file name")
        }
        val parentVpath = SafDocumentHelper.parentPathOf(parsed.vpath)
        val newVpath = SafDocumentHelper.joinChildPath(parentVpath, cleanName)
            ?: throw IllegalArgumentException("Invalid file name")

        runBlocking {
            withTimeout(RPC_TIMEOUT_MS) {
                manager.callMac(
                    "fs.rename",
                    JSONObject()
                        .put("path", parsed.vpath)
                        .put("new_name", cleanName)
                        .put("overwrite", false)
                )
            }
        }
        notifyChildChanged(active.macId, parentVpath)
        return SafDocumentHelper.encodeDocId(active.macId, newVpath)
    }

    override fun openDocumentThumbnail(
        documentId: String,
        sizeHint: Point,
        signal: CancellationSignal?
    ): AssetFileDescriptor {
        val parsed = parseAndValidateDocId(documentId)
        val maxDim = maxOf(sizeHint.x, sizeHint.y).coerceIn(128, 512)
        val bmp = runBlocking {
            withTimeout(RPC_TIMEOUT_MS) {
                manager.fetchThumbnailBitmap(parsed.vpath, maxSize = maxDim)
            }
        } ?: throw FileNotFoundException("Thumbnail unavailable")

        val ctx = context ?: throw FileNotFoundException("Provider unavailable")
        val thumbDir = File(ctx.cacheDir, "saf_thumbs").apply { mkdirs() }
        val tmp = File(thumbDir, "th_${UUID.randomUUID()}.jpg")
        val bytes = ByteArrayOutputStream().use { bos ->
            bmp.compress(Bitmap.CompressFormat.JPEG, 82, bos)
            bos.toByteArray()
        }
        FileOutputStream(tmp).use { it.write(bytes) }
        val pfd = ParcelFileDescriptor.open(tmp, ParcelFileDescriptor.MODE_READ_ONLY, ensureProxyHandler()) {
            runCatching { tmp.delete() }
        }
        return AssetFileDescriptor(pfd, 0L, bytes.size.toLong())
    }

    private fun notifySafUploadFailed(fileName: String, detail: String) {
        val appCtx = context?.applicationContext ?: return
        Handler(Looper.getMainLooper()).post {
            runCatching {
                Toast.makeText(
                    appCtx,
                    "Failed to save $fileName to device: $detail",
                    Toast.LENGTH_LONG
                ).show()
            }
        }
    }

    private fun ensureProxyHandler(): Handler {
        proxyHandler?.let { return it }
        val thread = HandlerThread("NoBordersSafProxy").apply { start() }
        proxyThread = thread
        return Handler(thread.looper).also { proxyHandler = it }
    }

    private fun parseAndValidateDocId(documentId: String): ParsedDocId {
        val parsed = SafDocumentHelper.parseDocId(documentId)
            ?: throw FileNotFoundException("Invalid document ID")
        val active = manager.activeHost()
            ?: throw FileNotFoundException("No paired device")
        if (parsed.macId != active.macId) {
            throw FileNotFoundException("Document belongs to a different device")
        }
        return parsed
    }

    private fun requireWritableHost() = manager.activeHost()?.also {
        if (it.readonly) throw SecurityException("View-only mode is enabled for ${it.macName}")
    } ?: throw FileNotFoundException("No paired device")

    private fun notifyChildChanged(macId: String, parentVpath: String) {
        val parentId = SafDocumentHelper.encodeDocId(macId, parentVpath)
        runCatching {
            context?.contentResolver?.notifyChange(
                DocumentsContract.buildChildDocumentsUri(AUTHORITY, parentId),
                null
            )
        }
    }

    private fun appendRootRow(cursor: MatrixCursor, macId: String, title: String, readonly: Boolean) {
        var flags = Document.FLAG_DIR_PREFERS_GRID
        if (!readonly) {
            flags = flags or Document.FLAG_DIR_SUPPORTS_CREATE
        }
        cursor.newRow().apply {
            add(Document.COLUMN_DOCUMENT_ID, SafDocumentHelper.encodeDocId(macId, ""))
            add(Document.COLUMN_MIME_TYPE, Document.MIME_TYPE_DIR)
            add(Document.COLUMN_DISPLAY_NAME, title)
            add(Document.COLUMN_LAST_MODIFIED, null)
            add(Document.COLUMN_FLAGS, flags)
            add(Document.COLUMN_SIZE, null)
        }
    }

    private fun appendEntryRow(cursor: MatrixCursor, macId: String, entry: JSONObject, readonly: Boolean) {
        val isDir = entry.optBoolean("is_dir", false)
        val vpath = entry.optString("path", "")
        val name = entry.optString("name", vpath.substringAfterLast('/'))
        if (name.isBlank() || vpath.isBlank()) return
        val mime = SafDocumentHelper.resolveMimeType(name, entry.optString("mime", ""), isDir)
        val mtimeSec = entry.optDouble("mtime", 0.0)
        val lastModified = if (mtimeSec > 0.0) (mtimeSec * 1000.0).toLong() else null
        val size = if (isDir) null else entry.optLong("size", 0L).coerceAtLeast(0L)
        val hasThumb = !isDir && (entry.optBoolean("has_thumb", false) || mime.startsWith("image/") || mime.startsWith("video/"))

        var flags = 0
        if (isDir) {
            if (!readonly) flags = flags or Document.FLAG_DIR_SUPPORTS_CREATE
        } else {
            if (!readonly) flags = flags or Document.FLAG_SUPPORTS_WRITE
            if (hasThumb) flags = flags or Document.FLAG_SUPPORTS_THUMBNAIL
        }
        if (!readonly) {
            flags = flags or Document.FLAG_SUPPORTS_DELETE or Document.FLAG_SUPPORTS_RENAME
        }

        cursor.newRow().apply {
            add(Document.COLUMN_DOCUMENT_ID, SafDocumentHelper.encodeDocId(macId, vpath))
            add(Document.COLUMN_MIME_TYPE, mime)
            add(Document.COLUMN_DISPLAY_NAME, name)
            add(Document.COLUMN_LAST_MODIFIED, lastModified)
            add(Document.COLUMN_FLAGS, flags)
            add(Document.COLUMN_SIZE, size)
        }
    }
}
