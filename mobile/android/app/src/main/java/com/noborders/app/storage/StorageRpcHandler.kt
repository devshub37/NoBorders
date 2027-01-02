package com.noborders.app.storage

import android.content.Context
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaMetadataRetriever
import android.os.Build
import android.os.Environment
import android.os.StatFs
import android.webkit.MimeTypeMap
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.RandomAccessFile
import java.nio.file.Files
import java.nio.file.Path
import java.util.Base64
import java.util.Locale

class StorageRpcException(val code: String, val status: Int, message: String) : Exception(message)

data class AccessPolicy(
    val allowedRoots: List<String>? = null,
    val allowedPaths: List<String>? = null,
    val deniedPaths: List<String> = emptyList(),
    val readonly: Boolean = true
) {
    private fun norm(p: String): String =
        p.replace('\\', '/').trim().trim('/').split('/').filter { it.isNotEmpty() && it != "." && it != ".." }.joinToString("/")

    fun isPathAllowed(vpath: String): Boolean {
        val clean = norm(vpath)
        if (clean.isEmpty()) return true
        for (d in deniedPaths) {
            val dc = norm(d)
            if (dc.isNotEmpty() && (clean == dc || clean.startsWith("$dc/"))) return false
        }
        allowedPaths?.let { ap ->
            for (a in ap) {
                val ac = norm(a)
                if (ac.isNotEmpty() && (clean == ac || clean.startsWith("$ac/"))) return true
            }
        }
        allowedRoots?.let { ar ->
            return ar.contains(clean.substringBefore('/'))
        }
        return true
    }

    fun isRootVisible(rootId: String): Boolean {
        val rid = norm(rootId)
        if (allowedRoots == null && allowedPaths == null) return isPathAllowed(rid)
        if (allowedRoots?.contains(rid) == true && isPathAllowed(rid)) return true
        if (allowedPaths?.any { val c = norm(it); c == rid || c.startsWith("$rid/") } == true) return true
        return false
    }

    fun hasDeniedDescendant(vpath: String): Boolean {
        val clean = norm(vpath)
        return deniedPaths.any { norm(it).startsWith("$clean/") }
    }

    fun toggle(vpath: String, isRoot: Boolean, allRootIds: List<String>): AccessPolicy {
        val clean = norm(vpath)
        val currentlyAllowed = isPathAllowed(clean)
        if (isRoot) {
            val baseRoots = (allowedRoots ?: allRootIds).toMutableList()
            var nextDenied = deniedPaths.filter { val d = norm(it); d != clean && !d.startsWith("$clean/") }
            var nextAllowedPaths = allowedPaths?.toMutableList()
            if (currentlyAllowed) {
                baseRoots.removeAll { it == clean }
                nextAllowedPaths?.removeAll { val a = norm(it); a == clean || a.startsWith("$clean/") }
            } else {
                if (!baseRoots.contains(clean)) baseRoots.add(clean)
            }
            return AccessPolicy(baseRoots, nextAllowedPaths, nextDenied, readonly)
        }
        return if (currentlyAllowed) {
            val nextDenied = (deniedPaths.filter { val d = norm(it); d != clean && !d.startsWith("$clean/") } + clean)
            val nextAllowedPaths = allowedPaths?.filter { val a = norm(it); a != clean && !a.startsWith("$clean/") }
            AccessPolicy(allowedRoots, nextAllowedPaths, nextDenied, readonly)
        } else {
            val nextDenied = deniedPaths.filter { val d = norm(it); d != clean && !d.startsWith("$clean/") }
            val rid = clean.substringBefore('/')
            val nextAllowedPaths = if (allowedRoots != null && !allowedRoots.contains(rid)) {
                ((allowedPaths ?: emptyList()) + clean).distinct()
            } else {
                allowedPaths
            }
            AccessPolicy(allowedRoots, nextAllowedPaths, nextDenied, readonly)
        }
    }

    fun summaryText(): String {
        val ar = allowedRoots
        val ap = allowedPaths
        val base = when {
            ar != null && ar.isEmpty() && ap.isNullOrEmpty() -> "Blocked"
            ar != null || ap != null || deniedPaths.isNotEmpty() -> "Custom"
            else -> "All Folders"
        }
        return if (readonly && base != "Blocked") "View Only · $base" else base
    }

    fun toJson(): JSONObject = JSONObject().apply {
        put("readonly", readonly)
        put("allowed_roots", if (allowedRoots == null) JSONObject.NULL else JSONArray(allowedRoots))
        put("allowed_paths", if (allowedPaths == null) JSONObject.NULL else JSONArray(allowedPaths))
        put("denied_paths", JSONArray(deniedPaths))
    }

    companion object {
        fun fromJson(raw: String?): AccessPolicy {
            if (raw.isNullOrBlank()) return AccessPolicy()
            return runCatching {
                val obj = JSONObject(raw)
                val ar = if (obj.isNull("allowed_roots")) null else obj.optJSONArray("allowed_roots")?.let { arr ->
                    (0 until arr.length()).mapNotNull { arr.optString(it).takeIf(String::isNotBlank) }
                }
                val ap = if (obj.isNull("allowed_paths")) null else obj.optJSONArray("allowed_paths")?.let { arr ->
                    (0 until arr.length()).mapNotNull { arr.optString(it).takeIf(String::isNotBlank) }
                }
                val dp = obj.optJSONArray("denied_paths")?.let { arr ->
                    (0 until arr.length()).mapNotNull { arr.optString(it).takeIf(String::isNotBlank) }
                } ?: emptyList()
                val ro = if (obj.has("readonly")) obj.optBoolean("readonly", true) else true
                AccessPolicy(ar, ap, dp, ro)
            }.getOrDefault(AccessPolicy())
        }
    }
}

