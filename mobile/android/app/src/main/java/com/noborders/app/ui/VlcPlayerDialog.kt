package com.noborders.app.ui

import android.app.Activity
import android.content.Context
import android.content.ContextWrapper
import android.content.pm.ActivityInfo
import android.net.Uri
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import android.view.WindowManager
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.compose.ui.window.DialogWindowProvider
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.noborders.app.R
import kotlinx.coroutines.delay
import org.videolan.libvlc.LibVLC
import org.videolan.libvlc.Media
import org.videolan.libvlc.MediaPlayer
import org.videolan.libvlc.util.VLCVideoLayout
import java.util.Locale

private val PlayerCanvas = Color(0xFF110F0D)
private val PlayerCard = Color(0xFF1E1A16)
private val PlayerBorder = Color(0xFF332A22)
private val PlayerAccent = Color(0xFF7D4E2D)
private val PlayerAccentLight = Color(0xFFC69A72)
private val PlayerMuted = Color(0xFFB3A698)

private val audioExtensions = setOf(
    "mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "amr", "3ga", "wma", "mid", "midi"
)

data class PickedMediaItem(
    val uri: Uri,
    val name: String,
    val size: Long,
    val mime: String,
    val isAudio: Boolean
)

fun resolvePickedMedia(ctx: Context, uri: Uri): PickedMediaItem {
    var name = uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() } ?: "Media"
    var size = -1L
    runCatching {
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE), null, null, null)?.use { c ->
            if (c.moveToFirst()) {
                val nIdx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (nIdx >= 0 && !c.isNull(nIdx)) {
                    c.getString(nIdx)?.takeIf { it.isNotBlank() }?.let { name = it }
                }
                val sIdx = c.getColumnIndex(OpenableColumns.SIZE)
                if (sIdx >= 0 && !c.isNull(sIdx)) {
                    size = c.getLong(sIdx)
                }
            }
        }
    }
    val mime = runCatching { ctx.contentResolver.getType(uri) }.getOrNull().orEmpty().lowercase(Locale.ROOT)
    val ext = name.substringAfterLast('.', "").lowercase(Locale.ROOT)
    val isAudio = mime.startsWith("audio/") || mime == "application/ogg" || (!mime.startsWith("video/") && ext in audioExtensions)
    return PickedMediaItem(
        uri = uri,
        name = name,
        size = size.coerceAtLeast(0L),
        mime = mime,
        isAudio = isAudio
    )
}

