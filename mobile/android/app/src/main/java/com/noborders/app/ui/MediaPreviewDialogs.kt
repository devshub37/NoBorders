package com.noborders.app.ui

import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.content.pm.ActivityInfo
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.view.WindowManager
import android.webkit.MimeTypeMap
import android.widget.Toast
import androidx.annotation.OptIn
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.detectTransformGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.content.FileProvider
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.DefaultRenderersFactory
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.ProgressiveMediaSource
import androidx.media3.exoplayer.upstream.DefaultAllocator
import androidx.media3.exoplayer.upstream.DefaultLoadErrorHandlingPolicy
import androidx.media3.extractor.DefaultExtractorsFactory
import androidx.media3.extractor.mp3.Mp3Extractor
import androidx.media3.ui.compose.ContentFrame
import androidx.media3.ui.compose.SURFACE_TYPE_SURFACE_VIEW
import androidx.media3.ui.compose.state.rememberMuteButtonState
import androidx.media3.ui.compose.state.rememberPlayPauseButtonState
import androidx.media3.ui.compose.state.rememberPlaybackSpeedState
import androidx.media3.ui.compose.state.rememberProgressStateWithTickCount
import androidx.media3.ui.compose.state.rememberProgressStateWithTickInterval
import com.noborders.app.R
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.network.NoBordersMediaDataSource
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.Locale

private val DarkCanvas = Color(0xFF110F0D)
private val DarkCard = Color(0xFF1E1A16)
private val DarkBorder = Color(0xFF332A22)
private val DarkBrown = Color(0xFF7D4E2D)
private val DarkBrownLight = Color(0xFFC69A72)
private val DarkMuted = Color(0xFFB3A698)

enum class MediaKind { IMAGE, VIDEO, AUDIO, OTHER }

data class PreviewMediaItem(
    val vpath: String,
    val name: String,
    val size: Long,
    val mime: String,
    val ext: String,
    val kind: MediaKind,
    val mtime: Double = 0.0
)

private val imageExts = setOf(".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tiff")
private val videoExts = setOf(".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".3gp", ".flv", ".ts")
private val audioExts = setOf(".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus")

fun classifyMedia(name: String, mime: String, extRaw: String): MediaKind {
    val ext = extRaw.ifBlank {
        val dot = name.lastIndexOf('.')
        if (dot >= 0) name.substring(dot).lowercase(Locale.ROOT) else ""
    }.lowercase(Locale.ROOT)
    val m = mime.lowercase(Locale.ROOT)
    return when {
        m.startsWith("image/") || ext in imageExts -> MediaKind.IMAGE
        m.startsWith("video/") || ext in videoExts -> MediaKind.VIDEO
        m.startsWith("audio/") || ext in audioExts -> MediaKind.AUDIO
        else -> MediaKind.OTHER
    }
}

fun resolveMimeForViewer(item: PreviewMediaItem): String {
    if (item.mime.isNotBlank() && item.mime != "application/octet-stream") {
        return item.mime
    }
    val extClean = item.ext.removePrefix(".").ifBlank {
        item.name.substringAfterLast('.', "").lowercase(Locale.ROOT)
    }
    if (extClean.isNotBlank()) {
        MimeTypeMap.getSingleton().getMimeTypeFromExtension(extClean)?.let { return it }
    }
    return when (item.kind) {
        MediaKind.IMAGE -> "image/*"
        MediaKind.VIDEO -> "video/*"
        MediaKind.AUDIO -> "audio/*"
        MediaKind.OTHER -> "*/*"
    }
}

fun openCachedFileInOfficialApp(ctx: Context, file: File, mime: String) {
    try {
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", file)
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(uri, mime)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        try {
            ctx.startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            val fallback = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, "*/*")
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            ctx.startActivity(Intent.createChooser(fallback, "Open with"))
        }
    } catch (e: Exception) {
        Toast.makeText(ctx, "No viewer app found: ${e.message}", Toast.LENGTH_LONG).show()
    }
}

fun openStreamInExternalPlayer(ctx: Context, streamUrl: String, mime: String) {
    try {
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(Uri.parse(streamUrl), mime)
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        ctx.startActivity(Intent.createChooser(intent, "Stream in external player"))
    } catch (e: Exception) {
        Toast.makeText(ctx, "No external streaming player found", Toast.LENGTH_LONG).show()
    }
}

private tailrec fun Context.findActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findActivity()
    else -> null
}

private fun formatMediaDuration(ms: Long): String {
    if (ms <= 0L || ms == C.TIME_UNSET) return "0:00"
    val totalSec = ms / 1000L
    val s = totalSec % 60L
    val m = (totalSec / 60L) % 60L
    val h = totalSec / 3600L
    return if (h > 0L) {
        String.format(Locale.US, "%d:%02d:%02d", h, m, s)
    } else {
        String.format(Locale.US, "%d:%02d", m, s)
    }
}

private fun formatCompactSize(bytes: Long): String {
    if (bytes <= 0L) return ""
    val kb = bytes / 1024.0
    val mb = kb / 1024.0
    val gb = mb / 1024.0
    return when {
        gb >= 1.0 -> String.format(Locale.US, "%.2f GB", gb)
        mb >= 1.0 -> String.format(Locale.US, "%.1f MB", mb)
        kb >= 1.0 -> String.format(Locale.US, "%.0f KB", kb)
        else -> "$bytes B"
    }
}

private suspend fun decodeSafeBitmap(file: File): Bitmap? = withContext(Dispatchers.IO) {
    val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeFile(file.absolutePath, opts)
    val maxDim = maxOf(opts.outWidth, opts.outHeight)
    var sample = 1
    while (maxDim / sample > 2560) {
        sample *= 2
    }
    val decodeOpts = BitmapFactory.Options().apply { inSampleSize = sample }
    BitmapFactory.decodeFile(file.absolutePath, decodeOpts)
}