class StorageRpcHandler internal constructor(
    private val accessPrefs: SharedPreferences,
    private val rootsProvider: () -> List<Pair<String, File>>
) {

    constructor(context: Context) : this(
        accessPrefs = context.applicationContext.getSharedPreferences("noborders_access_prefs", Context.MODE_PRIVATE),
        rootsProvider = {
            val list = mutableListOf<Pair<String, File>>()
            val external = Environment.getExternalStorageDirectory()
            if (external != null && external.exists()) {
                list.add("internal" to external)
            }
            val appDir = context.applicationContext.getExternalFilesDir(null) ?: context.applicationContext.filesDir
            list.add("app" to appDir)
            list
        }
    )

    @Volatile private var activeHostId: String? = null

    fun setActiveHost(macId: String?) {
        activeHostId = macId?.trim()?.ifBlank { null }
    }

    fun getDefaultPolicy(): AccessPolicy = AccessPolicy.fromJson(accessPrefs.getString("policy_default", null))

    fun setDefaultPolicy(policy: AccessPolicy) {
        accessPrefs.edit().putString("policy_default", policy.toJson().toString()).apply()
    }

    fun getHostPolicy(macId: String): AccessPolicy {
        val raw = accessPrefs.getString("policy_$macId", null)
        return if (!raw.isNullOrBlank()) AccessPolicy.fromJson(raw) else getDefaultPolicy()
    }

    fun setHostPolicy(macId: String, policy: AccessPolicy) {
        accessPrefs.edit().putString("policy_$macId", policy.toJson().toString()).apply()
    }

    private fun currentPolicy(): AccessPolicy {
        val id = activeHostId
        return if (!id.isNullOrBlank()) getHostPolicy(id) else getDefaultPolicy()
    }

    private fun ensureAllowed(vpath: String) {
        val norm = normalizeVPath(vpath)
        if (norm.isNotEmpty() && !currentPolicy().isPathAllowed(norm)) {
            throw StorageRpcException("permission_denied", 403, "Access blocked by phone owner: $norm")
        }
    }

    private fun ensureWritable(vpath: String) {
        ensureAllowed(vpath)
        if (currentPolicy().readonly) {
            throw StorageRpcException("permission_denied", 403, "View-only mode enabled by phone owner")
        }
    }

    private val imageExts = setOf(".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
    private val videoExts = setOf(".mp4", ".mov", ".m4v", ".mkv", ".webm")
    private val textExts = setOf(
        ".txt", ".md", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg",
        ".py", ".js", ".ts", ".kt", ".swift", ".java", ".html", ".css", ".xml", ".csv", ".log"
    )

    fun roots(): List<Pair<String, File>> = rootsProvider()

    private fun isCanonWithinRoot(candCanon: File, rootCanon: File): Boolean {
        val prefix = if (rootCanon.path.endsWith(File.separator)) rootCanon.path else rootCanon.path + File.separator
        return candCanon == rootCanon || candCanon.path.startsWith(prefix)
    }

    private fun resolveSymlinksSafely(path: Path): File {
        var hops = 0
        fun walk(base: Path, components: List<String>): Path {
            var cur = base
            for (comp in components) {
                when (comp) {
                    "", "." -> Unit
                    ".." -> cur = cur.parent ?: cur
                    else -> {
                        cur = cur.resolve(comp)
                        if (Files.isSymbolicLink(cur)) {
                            hops++
                            if (hops > 32) {
                                throw StorageRpcException("permission_denied", 403, "Too many symbolic links")
                            }
                            val target = Files.readSymbolicLink(cur)
                            val nextBase = if (target.isAbsolute) target.root else (cur.parent ?: cur)
                            val nextParts = (0 until target.nameCount).map { target.getName(it).toString() }
                            cur = walk(nextBase, nextParts)
                        }
                    }
                }
            }
            return cur
        }
        val abs = path.toAbsolutePath()
        val root = abs.root ?: return abs.toFile()
        val parts = (0 until abs.nameCount).map { abs.getName(it).toString() }
        return walk(root, parts).toFile()
    }

    private fun isWithinRoot(candidate: File, rootCanon: File): Boolean {
        return try {
            val candCanon = candidate.canonicalFile
            if (!isCanonWithinRoot(candCanon, rootCanon)) return false
            val resolved = resolveSymlinksSafely(candidate.toPath()).canonicalFile
            isCanonWithinRoot(resolved, rootCanon)
        } catch (_: Exception) {
            false
        }
    }

    private fun rootCanonForVpath(vpath: String): File? {
        val rootId = normalizeVPath(vpath).substringBefore('/')
        return roots().firstOrNull { it.first == rootId }?.second?.canonicalFile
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
        var current = rootCanon
        if (parts.size > 1) {
            for (seg in parts[1].split('/')) {
                if (seg.isEmpty()) continue
                val next = File(current, seg)
                val resolved = try {
                    resolveSymlinksSafely(next.toPath())
                } catch (e: StorageRpcException) {
                    throw e
                } catch (_: Exception) {
                    throw StorageRpcException("permission_denied", 403, "Escapes storage root")
                }
                val resolvedCanon = resolved.canonicalFile
                if (!isCanonWithinRoot(resolved, rootCanon) || !isCanonWithinRoot(resolvedCanon, rootCanon)) {
                    throw StorageRpcException("permission_denied", 403, "Escapes storage root")
                }
                current = resolvedCanon
            }
        }
        val candCanon = current.canonicalFile
        if (!isCanonWithinRoot(candCanon, rootCanon)) {
            throw StorageRpcException("permission_denied", 403, "Escapes storage root")
        }
        return norm to candCanon
    }

    fun resolveReadableFile(vpath: String): File {
        val (norm, f) = resolve(vpath)
        ensureAllowed(norm)
        if (!f.exists() || f.isDirectory) {
            throw StorageRpcException("not_found", 404, "File not found")
        }
        return f
    }

    private fun guessMime(file: File): String {
        if (file.isDirectory) return "inode/directory"
        val ext = file.extension.lowercase(Locale.ROOT)
        if (ext.isNotEmpty()) {
            runCatching {
                MimeTypeMap.getSingleton().getMimeTypeFromExtension(ext)
            }.getOrNull()?.let { return it }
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
            .put("readonly", currentPolicy().readonly)
    }

    fun listAllRootsEntriesUnfiltered(): JSONArray {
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

    fun listDirUnfiltered(vpath: String): List<Triple<String, String, Boolean>> {
        val norm = normalizeVPath(vpath)
        if (norm.isEmpty()) {
            return roots().map { (id, _) ->
                Triple(if (id == "internal") "Phone Internal Storage" else "App Shared Folder", id, true)
            }
        }
        val (_, dir) = resolve(norm)
        if (!dir.exists() || !dir.isDirectory) return emptyList()
        val rootCanon = rootCanonForVpath(norm) ?: return emptyList()
        return (dir.listFiles() ?: emptyArray())
            .filter { !it.name.startsWith(".") && isWithinRoot(it, rootCanon) }
            .sortedWith(compareBy<File>({ !it.isDirectory }, { it.name.lowercase(Locale.ROOT) }))
            .map { Triple(it.name, "$norm/${it.name}", it.isDirectory) }
    }

    fun listRootsEntries(): JSONArray {
        val policy = currentPolicy()
        val full = listAllRootsEntriesUnfiltered()
        val arr = JSONArray()
        for (i in 0 until full.length()) {
            val obj = full.optJSONObject(i) ?: continue
            val id = obj.optString("root_id", "")
            if (policy.isRootVisible(id)) {
                arr.put(obj)
            }
        }
        return arr
    }

    fun handle(method: String, params: JSONObject): Any {
        return when (method) {
            "fs.roots" -> JSONObject().put("roots", listRootsEntries())

            "fs.list" -> {
                val path = normalizeVPath(params.optString("path", ""))
                val includeHidden = params.optBoolean("include_hidden", false)
                val policy = currentPolicy()
                if (path.isEmpty()) {
                    JSONObject()
                        .put("path", "")
                        .put("name", "Phone Storage")
                        .put("entries", listRootsEntries())
                } else {
                    ensureAllowed(path)
                    val (norm, dir) = resolve(path)
                    if (!dir.exists()) throw StorageRpcException("not_found", 404, "Not found: $norm")
                    if (!dir.isDirectory) throw StorageRpcException("bad_request", 400, "Not a folder")
                    val rootCanon = rootCanonForVpath(norm)
                        ?: throw StorageRpcException("not_found", 404, "Unknown storage root")
                    val children = (dir.listFiles() ?: emptyArray())
                        .filter {
                            (includeHidden || !it.name.startsWith(".")) &&
                                isWithinRoot(it, rootCanon) &&
                                policy.isPathAllowed("$norm/${it.name}")
                        }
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
                    ensureAllowed(path)
                    val (norm, f) = resolve(path)
                    if (!f.exists()) throw StorageRpcException("not_found", 404, "Not found: $norm")
                    entryJson(f, norm)
                }
            }

            "fs.read_chunk" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureAllowed(norm)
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
                        .put("data_b64", Base64.getEncoder().encodeToString(slice))
                }
            }

            "fs.write_chunk" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureWritable(norm)
                if (f.exists() && f.isDirectory) {
                    throw StorageRpcException("bad_request", 400, "Cannot write chunks to a directory")
                }
                val offset = params.optLong("offset", 0L)
                if (offset < 0L) throw StorageRpcException("bad_request", 400, "Offset must be non-negative")
                val truncate = params.optBoolean("truncate", false)
                val rawB64 = params.getString("data_b64")
                val bytes = try {
                    Base64.getMimeDecoder().decode(rawB64.trim())
                } catch (_: IllegalArgumentException) {
                    throw StorageRpcException("bad_request", 400, "Invalid base64 data")
                }
                if (bytes.size > 8 * 1024 * 1024) {
                    throw StorageRpcException("bad_request", 400, "Chunk exceeds maximum size")
                }
                f.parentFile?.mkdirs()
                RandomAccessFile(f, "rw").use { raf ->
                    if (truncate) raf.setLength(0L)
                    raf.seek(offset)
                    raf.write(bytes)
                }
                entryJson(f, norm)
            }

            "fs.read_text" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureAllowed(norm)
                if (!f.exists() || f.isDirectory) throw StorageRpcException("not_found", 404, "File not found")
                if (f.length() > 5 * 1024 * 1024) throw StorageRpcException("bad_request", 400, "File too large")
                JSONObject().put("path", norm).put("text", f.readText(Charsets.UTF_8))
            }

            "fs.write_text" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureWritable(norm)
                if (f.exists() && f.isDirectory) {
                    throw StorageRpcException("bad_request", 400, "Cannot write text to a directory")
                }
                f.parentFile?.mkdirs()
                f.writeText(params.getString("text"), Charsets.UTF_8)
                entryJson(f, norm)
            }

            "fs.mkdir" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureWritable(norm)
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
                ensureWritable(srcNorm)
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
                val (srcNorm, src) = resolve(params.getString("src"))
                val (dstNorm, dst) = resolve(params.getString("dst"))
                ensureWritable(srcNorm)
                ensureWritable(dstNorm)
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
                val (srcNorm, src) = resolve(params.getString("src"))
                val (dstNorm, dst) = resolve(params.getString("dst"))
                ensureAllowed(srcNorm)
                ensureWritable(dstNorm)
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
                ensureWritable(norm)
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
                val limit = params.optInt("limit", 80).coerceIn(1, 500)
                val results = JSONArray()
                if (q.isNotEmpty()) {
                    for ((rid, rootDir) in roots()) {
                        val rootCanon = rootDir.canonicalFile
                        scanSearch(rootCanon, rootCanon, rid, q, results, limit, HashSet())
                        if (results.length() >= limit) break
                    }
                }
                JSONObject().put("entries", results)
            }

            "fs.thumbnail" -> {
                val (norm, f) = resolve(params.getString("path"))
                ensureAllowed(norm)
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
                    .put("data_b64", Base64.getEncoder().encodeToString(out.toByteArray()))
                    .put("mime", "image/jpeg")
            }

            "device.info" -> JSONObject()
                .put("device_name", Build.MODEL ?: "Android")
                .put("platform", "android")
                .put("roots", listRootsEntries())

            else -> throw StorageRpcException("method_not_found", 404, "Unknown method: $method")
        }
    }

    private fun scanSearch(
        dir: File,
        rootCanon: File,
        vpath: String,
        query: String,
        out: JSONArray,
        limit: Int,
        visitedDirs: MutableSet<String>
    ) {
        if (out.length() >= limit) return
        if (!isWithinRoot(dir, rootCanon)) return
        val dirCanonPath = runCatching { dir.canonicalPath }.getOrNull() ?: return
        if (!visitedDirs.add(dirCanonPath)) return
        val policy = currentPolicy()
        if (!policy.isPathAllowed(vpath) && !policy.isRootVisible(vpath.substringBefore('/'))) return
        val files = dir.listFiles() ?: return
        for (f in files) {
            if (f.name.startsWith(".")) continue
            if (!isWithinRoot(f, rootCanon)) continue
            val childVp = "$vpath/${f.name}"
            if (!policy.isPathAllowed(childVp)) continue
            if (query in f.name.lowercase(Locale.ROOT)) {
                out.put(entryJson(f, childVp))
                if (out.length() >= limit) return
            }
            if (f.isDirectory) {
                scanSearch(f, rootCanon, childVp, query, out, limit, visitedDirs)
            }
        }
    }
}
