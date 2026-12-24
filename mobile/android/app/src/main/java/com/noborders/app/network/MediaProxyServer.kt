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
import java.util.Locale
import java.util.concurrent.Executors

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
    private var mediaProxyServer: ServerSocket? = null
    private var mediaProxyPort: Int = 0
    private val mediaProxyExecutor = Executors.newCachedThreadPool()
    private val mediaProxyLock = Any()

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