@Composable
fun PhotoPreviewDialog(
    item: PreviewMediaItem,
    manager: HybridConnectionManager,
    onSave: () -> Unit,
    onDismiss: () -> Unit
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var cachedFile by remember(item.vpath) { mutableStateOf<File?>(null) }
    var bitmap by remember(item.vpath) { mutableStateOf<Bitmap?>(null) }
    var loading by remember(item.vpath) { mutableStateOf(true) }
    var progress by remember(item.vpath) { mutableFloatStateOf(0f) }
    var errMsg by remember(item.vpath) { mutableStateOf("") }

    var scale by remember(item.vpath) { mutableFloatStateOf(1f) }
    var offsetX by remember(item.vpath) { mutableFloatStateOf(0f) }
    var offsetY by remember(item.vpath) { mutableFloatStateOf(0f) }

    LaunchedEffect(item.vpath) {
        loading = true
        errMsg = ""
        val res = manager.cacheMacFileForPreview(item.vpath, item.name, item.size) { got, tot ->
            if (tot > 0) progress = (got.toFloat() / tot.toFloat()).coerceIn(0f, 1f)
        }
        res.onSuccess { file ->
            cachedFile = file
            val decoded = decodeSafeBitmap(file) ?: manager.fetchThumbnailBitmap(item.vpath, maxSize = 1600)
            if (decoded != null) {
                bitmap = decoded
            } else {
                errMsg = "Image format preview not supported natively — open in Photos / Gallery below."
            }
        }.onFailure {
            errMsg = it.message ?: "Failed to load image"
        }
        loading = false
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)
    ) {
        Surface(color = DarkCanvas, modifier = Modifier.fillMaxSize()) {
            Column(modifier = Modifier.fillMaxSize().systemBarsPadding()) {
                // Header
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(DarkCard)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            item.name,
                            color = Color.White,
                            fontWeight = FontWeight.Bold,
                            fontSize = 15.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                        Text(
                            if (scale > 1.05f) "Pinch or double-tap to reset (${String.format(Locale.US, "%.1fx", scale)})" else "Photo Preview",
                            color = DarkBrownLight,
                            fontSize = 11.5.sp
                        )
                    }
                    if (cachedFile != null) {
                        Button(
                            onClick = {
                                openCachedFileInOfficialApp(ctx, cachedFile!!, resolveMimeForViewer(item))
                            },
                            shape = RoundedCornerShape(8.dp),
                            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                            colors = ButtonDefaults.buttonColors(containerColor = DarkBrown, contentColor = Color.White)
                        ) { Text("Gallery", fontSize = 12.sp) }
                    }
                    OutlinedButton(
                        onClick = onSave,
                        shape = RoundedCornerShape(8.dp),
                        border = BorderStroke(1.dp, DarkBorder),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White)
                    ) { Text("Save", fontSize = 12.sp) }
                    TextButton(
                        onClick = onDismiss,
                        colors = ButtonDefaults.textButtonColors(contentColor = DarkMuted)
                    ) { Text("Close", fontSize = 12.sp) }
                }

                // Image Canvas
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .pointerInput(item.vpath) {
                            detectTapGestures(
                                onDoubleTap = {
                                    if (scale > 1.2f) {
                                        scale = 1f
                                        offsetX = 0f
                                        offsetY = 0f
                                    } else {
                                        scale = 2.5f
                                    }
                                }
                            )
                        }
                        .pointerInput(item.vpath) {
                            detectTransformGestures { _, pan, zoom, _ ->
                                val nextScale = (scale * zoom).coerceIn(1f, 5f)
                                scale = nextScale
                                if (nextScale <= 1.02f) {
                                    offsetX = 0f
                                    offsetY = 0f
                                } else {
                                    offsetX += pan.x
                                    offsetY += pan.y
                                }
                            }
                        },
                    contentAlignment = Alignment.Center
                ) {
                    if (loading) {
                        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            CircularProgressIndicator(color = DarkBrownLight)
                            if (progress > 0f) {
                                Text("${(progress * 100).toInt()}%", color = DarkMuted, fontSize = 12.sp)
                            }
                        }
                    } else if (bitmap != null) {
                        Image(
                            bitmap = bitmap!!.asImageBitmap(),
                            contentDescription = item.name,
                            contentScale = ContentScale.Fit,
                            modifier = Modifier
                                .fillMaxSize()
                                .graphicsLayer(
                                    scaleX = scale,
                                    scaleY = scale,
                                    translationX = offsetX,
                                    translationY = offsetY
                                )
                        )
                    } else {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(12.dp),
                            modifier = Modifier.padding(24.dp)
                        ) {
                            Text(errMsg.ifBlank { "Unable to display photo" }, color = DarkMuted, fontSize = 13.5.sp)
                            Button(
                                onClick = {
                                    scope.launch {
                                        val file = cachedFile ?: manager.cacheMacFileForPreview(item.vpath, item.name, item.size).getOrNull()
                                        if (file != null) {
                                            openCachedFileInOfficialApp(ctx, file, resolveMimeForViewer(item))
                                        }
                                    }
                                },
                                colors = ButtonDefaults.buttonColors(containerColor = DarkBrown, contentColor = Color.White)
                            ) { Text("Open in Official Viewer") }
                        }
                    }
                }
            }
        }
    }
}

