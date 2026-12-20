package com.noborders.app.storage

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.util.Base64
import android.webkit.MimeTypeMap
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile
import java.util.Locale

class StorageRpcException(val code: String, val status: Int, message: String) : Exception(message)

class StorageRpcHandler(private val context: Context) {

    private val imageExts = setOf(".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
    private val videoExts = setOf(".mp4", ".mov", ".m4v", ".mkv", ".webm")
    private val textExts = setOf(
        ".txt", ".md", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
        ".py", ".js", ".ts", ".kt", ".swift", ".java", ".html", ".css", ".xml", ".csv", ".log"
    )

    fun roots(): List<Pair<String, File>> {
        val list = mutableListOf<Pair<String, File>>()
        val external = Environment.getExternalStorageDirectory()
        if (external != null && external.exists()) {
            list.add("internal" to external)
        }
        val appDir = context.getExternalFilesDir(null) ?: context.filesDir
        list.add("app" to appDir)
        return list
    }

    private fun normalizeVPath(vpath: String): String {
        val cleaned = vpath.replace('\\', '/').trim()
        if (cleaned.isEmpty() || cleaned == "/") return ""
        val parts = mutableListOf<String>()
        for (p in cleaned.split('/')) {
            if (p.isEmpty() || p == ".") continue
            if (p == "..") throw StorageRpcException("permission_denied", 403, "Path traversal denied")
            parts.add(p)
        }
        return parts.joinToString("/")
    }

    private fun resolve(vpath: String): Pair<String, File> {
        val norm = normalizeVPath(vpath)
        if (norm.isEmpty()) throw StorageRpcException("bad_request", 400, "Empty path")
        val parts = norm.split('/', limit = 2)
        val rootId = parts[0]
        val rootFile = roots().firstOrNull { it.first == rootId }?.second
            ?: throw StorageRpcException("not_found", 404, "Unknown storage root: $rootId")
        val rootCanon = rootFile.canonicalFile
        val candidate = if (parts.size > 1) File(rootCanon, parts[1]) else rootCanon
        val candCanon = candidate.canonicalFile
        if (candCanon != rootCanon && !candCanon.path.startsWith(rootCanon.path + File.separator)) {
            throw StorageRpcException("permission_denied", 403, "Escapes storage root")
        }
        return norm to candCanon
    }

    fun resolveReadableFile(vpath: String): File {
        val (_, f) = resolve(vpath)
        if (!f.exists() || f.isDirectory) {
            throw StorageRpcException("not_found", 404, "File not found")
        }
        return f
    }

    private fun guessMime(file: File): String {
        if (file.isDirectory) return "inode/directory"
        val ext = file.extension.lowercase(Locale.ROOT)
        if (ext.isNotEmpty()) {
            MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)?.let { return it }
        }
        return if (".$ext" in textExts) "text/plain" else "application/octet-stream"
    }

    private fun entryJson(file: File, vpath: String, displayName: String = file.name): JSONObject {
        val isDir = file.isDirectory
        val ext = if (isDir || file.extension.isEmpty()) "" else ".${file.extension.lowercase(Locale.ROOT)}"
        val mime = guessMime(file)
        val size = if (isDir) 0L else file.length()
        val mtime = file.lastModified() / 1000.0
        val editable = !isDir && size <= 5 * 1024 * 1024 && (mime.startsWith("text/") || ext in textExts || mime == "application/json")
        return JSONObject()
            .put("name", displayName)
            .put("path", vpath)
            .put("is_dir", isDir)
            .put("size", size)
            .put("mtime", mtime)
            .put("ctime", mtime)
            .put("mime", mime)
            .put("ext", ext)
            .put("has_thumb", !isDir && (ext in imageExts || ext in videoExts))
            .put("editable", editable)
            .put("readonly", false)
    }

    fun listRootsEntries(): JSONArray {
        val arr = JSONArray()
        for ((id, dir) in roots()) {
            val label = if (id == "internal") "Phone Internal Storage" else "App Shared Folder"
            val obj = entryJson(dir, id, label)
                .put("is_root", true)
                .put("root_id", id)
            try {
                val stat = StatFs(dir.path)
                val total = stat.totalBytes
                val free = stat.availableBytes
                obj.put(
                    "disk_usage",
                    JSONObject()
                        .put("total", total)
                        .put("free", free)
                        .put("used", total - free)
                )
            } catch (_: Exception) {}
            arr.put(obj)
        }
        return arr
    }

