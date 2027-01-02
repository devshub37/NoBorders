package com.noborders.app.ui.player

import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.input.pointer.positionChange
import org.videolan.libvlc.MediaPlayer
import kotlin.math.abs

private enum class VlcGestureMode {
    NONE, BRIGHTNESS, VOLUME, SEEK, FASTPLAY, PINCH
}

private const val DOUBLE_TAP_JUMP_MS = 10_000L

@Composable
internal fun VlcPlayerGestureLayer(
    isLocked: Boolean,
    isAudioMode: Boolean,
    isPlaying: Boolean,
    isSeekable: Boolean,
    durationMs: Long,
    positionMs: Long,
    playbackRate: Float,
    currentScale: MediaPlayer.ScaleType,
    safetyMarginPx: Float,
    xdpi: Float,
    yRangePx: Int,
    onToggleControls: () -> Unit,
    onHideControls: () -> Unit,
    onTouchInteraction: () -> Unit,
    onTogglePlayPause: () -> Unit,
    onSeekToMs: (Long) -> Unit,
    onAdjustBrightness: (deltaY: Float, yRangePx: Int) -> Unit,
    onAdjustVolume: (deltaY: Float, yRangePx: Int) -> Unit,
    onUpdateGestureFeedback: (label: String?, percent: Float) -> Unit,
    onSetFastPlay: (active: Boolean, rate: Float) -> Unit,
    onDoubleTapSeekFeedback: (dir: Int) -> Unit,
    onSetVideoScaleMode: (MediaPlayer.ScaleType) -> Unit
) {
    var lastTapAtMs by remember { mutableLongStateOf(0L) }
    var lastTapX by remember { mutableFloatStateOf(0f) }

    val currentIsPlaying by rememberUpdatedState(isPlaying)
    val currentPositionMs by rememberUpdatedState(positionMs)
    val currentPlaybackRate by rememberUpdatedState(playbackRate)
    val currentVideoScale by rememberUpdatedState(currentScale)
    val currentIsLocked by rememberUpdatedState(isLocked)
    val currentIsAudioMode by rememberUpdatedState(isAudioMode)
    val currentIsSeekable by rememberUpdatedState(isSeekable)
    val currentDurationMs by rememberUpdatedState(durationMs)
    val currentSafetyMarginPx by rememberUpdatedState(safetyMarginPx)
    val currentXdpi by rememberUpdatedState(xdpi)
    val currentYRangePx by rememberUpdatedState(yRangePx)

    val latestOnToggleControls by rememberUpdatedState(onToggleControls)
    val latestOnHideControls by rememberUpdatedState(onHideControls)
    val latestOnTouchInteraction by rememberUpdatedState(onTouchInteraction)
    val latestOnTogglePlayPause by rememberUpdatedState(onTogglePlayPause)
    val latestOnSeekToMs by rememberUpdatedState(onSeekToMs)
    val latestOnAdjustBrightness by rememberUpdatedState(onAdjustBrightness)
    val latestOnAdjustVolume by rememberUpdatedState(onAdjustVolume)
    val latestOnUpdateGestureFeedback by rememberUpdatedState(onUpdateGestureFeedback)
    val latestOnSetFastPlay by rememberUpdatedState(onSetFastPlay)
    val latestOnDoubleTapSeekFeedback by rememberUpdatedState(onDoubleTapSeekFeedback)
    val latestOnSetVideoScaleMode by rememberUpdatedState(onSetVideoScaleMode)

    Box(
        modifier = Modifier
            .fillMaxSize()
            .pointerInput(isLocked, isAudioMode, durationMs, isSeekable) {
                val touchSlop = viewConfiguration.touchSlop
                awaitEachGesture {
                    val down = awaitFirstDown(requireUnconsumed = false)
                    val downX = down.position.x
                    val downY = down.position.y
                    val w = size.width.toFloat().coerceAtLeast(1f)
                    val h = size.height.toFloat().coerceAtLeast(1f)
                    val inSafeBounds = downX in currentSafetyMarginPx..(w - currentSafetyMarginPx) &&
                        downY in currentSafetyMarginPx..(h - currentSafetyMarginPx)

                    var gestureMode = VlcGestureMode.NONE
                    var lastX = downX
                    var lastY = downY
                    var totalDx = 0f
                    var totalDy = 0f
                    var savedRateForFastPlay = currentPlaybackRate
                    var pendingSeekJumpMs = 0
                    val downTime = System.currentTimeMillis()
                    var multiTouch = false
                    var longPressedFastPlay = false

                    while (true) {
                        val event = awaitPointerEvent(PointerEventPass.Main)
                        val activePointers = event.changes.filter { it.pressed }

                        if (activePointers.isEmpty()) {
                            val elapsed = System.currentTimeMillis() - downTime
                            if (longPressedFastPlay) {
                                latestOnSetFastPlay(false, savedRateForFastPlay)
                            } else if (gestureMode == VlcGestureMode.SEEK && pendingSeekJumpMs != 0 && currentIsSeekable) {
                                latestOnSeekToMs(currentPositionMs + pendingSeekJumpMs)
                                latestOnUpdateGestureFeedback(null, -1f)
                            } else if (gestureMode == VlcGestureMode.BRIGHTNESS || gestureMode == VlcGestureMode.VOLUME) {
                                latestOnUpdateGestureFeedback(null, -1f)
                            } else if (!multiTouch && gestureMode == VlcGestureMode.NONE && elapsed < 350L && abs(totalDx) < touchSlop && abs(totalDy) < touchSlop) {
                                if (currentIsLocked) {
                                    latestOnToggleControls()
                                    latestOnTouchInteraction()
                                } else {
                                    val now = System.currentTimeMillis()
                                    val isDoubleTap = (now - lastTapAtMs) < 280L && abs(downX - lastTapX) < w * 0.22f
                                    if (isDoubleTap) {
                                        lastTapAtMs = 0L
                                        when {
                                            downX < w * 0.28f && currentIsSeekable -> {
                                                latestOnSeekToMs(currentPositionMs - DOUBLE_TAP_JUMP_MS)
                                                latestOnDoubleTapSeekFeedback(-1)
                                            }
                                            downX > w * 0.72f && currentIsSeekable -> {
                                                latestOnSeekToMs(currentPositionMs + DOUBLE_TAP_JUMP_MS)
                                                latestOnDoubleTapSeekFeedback(1)
                                            }
                                            else -> {
                                                latestOnTogglePlayPause()
                                                latestOnTouchInteraction()
                                            }
                                        }
                                    } else {
                                        lastTapAtMs = now
                                        lastTapX = downX
                                        latestOnToggleControls()
                                    }
                                }
                            }
                            break
                        }

                        if (activePointers.size >= 2 && !currentIsLocked && !currentIsAudioMode) {
                            multiTouch = true
                            gestureMode = VlcGestureMode.PINCH
                            val zoom = event.calculateZoom()
                            if (zoom > 1.12f && currentVideoScale != MediaPlayer.ScaleType.SURFACE_FIT_SCREEN) {
                                latestOnSetVideoScaleMode(MediaPlayer.ScaleType.SURFACE_FIT_SCREEN)
                            } else if (zoom < 0.88f && currentVideoScale == MediaPlayer.ScaleType.SURFACE_FIT_SCREEN) {
                                latestOnSetVideoScaleMode(MediaPlayer.ScaleType.SURFACE_BEST_FIT)
                            }
                            event.changes.forEach { it.consume() }
                            continue
                        }

                        val p = activePointers.first()
                        val delta = p.positionChange()
                        totalDx += delta.x
                        totalDy += delta.y
                        lastX = p.position.x
                        lastY = p.position.y

                        if (currentIsLocked || currentIsAudioMode) continue

                        if (gestureMode == VlcGestureMode.NONE && inSafeBounds &&
                            System.currentTimeMillis() - downTime > 260L &&
                            abs(totalDx) < touchSlop && abs(totalDy) < touchSlop && currentIsPlaying
                        ) {
                            savedRateForFastPlay = currentPlaybackRate
                            longPressedFastPlay = true
                            gestureMode = VlcGestureMode.FASTPLAY
                            latestOnSetFastPlay(true, 2.0f)
                            latestOnHideControls()
                            continue
                        }

                        if (gestureMode == VlcGestureMode.FASTPLAY) continue

                        if (gestureMode == VlcGestureMode.NONE && inSafeBounds && (abs(totalDx) > touchSlop * 1.4f || abs(totalDy) > touchSlop * 1.4f)) {
                            val coef = if (abs(totalDx) < 0.01f) 99f else abs(totalDy / totalDx)
                            gestureMode = if (coef > 2f) {
                                when {
                                    downX < w * 3f / 7f -> VlcGestureMode.BRIGHTNESS
                                    downX > w * 4f / 7f -> VlcGestureMode.VOLUME
                                    else -> VlcGestureMode.NONE
                                }
                            } else if (currentIsSeekable && currentDurationMs > 0L) {
                                VlcGestureMode.SEEK
                            } else {
                                VlcGestureMode.NONE
                            }
                            if (gestureMode != VlcGestureMode.NONE) latestOnHideControls()
                        }

                        when (gestureMode) {
                            VlcGestureMode.BRIGHTNESS -> {
                                latestOnAdjustBrightness(delta.y, currentYRangePx)
                                p.consume()
                            }
                            VlcGestureMode.VOLUME -> {
                                latestOnAdjustVolume(delta.y, currentYRangePx)
                                p.consume()
                            }
                            VlcGestureMode.SEEK -> {
                                val gestureSizeCm = totalDx / currentXdpi * 2.54f
                                val vCoef = (((abs(downY - lastY) / currentXdpi) + 0.5f) * 2f).toInt().coerceAtLeast(1)
                                pendingSeekJumpMs = VlcPlayerCore.computeSwipeSeekJumpMs(
                                    gestureSizeCm = gestureSizeCm,
                                    verticalCoef = vCoef,
                                    currentTimeMs = currentPositionMs,
                                    lengthMs = currentDurationMs
                                )
                                val target = (currentPositionMs + pendingSeekJumpMs).coerceIn(0L, currentDurationMs)
                                val signPrefix = if (pendingSeekJumpMs >= 0) "+" else ""
                                latestOnUpdateGestureFeedback(
                                    "$signPrefix${VlcPlayerCore.millisToString(pendingSeekJumpMs.toLong())} (${VlcPlayerCore.millisToString(target)})",
                                    -1f
                                )
                                p.consume()
                            }
                            else -> {}
                        }
                    }
                }
            }
    )
}