@OptIn(UnstableApi::class)
@Composable
fun VideoAndAudioPreviewDialog(
    item: PreviewMediaItem,
    manager: HybridConnectionManager,
    onSave: () -> Unit,
    onDismiss: () -> Unit
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val mime = remember(item) { resolveMimeForViewer(item) }

    val streamSession = remember(item.vpath, item.size, item.mtime) {
        manager.acquireMediaStreamSession(item.vpath, item.name, item.size, item.mtime, mime)
    }
    val transportBadge by streamSession.transportBadge.collectAsState()

    val exoPlayer = remember(item.vpath, item.size, item.mtime) {
        val renderersFactory = DefaultRenderersFactory(ctx)
            .forceEnableMediaCodecAsynchronousQueueing()
            .setEnableDecoderFallback(true)

        val extractorsFactory = DefaultExtractorsFactory()
            .setConstantBitrateSeekingEnabled(true)
            .setMp3ExtractorFlags(Mp3Extractor.FLAG_ENABLE_INDEX_SEEKING)

        val loadControl = DefaultLoadControl.Builder()
            .setAllocator(DefaultAllocator(true, C.DEFAULT_BUFFER_SEGMENT_SIZE))
            .setBufferDurationsMs(
                /* minBufferMs = */ 15_000,
                /* maxBufferMs = */ 60_000,
                /* bufferForPlaybackMs = */ 750,
                /* bufferForPlaybackAfterRebufferMs = */ 1_500
            )
            .setTargetBufferBytes(48 * 1024 * 1024)
            .setPrioritizeTimeOverSizeThresholds(false)
            .setBackBuffer(/* backBufferDurationMs = */ 15_000, /* retainBackBufferFromKeyframe = */ true)
            .build()

        val dataSourceFactory = NoBordersMediaDataSource.Factory(streamSession)
        val mediaSourceFactory = ProgressiveMediaSource.Factory(dataSourceFactory, extractorsFactory)
            .setLoadErrorHandlingPolicy(DefaultLoadErrorHandlingPolicy(6))

        val audioAttrs = AudioAttributes.Builder()
            .setUsage(C.USAGE_MEDIA)
            .setContentType(
                if (item.kind == MediaKind.AUDIO) C.AUDIO_CONTENT_TYPE_MUSIC else C.AUDIO_CONTENT_TYPE_MOVIE
            )
            .build()

        ExoPlayer.Builder(ctx, renderersFactory)
            .setMediaSourceFactory(mediaSourceFactory)
            .setLoadControl(loadControl)
            .setSeekBackIncrementMs(10_000L)
            .setSeekForwardIncrementMs(10_000L)
            .setWakeMode(C.WAKE_MODE_NETWORK)
            .setHandleAudioBecomingNoisy(true)
            .setVideoScalingMode(C.VIDEO_SCALING_MODE_SCALE_TO_FIT)
            .setVideoChangeFrameRateStrategy(C.VIDEO_CHANGE_FRAME_RATE_STRATEGY_ONLY_IF_SEAMLESS)
            .build()
            .apply {
                setAudioAttributes(audioAttrs, /* handleAudioFocus = */ true)
                val syntheticUri = Uri.Builder()
                    .scheme("noborders")
                    .authority("media")
                    .appendPath(item.name.ifBlank { "media.bin" })
                    .appendQueryParameter("path", item.vpath)
                    .build()
                setMediaItem(MediaItem.fromUri(syntheticUri))
                playWhenReady = true
            }
    }

    LaunchedEffect(exoPlayer) {
        exoPlayer.prepare()
    }

    var streamUrl by remember(item.vpath, item.size, item.mtime) { mutableStateOf<String?>(null) }
    var playbackState by remember(exoPlayer) { mutableIntStateOf(exoPlayer.playbackState) }
    var isPlaying by remember(exoPlayer) { mutableStateOf(exoPlayer.isPlaying) }
    var repeatOne by remember(exoPlayer) { mutableStateOf(false) }
    var videoResolution by remember(exoPlayer) { mutableStateOf("") }
    var playerError by remember(item.vpath, item.size, item.mtime) { mutableStateOf("") }
    var firstFrameRendered by remember(item.vpath, item.size, item.mtime) { mutableStateOf(false) }

    var controlsVisible by remember(item.vpath) { mutableStateOf(true) }
    var interactionTick by remember { mutableIntStateOf(0) }
    var isFullscreen by remember(item.vpath) { mutableStateOf(false) }
    var fillCrop by remember(item.vpath) { mutableStateOf(false) }
    var seekBurstText by remember { mutableStateOf<String?>(null) }
    var seekBurstSeq by remember { mutableIntStateOf(0) }

    var isScrubbing by remember { mutableStateOf(false) }
    var scrubFraction by remember { mutableFloatStateOf(0f) }

    var cachingJob by remember { mutableStateOf<Job?>(null) }
    var isCachingForExternal by remember { mutableStateOf(false) }
    var cacheProgress by remember { mutableFloatStateOf(0f) }

    LaunchedEffect(item.vpath, item.size, item.mtime) {
        streamUrl = manager.getStreamingMediaUrl(item.vpath, item.name, item.size, mime, item.mtime)
    }

    DisposableEffect(exoPlayer) {
        val listener = object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                playbackState = state
                if (state == Player.STATE_ENDED) {
                    controlsVisible = true
                }
            }

            override fun onIsPlayingChanged(playing: Boolean) {
                isPlaying = playing
            }

            override fun onRepeatModeChanged(repeatMode: Int) {
                repeatOne = repeatMode == Player.REPEAT_MODE_ONE
            }

            override fun onVideoSizeChanged(videoSize: VideoSize) {
                if (videoSize.width > 0 && videoSize.height > 0) {
                    videoResolution = "${videoSize.width}×${videoSize.height}"
                }
            }

            override fun onRenderedFirstFrame() {
                firstFrameRendered = true
            }

            override fun onPlayerError(error: PlaybackException) {
                controlsVisible = true
                val detail = error.errorCodeName
                playerError = "Built-in player could not play this stream ($detail). Tap Retry or open in VLC / Official Player below."
            }
        }
        exoPlayer.addListener(listener)
        playbackState = exoPlayer.playbackState
        isPlaying = exoPlayer.isPlaying
        onDispose {
            exoPlayer.removeListener(listener)
        }
    }

    DisposableEffect(item.vpath, item.size, item.mtime) {
        onDispose {
            cachingJob?.cancel()
            runCatching { exoPlayer.stop() }
            runCatching { exoPlayer.release() }
            manager.releaseMediaStreamSession(streamSession)
        }
    }

    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner, exoPlayer, item.kind) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP && item.kind == MediaKind.VIDEO && exoPlayer.isPlaying) {
                exoPlayer.pause()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    LaunchedEffect(controlsVisible, isPlaying, isScrubbing, playerError, interactionTick, item.kind) {
        if (item.kind == MediaKind.VIDEO && controlsVisible && isPlaying && !isScrubbing && playerError.isEmpty()) {
            delay(3600L)
            controlsVisible = false
        }
    }

    LaunchedEffect(seekBurstSeq) {
        if (seekBurstSeq > 0) {
            delay(750L)
            seekBurstText = null
        }
    }

    val playPauseState = rememberPlayPauseButtonState(exoPlayer)
    val muteState = rememberMuteButtonState(exoPlayer)
    val speedState = rememberPlaybackSpeedState(exoPlayer)
    val progressIntervalState = rememberProgressStateWithTickInterval(exoPlayer, tickIntervalMs = 500L)
    var barWidthPx by remember { mutableIntStateOf(400) }
    val progressTickState = rememberProgressStateWithTickCount(exoPlayer, totalTickCount = maxOf(100, barWidthPx))

    val speedOptions = remember { listOf(0.5f, 0.75f, 1.0f, 1.25f, 1.5f, 2.0f) }

    val triggerSeekBy: (Long, String) -> Unit = { deltaMs, label ->
        val dur = exoPlayer.duration.takeIf { it > 0L && it != C.TIME_UNSET }
        val rawNext = (exoPlayer.currentPosition + deltaMs).coerceAtLeast(0L)
        val target = if (dur != null) rawNext.coerceAtMost(dur) else rawNext
        exoPlayer.seekTo(target)
        seekBurstText = label
        seekBurstSeq++
        interactionTick++
    }

    val triggerPlayOrReplay: () -> Unit = {
        interactionTick++
        if (playbackState == Player.STATE_ENDED) {
            exoPlayer.seekTo(0L)
            exoPlayer.playWhenReady = true
            exoPlayer.play()
        } else {
            playPauseState.onClick()
        }
    }

    val retryPlayback: () -> Unit = {
        playerError = ""
        interactionTick++
        val pos = exoPlayer.currentPosition.coerceAtLeast(0L)
        exoPlayer.seekTo(pos)
        exoPlayer.playWhenReady = true
        exoPlayer.prepare()
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)
    ) {
        val view = LocalView.current
        val activity = remember(ctx) { ctx.findActivity() }
        val initialOrientation = remember(activity) {
            activity?.requestedOrientation ?: ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        }

        DisposableEffect(view, isPlaying, playbackState, item.kind) {
            val keepAwake = item.kind == MediaKind.VIDEO && (isPlaying || playbackState == Player.STATE_BUFFERING)
            view.keepScreenOn = keepAwake
            val dlgWin = (view.parent as? DialogWindowProvider)?.window
            if (keepAwake) {
                dlgWin?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            } else {
                dlgWin?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
            onDispose {
                view.keepScreenOn = false
                dlgWin?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
        }

        DisposableEffect(isFullscreen, view, activity) {
            val dlgWin = (view.parent as? DialogWindowProvider)?.window
            val controller = dlgWin?.let { WindowCompat.getInsetsController(it, view) }
            if (isFullscreen) {
                controller?.systemBarsBehavior =
                    WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                controller?.hide(WindowInsetsCompat.Type.systemBars())
                activity?.requestedOrientation = ActivityInfo.SCREEN_ORIENTATION_SENSOR_LANDSCAPE
            } else {
                controller?.show(WindowInsetsCompat.Type.systemBars())
                activity?.requestedOrientation = initialOrientation
            }
            onDispose {
                controller?.show(WindowInsetsCompat.Type.systemBars())
                activity?.requestedOrientation = initialOrientation
            }
        }

        Surface(color = DarkCanvas, modifier = Modifier.fillMaxSize()) {
            val stageModifier = if (isFullscreen) {
                Modifier.fillMaxSize()
            } else {
                Modifier.fillMaxSize().systemBarsPadding()
            }

            Column(modifier = stageModifier) {
                // Header (hidden in fullscreen when controls are hidden)
                if (!isFullscreen) {
                    PlayerTopHeader(
                        title = item.name,
                        subtitle = buildString {
                            append(if (item.kind == MediaKind.AUDIO) "Audio" else "Video")
                            append(" · ")
                            append(transportBadge)
                            if (videoResolution.isNotEmpty() && item.kind == MediaKind.VIDEO) {
                                append(" · ")
                                append(videoResolution)
                            } else {
                                val sz = formatCompactSize(item.size)
                                if (sz.isNotEmpty()) {
                                    append(" · ")
                                    append(sz)
                                }
                            }
                        },
                        isVideo = item.kind == MediaKind.VIDEO,
                        fillCrop = fillCrop,
                        isFullscreen = isFullscreen,
                        onToggleAspect = {
                            fillCrop = !fillCrop
                            interactionTick++
                        },
                        onToggleFullscreen = {
                            isFullscreen = !isFullscreen
                            controlsVisible = true
                            interactionTick++
                        },
                        onSave = onSave,
                        onDismiss = onDismiss
                    )
                }

                // Main Media Stage
                Box(
                    modifier = Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .background(DarkCanvas),
                    contentAlignment = Alignment.Center
                ) {
                    if (item.kind == MediaKind.VIDEO) {
                        ContentFrame(
                            player = exoPlayer,
                            modifier = Modifier
                                .fillMaxSize()
                                .pointerInput(item.vpath) {
                                    detectTapGestures(
                                        onTap = {
                                            controlsVisible = !controlsVisible
                                            if (controlsVisible) interactionTick++
                                        },
                                        onDoubleTap = { offset ->
                                            val w = size.width.toFloat().coerceAtLeast(1f)
                                            when {
                                                offset.x < w * 0.35f -> triggerSeekBy(-10_000L, "-10s")
                                                offset.x > w * 0.65f -> triggerSeekBy(10_000L, "+10s")
                                                else -> triggerPlayOrReplay()
                                            }
                                        }
                                    )
                                },
                            surfaceType = SURFACE_TYPE_SURFACE_VIEW,
                            contentScale = if (fillCrop) ContentScale.Crop else ContentScale.Fit,
                            keepContentOnReset = false,
                            shutter = {
                                Box(modifier = Modifier.fillMaxSize().background(DarkCanvas))
                            }
                        )

                        // Double-tap seek visual pill
                        androidx.compose.animation.AnimatedVisibility(
                            visible = seekBurstText != null,
                            enter = fadeIn(tween(120)),
                            exit = fadeOut(tween(240)),
                            modifier = Modifier.align(
                                when (seekBurstText) {
                                    "-10s" -> Alignment.CenterStart
                                    "+10s" -> Alignment.CenterEnd
                                    else -> Alignment.Center
                                }
                            ).padding(horizontal = 36.dp)
                        ) {
                            Surface(
                                shape = CircleShape,
                                color = Color(0xCC110F0D),
                                border = BorderStroke(1.dp, DarkBrownLight.copy(alpha = 0.55f))
                            ) {
                                Text(
                                    text = seekBurstText.orEmpty(),
                                    color = Color.White,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 15.sp,
                                    modifier = Modifier.padding(horizontal = 18.dp, vertical = 10.dp)
                                )
                            }
                        }

                        // Compact buffering indicator (never hides video frames once first frame renders)
                        if (playbackState == Player.STATE_BUFFERING && playerError.isEmpty()) {
                            if (!firstFrameRendered) {
                                Column(
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    verticalArrangement = Arrangement.spacedBy(10.dp)
                                ) {
                                    CircularProgressIndicator(color = DarkBrownLight)
                                    Text(
                                        "Buffering via $transportBadge…",
                                        color = DarkMuted,
                                        fontSize = 12.sp
                                    )
                                }
                            } else {
                                Surface(
                                    shape = RoundedCornerShape(999.dp),
                                    color = Color(0xBB110F0D),
                                    border = BorderStroke(1.dp, DarkBorder),
                                    modifier = Modifier.align(Alignment.TopCenter).padding(top = 14.dp)
                                ) {
                                    Row(
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                                        modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)
                                    ) {
                                        CircularProgressIndicator(
                                            color = DarkBrownLight,
                                            strokeWidth = 2.dp,
                                            modifier = Modifier.size(14.dp)
                                        )
                                        Text("Buffering…", color = Color.White, fontSize = 11.5.sp)
                                    }
                                }
                            }
                        }

                        // Fullscreen floating top header & video controls overlay
                        androidx.compose.animation.AnimatedVisibility(
                            visible = (controlsVisible || !isPlaying || playbackState == Player.STATE_ENDED) && playerError.isEmpty(),
                            enter = fadeIn(tween(180)),
                            exit = fadeOut(tween(220)),
                            modifier = Modifier.fillMaxSize()
                        ) {
                            Box(modifier = Modifier.fillMaxSize()) {
                                if (isFullscreen) {
                                    Box(
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .align(Alignment.TopCenter)
                                            .background(
                                                Brush.verticalGradient(
                                                    listOf(Color(0xCC110F0D), Color.Transparent)
                                                )
                                            )
                                            .windowInsetsPadding(
                                                WindowInsets.displayCutout.only(
                                                    WindowInsetsSides.Top + WindowInsetsSides.Horizontal
                                                )
                                            )
                                    ) {
                                        PlayerTopHeader(
                                            title = item.name,
                                            subtitle = if (videoResolution.isNotEmpty()) "$transportBadge · $videoResolution" else transportBadge,
                                            isVideo = true,
                                            fillCrop = fillCrop,
                                            isFullscreen = true,
                                            transparentBg = true,
                                            onToggleAspect = {
                                                fillCrop = !fillCrop
                                                interactionTick++
                                            },
                                            onToggleFullscreen = {
                                                isFullscreen = false
                                                controlsVisible = true
                                                interactionTick++
                                            },
                                            onSave = onSave,
                                            onDismiss = onDismiss
                                        )
                                    }
                                }

                                // Center play/pause & +/-10s cluster
                                Row(
                                    modifier = Modifier.align(Alignment.Center),
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(28.dp)
                                ) {
                                    PlayerCircleButton(
                                        iconRes = R.drawable.ic_replay_10,
                                        contentDescription = "Back 10 seconds",
                                        sizeDp = 48,
                                        iconSizeDp = 24,
                                        bgColor = Color(0xAA110F0D),
                                        onClick = { triggerSeekBy(-10_000L, "-10s") }
                                    )
                                    PlayerMainPlayButton(
                                        isBuffering = playbackState == Player.STATE_BUFFERING,
                                        isEnded = playbackState == Player.STATE_ENDED,
                                        showPlay = playPauseState.showPlay,
                                        enabled = playPauseState.isEnabled || playbackState == Player.STATE_ENDED,
                                        onClick = triggerPlayOrReplay
                                    )
                                    PlayerCircleButton(
                                        iconRes = R.drawable.ic_forward_10,
                                        contentDescription = "Forward 10 seconds",
                                        sizeDp = 48,
                                        iconSizeDp = 24,
                                        bgColor = Color(0xAA110F0D),
                                        onClick = { triggerSeekBy(10_000L, "+10s") }
                                    )
                                }

                                // Bottom scrub & speed bar overlay
                                val bottomBarModifier = if (isFullscreen) {
                                    Modifier
                                        .align(Alignment.BottomCenter)
                                        .fillMaxWidth()
                                        .background(
                                            Brush.verticalGradient(
                                                listOf(Color.Transparent, Color(0xD9110F0D))
                                            )
                                        )
                                        .windowInsetsPadding(
                                            WindowInsets.displayCutout
                                                .union(WindowInsets.systemGestures)
                                                .only(WindowInsetsSides.Bottom + WindowInsetsSides.Horizontal)
                                        )
                                } else {
                                    Modifier
                                        .align(Alignment.BottomCenter)
                                        .fillMaxWidth()
                                        .background(
                                            Brush.verticalGradient(
                                                listOf(Color.Transparent, Color(0xD9110F0D))
                                            )
                                        )
                                }

                                PlayerBottomControls(
                                    modifier = bottomBarModifier,
                                    exoPlayer = exoPlayer,
                                    currentPosMs = progressIntervalState.currentPositionMs,
                                    durationMs = progressIntervalState.durationMs,
                                    playedProgress = progressTickState.currentPositionProgress,
                                    bufferedProgress = progressTickState.bufferedPositionProgress,
                                    isScrubbing = isScrubbing,
                                    scrubFraction = scrubFraction,
                                    isMuted = muteState.showMuted,
                                    repeatOne = repeatOne,
                                    speed = speedState.playbackSpeed,
                                    onScrubBarWidthChanged = { w -> barWidthPx = w },
                                    onScrubStart = { frac ->
                                        isScrubbing = true
                                        scrubFraction = frac
                                        exoPlayer.isScrubbingModeEnabled = true
                                        interactionTick++
                                    },
                                    onScrubChange = { frac ->
                                        scrubFraction = frac
                                        interactionTick++
                                    },
                                    onScrubCommit = { frac ->
                                        val dur = progressIntervalState.durationMs
                                        if (dur > 0L && dur != C.TIME_UNSET) {
                                            exoPlayer.seekTo((frac * dur.toFloat()).toLong().coerceIn(0L, dur))
                                        }
                                        exoPlayer.isScrubbingModeEnabled = false
                                        isScrubbing = false
                                        interactionTick++
                                    },
                                    onToggleMute = {
                                        muteState.onClick()
                                        interactionTick++
                                    },
                                    onCycleSpeed = {
                                        val cur = speedState.playbackSpeed
                                        val idx = speedOptions.indexOfFirst { kotlin.math.abs(it - cur) < 0.05f }
                                        val next = speedOptions[(idx + 1) % speedOptions.size]
                                        speedState.updatePlaybackSpeed(next)
                                        interactionTick++
                                    },
                                    onToggleRepeat = {
                                        exoPlayer.repeatMode = if (repeatOne) Player.REPEAT_MODE_OFF else Player.REPEAT_MODE_ONE
                                        interactionTick++
                                    }
                                )
                            }
                        }
                    } else {
                        // Dedicated Rich Audio Player Stage
                        val pulseTransition = rememberInfiniteTransition(label = "audioPulse")
                        val pulseScale by pulseTransition.animateFloat(
                            initialValue = 0.96f,
                            targetValue = 1.06f,
                            animationSpec = infiniteRepeatable(
                                animation = tween(1100, easing = FastOutSlowInEasing),
                                repeatMode = RepeatMode.Reverse
                            ),
                            label = "pulseScale"
                        )
                        Column(
                            modifier = Modifier
                                .fillMaxSize()
                                .padding(horizontal = 20.dp, vertical = 16.dp),
                            verticalArrangement = Arrangement.SpaceBetween,
                            horizontalAlignment = Alignment.CenterHorizontally
                        ) {
                            Spacer(Modifier.height(8.dp))
                            Column(
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.spacedBy(16.dp),
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                Box(
                                    modifier = Modifier
                                        .size(116.dp)
                                        .scale(if (isPlaying) pulseScale else 1f)
                                        .clip(CircleShape)
                                        .background(
                                            Brush.radialGradient(
                                                listOf(DarkBrown, DarkCard)
                                            )
                                        ),
                                    contentAlignment = Alignment.Center
                                ) {
                                    if (playbackState == Player.STATE_BUFFERING) {
                                        CircularProgressIndicator(
                                            color = DarkBrownLight,
                                            strokeWidth = 3.dp,
                                            modifier = Modifier.size(46.dp)
                                        )
                                    } else {
                                        Icon(
                                            painter = painterResource(R.drawable.ic_music_note),
                                            contentDescription = null,
                                            tint = DarkBrownLight,
                                            modifier = Modifier.size(50.dp)
                                        )
                                    }
                                }

                                Column(
                                    horizontalAlignment = Alignment.CenterHorizontally,
                                    verticalArrangement = Arrangement.spacedBy(4.dp)
                                ) {
                                    Text(
                                        item.name,
                                        color = Color.White,
                                        fontWeight = FontWeight.Bold,
                                        fontSize = 17.sp,
                                        maxLines = 2,
                                        overflow = TextOverflow.Ellipsis
                                    )
                                    val extTag = item.ext.removePrefix(".").uppercase(Locale.ROOT).ifBlank { "AUDIO" }
                                    Text(
                                        if (playbackState == Player.STATE_BUFFERING) {
                                            "Buffering via $transportBadge…"
                                        } else {
                                            "$extTag · $transportBadge"
                                        },
                                        color = DarkBrownLight,
                                        fontSize = 12.sp
                                    )
                                }

                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.spacedBy(24.dp),
                                    modifier = Modifier.padding(top = 8.dp)
                                ) {
                                    PlayerCircleButton(
                                        iconRes = R.drawable.ic_replay_10,
                                        contentDescription = "Back 10 seconds",
                                        sizeDp = 46,
                                        iconSizeDp = 22,
                                        bgColor = DarkCard,
                                        onClick = { triggerSeekBy(-10_000L, "-10s") }
                                    )
                                    PlayerMainPlayButton(
                                        isBuffering = playbackState == Player.STATE_BUFFERING,
                                        isEnded = playbackState == Player.STATE_ENDED,
                                        showPlay = playPauseState.showPlay,
                                        enabled = playPauseState.isEnabled || playbackState == Player.STATE_ENDED,
                                        onClick = triggerPlayOrReplay
                                    )
                                    PlayerCircleButton(
                                        iconRes = R.drawable.ic_forward_10,
                                        contentDescription = "Forward 10 seconds",
                                        sizeDp = 46,
                                        iconSizeDp = 22,
                                        bgColor = DarkCard,
                                        onClick = { triggerSeekBy(10_000L, "+10s") }
                                    )
                                }
                            }

                            PlayerBottomControls(
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(14.dp))
                                    .background(DarkCard),
                                exoPlayer = exoPlayer,
                                currentPosMs = progressIntervalState.currentPositionMs,
                                durationMs = progressIntervalState.durationMs,
                                playedProgress = progressTickState.currentPositionProgress,
                                bufferedProgress = progressTickState.bufferedPositionProgress,
                                isScrubbing = isScrubbing,
                                scrubFraction = scrubFraction,
                                isMuted = muteState.showMuted,
                                repeatOne = repeatOne,
                                speed = speedState.playbackSpeed,
                                onScrubBarWidthChanged = { w -> barWidthPx = w },
                                onScrubStart = { frac ->
                                    isScrubbing = true
                                    scrubFraction = frac
                                    exoPlayer.isScrubbingModeEnabled = true
                                },
                                onScrubChange = { frac ->
                                    scrubFraction = frac
                                },
                                onScrubCommit = { frac ->
                                    val dur = progressIntervalState.durationMs
                                    if (dur > 0L && dur != C.TIME_UNSET) {
                                        exoPlayer.seekTo((frac * dur.toFloat()).toLong().coerceIn(0L, dur))
                                    }
                                    exoPlayer.isScrubbingModeEnabled = false
                                    isScrubbing = false
                                },
                                onToggleMute = { muteState.onClick() },
                                onCycleSpeed = {
                                    val cur = speedState.playbackSpeed
                                    val idx = speedOptions.indexOfFirst { kotlin.math.abs(it - cur) < 0.05f }
                                    val next = speedOptions[(idx + 1) % speedOptions.size]
                                    speedState.updatePlaybackSpeed(next)
                                },
                                onToggleRepeat = {
                                    exoPlayer.repeatMode = if (repeatOne) Player.REPEAT_MODE_OFF else Player.REPEAT_MODE_ONE
                                }
                            )
                        }
                    }

                    // Error Overlay with 1-tap Retry
                    if (playerError.isNotEmpty()) {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(14.dp),
                            modifier = Modifier
                                .padding(24.dp)
                                .clip(RoundedCornerShape(14.dp))
                                .background(DarkCard.copy(alpha = 0.94f))
                                .padding(20.dp)
                        ) {
                            Text(playerError, color = DarkMuted, fontSize = 13.5.sp)
                            Button(
                                onClick = retryPlayback,
                                shape = RoundedCornerShape(9.dp),
                                colors = ButtonDefaults.buttonColors(containerColor = DarkBrown, contentColor = Color.White)
                            ) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_refresh),
                                    contentDescription = null,
                                    modifier = Modifier.size(16.dp)
                                )
                                Spacer(Modifier.width(6.dp))
                                Text("Retry Playback", fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                            }
                        }
                    }
                }

                // External Official Player Bar (hidden during fullscreen video for clean theater view)
                if (!isFullscreen) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(DarkCard)
                            .padding(horizontal = 14.dp, vertical = 12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        if (isCachingForExternal) {
                            LinearProgressIndicator(
                                progress = { cacheProgress },
                                color = DarkBrownLight,
                                trackColor = DarkBorder,
                                modifier = Modifier.fillMaxWidth()
                            )
                            Row(
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.SpaceBetween,
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                Text(
                                    "Preparing for official player… ${(cacheProgress * 100).toInt()}%",
                                    color = DarkMuted,
                                    fontSize = 12.sp
                                )
                                TextButton(onClick = {
                                    cachingJob?.cancel()
                                    isCachingForExternal = false
                                }) { Text("Cancel", color = Color.White, fontSize = 12.sp) }
                            }
                        } else {
                            Row(
                                horizontalArrangement = Arrangement.spacedBy(8.dp),
                                modifier = Modifier.fillMaxWidth()
                            ) {
                                Button(
                                    onClick = {
                                        isCachingForExternal = true
                                        cacheProgress = 0f
                                        cachingJob = scope.launch {
                                            val res = manager.cacheMacFileForPreview(item.vpath, item.name, item.size) { got, tot ->
                                                if (tot > 0) cacheProgress = (got.toFloat() / tot.toFloat()).coerceIn(0f, 1f)
                                            }
                                            isCachingForExternal = false
                                            res.onSuccess { file ->
                                                runCatching { exoPlayer.pause() }
                                                openCachedFileInOfficialApp(ctx, file, mime)
                                            }.onFailure { err ->
                                                if (err !is CancellationException) {
                                                    Toast.makeText(ctx, err.message ?: "Failed", Toast.LENGTH_LONG).show()
                                                }
                                            }
                                        }
                                    },
                                    shape = RoundedCornerShape(9.dp),
                                    colors = ButtonDefaults.buttonColors(containerColor = DarkBrown, contentColor = Color.White),
                                    modifier = Modifier.weight(1f)
                                ) { Text("Official Player / Photos", fontSize = 12.5.sp, maxLines = 1) }

                                if (streamUrl != null) {
                                    OutlinedButton(
                                        onClick = {
                                            runCatching { exoPlayer.pause() }
                                            openStreamInExternalPlayer(ctx, streamUrl!!, mime)
                                        },
                                        shape = RoundedCornerShape(9.dp),
                                        border = BorderStroke(1.dp, DarkBorder),
                                        colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White)
                                    ) { Text("Stream (VLC/MX)", fontSize = 12.sp, maxLines = 1) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun PlayerTopHeader(
    title: String,
    subtitle: String,
    isVideo: Boolean,
    fillCrop: Boolean,
    isFullscreen: Boolean,
    transparentBg: Boolean = false,
    onToggleAspect: () -> Unit,
    onToggleFullscreen: () -> Unit,
    onSave: () -> Unit,
    onDismiss: () -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .then(if (transparentBg) Modifier else Modifier.background(DarkCard))
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        Column(modifier = Modifier.weight(1f)) {
            Text(
                title,
                color = Color.White,
                fontWeight = FontWeight.Bold,
                fontSize = 14.5.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Text(
                subtitle,
                color = DarkBrownLight,
                fontSize = 11.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }
        if (isVideo) {
            IconButton(
                onClick = onToggleAspect,
                modifier = Modifier.size(34.dp)
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_aspect_fit),
                    contentDescription = if (fillCrop) "Fit screen" else "Fill screen",
                    tint = if (fillCrop) DarkBrownLight else Color.White,
                    modifier = Modifier.size(19.dp)
                )
            }
            IconButton(
                onClick = onToggleFullscreen,
                modifier = Modifier.size(34.dp)
            ) {
                Icon(
                    painter = painterResource(if (isFullscreen) R.drawable.ic_fullscreen_exit else R.drawable.ic_fullscreen),
                    contentDescription = if (isFullscreen) "Exit fullscreen" else "Fullscreen",
                    tint = Color.White,
                    modifier = Modifier.size(20.dp)
                )
            }
        }
        OutlinedButton(
            onClick = onSave,
            shape = RoundedCornerShape(8.dp),
            border = BorderStroke(1.dp, DarkBorder),
            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
            colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White)
        ) { Text("Save", fontSize = 12.sp) }
        TextButton(
            onClick = onDismiss,
            colors = ButtonDefaults.textButtonColors(contentColor = DarkMuted),
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 6.dp)
        ) { Text("Close", fontSize = 12.sp) }
    }
}

@Composable
private fun PlayerCircleButton(
    iconRes: Int,
    contentDescription: String,
    sizeDp: Int,
    iconSizeDp: Int,
    bgColor: Color,
    onClick: () -> Unit
) {
    Surface(
        shape = CircleShape,
        color = bgColor,
        border = BorderStroke(1.dp, DarkBorder.copy(alpha = 0.8f)),
        modifier = Modifier
            .size(sizeDp.dp)
            .clip(CircleShape)
            .clickable(onClick = onClick)
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(
                painter = painterResource(iconRes),
                contentDescription = contentDescription,
                tint = Color.White,
                modifier = Modifier.size(iconSizeDp.dp)
            )
        }
    }
}

