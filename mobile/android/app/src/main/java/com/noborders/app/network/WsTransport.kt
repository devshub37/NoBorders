package com.noborders.app.network

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaScannerConnection
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.provider.OpenableColumns
import android.util.Base64
import android.util.LruCache
import com.noborders.app.crypto.CryptoManager
import com.noborders.app.storage.StorageRpcException
import com.noborders.app.storage.StorageRpcHandler
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.util.UUID
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong

internal class WsTransport(
    private val context: Context,
    private val client: OkHttpClient,
    private val pairingClient: PairingClient,
    private val storageHandler: StorageRpcHandler,
    private val scope: CoroutineScope
) {
    companion object {
        private const val CHUNK_RPC_CONCURRENCY = 2
        private const val WS_MAX_BUFFERED_BYTES = 4L * 1024L * 1024L
        private const val WS_BACKPRESSURE_TIMEOUT_MS = 60_000L
        private const val RPC_TIMEOUT_MS = 60_000L
    }

    var streamPushHandler: ((JSONObject) -> JSONObject)? = null
    var onCacheReset: () -> Unit = {}

    private class SessionCryptoState(
        val key: ByteArray,
        val version: Int,
        val sendSeq: AtomicLong = AtomicLong(0L),
        var recvSeq: Long = 0L
    )

    private val pendingRpc = ConcurrentHashMap<String, CompletableDeferred<JSONObject>>()
    private val socketCrypto = ConcurrentHashMap<WebSocket, SessionCryptoState>()
    private val wsSendMutex = Mutex()
    private val chunkRpcSemaphore = Semaphore(CHUNK_RPC_CONCURRENCY)
    private val clipImageCache = LruCache<String, Bitmap>(24)
    private val wakeSignal = Channel<Unit>(Channel.CONFLATED)
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    private var wifiNetworkCallback: ConnectivityManager.NetworkCallback? = null
    private val connectionGen = AtomicLong(0L)

    @Volatile private var activeConnectDone: CompletableDeferred<Unit>? = null
    @Volatile var activeLanHttpBase: String? = null
        private set
    @Volatile private var lastRemoteClipText: String = ""
    @Volatile private var lastPushedClipText: String = ""
    private var ws: WebSocket? = null
    private var loopJob: Job? = null
    private var sharedKey: ByteArray? = null

    private val _state = MutableStateFlow(pairingClient.loadInitialState())
    val state: StateFlow<ConnectionState> = _state

    private val _clipboardHistory = MutableStateFlow<List<ClipboardItem>>(emptyList())
    val clipboardHistory: StateFlow<List<ClipboardItem>> = _clipboardHistory

    fun onHostPaired(newHost: SavedHost) {
        val oldWs: WebSocket?
        synchronized(pairingClient.hostLock) {
            val updated = pairingClient.mergeDuplicateHosts(
                pairingClient.savedHosts.value.filterNot {
                    it.macId == newHost.macId ||
                        (newHost.tlsCertSha256.isNotBlank() && it.tlsCertSha256.equals(newHost.tlsCertSha256, ignoreCase = true))
                } + newHost
            )
            pairingClient.persistHostsLocked(updated, newHost.macId)
            connectionGen.incrementAndGet()
            oldWs = ws
            ws = null
            oldWs?.let { socketCrypto.remove(it) }
            sharedKey = null
            activeLanHttpBase = null
        }

        pairingClient.invalidatePinnedClients()
        onCacheReset()
        failPendingRpc("Re-paired")
        activeConnectDone?.complete(Unit)
        try {
            oldWs?.close(1000, "Re-paired")
        } catch (_: Exception) {}
        _state.value = pairingClient.loadInitialState()
        start()
    }

    private fun failPendingRpc(reason: String) {
        val keys = pendingRpc.keys.toList()
        for (k in keys) {
            pendingRpc.remove(k)?.completeExceptionally(IllegalStateException(reason))
        }
    }

    private fun handleRemoteUnlink(targetMacId: String, reason: String) {
        val oldWs: WebSocket?
        val hasRemaining: Boolean
        synchronized(pairingClient.hostLock) {
            val currentActive = pairingClient.activeHost()?.macId
            val remaining = pairingClient.savedHosts.value.filterNot { it.macId == targetMacId }
            val nextActive = if (currentActive == targetMacId) {
                remaining.firstOrNull()?.macId ?: ""
            } else {
                currentActive ?: remaining.firstOrNull()?.macId ?: ""
            }
            pairingClient.persistHostsLocked(remaining, nextActive)
            hasRemaining = remaining.isNotEmpty()
            if (currentActive == targetMacId || !hasRemaining) {
                connectionGen.incrementAndGet()
                oldWs = ws
                ws = null
                oldWs?.let { socketCrypto.remove(it) }
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
            }
        }

        if (oldWs != null) {
            try {
                oldWs.close(4003, "Unlinked")
            } catch (_: Exception) {}
        }

        if (!hasRemaining) {
            failPendingRpc(reason)
            activeConnectDone?.complete(Unit)
            unregisterNetworkObserver()
            loopJob?.cancel()
            loopJob = null
            pairingClient.invalidatePinnedClients()
            onCacheReset()
            _state.value = ConnectionState(
                paired = false,
                connected = false,
                transport = "disconnected",
                macName = "",
                macId = "",
                statusText = reason,
                readonly = false
            )
        } else if (oldWs != null) {
            failPendingRpc(reason)
            activeConnectDone?.complete(Unit)
            pairingClient.invalidatePinnedClients()
            onCacheReset()
            _state.value = pairingClient.loadInitialState("Switched device — connecting…")
            start()
        }
    }

    fun switchHost(macId: String) {
        val target: SavedHost
        val alreadyActive: Boolean
        val oldWs: WebSocket?
        synchronized(pairingClient.hostLock) {
            val found = pairingClient.savedHosts.value.firstOrNull { it.macId == macId } ?: return
            target = found
            val curActiveId = pairingClient.activeMacIdPref()
            alreadyActive = curActiveId == macId
            if (!alreadyActive) {
                pairingClient.persistHostsLocked(pairingClient.savedHosts.value, macId)
                connectionGen.incrementAndGet()
                oldWs = ws
                ws = null
                oldWs?.let { socketCrypto.remove(it) }
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
            }
        }

        if (alreadyActive) {
            if (!_state.value.connected) {
                start()
            }
            return
        }

        pairingClient.invalidatePinnedClients()
        onCacheReset()
        failPendingRpc("Switched device")
        activeConnectDone?.complete(Unit)
        try {
            oldWs?.close(1000, "Switched device")
        } catch (_: Exception) {}
        _state.value = ConnectionState(
            paired = true,
            connected = false,
            transport = "disconnected",
            macName = target.macName,
            macId = target.macId,
            statusText = "Connecting to ${target.macName}…",
            readonly = target.readonly
        )
        start()
    }

    fun unpair(macId: String? = null) {
        val targetId: String
        val wasActive: Boolean
        val oldWs: WebSocket?
        val oldCrypto: SessionCryptoState?
        val hasRemaining: Boolean

        synchronized(pairingClient.hostLock) {
            val active = pairingClient.activeHost()
            targetId = macId ?: active?.macId ?: return
            wasActive = active?.macId == targetId
            val remaining = pairingClient.savedHosts.value.filterNot { it.macId == targetId }
            val nextActive = if (wasActive) {
                remaining.firstOrNull()?.macId ?: ""
            } else {
                active?.macId ?: remaining.firstOrNull()?.macId ?: ""
            }
            pairingClient.persistHostsLocked(remaining, nextActive)
            hasRemaining = remaining.isNotEmpty()
            if (wasActive || !hasRemaining) {
                connectionGen.incrementAndGet()
                oldWs = ws
                oldCrypto = oldWs?.let { socketCrypto.remove(it) }
                ws = null
                sharedKey = null
                activeLanHttpBase = null
            } else {
                oldWs = null
                oldCrypto = null
            }
        }

        if (!wasActive && hasRemaining) {
            return
        }

        failPendingRpc("Disconnected")
        activeConnectDone?.complete(Unit)
        pairingClient.invalidatePinnedClients()
        onCacheReset()

        if (!hasRemaining) {
            unregisterNetworkObserver()
            loopJob?.cancel()
            loopJob = null
            _state.value = ConnectionState(
                paired = false,
                connected = false,
                transport = "disconnected",
                macName = "",
                macId = "",
                statusText = "Disconnected",
                readonly = false
            )
        } else {
            _state.value = pairingClient.loadInitialState("Connecting…")
            start()
        }

        if (oldWs != null) {
            scope.launch {
                try {
                    val notify = JSONObject()
                        .put("type", "notify")
                        .put("method", "peer.unlinked")
                        .put("params", JSONObject().put("reason", "Unlinked by phone"))
                    val wire = if (oldCrypto != null) {
                        if (oldCrypto.version == 2) {
                            val seq = oldCrypto.sendSeq.incrementAndGet()
                            CryptoManager.encryptEnvelopeV2(oldCrypto.key, notify, "p2h", seq)
                        } else {
                            CryptoManager.encryptEnvelope(oldCrypto.key, notify)
                        }
                    } else {
                        notify
                    }
                    oldWs.send(wire.toString())
                } catch (_: Exception) {}
                try {
                    oldWs.close(4003, "Unlinked by phone")
                } catch (_: Exception) {}
            }
        }
    }

    fun start() {
        if (!pairingClient.isPaired()) return
        registerNetworkObserver()
        if (loopJob?.isActive == true) {
            wakeSignal.trySend(Unit)
            return
        }
        loopJob = scope.launch {
            while (isActive && pairingClient.isPaired()) {
                try {
                    connectOnce()
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {}
                if (!pairingClient.isPaired()) break
                withTimeoutOrNull(2200L) {
                    wakeSignal.receive()
                }
            }
        }
    }

    fun stop() {
        connectionGen.incrementAndGet()
        unregisterNetworkObserver()
        activeLanHttpBase = null
        activeConnectDone?.complete(Unit)
        loopJob?.cancel()
        loopJob = null
        val oldWs = ws
        ws = null
        oldWs?.let { socketCrypto.remove(it) }
        oldWs?.close(1000, "Stopped")
    }

    private fun registerNetworkObserver() {
        if (networkCallback != null) return
        try {
            val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
            val cb = object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    wakeSignal.trySend(Unit)
                    val caps = cm.getNetworkCapabilities(network)
                    if (_state.value.connected && _state.value.transport == "relay" &&
                        caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
                    ) {
                        val host = pairingClient.activeHost() ?: return
                        scope.launch {
                            if (pairingClient.probeLanEndpoint(host) != null) {
                                ws?.close(1000, "Switching to direct Wi-Fi")
                            }
                        }
                    }
                }

                override fun onLost(network: Network) {
                    wakeSignal.trySend(Unit)
                }

                override fun onCapabilitiesChanged(network: Network, networkCapabilities: NetworkCapabilities) {
                    wakeSignal.trySend(Unit)
                }
            }
            cm.registerDefaultNetworkCallback(cb)
            networkCallback = cb
        } catch (_: Exception) {
        }
        if (wifiNetworkCallback == null) {
            try {
                val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return
                val wifiReq = android.net.NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build()
                val wcb = object : ConnectivityManager.NetworkCallback() {
                    override fun onAvailable(network: Network) {
                        wakeSignal.trySend(Unit)
                    }
                    override fun onLost(network: Network) {
                        wakeSignal.trySend(Unit)
                    }
                }
                cm.registerNetworkCallback(wifiReq, wcb)
                wifiNetworkCallback = wcb
            } catch (_: Exception) {
            }
        }
    }

    private fun unregisterNetworkObserver() {
        val cb = networkCallback
        networkCallback = null
        val wcb = wifiNetworkCallback
        wifiNetworkCallback = null
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager
        if (cb != null) {
            try { cm?.unregisterNetworkCallback(cb) } catch (_: Exception) {}
        }
        if (wcb != null) {
            try { cm?.unregisterNetworkCallback(wcb) } catch (_: Exception) {}
        }
    }

    private suspend fun connectOnce() {
        val host = pairingClient.activeHost() ?: return
        val gen = connectionGen.incrementAndGet()
        sharedKey = host.sharedKeyB64?.let { Base64.decode(it, Base64.DEFAULT) }

        val lanMatch = pairingClient.probeLanEndpoint(host)
        if (connectionGen.get() != gen) return

        val mode: String
        val targetWs = if (lanMatch != null) {
            mode = "lan"
            lanMatch.second
        } else if (host.relayUrl.isNotBlank() && host.macId.isNotBlank()) {
            mode = "relay"
            "${pairingClient.toWsBase(host.relayUrl)}/ws/peer/${host.macId}"
        } else {
            activeLanHttpBase = null
            _state.value = _state.value.copy(
                paired = true,
                connected = false,
                transport = "offline",
                macName = host.macName,
                macId = host.macId,
                readonly = host.readonly,
                statusText = "Disconnected — host unreachable"
            )
            return
        }

        val done = CompletableDeferred<Unit>()
        val authDone = CompletableDeferred<Unit>()
        activeConnectDone = done
        val authenticated = AtomicBoolean(false)
        val ephKeyPair = if (sharedKey != null) CryptoManager.generateEphemeralKeyPair() else null
        val localStaticKey = sharedKey

        val listener = object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (connectionGen.get() != gen) {
                    try {
                        webSocket.close(1000, "Superseded")
                    } catch (_: Exception) {}
                    authDone.complete(Unit)
                    done.complete(Unit)
                    return
                }
                ws = webSocket
                val hwId = pairingClient.computeHardwareId()
                val devInfo = JSONObject()
                    .put("platform", "android")
                    .put("device_name", pairingClient.getDeviceName())
                    .put("device_model", pairingClient.getDeviceModel())
                    .put("client_type", "native")
                    .put("binary_stream", true)
                    .put("roots", storageHandler.listRootsEntries())
                if (hwId.isNotBlank()) devInfo.put("hardware_id", hwId)
                val auth = JSONObject()
                    .put("type", "peer_auth")
                    .put("token", host.authToken)
                    .put("e2ee", localStaticKey != null)
                    .put("device_info", devInfo)
                if (ephKeyPair != null) {
                    auth.put("ephemeral_pub_b64", CryptoManager.spkiBase64(ephKeyPair))
                }
                if (!webSocket.send(auth.toString())) {
                    if (ws === webSocket) ws = null
                    authDone.complete(Unit)
                    done.complete(Unit)
                }
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                if (connectionGen.get() != gen) return
                val raw = runCatching { JSONObject(text) }.getOrNull() ?: return

                if (!authenticated.get()) {
                    val msgType = raw.optString("type")
                    if (msgType == "peer_auth_ok") {
                        if (localStaticKey != null) {
                            if (raw.has("e2ee") && !raw.optBoolean("e2ee", true)) {
                                authDone.complete(Unit)
                                webSocket.close(4003, "E2EE required")
                                done.complete(Unit)
                                return
                            }
                            val respV = raw.optInt("e2ee_v", 1)
                            val peerEphPub = raw.optCleanString("ephemeral_pub_b64", "")
                            val peerId = raw.optCleanString("peer_id", "")
                                .ifBlank { pairingClient.getOrCreateDeviceId() }
                            val cs = when {
                                respV == 2 && peerEphPub.isNotBlank() && ephKeyPair != null -> {
                                    val sessionKey = runCatching {
                                        CryptoManager.deriveSessionKey(
                                            staticSharedKey = localStaticKey,
                                            ephPrivateKey = ephKeyPair.private,
                                            peerEphPublicB64 = peerEphPub,
                                            macId = host.macId,
                                            peerId = peerId
                                        )
                                    }.getOrNull()
                                    if (sessionKey == null) {
                                        authDone.complete(Unit)
                                        webSocket.close(4003, "Invalid ephemeral key")
                                        done.complete(Unit)
                                        return
                                    }
                                    SessionCryptoState(key = sessionKey, version = 2)
                                }
                                respV == 2 -> {
                                    authDone.complete(Unit)
                                    webSocket.close(4003, "Missing server ephemeral key")
                                    done.complete(Unit)
                                    return
                                }
                                else -> SessionCryptoState(key = localStaticKey, version = 1)
                            }
                            socketCrypto[webSocket] = cs
                        } else if (mode == "relay" || raw.optBoolean("e2ee", false)) {
                            authDone.complete(Unit)
                            webSocket.close(4003, "Missing E2EE key")
                            done.complete(Unit)
                            return
                        }

                        authenticated.set(true)
                        authDone.complete(Unit)
                        scope.launch {
                            if (connectionGen.get() != gen) return@launch
                            activeLanHttpBase = if (mode == "lan") lanMatch?.first else null
                            val resolvedName = raw.optCleanString("mac_name", host.macName.ifBlank { "Device" })
                            val resolvedReadonly = AccessPolicyCodec.parseReadonly(raw, defaultValue = host.readonly)
                            val authOkSha = pairingClient.normalizeCertSha256(raw.optCleanString("tls_cert_sha256", ""))
                            val nextSha = if (authOkSha.isNotBlank() && (host.tlsCertSha256.isBlank() || mode == "relay")) {
                                authOkSha
                            } else {
                                null
                            }
                            pairingClient.updateHostMetadata(
                                host.macId,
                                macName = resolvedName,
                                readonly = resolvedReadonly,
                                tlsCertSha256 = nextSha
                            ) { nextName, nextRo ->
                                val cur = _state.value
                                _state.value = cur.copy(
                                    macName = nextName?.takeIf { it.isNotBlank() } ?: cur.macName,
                                    readonly = nextRo ?: cur.readonly
                                )
                            }
                            if (connectionGen.get() == gen) {
                                _state.value = _state.value.copy(
                                    paired = true,
                                    connected = true,
                                    transport = mode,
                                    macId = host.macId,
                                    macName = resolvedName,
                                    readonly = resolvedReadonly,
                                    statusText = if (mode == "lan") "Connected via LAN / Hotspot (Direct)" else "Connected via Encrypted Relay"
                                )
                            }
                        }
                    } else if (msgType == "peer_auth_error" && raw.optString("error") == "unauthorized") {
                        authDone.complete(Unit)
                        scope.launch {
                            handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                            done.complete(Unit)
                        }
                    } else {
                        authDone.complete(Unit)
                        webSocket.close(4003, "Auth rejected")
                        done.complete(Unit)
                    }
                    return
                }

                val cs = socketCrypto[webSocket]
                val msg = if (cs != null) {
                    val decoded = runCatching {
                        if (!raw.has("e2ee") || raw.isNull("e2ee")) {
                            throw SecurityException("Plaintext frame rejected while E2EE is active")
                        }
                        val envVerRaw = raw.opt("e2ee")
                        if (envVerRaw !is Int && envVerRaw !is Long) {
                            throw SecurityException("Invalid E2EE version")
                        }
                        val envVer = (envVerRaw as Number).toInt()
                        if (envVer != cs.version) {
                            throw SecurityException("Mismatched E2EE version: $envVer != ${cs.version}")
                        }
                        if (cs.version == 2) {
                            val seqRaw = raw.opt("seq")
                            if (seqRaw !is Int && seqRaw !is Long) {
                                throw SecurityException("Missing or non-integer E2EE v2 seq")
                            }
                            val seq = (seqRaw as Number).toLong()
                            if (seq <= cs.recvSeq) {
                                throw SecurityException("Replayed or out-of-order seq: $seq <= ${cs.recvSeq}")
                            }
                            val plain = CryptoManager.decryptEnvelopeV2(cs.key, raw, "h2p", seq)
                            cs.recvSeq = seq
                            plain
                        } else {
                            CryptoManager.decryptEnvelope(cs.key, raw)
                        }
                    }.getOrNull()
                    if (decoded == null) {
                        socketCrypto.remove(webSocket)
                        webSocket.close(4003, "E2EE verification failed")
                        done.complete(Unit)
                        return
                    }
                    decoded
                } else {
                    raw
                }

                scope.launch {
                    if (connectionGen.get() != gen) return@launch

                    when (msg.optString("type")) {
                        "res" -> {
                            val id = msg.optString("id")
                            pendingRpc.remove(id)?.complete(msg)
                        }
                        "req" -> {
                            val id = msg.getString("id")
                            val method = msg.getString("method")
                            val params = msg.optJSONObject("params") ?: JSONObject()
                            val isChunkMethod = method == "fs.read_chunk" || method == "fs.write_chunk"
                            val dispatch: suspend () -> Unit = {
                                val resp = try {
                                    val res = if (method == "fs.stream_push") {
                                        streamPushHandler?.invoke(params)
                                            ?: throw StorageRpcException("internal_error", 500, "Stream handler unavailable")
                                    } else {
                                        storageHandler.handle(method, params)
                                    }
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
                                runCatching { sendRpcFrame(webSocket, resp) }
                            }
                            if (isChunkMethod) {
                                chunkRpcSemaphore.withPermit { dispatch() }
                            } else {
                                dispatch()
                            }
                        }
                        "notify" -> {
                            when (msg.optString("method")) {
                                "clipboard.changed" -> {
                                    val paramsObj = msg.optJSONObject("params")
                                    val entry = paramsObj?.optJSONObject("entry") ?: paramsObj
                                    if (entry != null) {
                                        val kind = entry.optCleanString("kind", "text").ifBlank { "text" }
                                        val clipText = entry.optCleanString("text", "")
                                        val imgB64 = entry.optCleanString("image_b64", "")
                                            .ifBlank { entry.optCleanString("data_b64", "") }
                                            .ifBlank { null }
                                        if (kind == "image" && !imgB64.isNullOrBlank()) {
                                            applyRemoteClipboardImage(clipText, imgB64)
                                        } else if (clipText.isNotEmpty()) {
                                            applyAndroidClipboard(clipText)
                                        }
                                    }
                                }
                                "peer.access_changed" -> {
                                    val ro = AccessPolicyCodec.parseReadonly(msg.optJSONObject("params"), defaultValue = true)
                                    pairingClient.updateHostMetadata(host.macId, readonly = ro) { nextName, nextRo ->
                                        val cur = _state.value
                                        _state.value = cur.copy(
                                            macName = nextName?.takeIf { it.isNotBlank() } ?: cur.macName,
                                            readonly = nextRo ?: cur.readonly
                                        )
                                    }
                                }
                                "peer.unlinked" -> {
                                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                                    done.complete(Unit)
                                }
                            }
                        }
                    }
                }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                authDone.complete(Unit)
                socketCrypto.remove(webSocket)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
                if (code == 4003 || reason.contains("Unlinked", ignoreCase = true) || reason.contains("Invalid token", ignoreCase = true)) {
                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                } else if (pairingClient.isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc("Connection closed")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                authDone.complete(Unit)
                socketCrypto.remove(webSocket)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
                if (code == 4003 || reason.contains("Unlinked", ignoreCase = true) || reason.contains("Invalid token", ignoreCase = true)) {
                    handleRemoteUnlink(host.macId, "Disconnected — unlinked from device")
                } else if (pairingClient.isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc("Connection closed")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                authDone.complete(Unit)
                socketCrypto.remove(webSocket)
                if (connectionGen.get() != gen) {
                    done.complete(Unit)
                    return
                }
                if (ws === webSocket) ws = null
                if (pairingClient.isPaired()) {
                    activeLanHttpBase = null
                    failPendingRpc(t.message ?: "Connection lost")
                    _state.value = _state.value.copy(connected = false, transport = "offline", statusText = "Disconnected — reconnecting…")
                }
                done.complete(Unit)
            }
        }

        val wsClient = if (mode == "lan" && targetWs.startsWith("wss://") && host.tlsCertSha256.isNotBlank()) {
            pairingClient.pinnedWsClientForSha(host.tlsCertSha256)
        } else {
            client
        }
        val socketRef = wsClient.newWebSocket(Request.Builder().url(targetWs).build(), listener)
        val authTimeoutJob = scope.launch {
            delay(10_000L)
            if (!authDone.isCompleted && connectionGen.get() == gen) {
                if (ws === socketRef) ws = null
                runCatching { socketRef.cancel() }
                done.complete(Unit)
            }
        }
        try {
            done.await()
        } finally {
            authTimeoutJob.cancel()
            socketCrypto.remove(socketRef)
            if (activeConnectDone === done) {
                activeConnectDone = null
            }
        }
    }

    private suspend fun sendRpcFrame(socket: WebSocket, payload: JSONObject) {
        val approxLen = payload.toString().length
        if (approxLen > 48_000) {
            val deadline = System.currentTimeMillis() + WS_BACKPRESSURE_TIMEOUT_MS
            while (socket.queueSize() > WS_MAX_BUFFERED_BYTES) {
                currentCoroutineContext().ensureActive()
                if (ws !== socket) {
                    throw IOException("WebSocket closed")
                }
                if (System.currentTimeMillis() >= deadline) {
                    throw IOException("WebSocket send queue stalled")
                }
                delay(10L)
            }
        }
        wsSendMutex.withLock {
            if (ws !== socket) {
                throw IOException("WebSocket closed")
            }
            val cs = socketCrypto[socket]
            val wire = when {
                cs != null && cs.version == 2 -> {
                    val seq = cs.sendSeq.incrementAndGet()
                    CryptoManager.encryptEnvelopeV2(cs.key, payload, "p2h", seq)
                }
                cs != null -> CryptoManager.encryptEnvelope(cs.key, payload)
                sharedKey != null -> throw IOException("E2EE session not initialized")
                else -> payload
            }
            if (!socket.send(wire.toString())) {
                throw IOException("WebSocket send rejected")
            }
        }
    }

    suspend fun callMac(method: String, params: JSONObject = JSONObject()): JSONObject {
        val socket = ws ?: throw IllegalStateException("Not connected to device")
        val id = UUID.randomUUID().toString().take(12)
        val def = CompletableDeferred<JSONObject>()
        pendingRpc[id] = def
        val res = try {
            sendRpcFrame(socket, JSONObject().put("type", "req").put("id", id).put("method", method).put("params", params))
            withTimeout(RPC_TIMEOUT_MS) { def.await() }
        } finally {
            pendingRpc.remove(id)
        }
        if (res.has("error")) {
            throw IllegalStateException(res.getJSONObject("error").optString("message", "RPC error"))
        }
        return res.optJSONObject("result") ?: JSONObject()
    }

    fun pushClipboard(text: String) {
        val socket = ws ?: return
        lastPushedClipText = text
        val entry = ClipboardItem(text = text, kind = "text", imageB64 = null)
        _clipboardHistory.value = (listOf(entry) + _clipboardHistory.value.filterNot {
            it.kind == "text" && it.text == text
        }).take(20)
        scope.launch {
            try {
                sendRpcFrame(
                    socket,
                    JSONObject()
                        .put("type", "notify")
                        .put("method", "clipboard.changed")
                        .put("params", JSONObject().put("text", text).put("kind", "text"))
                )
            } catch (_: Exception) {}
        }
    }

    fun pushClipboardIfNew(text: String) {
        val clean = text.trim()
        if (clean.isEmpty() || clean.length > 500_000) return
        if (clean == lastRemoteClipText || clean == lastPushedClipText) return
        pushClipboard(clean)
    }

    suspend fun pushClipboardImageUri(uri: Uri): Result<Unit> = withContext(Dispatchers.IO) {
        runCatching {
            val socket = ws ?: throw IllegalStateException("Not connected to device")
            var label = "Image"
            context.contentResolver.query(uri, null, null, null, null)?.use { cursor ->
                val idx = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && cursor.moveToFirst()) {
                    cursor.getString(idx)?.takeIf { it.isNotBlank() }?.let { label = it }
                }
            }

            val boundsOpts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            context.contentResolver.openInputStream(uri)?.use { ins ->
                BitmapFactory.decodeStream(ins, null, boundsOpts)
            } ?: throw IllegalStateException("Cannot open selected image")

            var sample = 1
            val maxDim = maxOf(boundsOpts.outWidth, boundsOpts.outHeight)
            while (maxDim > 0 && maxDim / sample > 1600 * 2) {
                sample *= 2
            }

            val decoded = context.contentResolver.openInputStream(uri)?.use { ins ->
                BitmapFactory.decodeStream(ins, null, BitmapFactory.Options().apply { inSampleSize = sample })
            } ?: throw IllegalStateException("Cannot decode selected image")

            val scale = minOf(1600f / decoded.width, 1600f / decoded.height, 1f)
            val scaled = if (scale < 1f) {
                Bitmap.createScaledBitmap(
                    decoded,
                    (decoded.width * scale).toInt().coerceAtLeast(1),
                    (decoded.height * scale).toInt().coerceAtLeast(1),
                    true
                )
            } else {
                decoded
            }

            val out = ByteArrayOutputStream()
            val usePng = scaled.hasAlpha()
            var mime = if (usePng) "image/png" else "image/jpeg"
            scaled.compress(if (usePng) Bitmap.CompressFormat.PNG else Bitmap.CompressFormat.JPEG, 88, out)
            if (out.size() > 1_500_000) {
                out.reset()
                mime = "image/jpeg"
                scaled.compress(Bitmap.CompressFormat.JPEG, 80, out)
            }
            if (out.size() > 1_500_000) {
                out.reset()
                scaled.compress(Bitmap.CompressFormat.JPEG, 65, out)
            }
            val bytes = out.toByteArray()
            if (scaled !== decoded) decoded.recycle()
            scaled.recycle()

            val b64 = Base64.encodeToString(bytes, Base64.NO_WRAP)
            val item = ClipboardItem(text = label, kind = "image", imageB64 = b64)
            _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
                it.kind == "image" && it.imageB64 == b64
            }).take(20)

            sendRpcFrame(
                socket,
                JSONObject()
                    .put("type", "notify")
                    .put("method", "clipboard.changed")
                    .put(
                        "params",
                        JSONObject()
                            .put("kind", "image")
                            .put("text", label)
                            .put("image_b64", b64)
                            .put("mime", mime)
                    )
            )
        }
    }

    fun decodeClipboardBitmap(imageB64: String): Bitmap? {
        if (imageB64.isBlank()) return null
        val cacheKey = imageB64.take(64) + ":" + imageB64.length
        clipImageCache.get(cacheKey)?.let { return it }
        return try {
            val bytes = Base64.decode(imageB64, Base64.DEFAULT)
            val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
            var sample = 1
            val maxDim = maxOf(opts.outWidth, opts.outHeight)
            while (maxDim > 0 && maxDim / sample > 1200) {
                sample *= 2
            }
            val bmp = BitmapFactory.decodeByteArray(
                bytes,
                0,
                bytes.size,
                BitmapFactory.Options().apply { inSampleSize = sample }
            )
            if (bmp != null) {
                clipImageCache.put(cacheKey, bmp)
            }
            bmp
        } catch (_: Exception) {
            null
        }
    }

    suspend fun saveClipboardImageToPhone(item: ClipboardItem): Result<File> = withContext(Dispatchers.IO) {
        runCatching {
            val b64 = item.imageB64?.takeIf { it.isNotBlank() }
                ?: throw IllegalStateException("No image data")
            val bytes = Base64.decode(b64, Base64.DEFAULT)
            val ext = when {
                bytes.size >= 4 &&
                    bytes[0] == 0x89.toByte() &&
                    bytes[1] == 0x50.toByte() &&
                    bytes[2] == 0x4E.toByte() &&
                    bytes[3] == 0x47.toByte() -> "png"
                bytes.size >= 4 &&
                    bytes[0] == 'G'.code.toByte() &&
                    bytes[1] == 'I'.code.toByte() &&
                    bytes[2] == 'F'.code.toByte() -> "gif"
                bytes.size >= 12 &&
                    bytes[0] == 'R'.code.toByte() &&
                    bytes[1] == 'I'.code.toByte() &&
                    bytes[8] == 'W'.code.toByte() &&
                    bytes[9] == 'E'.code.toByte() -> "webp"
                else -> "jpg"
            }
            val dlDir = File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), "NoBorders")
            dlDir.mkdirs()
            val outFile = File(dlDir, "clipboard_${System.currentTimeMillis()}.$ext")
            FileOutputStream(outFile).use { fos ->
                fos.write(bytes)
                fos.flush()
            }
            MediaScannerConnection.scanFile(context, arrayOf(outFile.absolutePath), null, null)
            outFile
        }
    }

    private fun applyRemoteClipboardImage(label: String, imageB64: String) {
        val item = ClipboardItem(
            text = label.ifBlank { "Shared Image" },
            kind = "image",
            imageB64 = imageB64
        )
        _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
            it.kind == "image" && it.imageB64 == imageB64
        }).take(20)
    }

    private fun applyAndroidClipboard(text: String) {
        lastRemoteClipText = text.trim()
        val item = ClipboardItem(text = text, kind = "text", imageB64 = null)
        _clipboardHistory.value = (listOf(item) + _clipboardHistory.value.filterNot {
            it.kind == "text" && it.text == text
        }).take(20)
        Handler(Looper.getMainLooper()).post {
            try {
                val cm = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("NoBorders", text))
            } catch (_: Exception) {}
        }
    }
}
