package com.noborders.app.ui.player

import android.app.PictureInPictureParams
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import android.provider.Settings
import android.util.Rational
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import com.noborders.app.network.HybridConnectionManager
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.videolan.libvlc.LibVLC
import org.videolan.libvlc.Media
import org.videolan.libvlc.MediaPlayer
import org.videolan.libvlc.interfaces.IMedia
import org.videolan.libvlc.util.VLCVideoLayout
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

private val audioExtensions = setOf(
    "mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "amr", "3ga", "wma", "mid", "midi"
)

/**
 * Full-featured VLC media player Activity ported faithfully from videolan/vlc-android
 * (VideoPlayerActivity + Touch, Resize, Orientation, Delay, Stats, Speed, Equalizer,
 * Tracks, Chapters, A-B Repeat, Sleep Timer, Jump-to-Time, PiP, and Audio Boost).
 */
class VlcPlayerActivity : ComponentActivity() {

    companion object {
        const val EXTRA_TITLE = "noborders_vlc_title"
        const val EXTRA_IS_AUDIO = "noborders_vlc_is_audio"
        private const val PREFS_NAME = "noborders_vlc_player"
        private const val KEY_SCALE_ORDINAL = "video_scale_ordinal"
        private const val KEY_UNDER_NOTCH = "display_under_notch"
        private const val KEY_HW_ACCEL = "hw_accel_enabled"
        private const val KEY_AUDIO_BOOST = "audio_boost_enabled"
        private const val KEY_SHOW_REMAINING = "show_remaining_time"
        private const val KEY_ORIENTATION = "orientation_mode"

        fun createIntent(context: Context, uri: Uri, title: String? = null, isAudio: Boolean? = null): Intent {
            return Intent(context, VlcPlayerActivity::class.java).apply {
                data = uri
                addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                if (!title.isNullOrBlank()) putExtra(EXTRA_TITLE, title)
                if (isAudio != null) putExtra(EXTRA_IS_AUDIO, isAudio)
            }
        }
    }

    private lateinit var audioManager: AudioManager
    private var audioMax = 15
    private var audioFocusRequest: AudioFocusRequest? = null
    private var isAudioFocused = false
    private var noisyReceiverRegistered = false

    private var libVlc: LibVLC? = null
    private var mediaPlayer: MediaPlayer? = null
    private var activeMedia: Media? = null
    private var activePfd: ParcelFileDescriptor? = null
    private var streamResolveJob: Job? = null
    private var equalizer: MediaPlayer.Equalizer? = null
    private var attachedLayout: VLCVideoLayout? = null
    private var viewsAttached = false

    private var mediaUri: Uri? = null
    private var mediaKey: String = ""

    private var mediaTitle by mutableStateOf("Media")
    private var isAudioMode by mutableStateOf(false)
    private var isPlaying by mutableStateOf(false)
    private var isEnded by mutableStateOf(false)
    private var isBuffering by mutableStateOf(true)
    private var isSeekable by mutableStateOf(true)
    private var isLocked by mutableStateOf(false)
    private var isInPip by mutableStateOf(false)
    private var positionMs by mutableLongStateOf(0L)
    private var durationMs by mutableLongStateOf(0L)
    private var playbackRate by mutableFloatStateOf(1.0f)
    private var repeatOne by mutableStateOf(false)
    private var showRemaining by mutableStateOf(false)
    private var hwAccelEnabled by mutableStateOf(true)
    private var audioBoostEnabled by mutableStateOf(true)
    private var displayUnderNotch by mutableStateOf(true)
    private var currentScale by mutableStateOf(MediaPlayer.ScaleType.SURFACE_BEST_FIT)
    private var orientationMode by mutableStateOf(VlcOrientationMode.SENSOR)
    private var abRepeat by mutableStateOf(AbRepeatState())
    private var audioDelayUs by mutableLongStateOf(0L)
    private var spuDelayUs by mutableLongStateOf(0L)
    private var errorMsg by mutableStateOf("")

    private var audioTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    private var selectedAudioId by mutableIntStateOf(-1)
    private var spuTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    private var selectedSpuId by mutableIntStateOf(-1)
    private var videoTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    private var selectedVideoId by mutableIntStateOf(-1)
    private var chapters by mutableStateOf<List<VlcChapterUi>>(emptyList())
    private var currentChapter by mutableIntStateOf(-1)

    private var eqEnabled by mutableStateOf(false)
    private var eqPresetNames by mutableStateOf<List<String>>(emptyList())
    private var eqSelectedPreset by mutableIntStateOf(0)
    private var eqPreAmp by mutableFloatStateOf(0f)
    private var eqBandFreqs by mutableStateOf<List<Float>>(emptyList())
    private var eqBandAmps by mutableStateOf<List<Float>>(emptyList())

    private var sleepEndAtMs by mutableLongStateOf(0L)
    private var sleepStopAtEnd by mutableStateOf(false)

    private var infoBanner by mutableStateOf<String?>(null)
    private var infoBannerSeq by mutableIntStateOf(0)
    private var gestureOverlayLabel by mutableStateOf<String?>(null)
    private var gestureOverlayPercent by mutableFloatStateOf(-1f)
    private var gestureOverlayIsBrightness by mutableStateOf(false)
    private var videoWidth by mutableIntStateOf(16)
    private var videoHeight by mutableIntStateOf(9)
    private var statsSnapshot by mutableStateOf(VlcStatsSnapshot())
    private var inputSamples = ArrayDeque<Float>(40)
    private var demuxSamples = ArrayDeque<Float>(40)

    private var activeSheet by mutableStateOf(VlcOverlaySheet.NONE)
    private var pendingResumeMs by mutableLongStateOf(0L)
    private var initialVolumeForBoostWarned = false