@Composable
private fun PlayerMainPlayButton(
    isBuffering: Boolean,
    isEnded: Boolean,
    showPlay: Boolean,
    enabled: Boolean,
    onClick: () -> Unit
) {
    Surface(
        shape = CircleShape,
        color = DarkBrown.copy(alpha = 0.92f),
        border = BorderStroke(1.5.dp, DarkBrownLight.copy(alpha = 0.6f)),
        modifier = Modifier
            .size(64.dp)
            .clip(CircleShape)
            .clickable(enabled = enabled, onClick = onClick)
    ) {
        Box(contentAlignment = Alignment.Center) {
            if (isBuffering) {
                CircularProgressIndicator(
                    color = Color.White.copy(alpha = 0.45f),
                    strokeWidth = 2.5.dp,
                    modifier = Modifier.size(56.dp)
                )
            }
            val iconRes = when {
                isEnded -> R.drawable.ic_refresh
                showPlay -> R.drawable.ic_play
                else -> R.drawable.ic_pause
            }
            Icon(
                painter = painterResource(iconRes),
                contentDescription = if (showPlay) "Play" else "Pause",
                tint = Color.White,
                modifier = Modifier.size(30.dp)
            )
        }
    }
}

@Composable
private fun PlayerBottomControls(
    modifier: Modifier,
    exoPlayer: ExoPlayer,
    currentPosMs: Long,
    durationMs: Long,
    playedProgress: Float,
    bufferedProgress: Float,
    isScrubbing: Boolean,
    scrubFraction: Float,
    isMuted: Boolean,
    repeatOne: Boolean,
    speed: Float,
    onScrubBarWidthChanged: (Int) -> Unit,
    onScrubStart: (Float) -> Unit,
    onScrubChange: (Float) -> Unit,
    onScrubCommit: (Float) -> Unit,
    onToggleMute: () -> Unit,
    onCycleSpeed: () -> Unit,
    onToggleRepeat: () -> Unit
) {
    val hasValidDuration = durationMs > 0L && durationMs != C.TIME_UNSET
    val displayedFraction = if (isScrubbing) scrubFraction else playedProgress.coerceIn(0f, 1f)
    val displayedPosMs = if (isScrubbing && hasValidDuration) {
        (scrubFraction * durationMs.toFloat()).toLong()
    } else {
        currentPosMs.coerceAtLeast(0L)
    }

    val latestOnScrubStart by rememberUpdatedState(onScrubStart)
    val latestOnScrubChange by rememberUpdatedState(onScrubChange)
    val latestOnScrubCommit by rememberUpdatedState(onScrubCommit)
    var localDragFraction by remember { mutableFloatStateOf(0f) }

    Column(
        modifier = modifier.padding(horizontal = 14.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(6.dp)
    ) {
        // Seek Bar with Buffered + Played layers
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(28.dp)
                .onSizeChanged { sz ->
                    if (sz.width > 0) onScrubBarWidthChanged(sz.width)
                }
                .pointerInput(hasValidDuration) {
                    if (!hasValidDuration) return@pointerInput
                    detectTapGestures { offset ->
                        val w = size.width.toFloat().coerceAtLeast(1f)
                        val frac = (offset.x / w).coerceIn(0f, 1f)
                        latestOnScrubCommit(frac)
                    }
                }
                .pointerInput(hasValidDuration) {
                    if (!hasValidDuration) return@pointerInput
                    detectHorizontalDragGestures(
                        onDragStart = { offset ->
                            val w = size.width.toFloat().coerceAtLeast(1f)
                            val frac = (offset.x / w).coerceIn(0f, 1f)
                            localDragFraction = frac
                            latestOnScrubStart(frac)
                        },
                        onDragEnd = {
                            latestOnScrubCommit(localDragFraction)
                        },
                        onDragCancel = {
                            latestOnScrubCommit(localDragFraction)
                        },
                        onHorizontalDrag = { change, _ ->
                            change.consume()
                            val w = size.width.toFloat().coerceAtLeast(1f)
                            val frac = (change.position.x / w).coerceIn(0f, 1f)
                            localDragFraction = frac
                            latestOnScrubChange(frac)
                        }
                    )
                },
            contentAlignment = Alignment.Center
        ) {
            Canvas(modifier = Modifier.fillMaxWidth().height(20.dp)) {
                val trackHeight = 4.dp.toPx()
                val cy = size.height / 2f
                val top = cy - trackHeight / 2f
                val corner = CornerRadius(trackHeight / 2f, trackHeight / 2f)

                // Background track
                drawRoundRect(
                    color = Color.White.copy(alpha = 0.22f),
                    topLeft = Offset(0f, top),
                    size = Size(size.width, trackHeight),
                    cornerRadius = corner
                )
                // Buffered track
                val bufW = (size.width * bufferedProgress.coerceIn(0f, 1f))
                if (bufW > 0f) {
                    drawRoundRect(
                        color = DarkBrownLight.copy(alpha = 0.42f),
                        topLeft = Offset(0f, top),
                        size = Size(bufW, trackHeight),
                        cornerRadius = corner
                    )
                }
                // Played track
                val playW = (size.width * displayedFraction)
                if (playW > 0f) {
                    drawRoundRect(
                        color = DarkBrownLight,
                        topLeft = Offset(0f, top),
                        size = Size(playW, trackHeight),
                        cornerRadius = corner
                    )
                }
                // Thumb
                val thumbRadius = if (isScrubbing) 8.5.dp.toPx() else 6.5.dp.toPx()
                val thumbX = playW.coerceIn(thumbRadius, (size.width - thumbRadius).coerceAtLeast(thumbRadius))
                drawCircle(
                    color = Color.White,
                    radius = thumbRadius,
                    center = Offset(thumbX, cy)
                )
            }
        }

        // Time + Speed + Mute + Repeat row
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Text(
                text = if (hasValidDuration) {
                    "${formatMediaDuration(displayedPosMs)} / ${formatMediaDuration(durationMs)}"
                } else {
                    formatMediaDuration(displayedPosMs)
                },
                color = Color.White,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium
            )

            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                Surface(
                    shape = RoundedCornerShape(6.dp),
                    color = Color(0x88241F1A),
                    border = BorderStroke(1.dp, DarkBorder),
                    modifier = Modifier
                        .clip(RoundedCornerShape(6.dp))
                        .clickable(onClick = onCycleSpeed)
                ) {
                    val speedStr = if (speed == 1.0f || speed == 2.0f) {
                        "${speed.toInt()}x"
                    } else {
                        "${speed}x"
                    }
                    Text(
                        text = speedStr,
                        color = if (kotlin.math.abs(speed - 1.0f) > 0.05f) DarkBrownLight else Color.White,
                        fontSize = 11.5.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 4.dp)
                    )
                }

                IconButton(onClick = onToggleMute, modifier = Modifier.size(32.dp)) {
                    Icon(
                        painter = painterResource(if (isMuted) R.drawable.ic_volume_off else R.drawable.ic_volume_up),
                        contentDescription = if (isMuted) "Unmute" else "Mute",
                        tint = if (isMuted) DarkBrownLight else Color.White,
                        modifier = Modifier.size(18.dp)
                    )
                }

                IconButton(onClick = onToggleRepeat, modifier = Modifier.size(32.dp)) {
                    Icon(
                        painter = painterResource(R.drawable.ic_repeat),
                        contentDescription = if (repeatOne) "Loop on" else "Loop off",
                        tint = if (repeatOne) DarkBrownLight else Color.White.copy(alpha = 0.72f),
                        modifier = Modifier.size(18.dp)
                    )
                }
            }
        }
    }
}

