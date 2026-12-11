package com.noborders.app.network

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.util.Base64
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.storage.StorageRpcException
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import okhttp3.*
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.NetworkInterface
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.TimeUnit

data class ConnectionState(
    val paired: Boolean = false,
    val connected: Boolean = false,
    val transport: String = "disconnected",
    val macName: String = "",
    val macId: String = "",
    val statusText: String = "Not paired"
)

class HybridConnectionManager private constructor(private val context: Context) {
    companion object {
        @Volatile private var instance: HybridConnectionManager? = null
        fun get(context: Context): HybridConnectionManager =
            instance ?: synchronized(this) {
                instance ?: HybridConnectionManager(context.applicationContext).also { instance = it }
            }
    }

    private val prefs = context.getSharedPreferences("noborders_pairing", Context.MODE_PRIVATE)
    private val keyPair = CryptoManager.loadOrCreateKeyPair(context)
    private val storageHandler = StorageRpcHandler(context)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val client = OkHttpClient.Builder()
        .connectTimeout(4, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private val pendingRpc = ConcurrentHashMap<String, CompletableDeferred<JSONObject>>()
    private var ws: WebSocket? = null
    private var loopJob: Job? = null
    private var sharedKey: ByteArray? = null

    private val _state = MutableStateFlow(loadInitialState())
    val state: StateFlow<ConnectionState> = _state

    private val _clipboardHistory = MutableStateFlow<List<String>>(emptyList())
    val clipboardHistory: StateFlow<List<String>> = _clipboardHistory

    private fun loadInitialState(): ConnectionState {
        val tok = prefs.getString("auth_token", null)
        return if (tok != null) {
            ConnectionState(
                paired = true,
                macName = prefs.getString("mac_name", "Mac") ?: "Mac",
                macId = prefs.getString("mac_id", "") ?: "",
                statusText = "Paired — connecting…"
            )
        } else {
            ConnectionState()
        }
    }

    suspend fun pairWithQrUrl(qrText: String): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val trimmed = qrText.trim()
            if (trimmed.startsWith("{")) {
                val obj = JSONObject(trimmed)
                val token = obj.optString("pair_token", "")
                val pin = obj.optString("pin", "")
                val lanArr = obj.optJSONArray("lan_urls")
                val macUrl = if (lanArr != null && lanArr.length() > 0) lanArr.getString(0) else null
                val relay = obj.optString("relay_url", "").ifBlank { null }
                val macId = obj.optString("mac_id", "").ifBlank { null }
                completePair(
                    pin = pin.ifBlank { null },
                    pairToken = token.ifBlank { null },
                    macUrl = macUrl,
                    relayUrl = relay,
                    macId = macId
                )
            } else {
                val uri = Uri.parse(trimmed)
                val pairToken = uri.getQueryParameter("pair_token")
                    ?: throw IllegalStateException("QR code has no pair_token")
                val base = "${uri.scheme}://${uri.authority}"
                val path = uri.path ?: ""
                if (path.startsWith("/r/")) {
                    val segs = path.trim('/').split('/')
                    val macId = segs.getOrNull(1)
                    completePair(pin = null, pairToken = pairToken, macUrl = null, relayUrl = base, macId = macId)
                } else {
                    completePair(pin = null, pairToken = pairToken, macUrl = base, relayUrl = null, macId = null)
                }
            }
        }
    }

    suspend fun pairWithPin(
        pin: String,
        macUrl: String?,
        relayUrl: String?,
        macId: String?
    ): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            completePair(pin = pin.trim(), pairToken = null, macUrl = macUrl, relayUrl = relayUrl, macId = macId)
        }
    }

    private fun completePair(
        pin: String?,
        pairToken: String?,
        macUrl: String?,
        relayUrl: String?,
        macId: String?
    ) {
        val deviceId = prefs.getString("device_id", null) ?: UUID.randomUUID().toString().replace("-", "").take(16).also {
            prefs.edit().putString("device_id", it).apply()
        }
        val bodyJson = JSONObject()
            .put("device_id", deviceId)
            .put("device_name", Build.MODEL ?: "Android Phone")
            .put("platform", "android")
            .put("ecdh_public_b64", CryptoManager.spkiBase64(keyPair))
        if (!pin.isNullOrBlank()) bodyJson.put("pin", pin)
        if (!pairToken.isNullOrBlank()) bodyJson.put("pair_token", pairToken)

        var resolvedUrl = macUrl?.trimEnd('/')
        if (resolvedUrl.isNullOrBlank() && relayUrl.isNullOrBlank()) {
            resolvedUrl = discoverLanMacUrl()
        }

        val endpoint = when {
            !resolvedUrl.isNullOrBlank() -> "$resolvedUrl/api/pair/complete"
            !relayUrl.isNullOrBlank() && !macId.isNullOrBlank() -> {
                bodyJson.put("mac_id", macId.trim())
                "${relayUrl.trimEnd('/')}/api/relay/pair"
            }
            else -> throw IllegalStateException("Could not reach Mac on Wi-Fi/Hotspot. Enter Mac URL or scan QR.")
        }

        val req = Request.Builder()
            .url(endpoint)
            .post(bodyJson.toString().toRequestBody("application/json".toMediaType()))
            .build()

        client.newCall(req).execute().use { resp ->
            val text = resp.body?.string() ?: "{}"
            val data = JSONObject(text)
            if (!resp.isSuccessful) {
                throw IllegalStateException(data.optString("message", "Pairing failed (${resp.code})"))
            }
            val macPub = data.optString("mac_pub_b64", "")
            val sk = if (macPub.isNotEmpty()) CryptoManager.deriveSharedKey(keyPair.private, macPub) else null
            val lanArr = data.optJSONArray("lan_urls") ?: JSONArray()
            val lanList = mutableListOf<String>()
            if (!resolvedUrl.isNullOrBlank()) lanList.add(resolvedUrl)
            for (i in 0 until lanArr.length()) {
                val u = lanArr.getString(i)
                if (u !in lanList) lanList.add(u)
            }

            prefs.edit()
                .putString("auth_token", data.getString("auth_token"))
                .putString("mac_id", data.getString("mac_id"))
                .putString("mac_name", data.optString("mac_name", "Mac"))
                .putString("shared_key_b64", sk?.let { Base64.encodeToString(it, Base64.NO_WRAP) })
                .putString("lan_urls", JSONArray(lanList).toString())
                .putString("relay_url", data.optString("relay_url", relayUrl ?: ""))
                .apply()

            _state.value = loadInitialState()
            ws?.close(1000, "Re-paired")
            start()
        }
    }

    fun unpair() {
        prefs.edit().clear().apply()
        stop()
        _state.value = ConnectionState()
    }

    fun start() {
        if (prefs.getString("auth_token", null) == null) return
        if (loopJob?.isActive == true) return
        loopJob = scope.launch {
            while (isActive) {
                try {
                    connectOnce()
                } catch (_: Exception) {}
                delay(2500)
            }
        }
    }

    fun stop() {
        loopJob?.cancel()
        ws?.close(1000, "Stopped")
        ws = null
    }

    private fun discoverLanMacUrl(): String? {
        return try {
            DatagramSocket().use { sock ->
                sock.broadcast = true
                sock.soTimeout = 700
                val payload = JSONObject().put("discover", "noborders-v1").toString().toByteArray()
                val targets = mutableSetOf(InetAddress.getByName("255.255.255.255"))
                try {
                    val ifaces = NetworkInterface.getNetworkInterfaces()
                    while (ifaces.hasMoreElements()) {
                        val ni = ifaces.nextElement()
                        if (!ni.isUp || ni.isLoopback) continue
                        for (ia in ni.interfaceAddresses) {
                            ia.broadcast?.let { targets.add(it) }
                        }
                    }
                } catch (_: Exception) {}
                for (addr in targets) {
                    try {
                        sock.send(DatagramPacket(payload, payload.size, addr, 8767))
                    } catch (_: Exception) {}
                }
                val buf = ByteArray(4096)
                val pkt = DatagramPacket(buf, buf.size)
                sock.receive(pkt)
                val info = JSONObject(String(pkt.data, 0, pkt.length, Charsets.UTF_8))
                val port = info.optInt("port", 8765)
                "http://${pkt.address.hostAddress}:$port"
            }
        } catch (_: Exception) {
            null
        }
    }

    private fun toWsBase(httpUrl: String): String = when {
        httpUrl.startsWith("https://") -> "wss://" + httpUrl.removePrefix("https://")
        httpUrl.startsWith("http://") -> "ws://" + httpUrl.removePrefix("http://")
        else -> httpUrl
    }.trimEnd('/')

    private fun probeLanWsUrl(): String? {
        val macId = prefs.getString("mac_id", "") ?: ""
        val candidates = mutableListOf<String>()
        discoverLanMacUrl()?.let { candidates.add(it) }
        val savedJson = prefs.getString("lan_urls", "[]") ?: "[]"
        val arr = JSONArray(savedJson)
        for (i in 0 until arr.length()) candidates.add(arr.getString(i))

        val probeClient = client.newBuilder().callTimeout(1, TimeUnit.SECONDS).build()
        for (base in candidates.distinct()) {
            try {
                val req = Request.Builder().url("${base.trimEnd('/')}/api/health").build()
                probeClient.newCall(req).execute().use { resp ->
                    if (resp.isSuccessful) {
                        val j = JSONObject(resp.body?.string() ?: "{}")
                        if (macId.isEmpty() || j.optString("device_id") == macId) {
                            return "${toWsBase(base)}/ws/peer"
                        }
                    }
                }
            } catch (_: Exception) {}
        }
        return null
    }

    private suspend fun connectOnce() {
        val token = prefs.getString("auth_token", null) ?: return
        val macId = prefs.getString("mac_id", "") ?: ""
        val relayBase = prefs.getString("relay_url", "") ?: ""
        val skB64 = prefs.getString("shared_key_b64", null)
        sharedKey = skB64?.let { Base64.decode(it, Base64.DEFAULT) }

        val lanWs = probeLanWsUrl()
        val mode: String
        val targetWs = if (lanWs != null) {
            mode = "lan"
            lanWs
        } else if (relayBase.isNotBlank() && macId.isNotBlank()) {
            mode = "relay"
            "${toWsBase(relayBase)}/ws/peer/$macId"
        } else {
            _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Mac unreachable")
            return
        }

        val done = CompletableDeferred<Unit>()
        var authenticated = false

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                ws = webSocket
                val auth = JSONObject()
                    .put("type", "peer_auth")
                    .put("token", token)
                    .put("e2ee", sharedKey != null)
                    .put("device_info", JSONObject().put("platform", "android").put("roots", storageHandler.listRootsEntries()))
                webSocket.send(auth.toString())
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                scope.launch {
                    val raw = JSONObject(text)
                    if (!authenticated) {
                        if (raw.optString("type") == "peer_auth_ok") {
                            authenticated = true
                            _state.value = _state.value.copy(
                                connected = true,
                                transport = mode,
                                statusText = if (mode == "lan") "Connected via LAN / Hotspot (Direct)" else "Connected via Encrypted Relay"
                            )
                        } else {
                            webSocket.close(4003, "Auth rejected")
                        }
                        return@launch
                    }

                    val msg = if (raw.optInt("e2ee", 0) == 1 && sharedKey != null) {
                        CryptoManager.decryptEnvelope(sharedKey!!, raw)
                    } else {
                        raw
                    }

                    when (msg.optString("type")) {
                        "res" -> {
                            val id = msg.optString("id")
                            pendingRpc.remove(id)?.complete(msg)
                        }
                        "req" -> {
                            val id = msg.getString("id")
                            val method = msg.getString("method")
                            val params = msg.optJSONObject("params") ?: JSONObject()
                            val resp = try {
                                val res = storageHandler.handle(method, params)
                                JSONObject().put("type", "res").put("id", id).put("result", res)
                            } catch (e: StorageRpcException) {
                                JSONObject().put("type", "res").put("id", id).put(
                                    "error",
                                    JSONObject().put("code", e.code).put("status", e.status).put("message", e.message)
                                )
                            } catch (e: Exception) {
                                JSONObject().put("type", "res").put("id", id).put(
                                    "error",
                                    JSONObject().put("code", "internal_error").put("status", 500).put("message", e.message ?: "Error")
                                )
                            }
                            sendRpcFrame(webSocket, resp)
                        }
                        "notify" -> {
                            if (msg.optString("method") == "clipboard.changed") {
                                val clipText = msg.optJSONObject("params")?.optJSONObject("entry")?.optString("text", "")
                                if (!clipText.isNullOrEmpty()) {
                                    applyAndroidClipboard(clipText)
                                }
                            }
                        }
                    }
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Reconnecting…")
                done.complete(Unit)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Reconnecting…")
                done.complete(Unit)
            }
        }

        client.newWebSocket(Request.Builder().url(targetWs).build(), listener)
        done.await()
    }

    private fun sendRpcFrame(socket: WebSocket, payload: JSONObject) {
        val wire = sharedKey?.let { CryptoManager.encryptEnvelope(it, payload) } ?: payload
        socket.send(wire.toString())
    }

    suspend fun callMac(method: String, params: JSONObject = JSONObject()): JSONObject {
        val socket = ws ?: throw IllegalStateException("Not connected to Mac")
        val id = UUID.randomUUID().toString().take(12)
        val def = CompletableDeferred<JSONObject>()
        pendingRpc[id] = def
        sendRpcFrame(socket, JSONObject().put("type", "req").put("id", id).put("method", method).put("params", params))
        val res = withTimeout(30_000) { def.await() }
        if (res.has("error")) {
            throw IllegalStateException(res.getJSONObject("error").optString("message", "RPC error"))
        }
        return res.optJSONObject("result") ?: JSONObject()
    }

    suspend fun downloadMacFileToPhone(vpath: String, fileName: String): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            val dlDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NoBorders")
            dlDir.mkdirs()
            val outFile = File(dlDir, fileName)
            var offset = 0L
            FileOutputStream(outFile).use { fos ->
                while (true) {
                    val res = callMac(
                        "fs.read_chunk",
                        JSONObject().put("path", vpath).put("offset", offset).put("length", 262144)
                    )
                    val chunk = Base64.decode(res.getString("data_b64"), Base64.DEFAULT)
                    if (chunk.isNotEmpty()) {
                        fos.write(chunk)
                        offset += chunk.size
                    }
                    if (res.optBoolean("eof", true) || chunk.isEmpty()) break
                }
            }
            outFile
        }
    }

    suspend fun uploadUriToMac(uri: Uri, targetMacDir: String): Result<String> = withContext(Dispatchers.IO) {
        runCatching {
            var fileName = "upload_${System.currentTimeMillis()}"
            context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && cursor.moveToFirst()) {
                    fileName = cursor.getString(idx)
                }
            }
            val dstPath = if (targetMacDir.isEmpty()) "downloads/$fileName" else "$targetMacDir/$fileName"
            val buf = ByteArray(262144)
            var offset = 0L
            context.contentResolver.openInputStream(uri)?.use { ins ->
                while (true) {
                    val n = ins.read(buf)
                    if (n <= 0) {
                        if (offset == 0L) {
                            callMac("fs.write_chunk", JSONObject().put("path", dstPath).put("offset", 0).put("truncate", true).put("data_b64", ""))
                        }
                        break
                    }
                    val slice = if (n == buf.size) buf else buf.copyOf(n)
                    callMac(
                        "fs.write_chunk",
                        JSONObject()
                            .put("path", dstPath)
                            .put("offset", offset)
                            .put("truncate", offset == 0L)
                            .put("data_b64", Base64.encodeToString(slice, Base64.NO_WRAP))
                    )
                    offset += n
                }
            } ?: throw IllegalStateException("Cannot read selected file")
            fileName
        }
    }

    fun pushClipboard(text: String) {
        val socket = ws ?: return
        _clipboardHistory.value = (listOf(text) + _clipboardHistory.value).take(20)
        scope.launch {
            try {
                sendRpcFrame(
                    socket,
                    JSONObject()
                        .put("type", "notify")
                        .put("method", "clipboard.changed")
                        .put("params", JSONObject().put("text", text))
                )
            } catch (_: Exception) {}
        }
    }

    private fun applyAndroidClipboard(text: String) {
        _clipboardHistory.value = (listOf(text) + _clipboardHistory.value).take(20)
        Handler(Looper.getMainLooper()).post {
            try {
                val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("NoBorders", text))
            } catch (_: Exception) {}
        }
    }
}
