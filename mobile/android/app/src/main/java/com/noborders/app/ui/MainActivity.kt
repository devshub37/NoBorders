package com.noborders.app.ui

import android.Manifest
import android.content.ActivityNotFoundException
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
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.provider.Settings
import java.util.Locale
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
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
import androidx.compose.ui.draw.blur
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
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
import com.noborders.app.storage.AccessPolicy
import com.noborders.app.storage.NoBordersDocumentsProvider
import com.noborders.app.ui.player.VlcPlayerActivity
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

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
private val NbOk = Color(0xFF2D6A4F)
private val NbOnlineGreen = Color(0xFF22C55E)

@Composable
private fun AnimatedCheckDraw(
    color: Color,
    progress: Float,
    modifier: Modifier = Modifier.size(14.dp)
) {
    Canvas(modifier = modifier) {
        val w = size.width
        val h = size.height
        val p1 = Offset(w * 0.18f, h * 0.54f)
        val p2 = Offset(w * 0.43f, h * 0.78f)
        val p3 = Offset(w * 0.84f, h * 0.24f)
        val strokeW = (w * 0.16f).coerceAtLeast(2f)
        val firstLeg = (progress / 0.42f).coerceIn(0f, 1f)
        if (firstLeg > 0f) {
            drawLine(
                color = color,
                start = p1,
                end = Offset(p1.x + (p2.x - p1.x) * firstLeg, p1.y + (p2.y - p1.y) * firstLeg),
                strokeWidth = strokeW,
                cap = StrokeCap.Round
            )
        }
        val secondLeg = ((progress - 0.42f) / 0.58f).coerceIn(0f, 1f)
        if (secondLeg > 0f) {
            drawLine(
                color = color,
                start = p2,
                end = Offset(p2.x + (p3.x - p2.x) * secondLeg, p2.y + (p3.y - p2.y) * secondLeg),
                strokeWidth = strokeW,
                cap = StrokeCap.Round
            )
        }
    }
}

@Composable
private fun NbPulseButton(
    text: String,
    confirmedText: String = "Copied",
    containerColor: Color = NbBrown,
    contentColor: Color = NbWhite,
    modifier: Modifier = Modifier,
    shape: RoundedCornerShape = RoundedCornerShape(9.dp),
    contentPadding: PaddingValues = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
    onClick: () -> Unit
) {
    var confirmed by remember { mutableStateOf(false) }
    var pulseSeq by remember { mutableIntStateOf(0) }
    LaunchedEffect(pulseSeq) {
        if (pulseSeq > 0) {
            confirmed = true
            delay(1400)
            confirmed = false
        }
    }
    val bg by animateColorAsState(
        targetValue = if (confirmed) NbOk else containerColor,
        animationSpec = tween(180),
        label = "confirmBg"
    )
    val scale by animateFloatAsState(
        targetValue = if (confirmed) 1.04f else 1f,
        animationSpec = spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessMedium),
        label = "confirmScale"
    )
    val checkProgress by animateFloatAsState(
        targetValue = if (confirmed) 1f else 0f,
        animationSpec = tween(durationMillis = if (confirmed) 260 else 120),
        label = "checkDraw"
    )
    Button(
        onClick = {
            onClick()
            pulseSeq++
        },
        shape = shape,
        colors = ButtonDefaults.buttonColors(containerColor = bg, contentColor = contentColor),
        contentPadding = contentPadding,
        modifier = modifier.scale(scale)
    ) {
        AnimatedContent(
            targetState = confirmed,
            transitionSpec = {
                (fadeIn(tween(180)) + scaleIn(initialScale = 0.8f, animationSpec = tween(180)))
                    .togetherWith(fadeOut(tween(140)) + scaleOut(targetScale = 0.8f, animationSpec = tween(140)))
            },
            label = "confirmContent"
        ) { isOk ->
            if (isOk) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp)
                ) {
                    AnimatedCheckDraw(color = contentColor, progress = checkProgress)
                    Text(confirmedText, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold)
                }
            } else {
                Text(text, fontSize = 12.5.sp)
            }
        }
    }
}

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

data class PendingShare(
    val uris: List<Uri>,
    val text: String?,
    val mimeType: String?
)