@Composable
fun ExternalFileOpenDialog(
    item: PreviewMediaItem,
    manager: HybridConnectionManager,
    onSave: () -> Unit,
    onDismiss: () -> Unit
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val mime = remember(item) { resolveMimeForViewer(item) }
    var progress by remember(item.vpath) { mutableFloatStateOf(0f) }
    var status by remember(item.vpath) { mutableStateOf("Downloading from device to open…") }
    var failed by remember(item.vpath) { mutableStateOf(false) }

    LaunchedEffect(item.vpath) {
        failed = false
        val res = manager.cacheMacFileForPreview(item.vpath, item.name, item.size) { got, tot ->
            if (tot > 0) progress = (got.toFloat() / tot.toFloat()).coerceIn(0f, 1f)
        }
        res.onSuccess { file ->
            onDismiss()
            openCachedFileInOfficialApp(ctx, file, mime)
        }.onFailure { err ->
            if (err !is CancellationException) {
                failed = true
                status = err.message ?: "Failed to prepare file"
            }
        }
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = Color.White,
        title = {
            Text(item.name, maxLines = 1, overflow = TextOverflow.Ellipsis, fontWeight = FontWeight.Bold)
        },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(status, fontSize = 13.sp, color = Color(0xFF6F6256))
                if (!failed) {
                    LinearProgressIndicator(
                        progress = { progress },
                        color = DarkBrown,
                        modifier = Modifier.fillMaxWidth()
                    )
                    Text("${(progress * 100).toInt()}%", fontSize = 12.sp, color = Color(0xFF14110E))
                }
            }
        },
        confirmButton = {
            if (failed) {
                Button(
                    onClick = {
                        scope.launch {
                            onSave()
                            onDismiss()
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = DarkBrown, contentColor = Color.White)
                ) { Text("Save to Downloads") }
            }
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel") }
        }
    )
}
