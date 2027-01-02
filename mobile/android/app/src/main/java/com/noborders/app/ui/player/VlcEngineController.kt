package com.noborders.app.ui.player

import android.content.Context
import android.content.SharedPreferences
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.provider.OpenableColumns
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.noborders.app.network.HybridConnectionManager
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.videolan.libvlc.LibVLC
import org.videolan.libvlc.Media
import org.videolan.libvlc.MediaPlayer
import org.videolan.libvlc.interfaces.IMedia
import org.videolan.libvlc.util.VLCVideoLayout
import java.io.File
import java.io.FileOutputStream
import java.util.Locale
import java.util.concurrent.Executors

internal class VlcEngineController(
    private val appContext: Context,
    private val prefs: SharedPreferences,
    private val scope: CoroutineScope,
    private val audioFocusHelper: VlcAudioFocusHelper
) {
    companion object {
        const val KEY_SCALE_ORDINAL = "video_scale_ordinal"
        const val KEY_HW_ACCEL = "hw_accel_enabled"

        private val teardownExecutor = Executors.newSingleThreadExecutor { r ->
            Thread(r, "noborders-vlc-teardown").apply { isDaemon = true }
        }
    }

    private var libVlc: LibVLC? = null
    private var mediaPlayer: MediaPlayer? = null
    private var activeMedia: Media? = null
    private var activePfd: ParcelFileDescriptor? = null
    private var streamResolveJob: Job? = null
    private var equalizer: MediaPlayer.Equalizer? = null
    private val mainHandler = Handler(Looper.getMainLooper())
    var attachedLayout: VLCVideoLayout? = null
    private var viewsAttached = false

    var mediaUri: Uri? = null
    var mediaKey: String = ""

    var mediaTitle by mutableStateOf("Media")
    var isAudioMode by mutableStateOf(false)
    var isPlaying by mutableStateOf(false)
    var isEnded by mutableStateOf(false)
    var isBuffering by mutableStateOf(true)
    var isSeekable by mutableStateOf(true)
    var isLocked by mutableStateOf(false)
    var isInPip by mutableStateOf(false)
    var positionMs by mutableLongStateOf(0L)
    var durationMs by mutableLongStateOf(0L)
    var playbackRate by mutableFloatStateOf(1.0f)
    var repeatOne by mutableStateOf(false)
    var showRemaining by mutableStateOf(false)
    var hwAccelEnabled by mutableStateOf(true)
    var audioBoostEnabled by mutableStateOf(true)
    var displayUnderNotch by mutableStateOf(true)
    var currentScale by mutableStateOf(MediaPlayer.ScaleType.SURFACE_BEST_FIT)
    var orientationMode by mutableStateOf(VlcOrientationMode.SENSOR)
    var abRepeat by mutableStateOf(AbRepeatState())
    var audioDelayUs by mutableLongStateOf(0L)
    var spuDelayUs by mutableLongStateOf(0L)
    var errorMsg by mutableStateOf("")

    var audioTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    var selectedAudioId by mutableIntStateOf(-1)
    var spuTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    var selectedSpuId by mutableIntStateOf(-1)
    var videoTracks by mutableStateOf<List<VlcTrackUi>>(emptyList())
    var selectedVideoId by mutableIntStateOf(-1)
    var chapters by mutableStateOf<List<VlcChapterUi>>(emptyList())
    var currentChapter by mutableIntStateOf(-1)

    var eqEnabled by mutableStateOf(false)
    var eqPresetNames by mutableStateOf<List<String>>(emptyList())
    var eqSelectedPreset by mutableIntStateOf(0)
    var eqPreAmp by mutableFloatStateOf(0f)
    var eqBandFreqs by mutableStateOf<List<Float>>(emptyList())
    var eqBandAmps by mutableStateOf<List<Float>>(emptyList())

    var sleepEndAtMs by mutableLongStateOf(0L)
    var sleepStopAtEnd by mutableStateOf(false)

    var infoBanner by mutableStateOf<String?>(null)
    var infoBannerSeq by mutableIntStateOf(0)
    var gestureOverlayLabel by mutableStateOf<String?>(null)
    var gestureOverlayPercent by mutableFloatStateOf(-1f)
    var gestureOverlayIsBrightness by mutableStateOf(false)
    var videoWidth by mutableIntStateOf(16)
    var videoHeight by mutableIntStateOf(9)
    var statsSnapshot by mutableStateOf(VlcStatsSnapshot())
    private val inputSamples = ArrayDeque<Float>(40)
    private val demuxSamples = ArrayDeque<Float>(40)

    var activeSheet by mutableStateOf(VlcOverlaySheet.NONE)
    var pendingResumeMs by mutableLongStateOf(0L)

    fun isCurrentlyPlaying(): Boolean = mediaPlayer?.isPlaying == true

    fun currentPlayerVolume(): Int = mediaPlayer?.volume ?: 100

    fun setPlayerVolume(pct: Int) {
        mediaPlayer?.volume = pct
    }

    fun pauseIfPlaying() {
        runCatching {
            if (mediaPlayer?.isPlaying == true) mediaPlayer?.pause()
        }
    }

    fun showTransientInfo(text: String) {
        infoBanner = text
        infoBannerSeq++
    }

    fun initVlcEngine() {
        releaseVlcEngine()
        val options = arrayListOf(
            "--audio-time-stretch",
            "--file-caching=1000",
            "--network-caching=1500",
            "--avcodec-hw=${if (hwAccelEnabled) "any" else "none"}",
            "--freetype-rel-fontsize=16"
        )
        val vlc = LibVLC(appContext, options)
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
            val eventType = event.type
            val bufferingPct = event.buffering
            val seekable = event.seekable
            val lengthChanged = event.lengthChanged
            val timeChanged = event.timeChanged
            val voutCount = event.voutCount
            val runnable = Runnable {
                if (mediaPlayer !== mp) return@Runnable
                handlePlayerEvent(mp, eventType, bufferingPct, seekable, lengthChanged, timeChanged, voutCount)
            }
            if (Looper.myLooper() == Looper.getMainLooper()) {
                runnable.run()
            } else {
                mainHandler.post(runnable)
            }
        }
    }

    private fun handlePlayerEvent(
        mp: MediaPlayer,
        eventType: Int,
        bufferingPct: Float,
        seekable: Boolean,
        lengthChanged: Long,
        timeChanged: Long,
        voutCount: Int
    ) {
        when (eventType) {
            MediaPlayer.Event.Opening -> {
                isBuffering = true
                isEnded = false
            }
            MediaPlayer.Event.Buffering -> {
                isBuffering = bufferingPct < 100f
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
                isSeekable = seekable
            }
            MediaPlayer.Event.LengthChanged -> {
                if (lengthChanged > 0L) durationMs = lengthChanged
            }
            MediaPlayer.Event.TimeChanged -> {
                val t = timeChanged.coerceAtLeast(0L)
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
                if (voutCount > 0) {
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

    fun attachAndStartIfReady(startPositionMs: Long = pendingResumeMs) {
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

        if (uri.authority == "${appContext.packageName}.documents") {
            streamResolveJob = scope.launch {
                try {
                    val resolved = HybridConnectionManager.get(appContext).resolveDocumentStreamingUrl(uri)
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
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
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
            val pfd = appContext.contentResolver.openFileDescriptor(uri, "r")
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
        audioFocusHelper.requestAudioFocus(isAudioMode) { pauseIfPlaying() }
        pendingResumeMs = startPositionMs
        mp.play()
    }

    fun reloadEngineKeepingPosition(newHwAccel: Boolean) {
        val savedPos = positionMs.coerceAtLeast(0L)
        hwAccelEnabled = newHwAccel
        prefs.edit().putBoolean(KEY_HW_ACCEL, newHwAccel).apply()
        pendingResumeMs = savedPos
        initVlcEngine()
        attachAndStartIfReady(startPositionMs = savedPos)
        showTransientInfo(if (newHwAccel) "Hardware acceleration ON" else "Software decoding ON")
    }

    fun refreshTracksAndChapters() {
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

    fun collectStatsSnapshot() {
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

    fun applyCurrentEqualizer() {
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

    fun selectEqualizerPreset(index: Int) {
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

    private fun pruneSubtitleCache(subDir: File) {
        runCatching {
            val now = System.currentTimeMillis()
            val maxAgeMs = 7L * 24L * 60L * 60L * 1000L
            val files = subDir.listFiles()?.filter { it.isFile }?.sortedByDescending { it.lastModified() } ?: return
            files.forEachIndexed { idx, file ->
                if (idx >= 16 || (now - file.lastModified() > maxAgeMs)) {
                    file.delete()
                }
            }
        }
    }

    fun loadExternalSubtitle(uri: Uri) {
        val mp = mediaPlayer ?: return
        scope.launch {
            runCatching {
                val (dest, name) = withContext(Dispatchers.IO) {
                    val subDir = File(appContext.cacheDir, "vlc_subs").apply { mkdirs() }
                    pruneSubtitleCache(subDir)
                    var subName = "subtitle.srt"
                    appContext.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                        if (c.moveToFirst()) {
                            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                            if (idx >= 0 && !c.isNull(idx)) {
                                c.getString(idx)?.takeIf { it.isNotBlank() }?.let { subName = it }
                            }
                        }
                    }
                    val safeName = subName.replace(Regex("[^A-Za-z0-9._-]"), "_")
                    val target = File(subDir, "${System.currentTimeMillis()}_$safeName")
                    appContext.contentResolver.openInputStream(uri)?.use { ins ->
                        FileOutputStream(target).use { outs -> ins.copyTo(outs) }
                    } ?: throw IllegalStateException("Cannot read subtitle file")
                    target to subName
                }
                if (mediaPlayer !== mp) return@runCatching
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
    }

    fun setVideoScaleMode(scale: MediaPlayer.ScaleType) {
        currentScale = scale
        prefs.edit().putInt(KEY_SCALE_ORDINAL, scale.ordinal).apply()
        mediaPlayer?.videoScale = scale
        showTransientInfo(vlcScaleLabel(scale))
    }

    fun cycleMainVideoScale() {
        val mains = MediaPlayer.ScaleType.getMainScaleTypes()
        val idx = mains.indexOf(currentScale)
        val next = mains[(idx + 1).coerceAtLeast(0) % mains.size]
        setVideoScaleMode(next)
    }

    fun togglePlayPause() {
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
            audioFocusHelper.requestAudioFocus(isAudioMode) { pauseIfPlaying() }
            runCatching { mp.play() }
        }
    }

    fun seekToMs(targetMs: Long) {
        val mp = mediaPlayer ?: return
        val clamped = targetMs.coerceAtLeast(0L).let { if (durationMs > 0L) it.coerceAtMost(durationMs) else it }
        runCatching { mp.time = clamped }
        positionMs = clamped
    }

    fun applyPlaybackRate(rate: Float) {
        val clamped = rate.coerceIn(VlcPlayerCore.MIN_SPEED, VlcPlayerCore.MAX_SPEED)
        playbackRate = clamped
        mediaPlayer?.rate = clamped
    }

    fun selectAudioTrack(id: Int) {
        mediaPlayer?.audioTrack = id
        selectedAudioId = id
    }

    fun selectSpuTrack(id: Int) {
        mediaPlayer?.spuTrack = id
        selectedSpuId = id
    }

    fun selectVideoTrack(id: Int) {
        mediaPlayer?.videoTrack = id
        selectedVideoId = id
    }

    fun selectChapter(idx: Int) {
        mediaPlayer?.chapter = idx
        currentChapter = idx
    }

    fun adjustAudioDelay(deltaUs: Long) {
        val next = VlcPlayerCore.computeDelayStepUs(audioDelayUs, deltaUs)
        audioDelayUs = next
        mediaPlayer?.setAudioDelay(next)
    }

    fun resetAudioDelay() {
        audioDelayUs = 0L
        mediaPlayer?.setAudioDelay(0L)
    }

    fun adjustSubDelay(deltaUs: Long) {
        val next = VlcPlayerCore.computeDelayStepUs(spuDelayUs, deltaUs)
        spuDelayUs = next
        mediaPlayer?.setSpuDelay(next)
    }

    fun resetSubDelay() {
        spuDelayUs = 0L
        mediaPlayer?.setSpuDelay(0L)
    }

    fun toggleAudioOnlyMode() {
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
    }

    fun savePlaybackPosition(pos: Long) {
        if (mediaKey.isEmpty()) return
        val toSave = if (durationMs > 0L && pos >= durationMs - VlcPlayerCore.RESUME_END_MARGIN_MS) 0L else pos
        prefs.edit().putLong("pos_$mediaKey", toSave).apply()
    }

    fun releaseVlcEngine() {
        streamResolveJob?.cancel()
        streamResolveJob = null
        mainHandler.removeCallbacksAndMessages(null)
        val mp = mediaPlayer
        val vlc = libVlc
        val media = activeMedia
        val pfd = activePfd
        val wasAttached = viewsAttached

        mediaPlayer = null
        libVlc = null
        activeMedia = null
        activePfd = null
        viewsAttached = false

        if (wasAttached && mp != null) {
            runCatching { mp.detachViews() }
        }
        mp?.setEventListener(null)

        if (mp == null && vlc == null && media == null && pfd == null) return
        teardownExecutor.execute {
            runCatching { mp?.stop() }
            runCatching { media?.release() }
            runCatching { mp?.release() }
            runCatching { vlc?.release() }
            runCatching { pfd?.close() }
        }
    }
}
