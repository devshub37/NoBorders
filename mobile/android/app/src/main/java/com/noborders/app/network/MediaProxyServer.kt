package com.noborders.app.network

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.BufferedInputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.Locale
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.ThreadFactory
import java.util.concurrent.atomic.AtomicInteger

internal data class MediaProxyRequest(
    val method: String,
    val vpath: String,
    val fileName: String,
    val requestedSize: Long,
    val mtime: Double,
    val mime: String
)

internal sealed class MediaProxyParseResult {
    data class Valid(val request: MediaProxyRequest) : MediaProxyParseResult()
    data class Error(val statusCode: Int, val statusText: String) : MediaProxyParseResult()
}

internal object MediaProxyRequestParser {
    fun generateSessionToken(): String {
        val bytes = ByteArray(16)
        SecureRandom().nextBytes(bytes)
        return bytes.joinToString("") { "%02x".format(it) }
    }

    fun sanitizeVpath(raw: String?): String? {
        if (raw.isNullOrBlank() || raw.indexOf('\u0000') >= 0) return null
        val cleaned = raw.replace('\\', '/').trim().trim('/')
        if (cleaned.isEmpty()) return null
        val parts = cleaned.split('/')
        val safe = ArrayList<String>(parts.size)
        for (p in parts) {
            when {
                p.isEmpty() || p == "." -> continue
                p == ".." -> return null
                else -> safe.add(p)
            }
        }
        if (safe.isEmpty()) return null
        return safe.joinToString("/")
    }

    fun parseAndValidate(methodRaw: String, target: String, expectedToken: String): MediaProxyParseResult {
        val method = methodRaw.trim().uppercase(Locale.ROOT)
        if (method != "GET" && method != "HEAD") {
            return MediaProxyParseResult.Error(405, "Method Not Allowed")
        }
        if (target.isBlank() || !target.startsWith("/")) {
            return MediaProxyParseResult.Error(400, "Bad Request")
        }

        val qIdx = target.indexOf('?')
        val pathPart = if (qIdx >= 0) target.substring(0, qIdx) else target
        val queryPart = if (qIdx >= 0) target.substring(qIdx + 1) else ""

        val params = LinkedHashMap<String, String>()
        if (queryPart.isNotEmpty()) {
            for (pair in queryPart.split('&')) {
                if (pair.isEmpty()) continue
                val eq = pair.indexOf('=')
                val k = try {
                    URLDecoder.decode(if (eq >= 0) pair.substring(0, eq) else pair, "UTF-8")
                } catch (_: Exception) {
                    return MediaProxyParseResult.Error(400, "Bad Request")
                }
                val v = try {
                    if (eq >= 0) URLDecoder.decode(pair.substring(eq + 1), "UTF-8") else ""
                } catch (_: Exception) {
                    return MediaProxyParseResult.Error(400, "Bad Request")
                }
                params[k] = v
            }
        }

        val providedToken = params["token"].orEmpty()
        val tokenOk = expectedToken.isNotBlank() &&
            providedToken.isNotBlank() &&
            MessageDigest.isEqual(
                providedToken.toByteArray(Charsets.UTF_8),
                expectedToken.toByteArray(Charsets.UTF_8)
            )
        if (!tokenOk) {
            return MediaProxyParseResult.Error(403, "Forbidden")
        }

        val vpath = sanitizeVpath(params["path"])
            ?: return MediaProxyParseResult.Error(400, "Bad Request")

        val rawSegment = pathPart.trimEnd('/').substringAfterLast('/', "")
        val decodedSegment = try {
            URLDecoder.decode(rawSegment, "UTF-8")
        } catch (_: Exception) {
            ""
        }
        val fileName = decodedSegment.takeIf { it.isNotBlank() } ?: vpath.substringAfterLast('/', "media.bin")
        val requestedSize = params["size"]?.toLongOrNull() ?: -1L
        val mtime = params["mtime"]?.toDoubleOrNull() ?: 0.0
        val mime = params["mime"]?.takeIf { it.isNotBlank() } ?: "application/octet-stream"

        return MediaProxyParseResult.Valid(
            MediaProxyRequest(
                method = method,
                vpath = vpath,
                fileName = fileName,
                requestedSize = requestedSize,
                mtime = mtime,
                mime = mime
            )
        )
    }
}

