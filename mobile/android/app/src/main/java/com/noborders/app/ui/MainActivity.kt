package com.noborders.app.ui

import android.Manifest
import android.animation.ValueAnimator
import android.app.ForegroundServiceStartNotAllowedException
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.blur
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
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
import com.noborders.app.ui.components.AccessPolicyDialog
import com.noborders.app.ui.components.GuideDialog
import com.noborders.app.ui.components.LaunchOverlay
import com.noborders.app.ui.components.LivePulseDot
import com.noborders.app.ui.components.NbBorder
import com.noborders.app.ui.components.NbBrown
import com.noborders.app.ui.components.NbBrownLight
import com.noborders.app.ui.components.NbCharcoal
import com.noborders.app.ui.components.NbInk
import com.noborders.app.ui.components.NbIvory
import com.noborders.app.ui.components.NbMuted
import com.noborders.app.ui.components.NbObsidian
import com.noborders.app.ui.components.NbOk
import com.noborders.app.ui.components.NbOnlineGreen
import com.noborders.app.ui.components.NbWhite
import com.noborders.app.ui.components.NoBordersColorScheme
import com.noborders.app.ui.components.ViewOnlyBadge
import com.noborders.app.ui.components.resolveUriDisplayName
import com.noborders.app.ui.player.VlcPlayerActivity
import com.noborders.app.ui.tabs.ClipboardTab
import com.noborders.app.ui.tabs.ConnectTab
import com.noborders.app.ui.tabs.FilesTab
import com.noborders.app.ui.tabs.SettingsTab
import kotlinx.coroutines.launch

data class PendingShare(
    val uris: List<Uri>,
    val text: String?,
    val mimeType: String?
)

