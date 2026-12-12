package com.noborders.app.ui

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import com.noborders.app.R
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.service.NoBordersForegroundService
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.util.Locale

private val NbObsidian = Color(0xFF110F0D)
private val NbCharcoal = Color(0xFF1E1A16)
private val NbWhite = Color(0xFFFFFFFF)
private val NbIvory = Color(0xFFF8F5F0)
private val NbLinen = Color(0xFFEFEAE2)
private val NbBorder = Color(0xFFE4DDD3)
private val NbInk = Color(0xFF14110E)
private val NbMuted = Color(0xFF6F6256)
private val NbBrown = Color(0xFF7D4E2D)
private val NbBrownLight = Color(0xFFC69A72)
private val NbBrownSoft = Color(0x1A7D4E2D)
private val NbDanger = Color(0xFF9B2C2C)

private val NoBordersColorScheme = lightColorScheme(
    primary = NbBrown,
    onPrimary = NbWhite,
    secondary = NbObsidian,
    onSecondary = NbWhite,
    background = NbIvory,
    onBackground = NbInk,
    surface = NbWhite,
    onSurface = NbInk,
    surfaceVariant = NbLinen,
    onSurfaceVariant = NbMuted,
    outline = NbBorder,
    error = NbDanger,
    onError = NbWhite,
)

class MainActivity : ComponentActivity() {
    private lateinit var connectionManager: HybridConnectionManager

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(NbObsidian.toArgb()),
            navigationBarStyle = SystemBarStyle.dark(NbObsidian.toArgb())
        )
        connectionManager = HybridConnectionManager.get(applicationContext)
        connectionManager.start()
        startSyncServiceSafely()

        setContent {
            MaterialTheme(colorScheme = NoBordersColorScheme) {
                NoBordersApp(
                    manager = connectionManager,
                    hasAllFilesPermission = {
                        Build.VERSION.SDK_INT < Build.VERSION_CODES.R || Environment.isExternalStorageManager()
                    },
                    requestAllFilesPermission = {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                            try {
                                startActivity(
                                    Intent(
                                        Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                                        Uri.parse("package:$packageName")
                                    )
                                )
                            } catch (_: Exception) {
                                startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
                            }
                        }
                    },
                    isBatteryOptimizationIgnored = {
                        val pm = getSystemService(Context.POWER_SERVICE) as? PowerManager
                        pm?.isIgnoringBatteryOptimizations(packageName) ?: true
                    },
                    requestIgnoreBatteryOptimization = {
                        try {
                            startActivity(
                                Intent(
                                    Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                                    Uri.parse("package:$packageName")
                                )
                            )
                        } catch (_: Exception) {
                            try {
                                startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))
                            } catch (_: Exception) {}
                        }
                    },
                    ensureServiceRunning = { startSyncServiceSafely() }
                )
            }
        }
    }

    private fun startSyncServiceSafely() {
        try {
            val svc = Intent(this, NoBordersForegroundService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(svc)
            } else {
                startService(svc)
            }
        } catch (_: Exception) {
        }
    }
}