private fun openConnectedDeviceInFiles(ctx: Context, macId: String) {
    val rootUri = DocumentsContract.buildRootUri(NoBordersDocumentsProvider.AUTHORITY, macId)
    val attempts = listOf(
        Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(rootUri, DocumentsContract.Root.MIME_TYPE_ITEM)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        },
        Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(
                DocumentsContract.buildDocumentUri(NoBordersDocumentsProvider.AUTHORITY, "$macId:"),
                DocumentsContract.Document.MIME_TYPE_DIR
            )
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        },
        Intent(Intent.ACTION_VIEW).apply {
            setClassName("com.google.android.documentsui", "com.android.documentsui.files.FilesActivity")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        },
        Intent(Intent.ACTION_VIEW).apply {
            setClassName("com.android.documentsui", "com.android.documentsui.files.FilesActivity")
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
    )
    for (intent in attempts) {
        try {
            ctx.startActivity(intent)
            return
        } catch (_: ActivityNotFoundException) {
        } catch (_: Exception) {
        }
    }
    Toast.makeText(
        ctx,
        "Open your phone's Files app and pick your linked device from the sidebar.",
        Toast.LENGTH_LONG
    ).show()
}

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
                val restoredUris = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                    savedInstanceState.getParcelableArrayList("share_uris", Uri::class.java)
                } else {
                    @Suppress("DEPRECATION")
                    savedInstanceState.getParcelableArrayList<Uri>("share_uris")
                } ?: emptyList()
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
        val distinctUris = uris.distinct()
        if (distinctUris.isEmpty() && cleanText == null) return null
        return PendingShare(uris = distinctUris, text = cleanText, mimeType = intent.type)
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

private fun openAppBatteryDetails(ctx: Context) {
    val pkg = ctx.packageName
    val mfg = Build.MANUFACTURER.lowercase(Locale.ROOT)
    val oemIntents = mutableListOf<Intent>()
    if (mfg.contains("vivo") || mfg.contains("iqoo")) {
        oemIntents.add(
            Intent().setClassName(
                "com.iqoo.secure",
                "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager"
            )
        )
        oemIntents.add(
            Intent().setClassName(
                "com.vivo.permissionmanager",
                "com.vivo.permissionmanager.activity.BgStartUpManagerActivity"
            )
        )
    } else if (mfg.contains("xiaomi") || mfg.contains("redmi") || mfg.contains("poco")) {
        oemIntents.add(
            Intent().setClassName(
                "com.miui.securitycenter",
                "com.miui.permcenter.autostart.AutoStartManagementActivity"
            )
        )
    } else if (mfg.contains("oppo") || mfg.contains("realme") || mfg.contains("oneplus")) {
        oemIntents.add(
            Intent().setClassName(
                "com.coloros.safecenter",
                "com.coloros.safecenter.permission.startup.StartupAppListActivity"
            )
        )
    }
    oemIntents.add(
        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg"))
    )
    for (intent in oemIntents) {
        try {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            ctx.startActivity(intent)
            return
        } catch (_: Exception) {}
    }
}

private fun resolveUriDisplayName(ctx: Context, uri: Uri): String {
    try {
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (idx >= 0 && c.moveToFirst()) {
                c.getString(idx)?.takeIf { it.isNotBlank() }?.let { return it }
            }
        }
    } catch (_: Exception) {}
    return uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() } ?: "Shared item"
}