class MainActivity : ComponentActivity() {
    private lateinit var connectionManager: HybridConnectionManager
    private var pendingShareState by mutableStateOf<PendingShare?>(null)
    private var shareDismissed: Boolean = false
    private var openUpdatePromptRequested by mutableStateOf(false)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(NbObsidian.toArgb()),
            navigationBarStyle = SystemBarStyle.dark(NbObsidian.toArgb())
        )
        connectionManager = HybridConnectionManager.get(applicationContext)
        connectionManager.start()
        if (connectionManager.isPaired()) {
            startSyncServiceSafely()
        }
        if (intent?.getBooleanExtra(HybridConnectionManager.EXTRA_OPEN_UPDATE_PROMPT, false) == true) {
            openUpdatePromptRequested = true
        }

        if (savedInstanceState != null) {
            shareDismissed = savedInstanceState.getBoolean("share_dismissed", false)
            if (!shareDismissed) {
                val restoredUris = (if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    savedInstanceState.getParcelableArrayList("share_uris", Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    savedInstanceState.getParcelableArrayList<Uri>("share_uris")
                } ?: emptyList()).filter { it.scheme.equals("content", ignoreCase = true) }
                val restoredText = savedInstanceState.getString("share_text")?.takeIf { it.isNotBlank() }
                val restoredMime = savedInstanceState.getString("share_mime")
                if (restoredUris.isNotEmpty() || restoredText != null) {
                    pendingShareState = PendingShare(restoredUris, restoredText, restoredMime)
                }
            }
        } else {
            pendingShareState = extractPendingShare(intent)
        }

        setContent {
            MaterialTheme(colorScheme = NoBordersColorScheme) {
                NoBordersApp(
                    manager = connectionManager,
                    pendingShare = pendingShareState,
                    onDismissPendingShare = {
                        pendingShareState = null
                        shareDismissed = true
                    },
                    openUpdateRequested = openUpdatePromptRequested,
                    onConsumeOpenUpdateRequest = { openUpdatePromptRequested = false },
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

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (intent.getBooleanExtra(HybridConnectionManager.EXTRA_OPEN_UPDATE_PROMPT, false)) {
            openUpdatePromptRequested = true
        }
        val incoming = extractPendingShare(intent)
        if (incoming != null) {
            shareDismissed = false
            pendingShareState = incoming
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean("share_dismissed", shareDismissed)
        pendingShareState?.let { s ->
            outState.putParcelableArrayList("share_uris", ArrayList(s.uris))
            outState.putString("share_text", s.text)
            outState.putString("share_mime", s.mimeType)
        }
    }

    private fun extractPendingShare(intent: Intent?): PendingShare? {
        if (intent == null) return null
        val action = intent.action ?: return null
        if (action != Intent.ACTION_SEND && action != Intent.ACTION_SEND_MULTIPLE) return null

        val uris = mutableListOf<Uri>()
        if (action == Intent.ACTION_SEND) {
            val streamUri = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
            } else {
                @Suppress("DEPRECATION")
                intent.getParcelableExtra<Uri>(Intent.EXTRA_STREAM)
            }
            if (streamUri != null) uris.add(streamUri)
        } else {
            val list = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
            } else {
                @Suppress("DEPRECATION")
                intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)
            }
            if (list != null) uris.addAll(list.filterNotNull())
        }

        if (uris.isEmpty()) {
            val clip = intent.clipData
            if (clip != null) {
                for (i in 0 until clip.itemCount) {
                    clip.getItemAt(i)?.uri?.let { uris.add(it) }
                }
            }
        }

        val sharedText = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)?.toString()
            ?: intent.clipData?.takeIf { uris.isEmpty() && it.itemCount > 0 }
                ?.getItemAt(0)?.coerceToText(this)?.toString()

        val cleanText = sharedText?.takeIf { it.isNotBlank() }
        val distinctUris = uris
            .filter { it.scheme.equals("content", ignoreCase = true) }
            .distinct()
        if (distinctUris.isEmpty() && cleanText == null) return null
        return PendingShare(uris = distinctUris, text = cleanText, mimeType = intent.type)
    }

    private fun startSyncServiceSafely() {
        try {
            val svc = Intent(this, NoBordersForegroundService::class.java)
            startForegroundService(svc)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                Log.w("MainActivity", "Foreground service start deferred until user foreground interaction", e)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NoBordersApp(
    manager: HybridConnectionManager,
    pendingShare: PendingShare?,
    onDismissPendingShare: () -> Unit,
    openUpdateRequested: Boolean,
    onConsumeOpenUpdateRequest: () -> Unit,
    hasAllFilesPermission: () -> Boolean,
    requestAllFilesPermission: () -> Unit,
    isBatteryOptimizationIgnored: () -> Boolean,
    requestIgnoreBatteryOptimization: () -> Unit,
    ensureServiceRunning: () -> Unit
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val connState by manager.state.collectAsState()
    val savedHosts by manager.savedHosts.collectAsState()
    val clipHistory by manager.clipboardHistory.collectAsState()
    val updateState by manager.updateState.collectAsState()
    val scope = rememberCoroutineScope()

    var hasPerm by remember { mutableStateOf(hasAllFilesPermission()) }
    var batteryOk by remember { mutableStateOf(isBatteryOptimizationIgnored()) }
    var notifOk by remember {
        mutableStateOf(
            Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
                ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        )
    }
    var cameraOk by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        )
    }
    // 0 = Connect, 1 = Clipboard, 2 = Play (Files/Media), 3 = Settings
    var tab by rememberSaveable { mutableIntStateOf(0) }
    var tabSwitchCount by remember { mutableIntStateOf(0) }
    var shareBusy by remember { mutableStateOf(false) }
    var showInitialPermDialog by remember { mutableStateOf(false) }
    var showGuideDialog by remember { mutableStateOf(false) }
    var accessDialogTarget by remember { mutableStateOf<Pair<String?, String>?>(null) }
    var recentTick by remember { mutableIntStateOf(0) }
    var showLaunchOverlay by rememberSaveable { mutableStateOf(ValueAnimator.areAnimatorsEnabled()) }
    var connectEntrancePlayed by rememberSaveable { mutableStateOf(false) }

    LaunchedEffect(pendingShare, openUpdateRequested) {
        if (pendingShare != null || openUpdateRequested) {
            showLaunchOverlay = false
        }
    }

    val multiPermLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestMultiplePermissions()
    ) { results ->
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            notifOk = results[Manifest.permission.POST_NOTIFICATIONS]
                ?: (ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED)
        }
        cameraOk = results[Manifest.permission.CAMERA]
            ?: (ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED)
        hasPerm = hasAllFilesPermission()
    }

    val requestAllRuntimePermissions: () -> Unit = {
        val perms = mutableListOf<String>()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.POST_NOTIFICATIONS)
            }
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_MEDIA_IMAGES) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.READ_MEDIA_IMAGES)
            }
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_MEDIA_VIDEO) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.READ_MEDIA_VIDEO)
            }
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_MEDIA_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                perms.add(Manifest.permission.READ_MEDIA_AUDIO)
            }
        } else if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.READ_EXTERNAL_STORAGE) != PackageManager.PERMISSION_GRANTED) {
            perms.add(Manifest.permission.READ_EXTERNAL_STORAGE)
        }
        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            perms.add(Manifest.permission.CAMERA)
        }
        if (perms.isNotEmpty()) {
            multiPermLauncher.launch(perms.toTypedArray())
        }
    }

    LaunchedEffect(Unit) {
        if (manager.shouldPromptInitialPermissions()) {
            manager.markInitialPermissionsPrompted()
            requestAllRuntimePermissions()
            if (!hasAllFilesPermission() || !isBatteryOptimizationIgnored()) {
                showInitialPermDialog = true
            }
        } else {
            hasPerm = hasAllFilesPermission()
            batteryOk = isBatteryOptimizationIgnored()
        }
    }

    DisposableEffect(lifecycleOwner) {
        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
        val syncClipFromSystem = {
            if (manager.isAutoClipboardSyncEnabled()) {
                try {
                    val txt = cm?.primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
                    if (txt.isNotBlank()) manager.pushClipboardIfNew(txt)
                } catch (_: Exception) {}
            }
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
                cameraOk = ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    notifOk = ContextCompat.checkSelfPermission(ctx, Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
                }
                if (manager.isPaired()) ensureServiceRunning()
                manager.refreshInstallPermissionState()
                manager.checkForAppUpdateIfStale()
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
                    Toast.makeText(ctx, "Linked — storage now available in Files app", Toast.LENGTH_LONG).show()
                }.onFailure {
                    Toast.makeText(ctx, it.message ?: "QR pairing failed", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    val pickClipboardImageLauncher = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) {
            scope.launch {
                manager.pushClipboardImageUri(uri).onSuccess {
                    Toast.makeText(ctx, "Image sent to clipboard", Toast.LENGTH_SHORT).show()
                }.onFailure { err ->
                    Toast.makeText(ctx, err.message ?: "Failed to send image", Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    val pickPlayMediaLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            runCatching {
                ctx.contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            }
            ctx.startActivity(VlcPlayerActivity.createIntent(ctx, uri))
        }
    }

    LaunchedEffect(connState.paired) {
        if (connState.paired) {
            ensureServiceRunning()
        }
    }

    LaunchedEffect(openUpdateRequested, updateState.updateAvailable) {
        if (openUpdateRequested) {
            onConsumeOpenUpdateRequest()
            if (updateState.updateAvailable) {
                manager.openUpdatePrompt()
            } else {
                manager.checkForAppUpdate(force = true)
            }
        }
    }

    val runManualUpdateCheck: () -> Unit = {
        scope.launch {
            Toast.makeText(ctx, "Checking for updates (v${updateState.currentVersion})…", Toast.LENGTH_SHORT).show()
            manager.checkForAppUpdate(force = true)
            val after = manager.updateState.value
            if (!after.updateAvailable) {
                val msg = after.errorMessage ?: after.statusMessage ?: "You're on the latest version (v${after.currentVersion})"
                Toast.makeText(ctx, msg, Toast.LENGTH_SHORT).show()
            }
        }
    }

    val showUpdateDialog = updateState.promptPending && updateState.updateAvailable && !updateState.downloading
    if (showUpdateDialog) {
        val nextVer = updateState.latestVersion ?: "new version"
        AlertDialog(
            onDismissRequest = { manager.dismissUpdatePrompt(skipVersion = false) },
            containerColor = NbWhite,
            titleContentColor = NbInk,
            textContentColor = NbMuted,
            title = {
                Text("Update Available · v$nextVer", fontWeight = FontWeight.Bold, fontSize = 18.sp)
            },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "Installed: v${updateState.currentVersion} (build ${updateState.currentVersionCode})",
                        fontSize = 12.5.sp,
                        fontWeight = FontWeight.Medium,
                        color = NbInk
                    )
                    Text(
                        "A new release (v$nextVer) is ready. Download and install it now, or stay on your current version.",
                        fontSize = 13.5.sp,
                        color = NbMuted
                    )
                    val notesUrl = updateState.releaseNotesUrl?.takeIf { raw ->
                        runCatching {
                            val parsed = Uri.parse(raw.trim())
                            parsed.scheme.equals("https", ignoreCase = true) && !parsed.host.isNullOrBlank()
                        }.getOrDefault(false)
                    }
                    if (notesUrl != null) {
                        TextButton(
                            onClick = {
                                runCatching {
                                    ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(notesUrl)))
                                }
                            },
                            contentPadding = PaddingValues(horizontal = 0.dp, vertical = 2.dp),
                            colors = ButtonDefaults.textButtonColors(contentColor = NbBrown)
                        ) {
                            Text("View Release Notes", fontSize = 12.5.sp, fontWeight = FontWeight.Medium)
                        }
                    }
                }
            },
            confirmButton = {
                Button(
                    onClick = {
                        manager.dismissUpdatePrompt(skipVersion = false)
                        if (updateState.readyApkPath != null) {
                            manager.installDownloadedApk(ctx)
                        } else {
                            scope.launch { manager.downloadAndInstallUpdate(ctx) }
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite)
                ) {
                    Text(if (updateState.readyApkPath != null) "Install Now" else "Update Now")
                }
            },
            dismissButton = {
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TextButton(
                        onClick = { manager.dismissUpdatePrompt(skipVersion = true) },
                        colors = ButtonDefaults.textButtonColors(contentColor = NbMuted)
                    ) { Text("Skip v$nextVer") }
                    TextButton(
                        onClick = { manager.dismissUpdatePrompt(skipVersion = false) },
                        colors = ButtonDefaults.textButtonColors(contentColor = NbMuted)
                    ) { Text("Later") }
                }
            }
        )
    }

    if (showGuideDialog) {
        GuideDialog(onDismiss = { showGuideDialog = false })
    }

    if (showInitialPermDialog) {
        AlertDialog(
            onDismissRequest = { showInitialPermDialog = false },
            containerColor = NbIvory,
            titleContentColor = NbInk,
            textContentColor = NbInk,
            title = { Text("Grant Permissions Once", fontWeight = FontWeight.Bold, fontSize = 18.sp) },
            text = {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "Enable shareable folder access and background sync up front so connected computers never interrupt you with prompts.",
                        fontSize = 13.5.sp,
                        color = NbMuted
                    )
                    if (!hasPerm) {
                        Button(
                            onClick = requestAllFilesPermission,
                            shape = RoundedCornerShape(9.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                            modifier = Modifier.fillMaxWidth()
                        ) { Text("Allow All Files Access") }
                    } else {
                        Text("✓ All Files Access granted", fontSize = 13.sp, color = NbOk)
                    }
                    if (!batteryOk) {
                        OutlinedButton(
                            onClick = requestIgnoreBatteryOptimization,
                            shape = RoundedCornerShape(9.dp),
                            border = BorderStroke(1.dp, NbBrown),
                            modifier = Modifier.fillMaxWidth()
                        ) { Text("Allow Unrestricted Battery", color = NbBrown) }
                    } else {
                        Text("✓ Unrestricted Battery granted", fontSize = 13.sp, color = NbOk)
                    }
                    if (!notifOk || !cameraOk) {
                        OutlinedButton(
                            onClick = requestAllRuntimePermissions,
                            shape = RoundedCornerShape(9.dp),
                            border = BorderStroke(1.dp, NbBorder),
                            modifier = Modifier.fillMaxWidth()
                        ) { Text("Allow Notifications & Camera", color = NbInk) }
                    } else {
                        Text("✓ Notifications & Camera granted", fontSize = 13.sp, color = NbOk)
                    }
                }
            },
            confirmButton = {
                Button(
                    onClick = { showInitialPermDialog = false },
                    colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite)
                ) { Text("Done") }
            }
        )
    }

    accessDialogTarget?.let { (targetMacId, dialogTitle) ->
        val initialPolicy = remember(targetMacId) {
            if (targetMacId == null) manager.getDefaultAccessPolicy()
            else manager.getHostAccessPolicy(targetMacId)
        }
        AccessPolicyDialog(
            title = dialogTitle,
            initialPolicy = initialPolicy,
            loadChildren = { path -> manager.listShareableEntries(path) },
            onDismiss = { accessDialogTarget = null },
            onSave = { nextPolicy ->
                if (targetMacId == null) manager.setDefaultAccessPolicy(nextPolicy)
                else manager.setHostAccessPolicy(targetMacId, nextPolicy)
                recentTick++
                accessDialogTarget = null
                Toast.makeText(ctx, "Access updated: ${nextPolicy.summaryText()}", Toast.LENGTH_SHORT).show()
            }
        )
    }

    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    val hasOverlayModal = showUpdateDialog || showInitialPermDialog || accessDialogTarget != null
    val focusScale by animateFloatAsState(
        targetValue = if (hasOverlayModal && animatorsEnabled) 0.975f else 1f,
        animationSpec = if (animatorsEnabled) {
            spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow)
        } else {
            tween(0)
        },
        label = "focusStageScale"
    )
    val focusBlur by animateDpAsState(
        targetValue = if (hasOverlayModal && animatorsEnabled) 3.dp else 0.dp,
        animationSpec = tween(if (animatorsEnabled) 200 else 0),
        label = "focusStageBlur"
    )
    val selectTab: (Int) -> Unit = { next ->
        if (next != tab) {
            tabSwitchCount++
            tab = next
        }
    }
    val displayLaunchOverlay = showLaunchOverlay && pendingShare == null && !openUpdateRequested

    Box(modifier = Modifier.fillMaxSize()) {
        val stageModifier = if (focusBlur > 0.dp || focusScale != 1f) {
            Modifier.scale(focusScale).blur(focusBlur)
        } else {
            Modifier
        }
        Scaffold(
            modifier = stageModifier,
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
                        Image(
                            painter = painterResource(R.drawable.nb_brand_icon),
                            contentDescription = null,
                            contentScale = ContentScale.Crop,
                            modifier = Modifier
                                .size(32.dp)
                                .clip(RoundedCornerShape(8.dp))
                        )
                        Column {
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp)
                            ) {
                                Text("NoBorders", fontWeight = FontWeight.Bold, fontSize = 17.sp)
                                Surface(
                                    shape = RoundedCornerShape(6.dp),
                                    color = NbCharcoal,
                                    border = BorderStroke(1.dp, Color(0xFF3A3027)),
                                    modifier = Modifier
                                        .clip(RoundedCornerShape(6.dp))
                                        .semantics {
                                            role = Role.Button
                                            contentDescription = "App version ${updateState.currentVersion}. Tap to check for updates."
                                        }
                                        .clickable {
                                            if (updateState.updateAvailable && !updateState.downloading) {
                                                manager.openUpdatePrompt()
                                            } else if (!updateState.checking && !updateState.downloading) {
                                                runManualUpdateCheck()
                                            }
                                        }
                                ) {
                                    Text(
                                        "v${updateState.currentVersion}",
                                        fontSize = 10.sp,
                                        fontWeight = FontWeight.Medium,
                                        color = NbBrownLight,
                                        modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                                    )
                                }
                            }
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(6.dp)
                            ) {
                                LivePulseDot(
                                    isLive = connState.connected,
                                    color = NbOnlineGreen,
                                    inactiveColor = NbMuted,
                                    size = 7.dp
                                )
                                val roSuffix = if (connState.connected && connState.readonly) " · View Only" else ""
                                Text(
                                    if (connState.connected) {
                                        if (connState.transport == "relay") "${connState.macName} · Relay$roSuffix"
                                        else "${connState.macName} · Direct$roSuffix"
                                    } else if (connState.paired) {
                                        "Disconnected — reconnecting…"
                                    } else if (connState.statusText.startsWith("Disconnected")) {
                                        connState.statusText
                                    } else {
                                        "Disconnected"
                                    },
                                    style = MaterialTheme.typography.labelSmall,
                                    color = if (connState.connected) NbBrownLight else Color(0xFFB3A698),
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis
                                )
                            }
                        }
                    }
                },
                actions = {
                    if (updateState.updateAvailable && !updateState.downloading && updateState.latestVersion != null) {
                        Surface(
                            onClick = { manager.openUpdatePrompt() },
                            shape = RoundedCornerShape(8.dp),
                            color = NbBrown,
                            modifier = Modifier.padding(end = 6.dp)
                        ) {
                            Text(
                                "Update v${updateState.latestVersion}",
                                fontSize = 11.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = NbWhite,
                                modifier = Modifier.padding(horizontal = 9.dp, vertical = 5.dp)
                            )
                        }
                    }
                    Surface(
                        onClick = { showGuideDialog = true },
                        shape = RoundedCornerShape(8.dp),
                        color = NbCharcoal,
                        border = BorderStroke(1.dp, Color(0xFF473A2E)),
                        modifier = Modifier
                            .padding(end = 10.dp)
                            .semantics {
                                role = Role.Button
                                contentDescription = "Open setup guide"
                            }
                    ) {
                        Text(
                            "?",
                            fontSize = 13.sp,
                            fontWeight = FontWeight.Bold,
                            color = NbBrownLight,
                            modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp)
                        )
                    }
                }
            )
        },
        bottomBar = {
            NavigationBar(containerColor = NbObsidian, tonalElevation = 0.dp) {
                val navColors = NavigationBarItemDefaults.colors(
                    selectedIconColor = NbWhite,
                    selectedTextColor = NbWhite,
                    indicatorColor = NbBrown,
                    unselectedIconColor = Color(0xFFA89888),
                    unselectedTextColor = Color(0xFFA89888),
                )
                NavigationBarItem(
                    selected = tab == 0,
                    onClick = { selectTab(0) },
                    label = { Text("Connect") },
                    icon = { Icon(painterResource(R.drawable.ic_qr), contentDescription = "Connect", modifier = Modifier.size(20.dp)) },
                    colors = navColors
                )
                NavigationBarItem(
                    selected = tab == 1,
                    onClick = { selectTab(1) },
                    label = { Text("Clipboard") },
                    icon = { Icon(painterResource(R.drawable.ic_clipboard), contentDescription = "Clipboard", modifier = Modifier.size(20.dp)) },
                    colors = navColors
                )
                NavigationBarItem(
                    selected = tab == 2,
                    onClick = { selectTab(2) },
                    label = { Text("Play") },
                    icon = { Icon(painterResource(R.drawable.ic_play), contentDescription = "Play", modifier = Modifier.size(20.dp)) },
                    colors = navColors
                )
                NavigationBarItem(
                    selected = tab == 3,
                    onClick = { selectTab(3) },
                    label = { Text("Settings") },
                    icon = {
                        Text(
                            "⚙",
                            fontSize = 17.sp,
                            modifier = Modifier.semantics { contentDescription = "Settings" }
                        )
                    },
                    colors = navColors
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
            if (pendingShare != null) {
                val shareSummary = remember(pendingShare) {
                    when {
                        pendingShare.uris.size == 1 -> resolveUriDisplayName(ctx, pendingShare.uris[0])
                        pendingShare.uris.size > 1 -> "${pendingShare.uris.size} items ready to send"
                        else -> pendingShare.text.orEmpty()
                    }
                }
                val isSingleImage = remember(pendingShare) {
                    if (pendingShare.uris.size != 1) false
                    else {
                        val m = pendingShare.mimeType ?: ctx.contentResolver.getType(pendingShare.uris[0]) ?: ""
                        m.startsWith("image/", ignoreCase = true)
                    }
                }
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = NbWhite,
                    border = BorderStroke(1.5.dp, NbBrown),
                    modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)
                ) {
                    Column(
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(modifier = Modifier.weight(1f)) {
                                Text("Share to Device", fontWeight = FontWeight.Bold, fontSize = 14.5.sp, color = NbInk)
                                Text(
                                    if (connState.connected) "Target: ${connState.macName}" else "Connect to a device to send",
                                    fontSize = 11.5.sp,
                                    color = NbMuted
                                )
                            }
                            TextButton(
                                onClick = onDismissPendingShare,
                                enabled = !shareBusy,
                                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                                colors = ButtonDefaults.textButtonColors(contentColor = NbMuted)
                            ) { Text("Dismiss", fontSize = 12.sp) }
                        }

                        if (shareSummary.isNotBlank()) {
                            Text(
                                shareSummary,
                                fontSize = 13.sp,
                                color = NbInk,
                                maxLines = 2,
                                overflow = TextOverflow.Ellipsis
                            )
                        }

                        Row(
                            horizontalArrangement = Arrangement.spacedBy(8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            if (pendingShare.uris.isNotEmpty()) {
                                if (!connState.readonly) {
                                    Button(
                                        onClick = {
                                            shareBusy = true
                                            scope.launch {
                                                var okCount = 0
                                                var errMsg: String? = null
                                                for (u in pendingShare.uris) {
                                                    manager.uploadUriToMac(u, "")
                                                        .onSuccess { okCount++ }
                                                        .onFailure { errMsg = it.message }
                                                }
                                                shareBusy = false
                                                if (okCount > 0) {
                                                    Toast.makeText(
                                                        ctx,
                                                        "Sent $okCount item(s) to ${connState.macName}",
                                                        Toast.LENGTH_SHORT
                                                    ).show()
                                                    onDismissPendingShare()
                                                } else {
                                                    Toast.makeText(ctx, errMsg ?: "Send failed", Toast.LENGTH_LONG).show()
                                                }
                                            }
                                        },
                                        enabled = connState.connected && !shareBusy,
                                        shape = RoundedCornerShape(9.dp),
                                        colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp)
                                    ) { Text(if (shareBusy) "Sending…" else "Send to Device", fontSize = 12.5.sp) }
                                } else {
                                    ViewOnlyBadge()
                                }

                                if (isSingleImage) {
                                    OutlinedButton(
                                        onClick = {
                                            shareBusy = true
                                            scope.launch {
                                                val res = manager.pushClipboardImageUri(pendingShare.uris[0])
                                                shareBusy = false
                                                res.onSuccess {
                                                    Toast.makeText(ctx, "Image sent to clipboard", Toast.LENGTH_SHORT).show()
                                                    onDismissPendingShare()
                                                    selectTab(1)
                                                }.onFailure { err ->
                                                    Toast.makeText(ctx, err.message ?: "Failed", Toast.LENGTH_LONG).show()
                                                }
                                            }
                                        },
                                        enabled = connState.connected && !shareBusy,
                                        shape = RoundedCornerShape(9.dp),
                                        border = BorderStroke(1.dp, NbBorder),
                                        colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk),
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)
                                    ) { Text("Send to Clipboard", fontSize = 12.5.sp) }
                                } else if (!pendingShare.text.isNullOrBlank()) {
                                    OutlinedButton(
                                        onClick = {
                                            if (manager.pushClipboard(pendingShare.text)) {
                                                Toast.makeText(ctx, "Sent to clipboard", Toast.LENGTH_SHORT).show()
                                                onDismissPendingShare()
                                                selectTab(1)
                                            } else {
                                                Toast.makeText(ctx, "Could not send to clipboard", Toast.LENGTH_SHORT).show()
                                            }
                                        },
                                        enabled = connState.connected && !shareBusy,
                                        shape = RoundedCornerShape(9.dp),
                                        border = BorderStroke(1.dp, NbBorder),
                                        colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk),
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp)
                                    ) { Text("Send to Clipboard", fontSize = 12.5.sp) }
                                }
                            } else if (!pendingShare.text.isNullOrBlank()) {
                                Button(
                                    onClick = {
                                        if (manager.pushClipboard(pendingShare.text)) {
                                            Toast.makeText(ctx, "Sent to clipboard", Toast.LENGTH_SHORT).show()
                                            onDismissPendingShare()
                                            selectTab(1)
                                        } else {
                                            Toast.makeText(ctx, "Could not send to clipboard", Toast.LENGTH_SHORT).show()
                                        }
                                    },
                                    enabled = connState.connected && !shareBusy,
                                    shape = RoundedCornerShape(9.dp),
                                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp)
                                ) { Text("Send to Clipboard", fontSize = 12.5.sp) }
                            }
                        }
                    }
                }
            }

            AnimatedContent(
                targetState = tab,
                transitionSpec = {
                    val dur = if (tabSwitchCount > 3) 0 else 190
                    (fadeIn(tween(dur)) + slideInVertically(tween(dur)) { it / 24 })
                        .togetherWith(fadeOut(tween(dur / 2)))
                },
                modifier = Modifier.weight(1f).fillMaxWidth(),
                label = "mainTabSwitch"
            ) { activeTab ->
                Column(modifier = Modifier.fillMaxSize()) {
                    when (activeTab) {
                        0 -> ConnectTab(
                            manager = manager,
                            connState = connState,
                            savedHosts = savedHosts,
                            hasPerm = hasPerm,
                            batteryOk = batteryOk,
                            onOpenSettingsTab = { selectTab(3) },
                            onScanQr = {
                                val opts = ScanOptions().apply {
                                    setCaptureActivity(PortraitCaptureActivity::class.java)
                                    setDesiredBarcodeFormats(ScanOptions.QR_CODE)
                                    setPrompt("Scan the QR on your Mac or Windows PC")
                                    setOrientationLocked(true)
                                    setBeepEnabled(false)
                                }
                                qrLauncher.launch(opts)
                            },
                            onOpenAccessDialog = { id, title ->
                                accessDialogTarget = id to title
                            },
                            skipEntranceAnimation = connectEntrancePlayed,
                            onEntranceAnimated = { connectEntrancePlayed = true }
                        )

                        1 -> ClipboardTab(
                            manager = manager,
                            connState = connState,
                            clipHistory = clipHistory,
                            onPickImage = { pickClipboardImageLauncher.launch("image/*") }
                        )

                        2 -> FilesTab(
                            connState = connState,
                            onPickPlayMedia = {
                                pickPlayMediaLauncher.launch(arrayOf("video/*", "audio/*", "application/ogg"))
                            }
                        )

                        3 -> SettingsTab(
                            manager = manager,
                            updateState = updateState,
                            hasPerm = hasPerm,
                            batteryOk = batteryOk,
                            notifOk = notifOk,
                            cameraOk = cameraOk,
                            recentTick = recentTick,
                            onBumpRecentTick = { recentTick++ },
                            onOpenDefaultAccessDialog = {
                                accessDialogTarget = null to "Default Access for Computers"
                            },
                            onRequestPermissions = {
                                requestAllRuntimePermissions()
                                showInitialPermDialog = true
                            },
                            onRunManualUpdateCheck = runManualUpdateCheck
                        )
                    }
                }
            }
        }
        }

        if (displayLaunchOverlay) {
            LaunchOverlay(
                onFinished = { showLaunchOverlay = false }
            )
        }
    }
}