    fun handle(method: String, params: JSONObject): Any {
        return when (method) {
            "fs.roots" -> JSONObject().put("roots", listRootsEntries())

            "fs.list" -> {
                val path = normalizeVPath(params.optString("path", ""))
                val includeHidden = params.optBoolean("include_hidden", false)
                if (path.isEmpty()) {
                    JSONObject()
                        .put("path", "")
                        .put("name", "Phone Storage")
                        .put("entries", listRootsEntries())
                } else {
                    val (norm, dir) = resolve(path)
                    if (!dir.exists()) throw StorageRpcException("not_found", 404, "Not found: $norm")
                    if (!dir.isDirectory) throw StorageRpcException("bad_request", 400, "Not a folder")
                    val children = (dir.listFiles() ?: emptyArray())
                        .filter { includeHidden || !it.name.startsWith(".") }
                        .sortedWith(compareBy<File>({ !it.isDirectory }, { it.name.lowercase(Locale.ROOT) }))
                    val arr = JSONArray()
                    for (c in children) {
                        arr.put(entryJson(c, "$norm/${c.name}"))
                    }
                    JSONObject()
                        .put("path", norm)
                        .put("name", dir.name)
                        .put("entries", arr)
                }
            }

            "fs.stat" -> {
                val path = normalizeVPath(params.optString("path", ""))
                if (path.isEmpty()) {
                    JSONObject().put("name", "Phone Storage").put("path", "").put("is_dir", true)
                } else {
                    val (norm, f) = resolve(path)
                    if (!f.exists()) throw StorageRpcException("not_found", 404, "Not found: $norm")
                    entryJson(f, norm)
                }
            }

            "fs.read_chunk" -> {
                val (norm, f) = resolve(params.getString("path"))
                if (!f.exists() || f.isDirectory) throw StorageRpcException("not_found", 404, "File not found")
                val offset = params.optLong("offset", 0L)
                if (offset < 0L) throw StorageRpcException("bad_request", 400, "Offset must be non-negative")
                val length = params.optInt("length", 262144).coerceIn(1, 2 * 1024 * 1024)
                val total = f.length()
                if (offset >= total) {
                    JSONObject()
                        .put("path", norm)
                        .put("offset", offset)
                        .put("length", 0)
                        .put("total_size", total)
                        .put("eof", true)
                        .put("data_b64", "")
                } else {
                    val toRead = minOf(length.toLong(), total - offset).toInt()
                    val buf = ByteArray(toRead)
                    var readCount = 0
                    RandomAccessFile(f, "r").use { raf ->
                        raf.seek(offset)
                        while (readCount < toRead) {
                            val n = raf.read(buf, readCount, toRead - readCount)
                            if (n <= 0) break
                            readCount += n
                        }
                    }
                    val slice = if (readCount == buf.size) buf else buf.copyOf(readCount)
                    JSONObject()
                        .put("path", norm)
                        .put("offset", offset)
                        .put("length", readCount)
                        .put("total_size", total)
                        .put("eof", offset + readCount >= total)
                        .put("data_b64", Base64.encodeToString(slice, Base64.NO_WRAP))
                }
            }

            "fs.write_chunk" -> {
                val (norm, f) = resolve(params.getString("path"))
                val offset = params.optLong("offset", 0L)
                if (offset < 0L) throw StorageRpcException("bad_request", 400, "Offset must be non-negative")
                val truncate = params.optBoolean("truncate", false)
                val bytes = Base64.decode(params.getString("data_b64"), Base64.DEFAULT)
                f.parentFile?.mkdirs()
                if (truncate && f.exists()) f.delete()
                RandomAccessFile(f, "rw").use { raf ->
                    raf.seek(offset)
                    raf.write(bytes)
                }
                entryJson(f, norm)
            }

            "fs.read_text" -> {
                val (norm, f) = resolve(params.getString("path"))
                if (!f.exists() || f.isDirectory) throw StorageRpcException("not_found", 404, "File not found")
                if (f.length() > 5 * 1024 * 1024) throw StorageRpcException("bad_request", 400, "File too large")
                JSONObject().put("path", norm).put("text", f.readText(Charsets.UTF_8))
            }

            "fs.write_text" -> {
                val (norm, f) = resolve(params.getString("path"))
                f.parentFile?.mkdirs()
                f.writeText(params.getString("text"), Charsets.UTF_8)
                entryJson(f, norm)
            }

            "fs.mkdir" -> {
                val (norm, f) = resolve(params.getString("path"))
                val existOk = params.optBoolean("exist_ok", false)
                if (f.exists()) {
                    if (!existOk || !f.isDirectory) {
                        throw StorageRpcException("exists", 409, "Path already exists")
                    }
                } else if (!f.mkdirs()) {
                    throw StorageRpcException("storage_error", 400, "Failed to create directory")
                }
                entryJson(f, norm)
            }

            "fs.rename" -> {
                val (srcNorm, src) = resolve(params.getString("path"))
                if (!src.exists()) throw StorageRpcException("not_found", 404, "Not found")
                val newName = params.getString("new_name").trim()
                if (newName.isEmpty() || '/' in newName || '\\' in newName || newName == ".." || newName == ".") {
                    throw StorageRpcException("bad_request", 400, "Invalid filename")
                }
                val overwrite = params.optBoolean("overwrite", false)
                val dst = File(src.parentFile, newName)
                if (dst.exists()) {
                    if (!overwrite) throw StorageRpcException("exists", 409, "Destination already exists")
                    dst.deleteRecursively()
                }
                if (!src.renameTo(dst)) throw StorageRpcException("storage_error", 400, "Rename failed")
                val parentVp = srcNorm.substringBeforeLast('/', "")
                val dstNorm = if (parentVp.isEmpty()) newName else "$parentVp/$newName"
                entryJson(dst, dstNorm)
            }

            "fs.move" -> {
                val (_, src) = resolve(params.getString("src"))
                val (dstNorm, dst) = resolve(params.getString("dst"))
                if (!src.exists()) throw StorageRpcException("not_found", 404, "Not found")
                val srcCanon = src.canonicalFile
                val dstCanon = dst.canonicalFile
                if (dstCanon == srcCanon || dstCanon.path.startsWith(srcCanon.path + File.separator)) {
                    throw StorageRpcException("bad_request", 400, "Cannot move folder into itself")
                }
                val overwrite = params.optBoolean("overwrite", false)
                dst.parentFile?.mkdirs()
                if (dst.exists()) {
                    if (!overwrite) throw StorageRpcException("exists", 409, "Destination already exists")
                    dst.deleteRecursively()
                }
                if (!src.renameTo(dst)) {
                    src.copyRecursively(dst, overwrite = true)
                    src.deleteRecursively()
                }
                entryJson(dst, dstNorm)
            }

            "fs.copy" -> {
                val (_, src) = resolve(params.getString("src"))
                val (dstNorm, dst) = resolve(params.getString("dst"))
                if (!src.exists()) throw StorageRpcException("not_found", 404, "Not found")
                val overwrite = params.optBoolean("overwrite", false)
                dst.parentFile?.mkdirs()
                if (dst.exists() && !overwrite) {
                    throw StorageRpcException("exists", 409, "Destination already exists")
                }
                src.copyRecursively(dst, overwrite = overwrite)
                entryJson(dst, dstNorm)
            }

            "fs.delete" -> {
                val (norm, f) = resolve(params.getString("path"))
                if ('/' !in norm) throw StorageRpcException("permission_denied", 403, "Cannot delete a top-level storage root")
                if (!f.exists()) throw StorageRpcException("not_found", 404, "Not found")
                val toTrash = params.optBoolean("to_trash", true)
                val rootId = norm.substringBefore('/')
                val rootDir = roots().firstOrNull { it.first == rootId }?.second?.canonicalFile
                if (toTrash && rootDir != null && !norm.startsWith("$rootId/.noborders_trash/")) {
                    val trashDir = File(rootDir, ".noborders_trash")
                    trashDir.mkdirs()
                    val ext = if (f.extension.isEmpty() || f.isDirectory) "" else ".${f.extension}"
                    val stem = if (f.isDirectory || f.extension.isEmpty()) f.name else f.nameWithoutExtension
                    var candidate = File(trashDir, f.name)
                    var counter = 2
                    while (candidate.exists()) {
                        candidate = File(trashDir, "$stem ($counter)$ext")
                        counter++
                    }
                    if (!f.renameTo(candidate)) {
                        f.copyRecursively(candidate, overwrite = true)
                        f.deleteRecursively()
                    }
                    JSONObject().put("deleted", norm).put("trashed_to", candidate.name)
                } else {
                    if (!f.deleteRecursively()) throw StorageRpcException("storage_error", 400, "Delete failed")
                    JSONObject().put("deleted", norm)
                }
            }

            "fs.search" -> {
                val q = params.optString("query", "").trim().lowercase(Locale.ROOT)
                val limit = params.optInt("limit", 80)
                val results = JSONArray()
                if (q.isNotEmpty()) {
                    for ((rid, rootDir) in roots()) {
                        scanSearch(rootDir, rid, q, results, limit)
                        if (results.length() >= limit) break
                    }
                }
                JSONObject().put("entries", results)
            }

            "fs.thumbnail" -> {
                val (_, f) = resolve(params.getString("path"))
                if (!f.exists() || f.isDirectory) {
                    throw StorageRpcException("not_found", 404, "File not found")
                }
                val maxSize = params.optInt("max_size", 320).coerceIn(32, 1600)
                val ext = if (f.extension.isEmpty()) "" else ".${f.extension.lowercase(Locale.ROOT)}"
                val bmp = if (ext in videoExts) {
                    val retriever = MediaMetadataRetriever()
                    try {
                        retriever.setDataSource(f.absolutePath)
                        retriever.getFrameAtTime(1_000_000L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                            ?: retriever.getFrameAtTime(0L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC)
                            ?: retriever.frameAtTime
                    } catch (_: Exception) {
                        null
                    } finally {
                        try {
                            retriever.release()
                        } catch (_: Exception) {}
                    } ?: throw StorageRpcException("bad_request", 400, "Cannot extract video thumbnail")
                } else {
                    val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                    BitmapFactory.decodeFile(f.absolutePath, opts)
                    var sample = 1
                    while (opts.outWidth / sample > maxSize * 2 || opts.outHeight / sample > maxSize * 2) {
                        sample *= 2
                    }
                    BitmapFactory.decodeFile(
                        f.absolutePath,
                        BitmapFactory.Options().apply { inSampleSize = sample }
                    ) ?: throw StorageRpcException("bad_request", 400, "Cannot decode image")
                }
                val scale = minOf(maxSize.toFloat() / bmp.width, maxSize.toFloat() / bmp.height, 1f)
                val scaled = if (scale < 1f) {
                    Bitmap.createScaledBitmap(
                        bmp,
                        (bmp.width * scale).toInt().coerceAtLeast(1),
                        (bmp.height * scale).toInt().coerceAtLeast(1),
                        true
                    )
                } else {
                    bmp
                }
                val out = ByteArrayOutputStream()
                scaled.compress(Bitmap.CompressFormat.JPEG, 82, out)
                if (scaled !== bmp) bmp.recycle()
                scaled.recycle()
                JSONObject()
                    .put("data_b64", Base64.encodeToString(out.toByteArray(), Base64.NO_WRAP))
                    .put("mime", "image/jpeg")
            }

            "device.info" -> JSONObject()
                .put("device_name", Build.MODEL ?: "Android")
                .put("platform", "android")
                .put("roots", listRootsEntries())

            else -> throw StorageRpcException("method_not_found", 404, "Unknown method: $method")
        }
    }

    private fun scanSearch(dir: File, vpath: String, query: String, out: JSONArray, limit: Int) {
        if (out.length() >= limit) return
        val files = dir.listFiles() ?: return
        for (f in files) {
            if (f.name.startsWith(".")) continue
            val childVp = "$vpath/${f.name}"
            if (query in f.name.lowercase(Locale.ROOT)) {
                out.put(entryJson(f, childVp))
                if (out.length() >= limit) return
            }
            if (f.isDirectory) {
                scanSearch(f, childVp, query, out, limit)
            }
        }
    }
}