@Composable
private fun ViewOnlyBadge() {
    Surface(
        shape = RoundedCornerShape(7.dp),
        color = NbBrownSoft,
        border = BorderStroke(1.dp, NbBorder)
    ) {
        Text(
            "View Only",
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = NbBrown,
            maxLines = 1,
            softWrap = false,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
        )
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
    // 0 = Connect, 1 = Clipboard, 2 = Play, 3 = Settings
    var tab by remember { mutableIntStateOf(0) }
    var tabSwitchCount by remember { mutableIntStateOf(0) }
    var shareBusy by remember { mutableStateOf(false) }
    var showInitialPermDialog by remember { mutableStateOf(false) }
    var accessDialogTarget by remember { mutableStateOf<Pair<String?, String>?>(null) } // macId (null = default) to title
    var recentTick by remember { mutableIntStateOf(0) }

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
                    val notesUrl = updateState.releaseNotesUrl?.takeIf { it.isNotBlank() }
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
        AccessControlDropdownDialog(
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

    val hasOverlayModal = showUpdateDialog || showInitialPermDialog || accessDialogTarget != null
    val focusScale by animateFloatAsState(
        targetValue = if (hasOverlayModal) 0.975f else 1f,
        animationSpec = spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow),
        label = "focusStageScale"
    )
    val focusBlur by animateDpAsState(
        targetValue = if (hasOverlayModal) 3.dp else 0.dp,
        animationSpec = tween(200),
        label = "focusStageBlur"
    )
    val selectTab: (Int) -> Unit = { next ->
        if (next != tab) {
            tabSwitchCount++
            tab = next
        }
    }

    Scaffold(
        modifier = Modifier.scale(focusScale).blur(focusBlur),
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
                                Box(
                                    modifier = Modifier
                                        .size(7.dp)
                                        .clip(CircleShape)
                                        .background(if (connState.connected) NbOnlineGreen else NbMuted)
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
                            modifier = Modifier.padding(end = 8.dp)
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
                    icon = { Text("⚙", fontSize = 17.sp) },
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
                                            manager.pushClipboard(pendingShare.text)
                                            Toast.makeText(ctx, "Sent to clipboard", Toast.LENGTH_SHORT).show()
                                            onDismissPendingShare()
                                            selectTab(1)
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
                                        manager.pushClipboard(pendingShare.text)
                                        Toast.makeText(ctx, "Sent to clipboard", Toast.LENGTH_SHORT).show()
                                        onDismissPendingShare()
                                        selectTab(1)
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
                        // 1. CONNECT: Devices, Files app link, QR/PIN pairing, permissions, updates
                        0 -> {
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
                                // Active device status card
                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbObsidian,
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(
                                        modifier = Modifier.padding(16.dp),
                                        verticalArrangement = Arrangement.spacedBy(10.dp)
                                    ) {
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.SpaceBetween,
                                            modifier = Modifier.fillMaxWidth()
                                        ) {
                                            Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                                                Row(
                                                    modifier = Modifier.fillMaxWidth(),
                                                    verticalAlignment = Alignment.CenterVertically,
                                                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                                                ) {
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
                                                        fontSize = 16.sp,
                                                        maxLines = 1,
                                                        overflow = TextOverflow.Ellipsis,
                                                        modifier = Modifier.weight(1f, fill = false)
                                                    )
                                                    if (connState.paired && connState.readonly) {
                                                        Surface(
                                                            shape = RoundedCornerShape(6.dp),
                                                            color = NbCharcoal,
                                                            border = BorderStroke(1.dp, Color(0xFF473A2E))
                                                        ) {
                                                            Text(
                                                                "View Only",
                                                                color = NbBrownLight,
                                                                fontSize = 10.5.sp,
                                                                fontWeight = FontWeight.SemiBold,
                                                                maxLines = 1,
                                                                softWrap = false,
                                                                modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp)
                                                            )
                                                        }
                                                    }
                                                }
                                                Spacer(Modifier.height(2.dp))
                                                Text(
                                                    if (connState.paired) {
                                                        "${connState.statusText} · Shown in Files app"
                                                    } else {
                                                        "Link a device to mount its storage in your Files app"
                                                    },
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
                                                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = NbWhite),
                                                    modifier = Modifier.defaultMinSize(minWidth = 1.dp, minHeight = 34.dp)
                                                ) { Text("Unlink", fontSize = 12.sp, maxLines = 1, softWrap = false) }
                                            }
                                        }

                                        if (connState.paired && connState.macId.isNotBlank()) {
                                            Button(
                                                onClick = { openConnectedDeviceInFiles(ctx, connState.macId) },
                                                shape = RoundedCornerShape(9.dp),
                                                colors = ButtonDefaults.buttonColors(
                                                    containerColor = NbBrown,
                                                    contentColor = NbWhite
                                                ),
                                                modifier = Modifier.fillMaxWidth()
                                            ) {
                                                Icon(
                                                    painter = painterResource(R.drawable.ic_folder),
                                                    contentDescription = null,
                                                    modifier = Modifier.size(17.dp)
                                                )
                                                Spacer(Modifier.width(8.dp))
                                                Text(
                                                    "Open Device Storage in Files App",
                                                    fontWeight = FontWeight.SemiBold,
                                                    fontSize = 13.5.sp
                                                )
                                            }
                                        }
                                    }
                                }

                                // Compact banner if permissions are missing — full controls live in Settings
                                if (!hasPerm || !batteryOk) {
                                    Surface(
                                        shape = RoundedCornerShape(12.dp),
                                        color = NbWhite,
                                        border = BorderStroke(1.dp, NbBrown),
                                        modifier = Modifier.fillMaxWidth()
                                    ) {
                                        Row(
                                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.SpaceBetween
                                        ) {
                                            Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                                                Text("Finish permissions setup", fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp, color = NbInk)
                                                Text(
                                                    if (!hasPerm) "All Files Access needed to share phone folders" else "Unrestricted battery keeps sync alive",
                                                    fontSize = 11.5.sp,
                                                    color = NbMuted
                                                )
                                            }
                                            Button(
                                                onClick = { selectTab(3) },
                                                shape = RoundedCornerShape(9.dp),
                                                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                                            ) { Text("Settings", fontSize = 12.sp) }
                                        }
                                    }
                                }

                                // Saved / linked devices
                                if (savedHosts.isNotEmpty()) {
                                    Text(
                                        "Linked Devices",
                                        fontWeight = FontWeight.SemiBold,
                                        fontSize = 13.sp,
                                        color = NbMuted
                                    )
                                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                        for (host in savedHosts) {
                                            val isActive = host.macId == connState.macId
                                            val isConnectedActive = isActive && connState.connected
                                            Surface(
                                                shape = RoundedCornerShape(12.dp),
                                                color = NbWhite,
                                                border = BorderStroke(1.dp, if (isActive) NbBrown else NbBorder),
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .clickable {
                                                        pairMsg = ""
                                                        manager.switchHost(host.macId)
                                                    }
                                            ) {
                                                Column(
                                                    modifier = Modifier
                                                        .fillMaxWidth()
                                                        .padding(horizontal = 14.dp, vertical = 12.dp),
                                                    verticalArrangement = Arrangement.spacedBy(10.dp)
                                                ) {
                                                    Row(
                                                        modifier = Modifier.fillMaxWidth(),
                                                        verticalAlignment = Alignment.CenterVertically,
                                                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                                                    ) {
                                                        Box(
                                                            modifier = Modifier
                                                                .size(9.dp)
                                                                .clip(CircleShape)
                                                                .background(
                                                                    when {
                                                                        isConnectedActive -> NbOnlineGreen
                                                                        isActive -> NbBrownLight
                                                                        else -> NbBorder
                                                                    }
                                                                )
                                                        )
                                                        Column(
                                                            modifier = Modifier.weight(1f),
                                                            verticalArrangement = Arrangement.spacedBy(2.dp)
                                                        ) {
                                                            Row(
                                                                modifier = Modifier.fillMaxWidth(),
                                                                verticalAlignment = Alignment.CenterVertically,
                                                                horizontalArrangement = Arrangement.spacedBy(8.dp)
                                                            ) {
                                                                Text(
                                                                    host.macName.ifBlank { host.macId },
                                                                    fontWeight = FontWeight.SemiBold,
                                                                    fontSize = 14.sp,
                                                                    color = NbInk,
                                                                    maxLines = 1,
                                                                    overflow = TextOverflow.Ellipsis,
                                                                    modifier = Modifier.weight(1f)
                                                                )
                                                                if (host.readonly) {
                                                                    ViewOnlyBadge()
                                                                }
                                                            }
                                                            Text(
                                                                when {
                                                                    isConnectedActive && connState.transport == "relay" -> "Active · Relay"
                                                                    isConnectedActive -> "Active · Same Wi-Fi"
                                                                    isActive -> "Connecting…"
                                                                    else -> "Tap to switch"
                                                                },
                                                                fontSize = 11.5.sp,
                                                                color = NbMuted,
                                                                maxLines = 1,
                                                                overflow = TextOverflow.Ellipsis
                                                            )
                                                        }
                                                    }
                                                    Box(
                                                        modifier = Modifier
                                                            .fillMaxWidth()
                                                            .height(1.dp)
                                                            .background(NbBorder.copy(alpha = 0.7f))
                                                    )
                                                    Row(
                                                        modifier = Modifier.fillMaxWidth(),
                                                        verticalAlignment = Alignment.CenterVertically,
                                                        horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)
                                                    ) {
                                                        OutlinedButton(
                                                            onClick = {
                                                                accessDialogTarget = host.macId to "Access for ${host.macName.ifBlank { host.macId }}"
                                                            },
                                                            shape = RoundedCornerShape(8.dp),
                                                            border = BorderStroke(1.dp, NbBorder),
                                                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                                            modifier = Modifier.defaultMinSize(minWidth = 1.dp, minHeight = 34.dp)
                                                        ) {
                                                            Text("Access ▾", fontSize = 12.sp, color = NbInk, maxLines = 1, softWrap = false)
                                                        }
                                                        OutlinedButton(
                                                            onClick = {
                                                                pairMsg = ""
                                                                manager.unpair(host.macId)
                                                            },
                                                            shape = RoundedCornerShape(8.dp),
                                                            border = BorderStroke(1.dp, NbDanger.copy(alpha = 0.35f)),
                                                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                                            colors = ButtonDefaults.outlinedButtonColors(contentColor = NbDanger),
                                                            modifier = Modifier.defaultMinSize(minWidth = 1.dp, minHeight = 34.dp)
                                                        ) {
                                                            Text("Unlink", fontSize = 12.sp, maxLines = 1, softWrap = false)
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                // Scan QR pairing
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

                                // Manual PIN pairing
                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth().animateContentSize(
                                        spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow)
                                    )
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
                                                        pairMsg = r.fold(
                                                            onSuccess = { "Connected — storage now in Files app" },
                                                            onFailure = { it.message ?: "Failed" }
                                                        )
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
                                            Text(if (showManual) "Hide manual options" else "Enter address manually")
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

                                Spacer(Modifier.height(6.dp))
                            }
                        }

                        // 2. CLIPBOARD: Send text/photo & view/copy synced clipboard history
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
                                            onClick = { pickClipboardImageLauncher.launch("image/*") },
                                            enabled = connState.connected,
                                            shape = RoundedCornerShape(9.dp),
                                            border = BorderStroke(1.dp, NbBorder),
                                            colors = ButtonDefaults.outlinedButtonColors(contentColor = NbBrown)
                                        ) { Text("Photo") }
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
                                        NbPulseButton(
                                            text = "Send",
                                            confirmedText = "Sent",
                                            containerColor = NbBrown,
                                            contentColor = NbWhite,
                                            shape = RoundedCornerShape(9.dp)
                                        ) {
                                            if (draft.isNotBlank()) {
                                                manager.pushClipboard(draft)
                                                draft = ""
                                                Toast.makeText(ctx, "Sent to device", Toast.LENGTH_SHORT).show()
                                            }
                                        }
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
                                        if (item.kind == "image" && !item.imageB64.isNullOrBlank()) {
                                            val bmp by produceState<Bitmap?>(initialValue = null, item.imageB64) {
                                                value = withContext(Dispatchers.IO) {
                                                    manager.decodeClipboardBitmap(item.imageB64)
                                                }
                                            }
                                            Surface(
                                                shape = RoundedCornerShape(11.dp),
                                                color = NbWhite,
                                                border = BorderStroke(1.dp, NbBorder),
                                                modifier = Modifier.fillMaxWidth()
                                            ) {
                                                Column(
                                                    modifier = Modifier.padding(12.dp),
                                                    verticalArrangement = Arrangement.spacedBy(8.dp)
                                                ) {
                                                    if (bmp != null) {
                                                        Image(
                                                            bitmap = bmp!!.asImageBitmap(),
                                                            contentDescription = item.text.ifBlank { "Clipboard image" },
                                                            contentScale = ContentScale.Fit,
                                                            modifier = Modifier
                                                                .fillMaxWidth()
                                                                .heightIn(max = 180.dp)
                                                                .clip(RoundedCornerShape(8.dp))
                                                                .background(NbIvory)
                                                        )
                                                    }
                                                    Row(
                                                        verticalAlignment = Alignment.CenterVertically,
                                                        horizontalArrangement = Arrangement.SpaceBetween,
                                                        modifier = Modifier.fillMaxWidth()
                                                    ) {
                                                        Text(
                                                            item.text.ifBlank { "Shared Image" },
                                                            color = NbMuted,
                                                            fontSize = 12.sp,
                                                            maxLines = 1,
                                                            overflow = TextOverflow.Ellipsis,
                                                            modifier = Modifier.weight(1f).padding(end = 8.dp)
                                                        )
                                                        Button(
                                                            onClick = {
                                                                scope.launch {
                                                                    manager.saveClipboardImageToPhone(item).onSuccess { f ->
                                                                        Toast.makeText(
                                                                            ctx,
                                                                            "Saved to Downloads/NoBorders/${f.name}",
                                                                            Toast.LENGTH_LONG
                                                                        ).show()
                                                                    }.onFailure { err ->
                                                                        Toast.makeText(
                                                                            ctx,
                                                                            err.message ?: "Save failed",
                                                                            Toast.LENGTH_LONG
                                                                        ).show()
                                                                    }
                                                                }
                                                            },
                                                            shape = RoundedCornerShape(8.dp),
                                                            contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                                            colors = ButtonDefaults.buttonColors(
                                                                containerColor = NbObsidian,
                                                                contentColor = NbWhite
                                                            )
                                                        ) { Text("Save Image", fontSize = 12.sp) }
                                                    }
                                                }
                                            }
                                        } else {
                                            var rowCopied by remember(item.text) { mutableStateOf(false) }
                                            LaunchedEffect(rowCopied) {
                                                if (rowCopied) {
                                                    delay(1400)
                                                    rowCopied = false
                                                }
                                            }
                                            val cardBorder by animateColorAsState(
                                                targetValue = if (rowCopied) NbOk else NbBorder,
                                                animationSpec = tween(180),
                                                label = "clipCardBorder"
                                            )
                                            val cardScale by animateFloatAsState(
                                                targetValue = if (rowCopied) 1.015f else 1f,
                                                animationSpec = spring(dampingRatio = Spring.DampingRatioMediumBouncy),
                                                label = "clipCardScale"
                                            )
                                            val rowCheckProg by animateFloatAsState(
                                                targetValue = if (rowCopied) 1f else 0f,
                                                animationSpec = tween(260),
                                                label = "clipCheckProg"
                                            )
                                            Surface(
                                                shape = RoundedCornerShape(11.dp),
                                                color = NbWhite,
                                                border = BorderStroke(1.dp, cardBorder),
                                                modifier = Modifier
                                                    .fillMaxWidth()
                                                    .scale(cardScale)
                                                    .clickable {
                                                        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                                        cm.setPrimaryClip(ClipData.newPlainText("NoBorders", item.text))
                                                        rowCopied = true
                                                        Toast.makeText(ctx, "Copied", Toast.LENGTH_SHORT).show()
                                                    }
                                            ) {
                                                Column(Modifier.padding(12.dp)) {
                                                    Text(item.text, color = NbInk, fontSize = 13.5.sp, maxLines = 4, overflow = TextOverflow.Ellipsis)
                                                    Spacer(Modifier.height(4.dp))
                                                    AnimatedContent(
                                                        targetState = rowCopied,
                                                        transitionSpec = { fadeIn(tween(160)).togetherWith(fadeOut(tween(120))) },
                                                        label = "tapCopyLabel"
                                                    ) { ok ->
                                                        if (ok) {
                                                            Row(
                                                                verticalAlignment = Alignment.CenterVertically,
                                                                horizontalArrangement = Arrangement.spacedBy(4.dp)
                                                            ) {
                                                                AnimatedCheckDraw(color = NbOk, progress = rowCheckProg, modifier = Modifier.size(12.dp))
                                                                Text("Copied", color = NbOk, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                                            }
                                                        } else {
                                                            Text("Tap to copy", color = NbBrown, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        // 3. PLAY: Opens mobile's official file manager to pick video/audio and plays via LibVLC
                        2 -> {
                            Box(
                                modifier = Modifier.fillMaxSize(),
                                contentAlignment = Alignment.Center
                            ) {
                                Surface(
                                    shape = RoundedCornerShape(18.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(
                                        modifier = Modifier.padding(28.dp),
                                        horizontalAlignment = Alignment.CenterHorizontally,
                                        verticalArrangement = Arrangement.spacedBy(14.dp)
                                    ) {
                                        Box(
                                            modifier = Modifier
                                                .size(64.dp)
                                                .clip(CircleShape)
                                                .background(NbBrownSoft),
                                            contentAlignment = Alignment.Center
                                        ) {
                                            Icon(
                                                painter = painterResource(R.drawable.ic_play),
                                                contentDescription = null,
                                                tint = NbBrown,
                                                modifier = Modifier.size(28.dp)
                                            )
                                        }
                                        Text(
                                            "Play Media",
                                            fontWeight = FontWeight.Bold,
                                            fontSize = 20.sp,
                                            color = NbInk
                                        )
                                        Text(
                                            "Choose a video or voice recording from your phone or connected device.",
                                            fontSize = 13.5.sp,
                                            color = NbMuted,
                                            textAlign = TextAlign.Center
                                        )
                                        Spacer(Modifier.height(4.dp))
                                        Button(
                                            onClick = {
                                                pickPlayMediaLauncher.launch(arrayOf("video/*", "audio/*", "application/ogg"))
                                            },
                                            shape = RoundedCornerShape(12.dp),
                                            colors = ButtonDefaults.buttonColors(
                                                containerColor = NbBrown,
                                                contentColor = NbWhite
                                            ),
                                            modifier = Modifier.fillMaxWidth().height(54.dp)
                                        ) {
                                            Icon(
                                                painter = painterResource(R.drawable.ic_play),
                                                contentDescription = null,
                                                modifier = Modifier.size(20.dp)
                                            )
                                            Spacer(Modifier.width(10.dp))
                                            Text("Play", fontWeight = FontWeight.Bold, fontSize = 16.sp)
                                        }
                                    }
                                }
                            }
                        }

                        // 4. SETTINGS: Recently Used, Permissions, Access Control, Device Name & Updates
                        3 -> {
                            val recentItems = remember(recentTick) { manager.getRecentOptions() }
                            var nameDraft by remember { mutableStateOf(manager.getDeviceName()) }
                            val defaultPol = remember(recentTick) { manager.getDefaultAccessPolicy() }

                            Column(
                                verticalArrangement = Arrangement.spacedBy(12.dp),
                                modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState())
                            ) {
                                if (recentItems.isNotEmpty()) {
                                    Surface(
                                        shape = RoundedCornerShape(14.dp),
                                        color = NbWhite,
                                        border = BorderStroke(1.dp, NbBorder),
                                        modifier = Modifier.fillMaxWidth()
                                    ) {
                                        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Text("Recently Used", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                                            Row(
                                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                                modifier = Modifier.fillMaxWidth()
                                            ) {
                                                for (item in recentItems.take(3)) {
                                                    Surface(
                                                        onClick = {
                                                            when (item) {
                                                                "Default File Access" -> accessDialogTarget = null to "Default Access for New Hosts"
                                                                "Grant All Permissions" -> {
                                                                    requestAllRuntimePermissions()
                                                                    showInitialPermDialog = true
                                                                }
                                                                "Check for Updates" -> runManualUpdateCheck()
                                                                else -> Toast.makeText(ctx, item, Toast.LENGTH_SHORT).show()
                                                            }
                                                        },
                                                        shape = RoundedCornerShape(999.dp),
                                                        color = NbBrownSoft,
                                                        border = BorderStroke(1.dp, NbBorder)
                                                    ) {
                                                        Text(
                                                            item,
                                                            fontSize = 11.5.sp,
                                                            fontWeight = FontWeight.SemiBold,
                                                            color = NbBrown,
                                                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                                                            maxLines = 1,
                                                            overflow = TextOverflow.Ellipsis
                                                        )
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                        Text("Android Setup & Permissions", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                                        Text(
                                            "Files: ${if (hasPerm) "Allowed" else "Needed"} · Battery: ${if (batteryOk) "Unrestricted" else "Optimized"} · Notifications: ${if (notifOk) "Allowed" else "Ask"} · Camera: ${if (cameraOk) "Allowed" else "Ask"}",
                                            fontSize = 12.sp,
                                            color = NbMuted
                                        )
                                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                            Button(
                                                onClick = {
                                                    manager.recordRecentOption("Grant All Permissions")
                                                    recentTick++
                                                    requestAllRuntimePermissions()
                                                    showInitialPermDialog = true
                                                },
                                                shape = RoundedCornerShape(9.dp),
                                                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                                modifier = Modifier.weight(1f)
                                            ) { Text("Grant All") }
                                            OutlinedButton(
                                                onClick = { openAppBatteryDetails(ctx) },
                                                shape = RoundedCornerShape(9.dp),
                                                border = BorderStroke(1.dp, NbBorder),
                                                modifier = Modifier.weight(1f)
                                            ) { Text("App Battery", color = NbInk) }
                                        }
                                    }
                                }

                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                        Text("File Access Control", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                                        Text(
                                            "Default access for computers: ${defaultPol.summaryText()}",
                                            fontSize = 12.5.sp,
                                            color = NbMuted
                                        )
                                        Button(
                                            onClick = { accessDialogTarget = null to "Default Access for Computers" },
                                            shape = RoundedCornerShape(9.dp),
                                            colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                                            modifier = Modifier.fillMaxWidth()
                                        ) { Text("Default Shared Folders & Files ▾") }
                                    }
                                }

                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                        Text("Phone Display Name", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                                        OutlinedTextField(
                                            value = nameDraft,
                                            onValueChange = { nameDraft = it },
                                            singleLine = true,
                                            shape = RoundedCornerShape(9.dp),
                                            modifier = Modifier.fillMaxWidth()
                                        )
                                        Button(
                                            onClick = {
                                                manager.setDeviceName(nameDraft)
                                                recentTick++
                                                Toast.makeText(ctx, "Saved phone name", Toast.LENGTH_SHORT).show()
                                            },
                                            shape = RoundedCornerShape(9.dp),
                                            colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                            modifier = Modifier.fillMaxWidth()
                                        ) { Text("Save Name") }
                                    }
                                }

                                // App Updates card
                                Surface(
                                    shape = RoundedCornerShape(14.dp),
                                    color = NbWhite,
                                    border = BorderStroke(1.dp, NbBorder),
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                                        val latestVer = updateState.latestVersion?.takeIf { it.isNotBlank() }
                                        Text("App Updates · v${updateState.currentVersion}", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                                        updateState.errorMessage?.takeIf { it.isNotBlank() }?.let {
                                            Text(it, fontSize = 12.sp, color = NbDanger)
                                        } ?: updateState.statusMessage?.takeIf { it.isNotBlank() }?.let {
                                            Text(it, fontSize = 12.sp, color = NbMuted)
                                        }
                                        if (updateState.updateAvailable && !updateState.downloading) {
                                            Button(
                                                onClick = {
                                                    if (updateState.readyApkPath != null) manager.installDownloadedApk(ctx)
                                                    else scope.launch { manager.downloadAndInstallUpdate(ctx) }
                                                },
                                                shape = RoundedCornerShape(10.dp),
                                                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                                                modifier = Modifier.fillMaxWidth()
                                            ) { Text(if (updateState.readyApkPath != null) "Install APK" else "Update to v${latestVer ?: ""}") }
                                        }
                                        Button(
                                            onClick = {
                                                manager.recordRecentOption("Check for Updates")
                                                recentTick++
                                                runManualUpdateCheck()
                                            },
                                            enabled = !updateState.checking && !updateState.downloading,
                                            shape = RoundedCornerShape(10.dp),
                                            colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                                            modifier = Modifier.fillMaxWidth()
                                        ) { Text(if (updateState.checking) "Checking…" else "Check for Updates") }
                                    }
                                }
                                Spacer(Modifier.height(6.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AccessControlDropdownDialog(
    title: String,
    initialPolicy: AccessPolicy,
    loadChildren: (String) -> List<Triple<String, String, Boolean>>,
    onDismiss: () -> Unit,
    onSave: (AccessPolicy) -> Unit
) {
    var draft by remember { mutableStateOf(initialPolicy) }
    var expanded by remember { mutableStateOf(setOf<String>()) }
    val rootEntries = remember { loadChildren("") }
    val allRootIds = remember(rootEntries) { rootEntries.map { it.second } }
    val childrenCache = remember { mutableStateMapOf<String, List<Triple<String, String, Boolean>>>() }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = NbIvory,
        titleContentColor = NbInk,
        textContentColor = NbInk,
        title = { Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Button(
                        onClick = { draft = draft.copy(readonly = true) },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = if (draft.readonly) NbBrown else NbLinen,
                            contentColor = if (draft.readonly) NbWhite else NbInk
                        ),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        modifier = Modifier.weight(1f)
                    ) { Text("View Only", fontSize = 12.sp) }
                    Button(
                        onClick = { draft = draft.copy(readonly = false) },
                        colors = ButtonDefaults.buttonColors(
                            containerColor = if (!draft.readonly) NbBrown else NbLinen,
                            contentColor = if (!draft.readonly) NbWhite else NbInk
                        ),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
                        modifier = Modifier.weight(1f)
                    ) { Text("Full Access", fontSize = 12.sp) }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { draft = AccessPolicy(null, null, emptyList(), draft.readonly) },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp)
                    ) { Text("Allow All", fontSize = 12.sp, color = NbInk) }
                    OutlinedButton(
                        onClick = { draft = AccessPolicy(emptyList(), emptyList(), emptyList(), draft.readonly) },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp)
                    ) { Text("Block All", fontSize = 12.sp, color = NbDanger) }
                }
                val flatRows = mutableListOf<Triple<Triple<String, String, Boolean>, Int, Boolean>>()
                fun addKids(parent: String, depth: Int) {
                    val kids = childrenCache[parent] ?: return
                    for (k in kids) {
                        flatRows.add(Triple(k, depth, false))
                        if (k.third && k.second in expanded) addKids(k.second, depth + 1)
                    }
                }
                for (r in rootEntries) {
                    flatRows.add(Triple(r, 0, true))
                    if (r.third && r.second in expanded) addKids(r.second, 1)
                }
                Column(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(max = 300.dp)
                        .clip(RoundedCornerShape(10.dp))
                        .background(NbWhite)
                        .verticalScroll(rememberScrollState())
                        .padding(6.dp),
                    verticalArrangement = Arrangement.spacedBy(2.dp)
                ) {
                    for ((entry, depth, isRoot) in flatRows) {
                        val (name, vp, isDir) = entry
                        val allowed = draft.isPathAllowed(vp)
                        val partial = isDir && allowed && draft.hasDeniedDescendant(vp)
                        val mark = when {
                            partial -> "◐"
                            allowed -> "☑"
                            else -> "☐"
                        }
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier
                                .fillMaxWidth()
                                .padding(start = (depth * 14).dp, top = 3.dp, bottom = 3.dp)
                        ) {
                            if (isDir) {
                                Text(
                                    if (vp in expanded) "▾" else "▸",
                                    fontSize = 14.sp,
                                    color = NbMuted,
                                    modifier = Modifier
                                        .width(22.dp)
                                        .clickable {
                                            if (vp in expanded) expanded = expanded - vp
                                            else {
                                                if (vp !in childrenCache) childrenCache[vp] = loadChildren(vp)
                                                expanded = expanded + vp
                                            }
                                        }
                                )
                            } else {
                                Spacer(Modifier.width(22.dp))
                            }
                            Text(
                                "$mark  $name",
                                fontSize = 13.sp,
                                fontWeight = if (isRoot) FontWeight.SemiBold else FontWeight.Normal,
                                color = if (allowed) NbInk else NbMuted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier
                                    .weight(1f)
                                    .clickable { draft = draft.toggle(vp, isRoot, allRootIds) }
                            )
                        }
                    }
                }
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel", color = NbMuted) }
        },
        confirmButton = {
            Button(
                onClick = { onSave(draft) },
                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite)
            ) { Text("Save") }
        }
    )
}