internal class MediaProxyServer(
    private val context: Context,
    private val pairingClient: PairingClient,
    private val callMacFn: suspend (method: String, params: JSONObject) -> JSONObject,
    private val acquireSessionFn: (
        vpath: String,
        fileName: String,
        size: Long,
        mtime: Double,
        mime: String
    ) -> MediaStreamBlockSession,
    private val releaseSessionFn: (MediaStreamBlockSession) -> Unit
) {
    companion object {
        private const val PROXY_POOL_SIZE = 8
    }

    private var mediaProxyServer: ServerSocket? = null
    private var mediaProxyPort: Int = 0
    private var mediaProxyExecutor: ExecutorService? = null
    private val mediaProxyLock = Any()
    private val workerSeq = AtomicInteger(0)

    @Volatile
    private var sessionToken: String = MediaProxyRequestParser.generateSessionToken()

    private fun ensureExecutorLocked(): ExecutorService {
        val existing = mediaProxyExecutor
        if (existing != null && !existing.isShutdown && !existing.isTerminated) {
            return existing
        }
        val factory = ThreadFactory { r ->
            Thread(r, "noborders-proxy-worker-${workerSeq.incrementAndGet()}").apply {
                isDaemon = true
            }
        }
        return Executors.newFixedThreadPool(PROXY_POOL_SIZE, factory).also {
            mediaProxyExecutor = it
        }
    }

    fun shutdown() {
        synchronized(mediaProxyLock) {
            runCatching { mediaProxyServer?.close() }
            mediaProxyServer = null
            mediaProxyPort = 0
            mediaProxyExecutor?.shutdownNow()
            mediaProxyExecutor = null
            sessionToken = MediaProxyRequestParser.generateSessionToken()
        }
    }

    suspend fun resolveDocumentStreamingUrl(uri: Uri): Pair<String, String>? = withContext(Dispatchers.IO) {
        if (uri.authority != "${context.packageName}.documents") return@withContext null
        val docId = runCatching { DocumentsContract.getDocumentId(uri) }.getOrNull() ?: return@withContext null
        val sep = docId.indexOf(':')
        if (sep <= 0) return@withContext null
        val macId = docId.substring(0, sep).trim()
        val vpath = MediaProxyRequestParser.sanitizeVpath(docId.substring(sep + 1)) ?: return@withContext null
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
            val cleanVpath = MediaProxyRequestParser.sanitizeVpath(vpath)
                ?: throw IllegalArgumentException("Invalid media path")
            val port = ensureMediaProxyPort()
            val safeName = Uri.encode(fileName.ifBlank { "media.bin" })
            val tok = sessionToken
            "http://127.0.0.1:$port/media/$safeName?path=${Uri.encode(cleanVpath)}&size=$size&mtime=$mtime&mime=${Uri.encode(mime)}&token=${Uri.encode(tok)}"
        }

    private fun ensureMediaProxyPort(): Int {
        synchronized(mediaProxyLock) {
            val existing = mediaProxyServer
            if (existing != null && !existing.isClosed && mediaProxyPort > 0) {
                ensureExecutorLocked()
                return mediaProxyPort
            }
            val exec = ensureExecutorLocked()
            val server = ServerSocket(0, 32, InetAddress.getByName("127.0.0.1"))
            mediaProxyServer = server
            mediaProxyPort = server.localPort
            Thread({
                while (!server.isClosed) {
                    try {
                        val clientSock = server.accept()
                        exec.execute { handleMediaProxyClient(clientSock) }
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
                val parsed = when (val res = MediaProxyRequestParser.parseAndValidate(reqParts[0], reqParts[1], sessionToken)) {
                    is MediaProxyParseResult.Error -> {
                        val extraHdr = if (res.statusCode == 405) "Allow: GET, HEAD\r\n" else ""
                        sock.getOutputStream().write(
                            "HTTP/1.1 ${res.statusCode} ${res.statusText}\r\n${extraHdr}Connection: close\r\n\r\n".toByteArray(Charsets.US_ASCII)
                        )
                        return
                    }
                    is MediaProxyParseResult.Valid -> res.request
                }

                val method = parsed.method
                val vpath = parsed.vpath
                val fileName = parsed.fileName
                val requestedSize = parsed.requestedSize
                val mtime = parsed.mtime
                var mime = parsed.mime

                session = acquireSessionFn(vpath, fileName, requestedSize, mtime, mime)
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
                session?.let { releaseSessionFn(it) }
            }
        }
    }
}