private fun formatDurationMs(ms: Long): String {
    if (ms <= 0L) return "0:00"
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

private tailrec fun Context.findHostActivity(): Activity? = when (this) {
    is Activity -> this
    is ContextWrapper -> baseContext.findHostActivity()
    else -> null
}

/**
 * Minimal in-app player powered by LibVLC (org.videolan.android:libvlc-all).
 * Keeps only essential playback controls: play/pause, seek bar, -10s/+10s, mute, and fullscreen (video).
 */
@Composable
fun VlcPlayerDialog(
    item: PickedMediaItem,
    onDismiss: () -> Unit
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current

    var isPlaying by remember(item.uri) { mutableStateOf(false) }
    var isEnded by remember(item.uri) { mutableStateOf(false) }
    var isBuffering by remember(item.uri) { mutableStateOf(true) }
    var isMuted by remember(item.uri) { mutableStateOf(false) }
    var positionMs by remember(item.uri) { mutableLongStateOf(0L) }
    var durationMs by remember(item.uri) { mutableLongStateOf(0L) }
    var isScrubbing by remember(item.uri) { mutableStateOf(false) }
    var scrubFraction by remember(item.uri) { mutableFloatStateOf(0f) }
    var errorMsg by remember(item.uri) { mutableStateOf("") }
    var retryTick by remember(item.uri) { mutableIntStateOf(0) }

    var controlsVisible by remember(item.uri) { mutableStateOf(true) }
    var interactionTick by remember { mutableIntStateOf(0) }
    var isFullscreen by remember(item.uri) { mutableStateOf(false) }
    var seekBurstText by remember { mutableStateOf<String?>(null) }
    var seekBurstSeq by remember { mutableIntStateOf(0) }

    val libVlc = remember(item.uri, retryTick) {
        val options = arrayListOf(
            "--avcodec-hw=any",
            "--file-caching=1000",
            "--network-caching=1500"
        )
        LibVLC(ctx.applicationContext, options)
    }

    val mediaPlayer = remember(libVlc) {
        MediaPlayer(libVlc)
    }

    var activePfd by remember(libVlc) { mutableStateOf<ParcelFileDescriptor?>(null) }
    var activeMedia by remember(libVlc) { mutableStateOf<Media?>(null) }
    var videoLayoutRef by remember { mutableStateOf<VLCVideoLayout?>(null) }
    var viewsAttached by remember(libVlc) { mutableStateOf(false) }

    LaunchedEffect(libVlc, mediaPlayer, videoLayoutRef, item.isAudio) {
        if (!item.isAudio && videoLayoutRef == null) return@LaunchedEffect
        if (activeMedia != null) return@LaunchedEffect
        errorMsg = ""
        isEnded = false
        isBuffering = true
        try {
            val pfd = ctx.contentResolver.openFileDescriptor(item.uri, "r")
                ?: throw IllegalStateException("Could not open selected media")
            activePfd = pfd
            val media = Media(libVlc, pfd.fileDescriptor).apply {
                setHWDecoderEnabled(true, false)
                addOption(":file-caching=1000")
                addOption(":network-caching=1500")
            }
            activeMedia = media
            mediaPlayer.media = media
            mediaPlayer.volume = if (isMuted) 0 else 100
            mediaPlayer.play()
        } catch (e: Exception) {
            isBuffering = false
            controlsVisible = true
            errorMsg = e.message ?: "Unable to play this file"
        }
    }

    // Attach VLC video output cleanly whenever both layout and player are ready
    DisposableEffect(mediaPlayer, videoLayoutRef, item.isAudio) {
        val layout = videoLayoutRef
        if (!item.isAudio && layout != null) {
            runCatching {
                mediaPlayer.attachViews(layout, null, false, false)
                viewsAttached = true
            }
        }
        onDispose {
            if (viewsAttached) {
                runCatching { mediaPlayer.detachViews() }
                viewsAttached = false
            }
        }
    }

    DisposableEffect(mediaPlayer) {
        val listener = MediaPlayer.EventListener { event ->
            when (event.type) {
                MediaPlayer.Event.Opening -> {
                    isBuffering = true
                    isEnded = false
                }
                MediaPlayer.Event.Buffering -> {
                    isBuffering = event.buffering < 100f
                }
                MediaPlayer.Event.Playing -> {
                    isPlaying = true
                    isEnded = false
                    isBuffering = false
                    val len = mediaPlayer.length
                    if (len > 0L) durationMs = len
                }
                MediaPlayer.Event.Paused -> {
                    isPlaying = false
                }
                MediaPlayer.Event.Stopped -> {
                    isPlaying = false
                }
                MediaPlayer.Event.TimeChanged -> {
                    if (!isScrubbing) {
                        positionMs = event.timeChanged.coerceAtLeast(0L)
                    }
                    val len = mediaPlayer.length
                    if (len > 0L) durationMs = len
                }
                MediaPlayer.Event.LengthChanged -> {
                    if (event.lengthChanged > 0L) {
                        durationMs = event.lengthChanged
                    }
                }
                MediaPlayer.Event.EndReached -> {
                    isPlaying = false
                    isEnded = true
                    isBuffering = false
                    controlsVisible = true
                    if (durationMs > 0L) positionMs = durationMs
                }
                MediaPlayer.Event.EncounteredError -> {
                    isPlaying = false
                    isBuffering = false
                    controlsVisible = true
                    errorMsg = "Could not decode this media file."
                }
            }
        }
        mediaPlayer.setEventListener(listener)
        onDispose {
            mediaPlayer.setEventListener(null)
            if (viewsAttached) {
                runCatching { mediaPlayer.detachViews() }
                viewsAttached = false
            }
            runCatching { mediaPlayer.stop() }
            runCatching { activeMedia?.release() }
            activeMedia = null
            runCatching { mediaPlayer.release() }
            runCatching { libVlc.release() }
            runCatching { activePfd?.close() }
            activePfd = null
        }
    }

    // Pause video when leaving app; allow voice recordings / audio to finish playing naturally
    DisposableEffect(lifecycleOwner, mediaPlayer, item.isAudio) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_STOP && !item.isAudio && mediaPlayer.isPlaying) {
                runCatching { mediaPlayer.pause() }
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
        }
    }

    LaunchedEffect(controlsVisible, isPlaying, isScrubbing, errorMsg, interactionTick, item.isAudio) {
        if (!item.isAudio && controlsVisible && isPlaying && !isScrubbing && errorMsg.isEmpty()) {
            delay(3500L)
            controlsVisible = false
        }
    }

    LaunchedEffect(seekBurstSeq) {
        if (seekBurstSeq > 0) {
            delay(700L)
            seekBurstText = null
        }
    }

    val seekBy: (Long, String) -> Unit = { deltaMs, label ->
        val target = (positionMs + deltaMs).coerceAtLeast(0L)
            .let { if (durationMs > 0L) it.coerceAtMost(durationMs) else it }
        runCatching { mediaPlayer.time = target }
        positionMs = target
        seekBurstText = label
        seekBurstSeq++
        interactionTick++
    }

    val togglePlayPause: () -> Unit = {
        interactionTick++
        if (isEnded) {
            runCatching {
                mediaPlayer.stop()
                mediaPlayer.play()
            }
            isEnded = false
        } else if (mediaPlayer.isPlaying) {
            runCatching { mediaPlayer.pause() }
        } else {
            runCatching { mediaPlayer.play() }
        }
    }

    val toggleMute: () -> Unit = {
        val next = !isMuted
        isMuted = next
        runCatching { mediaPlayer.volume = if (next) 0 else 100 }
        interactionTick++
    }

    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false, decorFitsSystemWindows = false)
    ) {
        val view = LocalView.current
        val activity = remember(ctx) { ctx.findHostActivity() }
        val initialOrientation = remember(activity) {
            activity?.requestedOrientation ?: ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
        }

        DisposableEffect(view, isPlaying, item.isAudio) {
            val keepAwake = !item.isAudio && isPlaying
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

        Surface(color = PlayerCanvas, modifier = Modifier.fillMaxSize()) {
            Box(
                modifier = Modifier
                    .fillMaxSize()
                    .then(if (isFullscreen) Modifier else Modifier.systemBarsPadding())
            ) {
                if (item.isAudio) {
                    // Clean minimal audio / voice recording stage
                    Column(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(horizontal = 24.dp),
                        horizontalAlignment = Alignment.CenterHorizontally,
                        verticalArrangement = Arrangement.Center
                    ) {
                        Surface(
                            shape = RoundedCornerShape(24.dp),
                            color = PlayerCard,
                            border = BorderStroke(1.dp, PlayerBorder),
                            modifier = Modifier.size(112.dp)
                        ) {
                            Box(contentAlignment = Alignment.Center) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_music_note),
                                    contentDescription = null,
                                    tint = PlayerAccentLight,
                                    modifier = Modifier.size(48.dp)
                                )
                            }
                        }
                        Spacer(Modifier.height(20.dp))
                        Text(
                            text = item.name,
                            color = Color.White,
                            fontSize = 18.sp,
                            fontWeight = FontWeight.SemiBold,
                            maxLines = 2,
                            overflow = TextOverflow.Ellipsis
                        )
                        Spacer(Modifier.height(6.dp))
                        Text(
                            text = if (isBuffering && errorMsg.isEmpty()) "Loading…"
                            else if (isEnded) "Finished"
                            else if (isPlaying) "Playing"
                            else "Paused",
                            color = PlayerMuted,
                            fontSize = 13.sp
                        )
                    }
                } else {
                    // LibVLC video surface
                    AndroidView(
                        factory = { viewCtx ->
                            VLCVideoLayout(viewCtx).also { layout ->
                                videoLayoutRef = layout
                            }
                        },
                        update = { layout ->
                            videoLayoutRef = layout
                        },
                        modifier = Modifier
                            .fillMaxSize()
                            .pointerInput(item.uri) {
                                detectTapGestures(
                                    onTap = {
                                        controlsVisible = !controlsVisible
                                        if (controlsVisible) interactionTick++
                                    },
                                    onDoubleTap = { offset ->
                                        val w = size.width.toFloat().coerceAtLeast(1f)
                                        when {
                                            offset.x < w * 0.35f -> seekBy(-10_000L, "-10s")
                                            offset.x > w * 0.65f -> seekBy(10_000L, "+10s")
                                            else -> togglePlayPause()
                                        }
                                    }
                                )
                            }
                    )

                    if (isBuffering && errorMsg.isEmpty()) {
                        CircularProgressIndicator(
                            color = PlayerAccentLight,
                            modifier = Modifier.align(Alignment.Center)
                        )
                    }

                    AnimatedVisibility(
                        visible = seekBurstText != null,
                        enter = fadeIn(tween(100)),
                        exit = fadeOut(tween(220)),
                        modifier = Modifier
                            .align(
                                when (seekBurstText) {
                                    "-10s" -> Alignment.CenterStart
                                    "+10s" -> Alignment.CenterEnd
                                    else -> Alignment.Center
                                }
                            )
                            .padding(horizontal = 36.dp)
                    ) {
                        Surface(
                            shape = CircleShape,
                            color = Color(0xCC110F0D),
                            border = BorderStroke(1.dp, PlayerAccentLight.copy(alpha = 0.55f))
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
                }

                // Error overlay
                if (errorMsg.isNotEmpty()) {
                    Surface(
                        shape = RoundedCornerShape(14.dp),
                        color = PlayerCard,
                        border = BorderStroke(1.dp, PlayerBorder),
                        modifier = Modifier
                            .align(Alignment.Center)
                            .padding(horizontal = 24.dp)
                    ) {
                        Column(
                            modifier = Modifier.padding(20.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(12.dp)
                        ) {
                            Text(
                                text = errorMsg,
                                color = Color.White,
                                fontSize = 14.sp
                            )
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                Button(
                                    onClick = { retryTick++ },
                                    colors = ButtonDefaults.buttonColors(
                                        containerColor = PlayerAccent,
                                        contentColor = Color.White
                                    ),
                                    shape = RoundedCornerShape(9.dp)
                                ) { Text("Retry") }
                                OutlinedButton(
                                    onClick = onDismiss,
                                    border = BorderStroke(1.dp, PlayerBorder),
                                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Color.White),
                                    shape = RoundedCornerShape(9.dp)
                                ) { Text("Close") }
                            }
                        }
                    }
                }

                // Minimal top bar
                AnimatedVisibility(
                    visible = controlsVisible || item.isAudio,
                    enter = fadeIn(tween(150)),
                    exit = fadeOut(tween(200)),
                    modifier = Modifier.align(Alignment.TopCenter)
                ) {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(
                                Brush.verticalGradient(
                                    listOf(Color(0xCC110F0D), Color.Transparent)
                                )
                            )
                            .padding(horizontal = 14.dp, vertical = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(10.dp)
                    ) {
                        Column(modifier = Modifier.weight(1f)) {
                            Text(
                                text = item.name,
                                color = Color.White,
                                fontWeight = FontWeight.SemiBold,
                                fontSize = 15.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                            Text(
                                text = if (item.isAudio) "Audio · VLC" else "Video · VLC",
                                color = PlayerAccentLight,
                                fontSize = 11.5.sp
                            )
                        }
                        if (!item.isAudio) {
                            IconButton(
                                onClick = {
                                    isFullscreen = !isFullscreen
                                    controlsVisible = true
                                    interactionTick++
                                }
                            ) {
                                Icon(
                                    painter = painterResource(
                                        if (isFullscreen) R.drawable.ic_fullscreen_exit else R.drawable.ic_fullscreen
                                    ),
                                    contentDescription = if (isFullscreen) "Exit fullscreen" else "Fullscreen",
                                    tint = Color.White,
                                    modifier = Modifier.size(22.dp)
                                )
                            }
                        }
                        TextButton(
                            onClick = onDismiss,
                            colors = ButtonDefaults.textButtonColors(contentColor = PlayerMuted)
                        ) { Text("Close", fontSize = 13.sp, fontWeight = FontWeight.Medium) }
                    }
                }

                // Minimal bottom transport bar
                AnimatedVisibility(
                    visible = (controlsVisible || item.isAudio) && errorMsg.isEmpty(),
                    enter = fadeIn(tween(150)),
                    exit = fadeOut(tween(200)),
                    modifier = Modifier.align(Alignment.BottomCenter)
                ) {
                    val displayedPos = if (isScrubbing && durationMs > 0L) {
                        (scrubFraction * durationMs).toLong()
                    } else {
                        positionMs
                    }
                    val sliderVal = if (isScrubbing) {
                        scrubFraction
                    } else if (durationMs > 0L) {
                        (positionMs.toFloat() / durationMs.toFloat()).coerceIn(0f, 1f)
                    } else {
                        0f
                    }

                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(
                                Brush.verticalGradient(
                                    listOf(Color.Transparent, Color(0xDD110F0D))
                                )
                            )
                            .padding(horizontal = 16.dp, vertical = 14.dp),
                        verticalArrangement = Arrangement.spacedBy(4.dp)
                    ) {
                        Slider(
                            value = sliderVal,
                            enabled = durationMs > 0L,
                            onValueChange = { frac ->
                                isScrubbing = true
                                scrubFraction = frac
                                interactionTick++
                            },
                            onValueChangeFinished = {
                                if (durationMs > 0L) {
                                    val target = (scrubFraction * durationMs).toLong().coerceIn(0L, durationMs)
                                    runCatching { mediaPlayer.time = target }
                                    positionMs = target
                                }
                                isScrubbing = false
                                interactionTick++
                            },
                            colors = SliderDefaults.colors(
                                thumbColor = PlayerAccentLight,
                                activeTrackColor = PlayerAccent,
                                inactiveTrackColor = PlayerBorder
                            ),
                            modifier = Modifier.fillMaxWidth()
                        )
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween
                        ) {
                            Text(formatDurationMs(displayedPos), color = PlayerMuted, fontSize = 11.5.sp)
                            Text(formatDurationMs(durationMs), color = PlayerMuted, fontSize = 11.5.sp)
                        }
                        Spacer(Modifier.height(6.dp))
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceEvenly
                        ) {
                            IconButton(onClick = { seekBy(-10_000L, "-10s") }) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_replay_10),
                                    contentDescription = "Back 10 seconds",
                                    tint = Color.White,
                                    modifier = Modifier.size(26.dp)
                                )
                            }
                            Box(
                                modifier = Modifier
                                    .size(56.dp)
                                    .clip(CircleShape)
                                    .background(PlayerAccent)
                                    .pointerInput(isPlaying, isEnded) {
                                        detectTapGestures(onTap = { togglePlayPause() })
                                    },
                                contentAlignment = Alignment.Center
                            ) {
                                Icon(
                                    painter = painterResource(
                                        if (isPlaying && !isEnded) R.drawable.ic_pause else R.drawable.ic_play
                                    ),
                                    contentDescription = if (isPlaying && !isEnded) "Pause" else "Play",
                                    tint = Color.White,
                                    modifier = Modifier.size(26.dp)
                                )
                            }
                            IconButton(onClick = { seekBy(10_000L, "+10s") }) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_forward_10),
                                    contentDescription = "Forward 10 seconds",
                                    tint = Color.White,
                                    modifier = Modifier.size(26.dp)
                                )
                            }
                            IconButton(onClick = toggleMute) {
                                Icon(
                                    painter = painterResource(
                                        if (isMuted) R.drawable.ic_volume_off else R.drawable.ic_volume_up
                                    ),
                                    contentDescription = if (isMuted) "Unmute" else "Mute",
                                    tint = if (isMuted) PlayerAccentLight else Color.White,
                                    modifier = Modifier.size(24.dp)
                                )
                            }
                        }
                    }
                }
            }
        }
    }
}