    private val becomingNoisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                runCatching {
                    if (mediaPlayer?.isPlaying == true) mediaPlayer?.pause()
                }
            }
        }
    }

    private val prefs by lazy { getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        audioManager = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        audioMax = audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)

        hwAccelEnabled = prefs.getBoolean(KEY_HW_ACCEL, true)
        audioBoostEnabled = prefs.getBoolean(KEY_AUDIO_BOOST, true)
        showRemaining = prefs.getBoolean(KEY_SHOW_REMAINING, false)
        displayUnderNotch = prefs.getBoolean(KEY_UNDER_NOTCH, true)
        val scaleOrd = prefs.getInt(KEY_SCALE_ORDINAL, MediaPlayer.ScaleType.SURFACE_BEST_FIT.ordinal)
        currentScale = MediaPlayer.ScaleType.entries.getOrElse(scaleOrd) { MediaPlayer.ScaleType.SURFACE_BEST_FIT }
        val orientOrd = prefs.getInt(KEY_ORIENTATION, VlcOrientationMode.SENSOR.ordinal)
        orientationMode = VlcOrientationMode.entries.getOrElse(orientOrd) { VlcOrientationMode.SENSOR }

        applyNotchMode(displayUnderNotch)
        applyOrientation(orientationMode)
        hideSystemBars()

        val incomingUri = intent?.data
        if (incomingUri == null) {
            Toast.makeText(this, "No media selected", Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        mediaUri = incomingUri
        resolveMediaMeta(incomingUri)
        mediaKey = hashKey("${incomingUri}|$mediaTitle")
        pendingResumeMs = prefs.getLong("pos_$mediaKey", 0L)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    activeSheet != VlcOverlaySheet.NONE -> activeSheet = VlcOverlaySheet.NONE
                    isLocked -> showTransientInfo("Tap unlock to exit")
                    else -> finish()
                }
            }
        })

        registerNoisyReceiver()
        initVlcEngine()

        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = VlcOrange, background = Color.Black)) {
                VlcPlayerScreen()
            }
        }
    }

    private fun hashKey(raw: String): String {
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.take(10).joinToString("") { "%02x".format(it) }
    }

    private fun resolveMediaMeta(uri: Uri) {
        var name = intent?.getStringExtra(EXTRA_TITLE)?.takeIf { it.isNotBlank() }
            ?: uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() }
            ?: "Media"
        runCatching {
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (idx >= 0 && !c.isNull(idx)) {
                        c.getString(idx)?.takeIf { it.isNotBlank() }?.let { name = it }
                    }
                }
            }
        }
        mediaTitle = name
        val explicitAudio = if (intent?.hasExtra(EXTRA_IS_AUDIO) == true) {
            intent.getBooleanExtra(EXTRA_IS_AUDIO, false)
        } else {
            null
        }
        val mime = runCatching { contentResolver.getType(uri) }.getOrNull().orEmpty().lowercase(Locale.ROOT)
        val ext = name.substringAfterLast('.', "").lowercase(Locale.ROOT)
        isAudioMode = explicitAudio
            ?: (mime.startsWith("audio/") || mime == "application/ogg" || (!mime.startsWith("video/") && ext in audioExtensions))
    }

    private fun initVlcEngine() {
        releaseVlcEngine()
        val options = arrayListOf(
            "--audio-time-stretch",
            "--file-caching=1000",
            "--network-caching=1500",
            "--avcodec-hw=${if (hwAccelEnabled) "any" else "none"}",
            "--freetype-rel-fontsize=16"
        )
        val vlc = LibVLC(applicationContext, options)
        val mp = MediaPlayer(vlc)
        libVlc = vlc
        mediaPlayer = mp

        val pCount = runCatching { MediaPlayer.Equalizer.getPresetCount() }.getOrDefault(0)
        eqPresetNames = (0 until pCount).map { i ->
            runCatching { MediaPlayer.Equalizer.getPresetName(i) }.getOrDefault("Preset $i")
        }
        val bCount = runCatching { MediaPlayer.Equalizer.getBandCount() }.getOrDefault(10)
        eqBandFreqs = (0 until bCount).map { i ->
            runCatching { MediaPlayer.Equalizer.getBandFrequency(i) }.getOrDefault(0f)
        }
        if (eqBandAmps.size != bCount) {
            eqBandAmps = List(bCount) { 0f }
        }
        if (eqEnabled) {
            applyCurrentEqualizer()
        }

        mp.setEventListener { event ->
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
                    val len = mp.length
                    if (len > 0L) durationMs = len
                    isSeekable = mp.isSeekable
                    if (pendingResumeMs > 0L && isSeekable) {
                        val resumeAt = pendingResumeMs
                        pendingResumeMs = 0L
                        if (VlcPlayerCore.shouldResumeFromPosition(resumeAt, durationMs)) {
                            runCatching { mp.time = resumeAt }
                            positionMs = resumeAt
                            showTransientInfo("Resumed at ${VlcPlayerCore.millisToString(resumeAt)}")
                        }
                    }
                    mp.getCurrentVideoTrack()?.let { vt ->
                        if (vt.width > 0 && vt.height > 0) {
                            videoWidth = vt.width
                            videoHeight = vt.height
                        }
                    }
                    refreshTracksAndChapters()
                }
                MediaPlayer.Event.Paused, MediaPlayer.Event.Stopped -> {
                    isPlaying = false
                }
                MediaPlayer.Event.SeekableChanged -> {
                    isSeekable = event.seekable
                }
                MediaPlayer.Event.LengthChanged -> {
                    if (event.lengthChanged > 0L) durationMs = event.lengthChanged
                }
                MediaPlayer.Event.TimeChanged -> {
                    val t = event.timeChanged.coerceAtLeast(0L)
                    positionMs = t
                    if (abRepeat.shouldLoopToStart(t)) {
                        runCatching { mp.time = abRepeat.startMs }
                        positionMs = abRepeat.startMs
                    }
                }
                MediaPlayer.Event.ESAdded, MediaPlayer.Event.ESDeleted, MediaPlayer.Event.ESSelected -> {
                    refreshTracksAndChapters()
                }
                MediaPlayer.Event.Vout -> {
                    if (event.voutCount > 0) {
                        mp.getCurrentVideoTrack()?.let { vt ->
                            if (vt.width > 0 && vt.height > 0) {
                                videoWidth = vt.width
                                videoHeight = vt.height
                            }
                        }
                    }
                }
                MediaPlayer.Event.EndReached -> {
                    isPlaying = false
                    isBuffering = false
                    savePlaybackPosition(0L)
                    when {
                        sleepStopAtEnd -> {
                            sleepStopAtEnd = false
                            showTransientInfo("Sleep timer paused playback")
                        }
                        repeatOne -> {
                            mp.stop()
                            mp.play()
                        }
                        else -> {
                            isEnded = true
                            if (durationMs > 0L) positionMs = durationMs
                        }
                    }
                }
                MediaPlayer.Event.EncounteredError -> {
                    isPlaying = false
                    isBuffering = false
                    errorMsg = "Could not decode this media file."
                }
            }
        }
    }

    private fun attachAndStartIfReady(startPositionMs: Long = pendingResumeMs) {
        val mp = mediaPlayer ?: return
        val vlc = libVlc ?: return
        val uri = mediaUri ?: return

        if (!isAudioMode) {
            val layout = attachedLayout ?: return
            if (!viewsAttached) {
                runCatching {
                    mp.attachViews(layout, null, true, false)
                    viewsAttached = true
                    mp.videoScale = currentScale
                }
            }
        }
        if (activeMedia != null || streamResolveJob?.isActive == true) return

        errorMsg = ""
        isBuffering = true
        isEnded = false

        if (uri.authority == "${packageName}.documents") {
            streamResolveJob = lifecycleScope.launch {
                try {
                    val resolved = HybridConnectionManager.get(applicationContext).resolveDocumentStreamingUrl(uri)
                    if (activeMedia != null || mediaPlayer !== mp || libVlc !== vlc) return@launch
                    if (resolved == null) {
                        throw IllegalStateException("Device disconnected or file unavailable")
                    }
                    val (streamUrl, resolvedName) = resolved
                    if (resolvedName.isNotBlank()) mediaTitle = resolvedName
                    val media = Media(vlc, Uri.parse(streamUrl)).apply {
                        setHWDecoderEnabled(hwAccelEnabled, false)
                        addOption(":network-caching=3000")
                        addOption(":http-reconnect")
                        addOption(":audio-time-stretch")
                    }
                    startPreparedMedia(mp, media, startPositionMs)
                } catch (e: kotlinx.coroutines.CancellationException) {
                    throw e
                } catch (e: Exception) {
                    if (activeMedia == null && mediaPlayer === mp && libVlc === vlc) {
                        openMediaViaFileDescriptor(mp, vlc, uri, startPositionMs)
                    }
                }
            }
            return
        }

        openMediaViaFileDescriptor(mp, vlc, uri, startPositionMs)
    }

    private fun openMediaViaFileDescriptor(mp: MediaPlayer, vlc: LibVLC, uri: Uri, startPositionMs: Long) {
        try {
            val pfd = contentResolver.openFileDescriptor(uri, "r")
                ?: throw IllegalStateException("Cannot open selected media")
            activePfd = pfd
            val media = Media(vlc, pfd.fileDescriptor).apply {
                setHWDecoderEnabled(hwAccelEnabled, false)
                addOption(":file-caching=1500")
                addOption(":network-caching=3000")
                addOption(":audio-time-stretch")
            }
            startPreparedMedia(mp, media, startPositionMs)
        } catch (e: Exception) {
            isBuffering = false
            errorMsg = e.message ?: "Unable to open media"
        }
    }

    private fun startPreparedMedia(mp: MediaPlayer, media: Media, startPositionMs: Long) {
        activeMedia = media
        mp.media = media
        mp.rate = playbackRate
        mp.videoScale = currentScale
        if (audioDelayUs != 0L) mp.setAudioDelay(audioDelayUs)
        if (spuDelayUs != 0L) mp.setSpuDelay(spuDelayUs)
        requestAudioFocus()
        pendingResumeMs = startPositionMs
        mp.play()
    }

    private fun reloadEngineKeepingPosition(newHwAccel: Boolean) {
        val savedPos = positionMs.coerceAtLeast(0L)
        hwAccelEnabled = newHwAccel
        prefs.edit().putBoolean(KEY_HW_ACCEL, newHwAccel).apply()
        pendingResumeMs = savedPos
        initVlcEngine()
        attachAndStartIfReady(startPositionMs = savedPos)
        showTransientInfo(if (newHwAccel) "Hardware acceleration ON" else "Software decoding ON")
    }

    private fun refreshTracksAndChapters() {
        val mp = mediaPlayer ?: return
        audioTracks = mp.audioTracks?.map { VlcTrackUi(it.id, it.name ?: "Track ${it.id}") } ?: emptyList()
        selectedAudioId = mp.audioTrack
        spuTracks = mp.spuTracks?.map { VlcTrackUi(it.id, it.name ?: "Subtitle ${it.id}") } ?: emptyList()
        selectedSpuId = mp.spuTrack
        videoTracks = mp.videoTracks?.map { VlcTrackUi(it.id, it.name ?: "Video ${it.id}") } ?: emptyList()
        selectedVideoId = mp.videoTrack
        chapters = mp.getChapters(-1)?.mapIndexed { idx, ch ->
            VlcChapterUi(idx, ch.name ?: "Chapter ${idx + 1}", ch.timeOffset, ch.duration)
        } ?: emptyList()
        currentChapter = mp.chapter
    }

    private fun collectStatsSnapshot() {
        val media = activeMedia ?: return
        val st = runCatching { media.stats }.getOrNull()
        val inRate = st?.inputBitrate ?: 0f
        val dmRate = st?.demuxBitrate ?: 0f
        inputSamples.addLast(inRate)
        if (inputSamples.size > 36) inputSamples.removeFirst()
        demuxSamples.addLast(dmRate)
        if (demuxSamples.size > 36) demuxSamples.removeFirst()

        val trackInfos = mutableListOf<VlcTrackInfoUi>()
        val count = runCatching { media.trackCount }.getOrDefault(0)
        for (i in 0 until count) {
            val tr = runCatching { media.getTrack(i) }.getOrNull() ?: continue
            val details = mutableListOf<Pair<String, String>>()
            if (!tr.codec.isNullOrBlank()) details.add("Codec" to tr.codec)
            if (tr.bitrate > 0) details.add("Bitrate" to VlcPlayerCore.formatBytes(tr.bitrate.toLong() / 8L) + "/s")
            if (!tr.language.isNullOrBlank() && !tr.language.equals("und", ignoreCase = true)) {
                details.add("Language" to tr.language)
            }
            val label = when (tr) {
                is IMedia.VideoTrack -> {
                    if (tr.width > 0 && tr.height > 0) details.add("Resolution" to "${tr.width}×${tr.height}")
                    if (tr.frameRateDen > 0 && tr.frameRateNum > 0) {
                        val fps = tr.frameRateNum.toDouble() / tr.frameRateDen.toDouble()
                        details.add("Frame rate" to String.format(Locale.US, "%.2f fps", fps))
                    }
                    "Video Track"
                }
                is IMedia.AudioTrack -> {
                    if (tr.channels > 0) details.add("Channels" to tr.channels.toString())
                    if (tr.rate > 0) details.add("Sample rate" to "${tr.rate} Hz")
                    "Audio Track"
                }
                else -> "Subtitle / Text Track"
            }
            if (details.isNotEmpty()) trackInfos.add(VlcTrackInfoUi(label, details))
        }

        statsSnapshot = VlcStatsSnapshot(
            inputBitrateSamples = inputSamples.toList(),
            demuxBitrateSamples = demuxSamples.toList(),
            currentInputBitrate = inRate,
            currentDemuxBitrate = dmRate,
            readBytes = (st?.readBytes ?: 0).toLong().coerceAtLeast(0L),
            demuxReadBytes = (st?.demuxReadBytes ?: 0).toLong().coerceAtLeast(0L),
            decodedVideo = st?.decodedVideo ?: 0,
            displayedPictures = st?.displayedPictures ?: 0,
            lostPictures = st?.lostPictures ?: 0,
            decodedAudio = st?.decodedAudio ?: 0,
            lostAbuffers = st?.lostAbuffers ?: 0,
            demuxCorrupted = st?.demuxCorrupted ?: 0,
            tracks = trackInfos
        )
    }

    private fun applyCurrentEqualizer() {
        val mp = mediaPlayer ?: return
        if (!eqEnabled) {
            mp.setEqualizer(null)
            return
        }
        val eq = equalizer ?: MediaPlayer.Equalizer.create().also { equalizer = it }
        eq.preAmp = eqPreAmp
        eqBandAmps.forEachIndexed { idx, amp ->
            eq.setAmp(idx, amp)
        }
        mp.setEqualizer(eq)
    }

    private fun selectEqualizerPreset(index: Int) {
        val eq = MediaPlayer.Equalizer.createFromPreset(index) ?: return
        equalizer = eq
        eqSelectedPreset = index
        eqPreAmp = eq.preAmp
        val count = MediaPlayer.Equalizer.getBandCount()
        eqBandAmps = (0 until count).map { i -> eq.getAmp(i) }
        eqEnabled = true
        mediaPlayer?.setEqualizer(eq)
        showTransientInfo("EQ: ${eqPresetNames.getOrElse(index) { "Preset" }}")
    }

    private fun loadExternalSubtitle(uri: Uri) {
        val mp = mediaPlayer ?: return
        runCatching {
            val subDir = File(cacheDir, "vlc_subs").apply { mkdirs() }
            var name = "subtitle.srt"
            contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                if (c.moveToFirst()) {
                    val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                    if (idx >= 0 && !c.isNull(idx)) {
                        c.getString(idx)?.takeIf { it.isNotBlank() }?.let { name = it }
                    }
                }
            }
            val safeName = name.replace(Regex("[^A-Za-z0-9._-]"), "_")
            val dest = File(subDir, safeName)
            contentResolver.openInputStream(uri)?.use { ins ->
                FileOutputStream(dest).use { outs -> ins.copyTo(outs) }
            } ?: throw IllegalStateException("Cannot read subtitle file")
            val ok = mp.addSlave(IMedia.Slave.Type.Subtitle, Uri.fromFile(dest), true)
            if (ok) {
                refreshTracksAndChapters()
                showTransientInfo("Loaded subtitle: $name")
            } else {
                showTransientInfo("Could not load subtitle")
            }
        }.onFailure {
            showTransientInfo("Subtitle error: ${it.message}")
        }
    }

    private fun setVideoScaleMode(scale: MediaPlayer.ScaleType) {
        currentScale = scale
        prefs.edit().putInt(KEY_SCALE_ORDINAL, scale.ordinal).apply()
        mediaPlayer?.videoScale = scale
        showTransientInfo(vlcScaleLabel(scale))
    }

    private fun cycleMainVideoScale() {
        val mains = MediaPlayer.ScaleType.getMainScaleTypes()
        val idx = mains.indexOf(currentScale)
        val next = mains[(idx + 1).coerceAtLeast(0) % mains.size]
        setVideoScaleMode(next)
    }

    private fun applyOrientation(mode: VlcOrientationMode) {
        orientationMode = mode
        prefs.edit().putInt(KEY_ORIENTATION, mode.ordinal).apply()
        requestedOrientation = when (mode) {
            VlcOrientationMode.SENSOR -> ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            else -> mode.activityOrientation
        }
    }

    private fun applyNotchMode(underNotch: Boolean) {
        displayUnderNotch = underNotch
        prefs.edit().putBoolean(KEY_UNDER_NOTCH, underNotch).apply()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            window.attributes = window.attributes.apply {
                layoutInDisplayCutoutMode = if (underNotch) {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
                } else {
                    WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_NEVER
                }
            }
        }
    }

    private fun hideSystemBars() {
        WindowCompat.setDecorFitsSystemWindows(window, false)
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        controller.systemBarsBehavior = WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller.hide(WindowInsetsCompat.Type.systemBars())
    }

    private fun showTransientInfo(text: String) {
        infoBanner = text
        infoBannerSeq++
    }

    private fun canUsePip(): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            packageManager.hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)

    private fun enterPip() {
        if (!canUsePip() || isAudioMode) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ratio = if (videoWidth > 0 && videoHeight > 0) {
                val r = videoWidth.toFloat() / videoHeight.toFloat()
                val clamped = r.coerceIn(0.45f, 2.35f)
                Rational((clamped * 1000).toInt(), 1000)
            } else {
                Rational(16, 9)
            }
            runCatching {
                enterPictureInPictureMode(PictureInPictureParams.Builder().setAspectRatio(ratio).build())
            }
        }
    }

    override fun onPictureInPictureModeChanged(isInPictureInPictureMode: Boolean, newConfig: Configuration) {
        super.onPictureInPictureModeChanged(isInPictureInPictureMode, newConfig)
        isInPip = isInPictureInPictureMode
        if (isInPictureInPictureMode) {
            activeSheet = VlcOverlaySheet.NONE
        } else {
            hideSystemBars()
        }
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (!isAudioMode && isPlaying && canUsePip()) {
            enterPip()
        }
    }

    private fun adjustBrightnessByDelta(deltaY: Float, yRangePx: Int) {
        val lp = window.attributes
        val current = if (lp.screenBrightness in 0f..1f) {
            lp.screenBrightness
        } else {
            val mode = runCatching {
                Settings.System.getInt(contentResolver, Settings.System.SCREEN_BRIGHTNESS_MODE)
            }.getOrDefault(Settings.System.SCREEN_BRIGHTNESS_MODE_AUTOMATIC)
            if (mode == Settings.System.SCREEN_BRIGHTNESS_MODE_AUTOMATIC) {
                0.5f
            } else {
                runCatching {
                    Settings.System.getInt(contentResolver, Settings.System.SCREEN_BRIGHTNESS) / 255f
                }.getOrDefault(0.5f)
            }
        }
        val delta = -(deltaY / yRangePx.coerceAtLeast(1) * 1.25f)
        val next = (current + delta).coerceIn(0.01f, 1.0f)
        window.attributes = lp.apply { screenBrightness = next }
        gestureOverlayIsBrightness = true
        gestureOverlayPercent = next
        gestureOverlayLabel = "Brightness ${(next * 100).toInt()}%"
    }

    private fun adjustVolumeByDelta(deltaY: Float, yRangePx: Int) {
        val sysVol = audioManager.getStreamVolume(AudioManager.STREAM_MUSIC).toFloat()
        val mpBoostRatio = ((mediaPlayer?.volume ?: 100) / 100f).coerceIn(1f, 2f)
        val effectiveCurrent = if (sysVol >= audioMax) sysVol * mpBoostRatio else sysVol
        val next = VlcPlayerCore.computeNextVolume(effectiveCurrent, deltaY, yRangePx, audioMax, audioBoostEnabled)

        if (next <= audioMax) {
            initialVolumeForBoostWarned = false
            audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, next.toInt().coerceIn(0, audioMax), 0)
            mediaPlayer?.volume = 100
        } else {
            audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, audioMax, 0)
            val pct = ((next / audioMax.toFloat()) * 100f).toInt().coerceIn(100, 200)
            if (!initialVolumeForBoostWarned) {
                initialVolumeForBoostWarned = true
                showTransientInfo("Audio boost enabled (above 100%)")
            }
            mediaPlayer?.volume = pct
        }
        val displayPct = ((next / audioMax.toFloat()) * 100f).toInt().coerceIn(0, 200)
        gestureOverlayIsBrightness = false
        gestureOverlayPercent = (displayPct / (if (audioBoostEnabled) 200f else 100f)).coerceIn(0f, 1f)
        gestureOverlayLabel = "Volume $displayPct%"
    }

    private fun togglePlayPause() {
        val mp = mediaPlayer ?: return
        if (isEnded) {
            isEnded = false
            runCatching {
                mp.stop()
                mp.play()
            }
        } else if (mp.isPlaying) {
            runCatching { mp.pause() }
        } else {
            requestAudioFocus()
            runCatching { mp.play() }
        }
    }

    private fun seekToMs(targetMs: Long) {
        val mp = mediaPlayer ?: return
        val clamped = targetMs.coerceAtLeast(0L).let { if (durationMs > 0L) it.coerceAtMost(durationMs) else it }
        runCatching { mp.time = clamped }
        positionMs = clamped
    }

    private fun requestAudioFocus() {
        if (isAudioFocused) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(
                            if (isAudioMode) AudioAttributes.CONTENT_TYPE_MUSIC else AudioAttributes.CONTENT_TYPE_MOVIE
                        )
                        .build()
                )
                .setOnAudioFocusChangeListener { change ->
                    if (change == AudioManager.AUDIOFOCUS_LOSS || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                        runCatching {
                            if (mediaPlayer?.isPlaying == true) mediaPlayer?.pause()
                        }
                    }
                }
                .build()
            audioFocusRequest = req
            isAudioFocused = audioManager.requestAudioFocus(req) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        } else {
            @Suppress("DEPRECATION")
            isAudioFocused = audioManager.requestAudioFocus(
                null,
                AudioManager.STREAM_MUSIC,
                AudioManager.AUDIOFOCUS_GAIN
            ) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        }
    }

    private fun abandonAudioFocus() {
        if (!isAudioFocused) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            audioFocusRequest?.let { audioManager.abandonAudioFocusRequest(it) }
        } else {
            @Suppress("DEPRECATION")
            audioManager.abandonAudioFocus(null)
        }
        isAudioFocused = false
    }

    private fun registerNoisyReceiver() {
        if (noisyReceiverRegistered) return
        val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            registerReceiver(becomingNoisyReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            registerReceiver(becomingNoisyReceiver, filter)
        }
        noisyReceiverRegistered = true
    }

    private fun savePlaybackPosition(pos: Long) {
        if (mediaKey.isEmpty()) return
        val toSave = if (durationMs > 0L && pos >= durationMs - VlcPlayerCore.RESUME_END_MARGIN_MS) 0L else pos
        prefs.edit().putLong("pos_$mediaKey", toSave).apply()
    }

    private fun releaseVlcEngine() {
        streamResolveJob?.cancel()
        streamResolveJob = null
        if (viewsAttached) {
            runCatching { mediaPlayer?.detachViews() }
            viewsAttached = false
        }
        mediaPlayer?.setEventListener(null)
        runCatching { mediaPlayer?.stop() }
        runCatching { activeMedia?.release() }
        activeMedia = null
        runCatching { mediaPlayer?.release() }
        mediaPlayer = null
        runCatching { libVlc?.release() }
        libVlc = null
        runCatching { activePfd?.close() }
        activePfd = null
    }

    override fun onStop() {
        super.onStop()
        savePlaybackPosition(positionMs)
        if (!isInPip && !isAudioMode && mediaPlayer?.isPlaying == true) {
            runCatching { mediaPlayer?.pause() }
        }
    }

    override fun onDestroy() {
        savePlaybackPosition(positionMs)
        if (noisyReceiverRegistered) {
            runCatching { unregisterReceiver(becomingNoisyReceiver) }
            noisyReceiverRegistered = false
        }
        abandonAudioFocus()
        releaseVlcEngine()
        super.onDestroy()
    }

    @Composable
    private fun VlcPlayerScreen() {
        val ctx = LocalContext.current
        val density = LocalDensity.current
        val safetyMarginPx = remember(density) { with(density) { 24.dp.toPx() } }
        val xdpi = remember { ctx.resources.displayMetrics.xdpi.coerceAtLeast(120f) }
        val yRangePx = remember { ctx.resources.displayMetrics.heightPixels.coerceAtLeast(1) }

        var controlsVisible by remember { mutableStateOf(true) }
        var interactionTick by remember { mutableIntStateOf(0) }
        var isScrubbing by remember { mutableStateOf(false) }
        var scrubFraction by remember { mutableFloatStateOf(0f) }
        var clockText by remember { mutableStateOf("") }
        var sleepRemainingLabel by remember { mutableStateOf<String?>(null) }
        var fastPlayActive by remember { mutableStateOf(false) }
        var doubleTapSeekText by remember { mutableStateOf<String?>(null) }
        var doubleTapSeekSeq by remember { mutableIntStateOf(0) }
        var doubleTapSeekAccum by mutableIntStateOf(0)
        var doubleTapLastDir by mutableIntStateOf(0)

        val subtitlePickerLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
            if (uri != null) loadExternalSubtitle(uri)
        }

        DisposableEffect(isPlaying, isAudioMode) {
            if (!isAudioMode && isPlaying) {
                window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            } else {
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            }
            onDispose { window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
        }

        LaunchedEffect(controlsVisible, isPlaying, isScrubbing, activeSheet, isLocked, isAudioMode, interactionTick) {
            if (!isAudioMode && controlsVisible && isPlaying && !isScrubbing && activeSheet == VlcOverlaySheet.NONE && !isLocked) {
                delay(3600L)
                controlsVisible = false
            }
        }

        LaunchedEffect(infoBannerSeq) {
            if (infoBannerSeq > 0) {
                delay(1800L)
                infoBanner = null
            }
        }

        LaunchedEffect(doubleTapSeekSeq) {
            if (doubleTapSeekSeq > 0) {
                delay(750L)
                doubleTapSeekText = null
                doubleTapSeekAccum = 0
                doubleTapLastDir = 0
            }
        }

        LaunchedEffect(sleepEndAtMs, sleepStopAtEnd, activeSheet) {
            val fmt = SimpleDateFormat("HH:mm", Locale.getDefault())
            while (true) {
                clockText = fmt.format(Date())
                sleepRemainingLabel = when {
                    sleepStopAtEnd -> "End of media"
                    sleepEndAtMs > 0L -> {
                        val rem = sleepEndAtMs - System.currentTimeMillis()
                        if (rem <= 0L) {
                            sleepEndAtMs = 0L
                            runCatching { mediaPlayer?.pause() }
                            showTransientInfo("Sleep timer stopped playback")
                            null
                        } else {
                            VlcPlayerCore.millisToString(rem, text = true)
                        }
                    }
                    else -> null
                }
                if (activeSheet == VlcOverlaySheet.STATS) {
                    collectStatsSnapshot()
                }
                delay(1000L)
            }
        }

        LaunchedEffect(isAudioMode) {
            if (isAudioMode || attachedLayout != null) {
                attachAndStartIfReady()
            }
        }

        Box(
            modifier = Modifier
                .fillMaxSize()
                .background(Color.Black)
        ) {
            if (isAudioMode) {
                VlcAudioStage(
                    mediaTitle = mediaTitle,
                    isBuffering = isBuffering,
                    errorMsg = errorMsg,
                    isEnded = isEnded,
                    isPlaying = isPlaying,
                    onTapStage = {
                        controlsVisible = true
                        interactionTick++
                    }
                )
            } else {
                AndroidView(
                    factory = { viewCtx ->
                        VLCVideoLayout(viewCtx).also { layout ->
                            attachedLayout = layout
                            attachAndStartIfReady()
                        }
                    },
                    update = { layout ->
                        if (attachedLayout !== layout) {
                            attachedLayout = layout
                        }
                        attachAndStartIfReady()
                    },
                    modifier = Modifier.fillMaxSize()
                )
            }

            if (!isInPip && activeSheet == VlcOverlaySheet.NONE) {
                VlcPlayerGestureLayer(
                    isLocked = isLocked,
                    isAudioMode = isAudioMode,
                    isPlaying = isPlaying,
                    isSeekable = isSeekable,
                    durationMs = durationMs,
                    positionMs = positionMs,
                    playbackRate = playbackRate,
                    currentScale = currentScale,
                    safetyMarginPx = safetyMarginPx,
                    xdpi = xdpi,
                    yRangePx = yRangePx,
                    onToggleControls = {
                        controlsVisible = !controlsVisible
                        if (controlsVisible) interactionTick++
                    },
                    onHideControls = { controlsVisible = false },
                    onTouchInteraction = { interactionTick++ },
                    onTogglePlayPause = { togglePlayPause() },
                    onSeekToMs = { seekToMs(it) },
                    onAdjustBrightness = { dy, range -> adjustBrightnessByDelta(dy, range) },
                    onAdjustVolume = { dy, range -> adjustVolumeByDelta(dy, range) },
                    onUpdateGestureFeedback = { label, pct ->
                        gestureOverlayLabel = label
                        gestureOverlayPercent = pct
                    },
                    onSetFastPlay = { active, rate ->
                        fastPlayActive = active
                        mediaPlayer?.rate = rate
                        playbackRate = rate
                    },
                    onDoubleTapSeekFeedback = { dir ->
                        doubleTapSeekAccum = if (doubleTapLastDir == dir) doubleTapSeekAccum + 10 else 10
                        doubleTapLastDir = dir
                        doubleTapSeekText = if (dir < 0) "-${doubleTapSeekAccum}s" else "+${doubleTapSeekAccum}s"
                        doubleTapSeekSeq++
                    },
                    onSetVideoScaleMode = { setVideoScaleMode(it) }
                )
            }

            VlcPlayerStatusOverlays(
                isInPip = isInPip,
                isBuffering = isBuffering,
                errorMsg = errorMsg,
                hwAccelEnabled = hwAccelEnabled,
                fastPlayActive = fastPlayActive,
                gestureOverlayLabel = gestureOverlayLabel,
                gestureOverlayPercent = gestureOverlayPercent,
                gestureOverlayIsBrightness = gestureOverlayIsBrightness,
                doubleTapSeekText = doubleTapSeekText,
                doubleTapLastDir = doubleTapLastDir,
                infoBanner = infoBanner,
                isLocked = isLocked,
                controlsVisible = controlsVisible,
                onUnlock = {
                    isLocked = false
                    controlsVisible = true
                    interactionTick++
                },
                onToggleDecodeMode = { reloadEngineKeepingPosition(!hwAccelEnabled) },
                onClose = { finish() }
            )

            val showHud = !isInPip && !isLocked && (controlsVisible || isAudioMode) && activeSheet == VlcOverlaySheet.NONE
            VlcPlayerTopBar(
                visible = showHud,
                mediaTitle = mediaTitle,
                canPip = canUsePip(),
                isAudioMode = isAudioMode,
                clockText = clockText,
                playbackRate = playbackRate,
                sleepRemainingLabel = sleepRemainingLabel,
                audioDelayUs = audioDelayUs,
                spuDelayUs = spuDelayUs,
                eqEnabled = eqEnabled,
                onBack = { finish() },
                onEnterPip = { enterPip() },
                onOpenSheet = { activeSheet = it }
            )

            VlcPlayerBottomBar(
                visible = showHud,
                isScrubbing = isScrubbing,
                scrubFraction = scrubFraction,
                positionMs = positionMs,
                durationMs = durationMs,
                isSeekable = isSeekable,
                showRemaining = showRemaining,
                isPlaying = isPlaying,
                isEnded = isEnded,
                isAudioMode = isAudioMode,
                abRepeat = abRepeat,
                onSetScrubbing = { scrubbing, frac ->
                    isScrubbing = scrubbing
                    scrubFraction = frac
                },
                onSeekToMs = { seekToMs(it) },
                onToggleRemaining = {
                    showRemaining = !showRemaining
                    prefs.edit().putBoolean(KEY_SHOW_REMAINING, showRemaining).apply()
                },
                onUpdateAbRepeat = { abRepeat = it },
                onLock = { isLocked = true },
                onOpenTracks = {
                    refreshTracksAndChapters()
                    activeSheet = VlcOverlaySheet.TRACKS
                },
                onTogglePlayPause = { togglePlayPause() },
                onCycleScaleOrEq = {
                    if (isAudioMode) {
                        activeSheet = VlcOverlaySheet.EQUALIZER
                    } else {
                        cycleMainVideoScale()
                        interactionTick++
                    }
                },
                onOpenOptions = {
                    refreshTracksAndChapters()
                    activeSheet = VlcOverlaySheet.OPTIONS
                },
                onInteraction = { interactionTick++ }
            )

            if (!isInPip) {
                when (activeSheet) {
                    VlcOverlaySheet.OPTIONS -> VlcOptionsSheet(
                        isAudioMode = isAudioMode,
                        hasChapters = chapters.isNotEmpty(),
                        playbackRate = playbackRate,
                        repeatOne = repeatOne,
                        abRepeatActive = abRepeat.active,
                        sleepTimerLabel = sleepRemainingLabel,
                        hwAccelEnabled = hwAccelEnabled,
                        audioBoostEnabled = audioBoostEnabled,
                        eqEnabled = eqEnabled,
                        canPip = canUsePip(),
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE },
                        onOpenSpeed = { activeSheet = VlcOverlaySheet.SPEED },
                        onOpenEqualizer = { activeSheet = VlcOverlaySheet.EQUALIZER },
                        onOpenSleepTimer = { activeSheet = VlcOverlaySheet.SLEEP_TIMER },
                        onOpenJumpToTime = { activeSheet = VlcOverlaySheet.JUMP_TO_TIME },
                        onToggleAbRepeat = {
                            abRepeat = if (abRepeat.active) abRepeat.disable() else abRepeat.enable()
                            activeSheet = VlcOverlaySheet.NONE
                        },
                        onOpenChapters = { activeSheet = VlcOverlaySheet.CHAPTERS },
                        onToggleRepeat = {
                            repeatOne = !repeatOne
                            showTransientInfo(if (repeatOne) "Repeat: On" else "Repeat: Off")
                            activeSheet = VlcOverlaySheet.NONE
                        },
                        onOpenAudioDelay = { activeSheet = VlcOverlaySheet.AUDIO_DELAY },
                        onOpenSubDelay = { activeSheet = VlcOverlaySheet.SUB_DELAY },
                        onPickSubtitle = {
                            activeSheet = VlcOverlaySheet.NONE
                            subtitlePickerLauncher.launch(arrayOf("*/*"))
                        },
                        onToggleAudioOnly = {
                            isAudioMode = !isAudioMode
                            if (isAudioMode) {
                                if (viewsAttached) {
                                    runCatching { mediaPlayer?.detachViews() }
                                    viewsAttached = false
                                }
                            } else {
                                attachedLayout?.let { layout ->
                                    if (!viewsAttached) {
                                        runCatching {
                                            mediaPlayer?.attachViews(layout, null, true, false)
                                            viewsAttached = true
                                            mediaPlayer?.videoScale = currentScale
                                        }
                                    }
                                }
                            }
                            activeSheet = VlcOverlaySheet.NONE
                        },
                        onToggleHwAccel = {
                            activeSheet = VlcOverlaySheet.NONE
                            reloadEngineKeepingPosition(!hwAccelEnabled)
                        },
                        onToggleAudioBoost = {
                            audioBoostEnabled = !audioBoostEnabled
                            prefs.edit().putBoolean(KEY_AUDIO_BOOST, audioBoostEnabled).apply()
                            if (!audioBoostEnabled && (mediaPlayer?.volume ?: 100) > 100) {
                                mediaPlayer?.volume = 100
                            }
                            showTransientInfo(if (audioBoostEnabled) "Audio boost 200% ON" else "Audio boost capped at 100%")
                            activeSheet = VlcOverlaySheet.NONE
                        },
                        onEnterPip = {
                            activeSheet = VlcOverlaySheet.NONE
                            enterPip()
                        },
                        onOpenStats = {
                            collectStatsSnapshot()
                            activeSheet = VlcOverlaySheet.STATS
                        },
                        onLockControls = {
                            activeSheet = VlcOverlaySheet.NONE
                            isLocked = true
                        },
                        onOpenOrientation = { activeSheet = VlcOverlaySheet.ORIENTATION },
                        onOpenResize = { activeSheet = VlcOverlaySheet.RESIZE }
                    )

                    VlcOverlaySheet.TRACKS -> VlcTracksSheet(
                        audioTracks = audioTracks,
                        selectedAudioId = selectedAudioId,
                        spuTracks = spuTracks,
                        selectedSpuId = selectedSpuId,
                        videoTracks = videoTracks,
                        selectedVideoId = selectedVideoId,
                        onSelectAudio = { id ->
                            mediaPlayer?.audioTrack = id
                            selectedAudioId = id
                        },
                        onSelectSpu = { id ->
                            mediaPlayer?.spuTrack = id
                            selectedSpuId = id
                        },
                        onSelectVideo = { id ->
                            mediaPlayer?.videoTrack = id
                            selectedVideoId = id
                        },
                        onOpenAudioDelay = { activeSheet = VlcOverlaySheet.AUDIO_DELAY },
                        onOpenSubDelay = { activeSheet = VlcOverlaySheet.SUB_DELAY },
                        onPickSubtitle = {
                            activeSheet = VlcOverlaySheet.NONE
                            subtitlePickerLauncher.launch(arrayOf("*/*"))
                        },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.SPEED -> VlcSpeedSheet(
                        currentRate = playbackRate,
                        onSetRate = { rate ->
                            val clamped = rate.coerceIn(VlcPlayerCore.MIN_SPEED, VlcPlayerCore.MAX_SPEED)
                            playbackRate = clamped
                            mediaPlayer?.rate = clamped
                        },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.RESIZE -> VlcResizeSheet(
                        currentScale = currentScale,
                        displayUnderNotch = displayUnderNotch,
                        onSelectScale = { setVideoScaleMode(it) },
                        onToggleNotch = { applyNotchMode(it) },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.ORIENTATION -> VlcOrientationSheet(
                        currentMode = orientationMode,
                        onSelectMode = { applyOrientation(it) },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.EQUALIZER -> VlcEqualizerSheet(
                        enabled = eqEnabled,
                        presetNames = eqPresetNames,
                        selectedPreset = eqSelectedPreset,
                        preAmp = eqPreAmp,
                        bandFreqs = eqBandFreqs,
                        bandAmps = eqBandAmps,
                        onToggleEnabled = { on ->
                            eqEnabled = on
                            applyCurrentEqualizer()
                        },
                        onSelectPreset = { idx -> selectEqualizerPreset(idx) },
                        onChangePreAmp = { p ->
                            eqPreAmp = p
                            applyCurrentEqualizer()
                        },
                        onChangeBand = { bandIdx, amp ->
                            eqBandAmps = eqBandAmps.toMutableList().also {
                                if (bandIdx in it.indices) it[bandIdx] = amp
                            }
                            applyCurrentEqualizer()
                        },
                        onReset = {
                            eqPreAmp = 0f
                            eqBandAmps = List(eqBandFreqs.size) { 0f }
                            applyCurrentEqualizer()
                        },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.SLEEP_TIMER -> VlcSleepTimerSheet(
                        activeLabel = sleepRemainingLabel,
                        onSetMinutes = { mins ->
                            sleepStopAtEnd = false
                            sleepEndAtMs = System.currentTimeMillis() + mins * 60_000L
                            showTransientInfo("Sleep timer set for ${mins}m")
                        },
                        onStopAtEnd = {
                            sleepEndAtMs = 0L
                            sleepStopAtEnd = true
                            showTransientInfo("Will stop at end of media")
                        },
                        onCancelTimer = {
                            sleepEndAtMs = 0L
                            sleepStopAtEnd = false
                            showTransientInfo("Sleep timer cancelled")
                        },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.JUMP_TO_TIME -> VlcJumpToTimeSheet(
                        durationMs = durationMs,
                        currentPosMs = positionMs,
                        onJumpToMs = { seekToMs(it) },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.CHAPTERS -> VlcChaptersSheet(
                        chapters = chapters,
                        currentChapter = currentChapter,
                        onSelectChapter = { idx ->
                            mediaPlayer?.chapter = idx
                            currentChapter = idx
                        },
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.STATS -> VlcStatsOverlay(
                        stats = statsSnapshot,
                        onDismiss = { activeSheet = VlcOverlaySheet.NONE }
                    )

                    VlcOverlaySheet.AUDIO_DELAY -> Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .clickable { activeSheet = VlcOverlaySheet.NONE },
                        contentAlignment = Alignment.BottomCenter
                    ) {
                        VlcDelayBar(
                            title = "Audio delay",
                            delayUs = audioDelayUs,
                            onAdjustDeltaUs = { delta ->
                                val next = VlcPlayerCore.computeDelayStepUs(audioDelayUs, delta)
                                audioDelayUs = next
                                mediaPlayer?.setAudioDelay(next)
                            },
                            onReset = {
                                audioDelayUs = 0L
                                mediaPlayer?.setAudioDelay(0L)
                            },
                            onDismiss = { activeSheet = VlcOverlaySheet.NONE },
                            modifier = Modifier.navigationBarsPadding().padding(bottom = 28.dp)
                        )
                    }

                    VlcOverlaySheet.SUB_DELAY -> Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .clickable { activeSheet = VlcOverlaySheet.NONE },
                        contentAlignment = Alignment.BottomCenter
                    ) {
                        VlcDelayBar(
                            title = "Subtitle delay",
                            delayUs = spuDelayUs,
                            onAdjustDeltaUs = { delta ->
                                val next = VlcPlayerCore.computeDelayStepUs(spuDelayUs, delta)
                                spuDelayUs = next
                                mediaPlayer?.setSpuDelay(next)
                            },
                            onReset = {
                                spuDelayUs = 0L
                                mediaPlayer?.setSpuDelay(0L)
                            },
                            onDismiss = { activeSheet = VlcOverlaySheet.NONE },
                            modifier = Modifier.navigationBarsPadding().padding(bottom = 28.dp)
                        )
                    }

                    VlcOverlaySheet.NONE -> {}
                }
            }
        }
    }
}
