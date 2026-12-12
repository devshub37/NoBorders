package com.noborders.app.ui

import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.media.MediaPlayer
import android.net.Uri
import android.webkit.MimeTypeMap
import android.widget.MediaController
import android.widget.Toast
import android.widget.VideoView
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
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
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import androidx.core.content.FileProvider
import com.noborders.app.R
import com.noborders.app.network.HybridConnectionManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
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
    val kind: MediaKind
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

    var streamUrl by remember(item.vpath) { mutableStateOf<String?>(null) }
    var preparing by remember(item.vpath) { mutableStateOf(true) }
    var playerError by remember(item.vpath) { mutableStateOf("") }
    var videoViewRef by remember { mutableStateOf<VideoView?>(null) }

    var cachingJob by remember { mutableStateOf<Job?>(null) }
    var isCachingForExternal by remember { mutableStateOf(false) }
    var cacheProgress by remember { mutableFloatStateOf(0f) }

    LaunchedEffect(item.vpath) {
        preparing = true
        playerError = ""
        streamUrl = manager.getStreamingMediaUrl(item.vpath, item.name, item.size, mime)
    }

    DisposableEffect(Unit) {
        onDispose {
            cachingJob?.cancel()
            try {
                videoViewRef?.stopPlayback()
            } catch (_: Exception) {}
        }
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
                            if (item.kind == MediaKind.AUDIO) "Streaming Audio" else "Streaming Video",
                            color = DarkBrownLight,
                            fontSize = 11.5.sp
                        )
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

                // Video / Audio Stage
                Box(
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                    contentAlignment = Alignment.Center
                ) {
                    if (streamUrl != null && playerError.isEmpty()) {
                        AndroidView(
                            factory = { context ->
                                VideoView(context).apply {
                                    val ctrl = MediaController(context)
                                    ctrl.setAnchorView(this)
                                    setMediaController(ctrl)
                                    setOnPreparedListener { mp: MediaPlayer ->
                                        mp.isLooping = false
                                        preparing = false
                                        start()
                                    }
                                    setOnErrorListener { _, what, extra ->
                                        preparing = false
                                        playerError = "Built-in player could not decode this video ($what/$extra). Play it in your phone's official player or VLC below."
                                        true
                                    }
                                    setVideoURI(Uri.parse(streamUrl))
                                    videoViewRef = this
                                }
                            },
                            modifier = if (item.kind == MediaKind.AUDIO) {
                                Modifier.fillMaxWidth().height(120.dp)
                            } else {
                                Modifier.fillMaxSize()
                            }
                        )
                    }

                    if (item.kind == MediaKind.AUDIO && playerError.isEmpty()) {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                            modifier = Modifier.padding(24.dp)
                        ) {
                            Box(
                                modifier = Modifier
                                    .size(72.dp)
                                    .clip(CircleShape)
                                    .background(DarkBrown),
                                contentAlignment = Alignment.Center
                            ) {
                                Icon(
                                    painter = painterResource(R.drawable.ic_play),
                                    contentDescription = null,
                                    tint = Color.White,
                                    modifier = Modifier.size(34.dp)
                                )
                            }
                            Text(item.name, color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 15.sp)
                        }
                    }

                    if (preparing && playerError.isEmpty()) {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(10.dp)
                        ) {
                            CircularProgressIndicator(color = DarkBrownLight)
                            Text("Buffering from device…", color = DarkMuted, fontSize = 12.sp)
                        }
                    }

                    if (playerError.isNotEmpty()) {
                        Column(
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(12.dp),
                            modifier = Modifier.padding(24.dp)
                        ) {
                            Text(playerError, color = DarkMuted, fontSize = 13.5.sp)
                        }
                    }
                }

                // External Official Player Bar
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
                                            try {
                                                videoViewRef?.pause()
                                            } catch (_: Exception) {}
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
                                        try {
                                            videoViewRef?.pause()
                                        } catch (_: Exception) {}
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