private fun formatFileSize(bytes: Long): String {
    if (bytes <= 0L) return "0 B"
    val units = arrayOf("B", "KB", "MB", "GB", "TB")
    var v = bytes.toDouble()
    var idx = 0
    while (v >= 1024.0 && idx < units.lastIndex) {
        v /= 1024.0
        idx++
    }
    return if (idx == 0) "${bytes.toInt()} B" else String.format(Locale.US, "%.1f %s", v, units[idx])
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NoBordersApp(
    manager: HybridConnectionManager,
    hasAllFilesPermission: () -> Boolean,
    requestAllFilesPermission: () -> Unit,
    isBatteryOptimizationIgnored: () -> Boolean,
    requestIgnoreBatteryOptimization: () -> Unit,
    ensureServiceRunning: () -> Unit
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val connState by manager.state.collectAsState()
    val clipHistory by manager.clipboardHistory.collectAsState()
    val scope = rememberCoroutineScope()

    var hasPerm by remember { mutableStateOf(hasAllFilesPermission()) }
    var batteryOk by remember { mutableStateOf(isBatteryOptimizationIgnored()) }
    var tab by remember { mutableIntStateOf(if (connState.paired) 0 else 2) }
    var macPath by remember { mutableStateOf("") }
    var searchQuery by remember { mutableStateOf("") }
    var macEntries by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var errorMsg by remember { mutableStateOf("") }
    var refreshTick by remember { mutableIntStateOf(0) }
    var editTarget by remember { mutableStateOf<Pair<String, String>?>(null) }
    var editText by remember { mutableStateOf("") }
    var previewMedia by remember { mutableStateOf<PreviewMediaItem?>(null) }
    var externalOpenTarget by remember { mutableStateOf<PreviewMediaItem?>(null) }

    val notifPermLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {}

    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            val granted = ContextCompat.checkSelfPermission(
                ctx,
                Manifest.permission.POST_NOTIFICATIONS
            ) == PackageManager.PERMISSION_GRANTED
            if (!granted) notifPermLauncher.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    DisposableEffect(lifecycleOwner) {
        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
        val syncClipFromSystem = {
            try {
                val txt = cm?.primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
                if (txt.isNotBlank()) manager.pushClipboardIfNew(txt)
            } catch (_: Exception) {}
        }
        val clipListener = ClipboardManager.OnPrimaryClipChangedListener {
            syncClipFromSystem()
        }
        try {
            cm?.addPrimaryClipChangedListener(clipListener)
        } catch (_: Exception) {}

        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                hasPerm = hasAllFilesPermission()
                batteryOk = isBatteryOptimizationIgnored()
                if (manager.isPaired()) ensureServiceRunning()
                syncClipFromSystem()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            try {
                cm?.removePrimaryClipChangedListener(clipListener)
            } catch (_: Exception) {}
        }
    }

    val qrLauncher = rememberLauncherForActivityResult(ScanContract()) { result ->
        val contents = result.contents
        if (!contents.isNullOrBlank()) {
            scope.launch {
                val r = manager.pairWithQrUrl(contents)
                r.onSuccess {
                    Toast.makeText(ctx, "Linked to device", Toast.LENGTH_SHORT).show()
                    tab = 0
                }.onFailure {
                    Toast.makeText(ctx, it.message ?: "QR pairing failed", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    val pickUploadLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetMultipleContents()) { uris ->
        if (uris.isNotEmpty()) {
            scope.launch {
                var okCount = 0
                for (u in uris) {
                    manager.uploadUriToMac(u, macPath).onSuccess { okCount++ }
                }
                Toast.makeText(ctx, "Uploaded $okCount file(s)", Toast.LENGTH_SHORT).show()
                refreshTick++
            }
        }
    }

    LaunchedEffect(connState.paired, connState.connected, macPath, searchQuery, refreshTick) {
        hasPerm = hasAllFilesPermission()
        if (connState.connected && connState.paired) {
            try {
                val q = searchQuery.trim()
                val res = if (q.isNotEmpty()) {
                    manager.callMac("fs.search", JSONObject().put("query", q).put("root", macPath))
                } else {
                    manager.callMac("fs.list", JSONObject().put("path", macPath))
                }
                val arr = res.optJSONArray("entries")
                val list = mutableListOf<JSONObject>()
                if (arr != null) {
                    for (i in 0 until arr.length()) list.add(arr.getJSONObject(i))
                }
                macEntries = list
                errorMsg = ""
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                errorMsg = e.message ?: "Unable to reach device"
            }
        } else {
            macEntries = emptyList()
            macPath = ""
            searchQuery = ""
            errorMsg = ""
            editTarget = null
            previewMedia = null
            externalOpenTarget = null
        }
    }

    if (editTarget != null) {
        AlertDialog(
            onDismissRequest = { editTarget = null },
            containerColor = NbWhite,
            title = {
                Text(
                    editTarget!!.second,
                    color = NbInk,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            },
            text = {
                OutlinedTextField(
                    value = editText,
                    onValueChange = { editText = it },
                    textStyle = LocalTextStyle.current.copy(
                        fontFamily = FontFamily.Monospace,
                        fontSize = 13.sp,
                        color = NbInk
                    ),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = NbBrown,
                        unfocusedBorderColor = NbBorder,
                        focusedContainerColor = NbIvory,
                        unfocusedContainerColor = NbIvory,
                    ),
                    modifier = Modifier.fillMaxWidth().heightIn(min = 220.dp, max = 360.dp)
                )
            },
            confirmButton = {
                Button(
                    onClick = {
                        val vp = editTarget!!.first
                        scope.launch {
                            manager.callMac("fs.write_text", JSONObject().put("path", vp).put("text", editText))
                            editTarget = null
                            refreshTick++
                            Toast.makeText(ctx, "Saved", Toast.LENGTH_SHORT).show()
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite)
                ) { Text("Save") }
            },
            dismissButton = {
                TextButton(
                    onClick = { editTarget = null },
                    colors = ButtonDefaults.textButtonColors(contentColor = NbMuted)
                ) { Text("Close") }
            }
        )
    }

    if (previewMedia != null) {
        val current = previewMedia!!
        val triggerSave = {
            scope.launch {
                val res = manager.downloadMacFileToPhone(current.vpath, current.name)
                res.onSuccess {
                    Toast.makeText(ctx, "Saved to Downloads/NoBorders/${current.name}", Toast.LENGTH_LONG).show()
                }.onFailure {
                    Toast.makeText(ctx, "Download failed: ${it.message}", Toast.LENGTH_LONG).show()
                }
            }
            Unit
        }
        when (current.kind) {
            MediaKind.IMAGE -> PhotoPreviewDialog(
                item = current,
                manager = manager,
                onSave = triggerSave,
                onDismiss = { previewMedia = null }
            )
            MediaKind.VIDEO, MediaKind.AUDIO -> VideoAndAudioPreviewDialog(
                item = current,
                manager = manager,
                onSave = triggerSave,
                onDismiss = { previewMedia = null }
            )
            MediaKind.OTHER -> ExternalFileOpenDialog(
                item = current,
                manager = manager,
                onSave = triggerSave,
                onDismiss = { previewMedia = null }
            )
        }
    }

    if (externalOpenTarget != null) {
        val target = externalOpenTarget!!
        ExternalFileOpenDialog(
            item = target,
            manager = manager,
            onSave = {
                scope.launch {
                    val res = manager.downloadMacFileToPhone(target.vpath, target.name)
                    res.onSuccess {
                        Toast.makeText(ctx, "Saved to Downloads/NoBorders/${target.name}", Toast.LENGTH_LONG).show()
                    }.onFailure {
                        Toast.makeText(ctx, "Download failed: ${it.message}", Toast.LENGTH_LONG).show()
                    }
                }
            },
            onDismiss = { externalOpenTarget = null }
        )
    }

    Scaffold(
        containerColor = NbIvory,
        topBar = {
            TopAppBar(
                colors = TopAppBarDefaults.topAppBarColors(
                    containerColor = NbObsidian,
                    titleContentColor = NbWhite,
                    actionIconContentColor = NbBrownLight,
                ),
                title = {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        Box(
                            modifier = Modifier
                                .size(32.dp)
                                .clip(RoundedCornerShape(8.dp))
                                .background(NbCharcoal),
                            contentAlignment = Alignment.Center
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_mac),
                                contentDescription = null,
                                tint = NbBrownLight,
                                modifier = Modifier.size(18.dp)
                            )
                        }
                        Column {
                            Text("NoBorders", fontWeight = FontWeight.Bold, fontSize = 17.sp)
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp)
                            ) {
                                Box(
                                    modifier = Modifier
                                        .size(7.dp)
                                        .clip(CircleShape)
                                        .background(if (connState.connected) NbBrownLight else NbMuted)
                                )
                                Text(
                                    if (connState.connected) {
                                        if (connState.transport == "relay") "${connState.macName} · Relay" else "${connState.macName} · Direct"
                                    } else if (connState.paired) {
                                        "Disconnected — reconnecting…"
                                    } else if (connState.statusText.startsWith("Disconnected")) {
                                        connState.statusText
                                    } else {
                                        "Disconnected"
                                    },
                                    style = MaterialTheme.typography.labelSmall,
                                    color = if (connState.connected) NbBrownLight else Color(0xFFB3A698)
                                )
                            }
                        }
                    }
                },
                actions = {
                    if (tab == 0 && connState.connected) {
                        TextButton(
                            onClick = { refreshTick++ },
                            colors = ButtonDefaults.textButtonColors(contentColor = NbWhite)
                        ) { Text("Refresh", fontSize = 12.sp) }
                    }
                }
            )
        },
        bottomBar = {
            NavigationBar(containerColor = NbObsidian, tonalElevation = 0.dp) {
                NavigationBarItem(
                    selected = tab == 0,
                    onClick = { tab = 0 },
                    label = { Text("Device") },
                    icon = { Icon(painterResource(R.drawable.ic_mac), contentDescription = "Device", modifier = Modifier.size(20.dp)) },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = NbWhite,
                        selectedTextColor = NbWhite,
                        indicatorColor = NbBrown,
                        unselectedIconColor = Color(0xFFA89888),
                        unselectedTextColor = Color(0xFFA89888),
                    )
                )
                NavigationBarItem(
                    selected = tab == 1,
                    onClick = { tab = 1 },
                    label = { Text("Clipboard") },
                    icon = { Icon(painterResource(R.drawable.ic_clipboard), contentDescription = "Clipboard", modifier = Modifier.size(20.dp)) },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = NbWhite,
                        selectedTextColor = NbWhite,
                        indicatorColor = NbBrown,
                        unselectedIconColor = Color(0xFFA89888),
                        unselectedTextColor = Color(0xFFA89888),
                    )
                )
                NavigationBarItem(
                    selected = tab == 2,
                    onClick = { tab = 2 },
                    label = { Text("Connect") },
                    icon = { Icon(painterResource(R.drawable.ic_qr), contentDescription = "Connect", modifier = Modifier.size(20.dp)) },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = NbWhite,
                        selectedTextColor = NbWhite,
                        indicatorColor = NbBrown,
                        unselectedIconColor = Color(0xFFA89888),
                        unselectedTextColor = Color(0xFFA89888),
                    )
                )
            }
        }
    ) { padding ->
        Column(
            modifier = Modifier
                .padding(padding)
                .fillMaxSize()
                .padding(horizontal = 14.dp, vertical = 12.dp)
        ) {
            if (!hasPerm) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = NbWhite,
                    border = BorderStroke(1.dp, NbBorder),
                    modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                            Text("Storage access required", fontWeight = FontWeight.SemiBold, fontSize = 14.sp, color = NbInk)
                            Text("Needed to share phone files", fontSize = 12.sp, color = NbMuted)
                        }
                        Button(
                            onClick = requestAllFilesPermission,
                            shape = RoundedCornerShape(9.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp)
                        ) { Text("Allow") }
                    }
                }
            }

            if (!batteryOk && connState.paired) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = NbWhite,
                    border = BorderStroke(1.dp, NbBorder),
                    modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                            Text("Keep connected in sleep", fontWeight = FontWeight.SemiBold, fontSize = 14.sp, color = NbInk)
                            Text("Disable battery limits so link stays active when locked", fontSize = 12.sp, color = NbMuted)
                        }
                        Button(
                            onClick = requestIgnoreBatteryOptimization,
                            shape = RoundedCornerShape(9.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)
                        ) { Text("Enable") }
                    }
                }
            }

            when (tab) {
                0 -> {
                    if (!connState.connected) {
                        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Surface(
                                shape = RoundedCornerShape(16.dp),
                                color = NbWhite,
                                border = BorderStroke(1.dp, NbBorder),
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                Column(
                                    modifier = Modifier.padding(24.dp),
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    verticalArrangement = Arrangement.spacedBy(12.dp)
                                ) {
                                    Box(
                                        modifier = Modifier
                                            .size(48.dp)
                                            .clip(RoundedCornerShape(12.dp))
                                            .background(NbBrownSoft),
                                        contentAlignment = Alignment.Center
                                    ) {
                                        Icon(
                                            painter = painterResource(R.drawable.ic_mac),
                                            contentDescription = null,
                                            tint = NbBrown,
                                            modifier = Modifier.size(24.dp)
                                        )
                                    }
                                    Text(
                                        if (connState.paired) {
                                            "Waiting for ${connState.macName.ifBlank { "Device" }}"
                                        } else if (connState.statusText.startsWith("Disconnected")) {
                                            "Disconnected"
                                        } else {
                                            "Link a Device"
                                        },
                                        fontWeight = FontWeight.Bold,
                                        fontSize = 17.sp,
                                        color = NbInk
                                    )
                                    Text(
                                        if (connState.paired) {
                                            "Disconnected — reconnecting automatically…"
                                        } else if (connState.statusText.contains("unlinked", ignoreCase = true)) {
                                            connState.statusText
                                        } else {
                                            "Scan the QR code shown on your Mac or Windows PC"
                                        },
                                        style = MaterialTheme.typography.bodySmall,
                                        color = NbMuted
                                    )
                                    Button(
                                        onClick = { tab = 2 },
                                        shape = RoundedCornerShape(10.dp),
                                        colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite)
                                    ) { Text("Open Connect") }
                                }
                            }
                        }
                    } else {
                        OutlinedTextField(
                            value = searchQuery,
                            onValueChange = { searchQuery = it },
                            placeholder = { Text("Search device files…", color = NbMuted, fontSize = 14.sp) },
                            singleLine = true,
                            shape = RoundedCornerShape(10.dp),
                            colors = OutlinedTextFieldDefaults.colors(
                                focusedBorderColor = NbBrown,
                                unfocusedBorderColor = NbBorder,
                                focusedContainerColor = NbWhite,
                                unfocusedContainerColor = NbWhite,
                            ),
                            modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
                        )

                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
                        ) {
                            if (macPath.isNotEmpty() && searchQuery.isBlank()) {
                                OutlinedButton(
                                    onClick = { macPath = macPath.substringBeforeLast('/', "") },
                                    shape = RoundedCornerShape(8.dp),
                                    border = BorderStroke(1.dp, NbBorder),
                                    colors = ButtonDefaults.outlinedButtonColors(containerColor = NbWhite, contentColor = NbInk),
                                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                ) { Text("← Up") }
                            }
                            Text(
                                if (searchQuery.isNotBlank()) "Search results"
                                else if (macPath.isEmpty()) connState.macName.ifBlank { "Device Folders" }
                                else macPath,
                                modifier = Modifier.weight(1f),
                                style = MaterialTheme.typography.titleSmall,
                                fontWeight = FontWeight.SemiBold,
                                color = NbInk,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                            Button(
                                onClick = { pickUploadLauncher.launch("*/*") },
                                shape = RoundedCornerShape(8.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                            ) { Text("Upload") }
                        }

                        if (errorMsg.isNotEmpty()) {
                            Text(errorMsg, color = NbDanger, fontSize = 13.sp, modifier = Modifier.padding(bottom = 8.dp))
                        }

                        LazyColumn(
                            verticalArrangement = Arrangement.spacedBy(6.dp),
                            modifier = Modifier.fillMaxSize()
                        ) {
                            items(macEntries, key = { it.optString("path") }) { entry ->
                                val isDir = entry.optBoolean("is_dir")
                                val vp = entry.optString("path")
                                val name = entry.optString("name")
                                val editable = entry.optBoolean("editable", false)
                                val size = entry.optLong("size", 0L)
                                val mime = entry.optString("mime", "")
                                val ext = entry.optString("ext", "")
                                val hasThumb = entry.optBoolean("has_thumb", false)
                                val mediaKind = remember(name, mime, ext) { classifyMedia(name, mime, ext) }
                                val mediaItem = remember(vp, name, size, mime, ext, mediaKind) {
                                    PreviewMediaItem(vp, name, size, mime, ext, mediaKind)
                                }
                                var thumbBmp by remember(vp) { mutableStateOf<Bitmap?>(null) }

                                LaunchedEffect(vp, hasThumb) {
                                    if (!isDir && (hasThumb || mediaKind == MediaKind.IMAGE)) {
                                        thumbBmp = manager.fetchThumbnailBitmap(vp, maxSize = 180)
                                    }
                                }

                                Surface(
                                    shape = RoundedCornerShape(11.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clickable {
                                            if (isDir) {
                                                searchQuery = ""
                                                macPath = vp
                                            } else if (mediaKind == MediaKind.IMAGE || mediaKind == MediaKind.VIDEO || mediaKind == MediaKind.AUDIO) {
                                                previewMedia = mediaItem
                                            } else if (editable) {
                                                scope.launch {
                                                    val r = manager.callMac("fs.read_text", JSONObject().put("path", vp))
                                                    editText = r.optString("text", "")
                                                    editTarget = vp to name
                                                }
                                            } else {
                                                externalOpenTarget = mediaItem
                                            }
                                        }
                                ) {
                                    Row(
                                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(12.dp)
                                    ) {
                                        Box(
                                            modifier = Modifier
                                                .size(40.dp)
                                                .clip(RoundedCornerShape(9.dp))
                                                .background(
                                                    when {
                                                        isDir -> NbBrownSoft
                                                        mediaKind == MediaKind.VIDEO || mediaKind == MediaKind.AUDIO -> NbObsidian
                                                        else -> NbIvory
                                                    }
                                                ),
                                            contentAlignment = Alignment.Center
                                        ) {
                                            if (thumbBmp != null) {
                                                Image(
                                                    bitmap = thumbBmp!!.asImageBitmap(),
                                                    contentDescription = null,
                                                    contentScale = ContentScale.Crop,
                                                    modifier = Modifier.fillMaxSize()
                                                )
                                            } else {
                                                Icon(
                                                    painter = painterResource(
                                                        when {
                                                            isDir -> R.drawable.ic_folder
                                                            mediaKind == MediaKind.VIDEO || mediaKind == MediaKind.AUDIO -> R.drawable.ic_play
                                                            else -> R.drawable.ic_file
                                                        }
                                                    ),
                                                    contentDescription = null,
                                                    tint = when {
                                                        isDir -> NbBrown
                                                        mediaKind == MediaKind.VIDEO || mediaKind == MediaKind.AUDIO -> NbBrownLight
                                                        else -> NbInk
                                                    },
                                                    modifier = Modifier.size(19.dp)
                                                )
                                            }
                                        }
                                        Column(modifier = Modifier.weight(1f)) {
                                            Text(
                                                name,
                                                fontWeight = FontWeight.SemiBold,
                                                fontSize = 14.sp,
                                                color = NbInk,
                                                maxLines = 1,
                                                overflow = TextOverflow.Ellipsis
                                            )
                                            Text(
                                                when {
                                                    isDir -> "Folder"
                                                    mediaKind == MediaKind.IMAGE -> "${formatFileSize(size)} · Tap to preview"
                                                    mediaKind == MediaKind.VIDEO -> "${formatFileSize(size)} · Tap to play"
                                                    mediaKind == MediaKind.AUDIO -> "${formatFileSize(size)} · Tap to play"
                                                    else -> formatFileSize(size)
                                                },
                                                fontSize = 12.sp,
                                                color = NbMuted
                                            )
                                        }
                                        if (!isDir) {
                                            Row(
                                                horizontalArrangement = Arrangement.spacedBy(4.dp),
                                                verticalAlignment = Alignment.CenterVertically
                                            ) {
                                                OutlinedButton(
                                                    onClick = { externalOpenTarget = mediaItem },
                                                    shape = RoundedCornerShape(7.dp),
                                                    border = BorderStroke(1.dp, NbBorder),
                                                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = NbBrown)
                                                ) {
                                                    Icon(
                                                        painter = painterResource(R.drawable.ic_open_external),
                                                        contentDescription = "Open in external viewer",
                                                        modifier = Modifier.size(15.dp)
                                                    )
                                                }
                                                if (editable) {
                                                    OutlinedButton(
                                                        onClick = {
                                                            scope.launch {
                                                                val r = manager.callMac("fs.read_text", JSONObject().put("path", vp))
                                                                editText = r.optString("text", "")
                                                                editTarget = vp to name
                                                            }
                                                        },
                                                        shape = RoundedCornerShape(7.dp),
                                                        border = BorderStroke(1.dp, NbBorder),
                                                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                                        colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk)
                                                    ) { Text("Edit", fontSize = 12.sp) }
                                                }
                                                Button(
                                                    onClick = {
                                                        scope.launch {
                                                            val res = manager.downloadMacFileToPhone(vp, name)
                                                            res.onSuccess {
                                                                Toast.makeText(ctx, "Saved to Downloads/NoBorders/$name", Toast.LENGTH_LONG).show()
                                                            }.onFailure {
                                                                Toast.makeText(ctx, "Download failed: ${it.message}", Toast.LENGTH_LONG).show()
                                                            }
                                                        }
                                                    },
                                                    shape = RoundedCornerShape(7.dp),
                                                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                                                    colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite)
                                                ) { Text("Save", fontSize = 12.sp) }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                1 -> {
                    var draft by remember { mutableStateOf("") }
                    Surface(
                        shape = RoundedCornerShape(14.dp),
                        color = NbWhite,
                        border = BorderStroke(1.dp, NbBorder),
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            OutlinedTextField(
                                value = draft,
                                onValueChange = { draft = it },
                                placeholder = { Text("Send text to connected device…", color = NbMuted) },
                                minLines = 2,
                                maxLines = 4,
                                shape = RoundedCornerShape(10.dp),
                                colors = OutlinedTextFieldDefaults.colors(
                                    focusedBorderColor = NbBrown,
                                    unfocusedBorderColor = NbBorder,
                                    focusedContainerColor = NbIvory,
                                    unfocusedContainerColor = NbIvory,
                                ),
                                modifier = Modifier.fillMaxWidth()
                            )
                            Row(
                                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                OutlinedButton(
                                    onClick = {
                                        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                        val txt = cm.primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
                                        if (txt.isNotBlank()) draft = txt
                                    },
                                    shape = RoundedCornerShape(9.dp),
                                    border = BorderStroke(1.dp, NbBorder),
                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk)
                                ) { Text("Paste") }
                                Button(
                                    onClick = {
                                        if (draft.isNotBlank()) {
                                            manager.pushClipboard(draft)
                                            draft = ""
                                            Toast.makeText(ctx, "Sent to device", Toast.LENGTH_SHORT).show()
                                        }
                                    },
                                    shape = RoundedCornerShape(9.dp),
                                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite)
                                ) { Text("Send") }
                            }
                        }
                    }
                    Spacer(Modifier.height(12.dp))
                    if (clipHistory.isEmpty()) {
                        Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Text("Clipboard history appears here", color = NbMuted, fontSize = 13.sp)
                        }
                    } else {
                        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxSize()) {
                            items(clipHistory) { item ->
                                Surface(
                                    shape = RoundedCornerShape(11.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .clickable {
                                            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                            cm.setPrimaryClip(ClipData.newPlainText("NoBorders", item))
                                            Toast.makeText(ctx, "Copied", Toast.LENGTH_SHORT).show()
                                        }
                                ) {
                                    Column(Modifier.padding(12.dp)) {
                                        Text(item, color = NbInk, fontSize = 13.5.sp, maxLines = 4, overflow = TextOverflow.Ellipsis)
                                        Spacer(Modifier.height(4.dp))
                                        Text("Tap to copy", color = NbBrown, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                    }
                                }
                            }
                        }
                    }
                }

                2 -> {
                    var pin by remember { mutableStateOf("") }
                    var macUrl by remember { mutableStateOf("") }
                    var relayUrl by remember { mutableStateOf("") }
                    var macId by remember { mutableStateOf("") }
                    var showManual by remember { mutableStateOf(false) }
                    var pairMsg by remember { mutableStateOf("") }

                    Column(
                        verticalArrangement = Arrangement.spacedBy(12.dp),
                        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState())
                    ) {
                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = NbObsidian,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Row(
                                modifier = Modifier.padding(16.dp),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween
                            ) {
                                Column(modifier = Modifier.weight(1f)) {
                                    Text(
                                        if (connState.paired) {
                                            connState.macName.ifBlank { "Device Linked" }
                                        } else if (connState.statusText.startsWith("Disconnected")) {
                                            "Disconnected"
                                        } else {
                                            "No Device Linked"
                                        },
                                        color = NbWhite,
                                        fontWeight = FontWeight.Bold,
                                        fontSize = 16.sp
                                    )
                                    Spacer(Modifier.height(2.dp))
                                    Text(
                                        connState.statusText,
                                        color = NbBrownLight,
                                        fontSize = 12.sp
                                    )
                                }
                                if (connState.paired) {
                                    OutlinedButton(
                                        onClick = {
                                            pairMsg = ""
                                            manager.unpair()
                                        },
                                        shape = RoundedCornerShape(8.dp),
                                        border = BorderStroke(1.dp, Color(0xFF473A2E)),
                                        colors = ButtonDefaults.outlinedButtonColors(contentColor = NbWhite)
                                    ) { Text("Unlink", fontSize = 12.sp) }
                                }
                            }
                        }

                        Button(
                            onClick = {
                                val opts = ScanOptions().apply {
                                    setCaptureActivity(PortraitCaptureActivity::class.java)
                                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                                    setPrompt("Scan the QR on your Mac or Windows PC")
                                    setOrientationLocked(true)
                                    setBeepEnabled(false)
                                }
                                qrLauncher.launch(opts)
                            },
                            shape = RoundedCornerShape(12.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                            modifier = Modifier.fillMaxWidth().height(54.dp)
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_qr),
                                contentDescription = null,
                                modifier = Modifier.size(20.dp)
                            )
                            Spacer(Modifier.width(10.dp))
                            Text("Scan Device QR Code", fontWeight = FontWeight.Bold, fontSize = 15.sp)
                        }

                        Surface(
                            shape = RoundedCornerShape(14.dp),
                            color = NbWhite,
                            border = BorderStroke(1.dp, NbBorder),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                Text("Or link with 6-digit PIN", fontWeight = FontWeight.SemiBold, fontSize = 14.sp, color = NbInk)
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                                ) {
                                    OutlinedTextField(
                                        value = pin,
                                        onValueChange = { if (it.length <= 6) pin = it },
                                        placeholder = { Text("123456", color = NbMuted) },
                                        singleLine = true,
                                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                        shape = RoundedCornerShape(9.dp),
                                        colors = OutlinedTextFieldDefaults.colors(
                                            focusedBorderColor = NbBrown,
                                            unfocusedBorderColor = NbBorder,
                                            focusedContainerColor = NbIvory,
                                            unfocusedContainerColor = NbIvory,
                                        ),
                                        modifier = Modifier.weight(1f)
                                    )
                                    Button(
                                        onClick = {
                                            scope.launch {
                                                val r = manager.pairWithPin(
                                                    pin,
                                                    macUrl.ifBlank { null },
                                                    relayUrl.ifBlank { null },
                                                    macId.ifBlank { null }
                                                )
                                                pairMsg = r.fold(onSuccess = { "Connected" }, onFailure = { it.message ?: "Failed" })
                                                if (r.isSuccess) tab = 0
                                            }
                                        },
                                        shape = RoundedCornerShape(9.dp),
                                        colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                                        modifier = Modifier.height(52.dp)
                                    ) { Text("Connect") }
                                }

                                TextButton(
                                    onClick = { showManual = !showManual },
                                    contentPadding = PaddingValues(0.dp),
                                    colors = ButtonDefaults.textButtonColors(contentColor = NbBrown)
                                ) {
                                    Text(if (showManual) "Hide manual options" else "Manual URL or Relay")
                                }

                                if (showManual) {
                                    OutlinedTextField(
                                        value = macUrl,
                                        onValueChange = { macUrl = it },
                                        label = { Text("Device URL (optional)") },
                                        singleLine = true,
                                        shape = RoundedCornerShape(9.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    OutlinedTextField(
                                        value = relayUrl,
                                        onValueChange = { relayUrl = it },
                                        label = { Text("Relay URL (different Wi-Fi)") },
                                        singleLine = true,
                                        shape = RoundedCornerShape(9.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                    OutlinedTextField(
                                        value = macId,
                                        onValueChange = { macId = it },
                                        label = { Text("Device ID") },
                                        singleLine = true,
                                        shape = RoundedCornerShape(9.dp),
                                        modifier = Modifier.fillMaxWidth()
                                    )
                                }

                                if (pairMsg.isNotEmpty()) {
                                    Text(pairMsg, color = NbMuted, fontSize = 13.sp)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
