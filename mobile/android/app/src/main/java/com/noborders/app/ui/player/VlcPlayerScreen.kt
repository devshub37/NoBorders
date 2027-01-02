package com.noborders.app.ui.player

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.delay
import org.videolan.libvlc.util.VLCVideoLayout
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

@Composable
internal fun VlcPlayerScreen(
    controller: VlcEngineController,
    canUsePip: Boolean,
    onBack: () -> Unit,
    onEnterPip: () -> Unit,
    onKeepScreenOn: (Boolean) -> Unit,
    onAdjustBrightness: (deltaY: Float, yRangePx: Int) -> Unit,
    onAdjustVolume: (deltaY: Float, yRangePx: Int) -> Unit,
    onToggleNotch: (Boolean) -> Unit,
    onSelectOrientation: (VlcOrientationMode) -> Unit,
    onSaveShowRemaining: (Boolean) -> Unit,
    onSaveAudioBoost: (Boolean) -> Unit
) {
    val ctx = LocalContext.current
    val configuration = LocalConfiguration.current
    val density = LocalDensity.current
    val safetyMarginPx = remember(density) { with(density) { 24.dp.toPx() } }
    val xdpi = remember(configuration) { ctx.resources.displayMetrics.xdpi.coerceAtLeast(120f) }
    val configHeightPx = remember(configuration, density) {
        with(density) { configuration.screenHeightDp.dp.toPx().toInt().coerceAtLeast(1) }
    }
    var yRangePx by remember(configHeightPx) { mutableIntStateOf(configHeightPx) }

    var controlsVisible by remember { mutableStateOf(true) }
    var interactionTick by remember { mutableIntStateOf(0) }
    var isScrubbing by remember { mutableStateOf(false) }
    var scrubFraction by remember { mutableFloatStateOf(0f) }
    var clockText by remember { mutableStateOf("") }
    var sleepRemainingLabel by remember { mutableStateOf<String?>(null) }
    var fastPlayActive by remember { mutableStateOf(false) }
    var doubleTapSeekText by remember { mutableStateOf<String?>(null) }
    var doubleTapSeekSeq by remember { mutableIntStateOf(0) }
    var doubleTapSeekAccum by remember { mutableIntStateOf(0) }
    var doubleTapLastDir by remember { mutableIntStateOf(0) }

    val subtitlePickerLauncher = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) controller.loadExternalSubtitle(uri)
    }

    DisposableEffect(controller.isPlaying, controller.isAudioMode) {
        onKeepScreenOn(!controller.isAudioMode && controller.isPlaying)
        onDispose { onKeepScreenOn(false) }
    }

    LaunchedEffect(
        controlsVisible,
        controller.isPlaying,
        isScrubbing,
        controller.activeSheet,
        controller.isLocked,
        controller.isAudioMode,
        interactionTick
    ) {
        if (!controller.isAudioMode && controlsVisible && controller.isPlaying && !isScrubbing &&
            controller.activeSheet == VlcOverlaySheet.NONE && !controller.isLocked
        ) {
            delay(3600L)
            controlsVisible = false
        }
    }

    LaunchedEffect(controller.infoBannerSeq) {
        if (controller.infoBannerSeq > 0) {
            delay(1800L)
            controller.infoBanner = null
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

    LaunchedEffect(controller.sleepEndAtMs, controller.sleepStopAtEnd, controller.activeSheet) {
        val fmt = SimpleDateFormat("HH:mm", Locale.getDefault())
        while (true) {
            clockText = fmt.format(Date())
            sleepRemainingLabel = when {
                controller.sleepStopAtEnd -> "End of media"
                controller.sleepEndAtMs > 0L -> {
                    val rem = controller.sleepEndAtMs - System.currentTimeMillis()
                    if (rem <= 0L) {
                        controller.sleepEndAtMs = 0L
                        controller.pauseIfPlaying()
                        controller.showTransientInfo("Sleep timer stopped playback")
                        null
                    } else {
                        VlcPlayerCore.millisToString(rem, text = true)
                    }
                }
                else -> null
            }
            if (controller.activeSheet == VlcOverlaySheet.STATS) {
                controller.collectStatsSnapshot()
            }
            delay(1000L)
        }
    }

    LaunchedEffect(controller.isAudioMode) {
        if (controller.isAudioMode || controller.attachedLayout != null) {
            controller.attachAndStartIfReady()
        }
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color.Black)
            .onSizeChanged { size ->
                if (size.height > 0) yRangePx = size.height
            }
    ) {
        if (controller.isAudioMode) {
            VlcAudioStage(
                mediaTitle = controller.mediaTitle,
                isBuffering = controller.isBuffering,
                errorMsg = controller.errorMsg,
                isEnded = controller.isEnded,
                isPlaying = controller.isPlaying,
                onTapStage = {
                    controlsVisible = true
                    interactionTick++
                }
            )
        } else {
            AndroidView(
                factory = { viewCtx ->
                    VLCVideoLayout(viewCtx).also { layout ->
                        controller.attachedLayout = layout
                        controller.attachAndStartIfReady()
                    }
                },
                update = { layout ->
                    if (controller.attachedLayout !== layout) {
                        controller.attachedLayout = layout
                    }
                    controller.attachAndStartIfReady()
                },
                modifier = Modifier.fillMaxSize()
            )
        }

        if (!controller.isInPip && controller.activeSheet == VlcOverlaySheet.NONE) {
            VlcPlayerGestureLayer(
                isLocked = controller.isLocked,
                isAudioMode = controller.isAudioMode,
                isPlaying = controller.isPlaying,
                isSeekable = controller.isSeekable,
                durationMs = controller.durationMs,
                positionMs = controller.positionMs,
                playbackRate = controller.playbackRate,
                currentScale = controller.currentScale,
                safetyMarginPx = safetyMarginPx,
                xdpi = xdpi,
                yRangePx = yRangePx,
                onToggleControls = {
                    controlsVisible = !controlsVisible
                    if (controlsVisible) interactionTick++
                },
                onHideControls = { controlsVisible = false },
                onTouchInteraction = { interactionTick++ },
                onTogglePlayPause = { controller.togglePlayPause() },
                onSeekToMs = { controller.seekToMs(it) },
                onAdjustBrightness = onAdjustBrightness,
                onAdjustVolume = onAdjustVolume,
                onUpdateGestureFeedback = { label, pct ->
                    controller.gestureOverlayLabel = label
                    controller.gestureOverlayPercent = pct
                },
                onSetFastPlay = { active, rate ->
                    fastPlayActive = active
                    controller.applyPlaybackRate(rate)
                },
                onDoubleTapSeekFeedback = { dir ->
                    doubleTapSeekAccum = if (doubleTapLastDir == dir) doubleTapSeekAccum + 10 else 10
                    doubleTapLastDir = dir
                    doubleTapSeekText = if (dir < 0) "-${doubleTapSeekAccum}s" else "+${doubleTapSeekAccum}s"
                    doubleTapSeekSeq++
                },
                onSetVideoScaleMode = { controller.setVideoScaleMode(it) }
            )
        }

        VlcPlayerStatusOverlays(
            isInPip = controller.isInPip,
            isBuffering = controller.isBuffering,
            errorMsg = controller.errorMsg,
            hwAccelEnabled = controller.hwAccelEnabled,
            fastPlayActive = fastPlayActive,
            gestureOverlayLabel = controller.gestureOverlayLabel,
            gestureOverlayPercent = controller.gestureOverlayPercent,
            gestureOverlayIsBrightness = controller.gestureOverlayIsBrightness,
            doubleTapSeekText = doubleTapSeekText,
            doubleTapLastDir = doubleTapLastDir,
            infoBanner = controller.infoBanner,
            isLocked = controller.isLocked,
            controlsVisible = controlsVisible,
            onUnlock = {
                controller.isLocked = false
                controlsVisible = true
                interactionTick++
            },
            onToggleDecodeMode = { controller.reloadEngineKeepingPosition(!controller.hwAccelEnabled) },
            onClose = onBack
        )

        val showHud = !controller.isInPip && !controller.isLocked &&
            (controlsVisible || controller.isAudioMode) &&
            controller.activeSheet == VlcOverlaySheet.NONE
        VlcPlayerTopBar(
            visible = showHud,
            mediaTitle = controller.mediaTitle,
            canPip = canUsePip,
            isAudioMode = controller.isAudioMode,
            clockText = clockText,
            playbackRate = controller.playbackRate,
            sleepRemainingLabel = sleepRemainingLabel,
            audioDelayUs = controller.audioDelayUs,
            spuDelayUs = controller.spuDelayUs,
            eqEnabled = controller.eqEnabled,
            onBack = onBack,
            onEnterPip = onEnterPip,
            onOpenSheet = { controller.activeSheet = it }
        )

        VlcPlayerBottomBar(
            visible = showHud,
            isScrubbing = isScrubbing,
            scrubFraction = scrubFraction,
            positionMs = controller.positionMs,
            durationMs = controller.durationMs,
            isSeekable = controller.isSeekable,
            showRemaining = controller.showRemaining,
            isPlaying = controller.isPlaying,
            isEnded = controller.isEnded,
            isAudioMode = controller.isAudioMode,
            abRepeat = controller.abRepeat,
            onSetScrubbing = { scrubbing, frac ->
                isScrubbing = scrubbing
                scrubFraction = frac
            },
            onSeekToMs = { controller.seekToMs(it) },
            onToggleRemaining = {
                controller.showRemaining = !controller.showRemaining
                onSaveShowRemaining(controller.showRemaining)
            },
            onUpdateAbRepeat = { controller.abRepeat = it },
            onLock = { controller.isLocked = true },
            onOpenTracks = {
                controller.refreshTracksAndChapters()
                controller.activeSheet = VlcOverlaySheet.TRACKS
            },
            onTogglePlayPause = { controller.togglePlayPause() },
            onCycleScaleOrEq = {
                if (controller.isAudioMode) {
                    controller.activeSheet = VlcOverlaySheet.EQUALIZER
                } else {
                    controller.cycleMainVideoScale()
                    interactionTick++
                }
            },
            onOpenOptions = {
                controller.refreshTracksAndChapters()
                controller.activeSheet = VlcOverlaySheet.OPTIONS
            },
            onInteraction = { interactionTick++ }
        )

        if (!controller.isInPip) {
            when (controller.activeSheet) {
                VlcOverlaySheet.OPTIONS -> VlcOptionsSheet(
                    isAudioMode = controller.isAudioMode,
                    hasChapters = controller.chapters.isNotEmpty(),
                    playbackRate = controller.playbackRate,
                    repeatOne = controller.repeatOne,
                    abRepeatActive = controller.abRepeat.active,
                    sleepTimerLabel = sleepRemainingLabel,
                    hwAccelEnabled = controller.hwAccelEnabled,
                    audioBoostEnabled = controller.audioBoostEnabled,
                    eqEnabled = controller.eqEnabled,
                    canPip = canUsePip,
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE },
                    onOpenSpeed = { controller.activeSheet = VlcOverlaySheet.SPEED },
                    onOpenEqualizer = { controller.activeSheet = VlcOverlaySheet.EQUALIZER },
                    onOpenSleepTimer = { controller.activeSheet = VlcOverlaySheet.SLEEP_TIMER },
                    onOpenJumpToTime = { controller.activeSheet = VlcOverlaySheet.JUMP_TO_TIME },
                    onToggleAbRepeat = {
                        controller.abRepeat = if (controller.abRepeat.active) {
                            controller.abRepeat.disable()
                        } else {
                            controller.abRepeat.enable()
                        }
                        controller.activeSheet = VlcOverlaySheet.NONE
                    },
                    onOpenChapters = { controller.activeSheet = VlcOverlaySheet.CHAPTERS },
                    onToggleRepeat = {
                        controller.repeatOne = !controller.repeatOne
                        controller.showTransientInfo(if (controller.repeatOne) "Repeat: On" else "Repeat: Off")
                        controller.activeSheet = VlcOverlaySheet.NONE
                    },
                    onOpenAudioDelay = { controller.activeSheet = VlcOverlaySheet.AUDIO_DELAY },
                    onOpenSubDelay = { controller.activeSheet = VlcOverlaySheet.SUB_DELAY },
                    onPickSubtitle = {
                        controller.activeSheet = VlcOverlaySheet.NONE
                        subtitlePickerLauncher.launch(arrayOf("*/*"))
                    },
                    onToggleAudioOnly = {
                        controller.toggleAudioOnlyMode()
                        controller.activeSheet = VlcOverlaySheet.NONE
                    },
                    onToggleHwAccel = {
                        controller.activeSheet = VlcOverlaySheet.NONE
                        controller.reloadEngineKeepingPosition(!controller.hwAccelEnabled)
                    },
                    onToggleAudioBoost = {
                        controller.audioBoostEnabled = !controller.audioBoostEnabled
                        onSaveAudioBoost(controller.audioBoostEnabled)
                        if (!controller.audioBoostEnabled && controller.currentPlayerVolume() > 100) {
                            controller.setPlayerVolume(100)
                        }
                        controller.showTransientInfo(
                            if (controller.audioBoostEnabled) "Audio boost 200% ON" else "Audio boost capped at 100%"
                        )
                        controller.activeSheet = VlcOverlaySheet.NONE
                    },
                    onEnterPip = {
                        controller.activeSheet = VlcOverlaySheet.NONE
                        onEnterPip()
                    },
                    onOpenStats = {
                        controller.collectStatsSnapshot()
                        controller.activeSheet = VlcOverlaySheet.STATS
                    },
                    onLockControls = {
                        controller.activeSheet = VlcOverlaySheet.NONE
                        controller.isLocked = true
                    },
                    onOpenOrientation = { controller.activeSheet = VlcOverlaySheet.ORIENTATION },
                    onOpenResize = { controller.activeSheet = VlcOverlaySheet.RESIZE }
                )

                VlcOverlaySheet.TRACKS -> VlcTracksSheet(
                    audioTracks = controller.audioTracks,
                    selectedAudioId = controller.selectedAudioId,
                    spuTracks = controller.spuTracks,
                    selectedSpuId = controller.selectedSpuId,
                    videoTracks = controller.videoTracks,
                    selectedVideoId = controller.selectedVideoId,
                    onSelectAudio = { controller.selectAudioTrack(it) },
                    onSelectSpu = { controller.selectSpuTrack(it) },
                    onSelectVideo = { controller.selectVideoTrack(it) },
                    onOpenAudioDelay = { controller.activeSheet = VlcOverlaySheet.AUDIO_DELAY },
                    onOpenSubDelay = { controller.activeSheet = VlcOverlaySheet.SUB_DELAY },
                    onPickSubtitle = {
                        controller.activeSheet = VlcOverlaySheet.NONE
                        subtitlePickerLauncher.launch(arrayOf("*/*"))
                    },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.SPEED -> VlcSpeedSheet(
                    currentRate = controller.playbackRate,
                    onSetRate = { controller.applyPlaybackRate(it) },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.RESIZE -> VlcResizeSheet(
                    currentScale = controller.currentScale,
                    displayUnderNotch = controller.displayUnderNotch,
                    onSelectScale = { controller.setVideoScaleMode(it) },
                    onToggleNotch = onToggleNotch,
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.ORIENTATION -> VlcOrientationSheet(
                    currentMode = controller.orientationMode,
                    onSelectMode = onSelectOrientation,
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.EQUALIZER -> VlcEqualizerSheet(
                    enabled = controller.eqEnabled,
                    presetNames = controller.eqPresetNames,
                    selectedPreset = controller.eqSelectedPreset,
                    preAmp = controller.eqPreAmp,
                    bandFreqs = controller.eqBandFreqs,
                    bandAmps = controller.eqBandAmps,
                    onToggleEnabled = { on ->
                        controller.eqEnabled = on
                        controller.applyCurrentEqualizer()
                    },
                    onSelectPreset = { idx -> controller.selectEqualizerPreset(idx) },
                    onChangePreAmp = { p ->
                        controller.eqPreAmp = p
                        controller.applyCurrentEqualizer()
                    },
                    onChangeBand = { bandIdx, amp ->
                        controller.eqBandAmps = controller.eqBandAmps.toMutableList().also {
                            if (bandIdx in it.indices) it[bandIdx] = amp
                        }
                        controller.applyCurrentEqualizer()
                    },
                    onReset = {
                        controller.eqPreAmp = 0f
                        controller.eqBandAmps = List(controller.eqBandFreqs.size) { 0f }
                        controller.applyCurrentEqualizer()
                    },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.SLEEP_TIMER -> VlcSleepTimerSheet(
                    activeLabel = sleepRemainingLabel,
                    onSetMinutes = { mins ->
                        controller.sleepStopAtEnd = false
                        controller.sleepEndAtMs = System.currentTimeMillis() + mins * 60_000L
                        controller.showTransientInfo("Sleep timer set for ${mins}m")
                    },
                    onStopAtEnd = {
                        controller.sleepEndAtMs = 0L
                        controller.sleepStopAtEnd = true
                        controller.showTransientInfo("Will stop at end of media")
                    },
                    onCancelTimer = {
                        controller.sleepEndAtMs = 0L
                        controller.sleepStopAtEnd = false
                        controller.showTransientInfo("Sleep timer cancelled")
                    },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.JUMP_TO_TIME -> VlcJumpToTimeSheet(
                    durationMs = controller.durationMs,
                    currentPosMs = controller.positionMs,
                    onJumpToMs = { controller.seekToMs(it) },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.CHAPTERS -> VlcChaptersSheet(
                    chapters = controller.chapters,
                    currentChapter = controller.currentChapter,
                    onSelectChapter = { controller.selectChapter(it) },
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.STATS -> VlcStatsOverlay(
                    stats = controller.statsSnapshot,
                    onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE }
                )

                VlcOverlaySheet.AUDIO_DELAY -> Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .clickable { controller.activeSheet = VlcOverlaySheet.NONE },
                    contentAlignment = Alignment.BottomCenter
                ) {
                    VlcDelayBar(
                        title = "Audio delay",
                        delayUs = controller.audioDelayUs,
                        onAdjustDeltaUs = { controller.adjustAudioDelay(it) },
                        onReset = { controller.resetAudioDelay() },
                        onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE },
                        modifier = Modifier.navigationBarsPadding().padding(bottom = 28.dp)
                    )
                }

                VlcOverlaySheet.SUB_DELAY -> Box(
                    modifier = Modifier
                        .fillMaxSize()
                        .clickable { controller.activeSheet = VlcOverlaySheet.NONE },
                    contentAlignment = Alignment.BottomCenter
                ) {
                    VlcDelayBar(
                        title = "Subtitle delay",
                        delayUs = controller.spuDelayUs,
                        onAdjustDeltaUs = { controller.adjustSubDelay(it) },
                        onReset = { controller.resetSubDelay() },
                        onDismiss = { controller.activeSheet = VlcOverlaySheet.NONE },
                        modifier = Modifier.navigationBarsPadding().padding(bottom = 28.dp)
                    )
                }

                VlcOverlaySheet.NONE -> {}
            }
        }
    }
}
