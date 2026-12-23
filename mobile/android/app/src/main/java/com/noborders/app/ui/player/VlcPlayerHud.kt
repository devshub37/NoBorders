package com.noborders.app.ui.player

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.R

private const val HUD_JUMP_MS = 10_000L

@Composable
internal fun VlcAudioStage(
    mediaTitle: String,
    isBuffering: Boolean,
    errorMsg: String,
    isEnded: Boolean,
    isPlaying: Boolean,
    onTapStage: () -> Unit
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(horizontal = 32.dp)
            .clickable(onClick = onTapStage),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center
    ) {
        Surface(
            shape = RoundedCornerShape(28.dp),
            color = Color(0xFF1A1A1A),
            border = BorderStroke(1.dp, VlcDivider),
            modifier = Modifier.size(136.dp)
        ) {
            Box(contentAlignment = Alignment.Center) {
                Icon(
                    painter = painterResource(R.drawable.ic_music_note),
                    contentDescription = null,
                    tint = VlcOrange,
                    modifier = Modifier.size(60.dp)
                )
            }
        }
        Spacer(Modifier.height(22.dp))
        Text(
            text = mediaTitle,
            color = Color.White,
            fontSize = 19.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 2,
            overflow = TextOverflow.Ellipsis
        )
        Spacer(Modifier.height(6.dp))
        Text(
            text = if (isBuffering && errorMsg.isEmpty()) "Loading…"
            else if (isEnded) "Finished"
            else if (isPlaying) "Playing audio"
            else "Paused",
            color = VlcTextMuted,
            fontSize = 13.sp
        )
    }
}

@Composable
internal fun BoxScope.VlcPlayerStatusOverlays(
    isInPip: Boolean,
    isBuffering: Boolean,
    errorMsg: String,
    hwAccelEnabled: Boolean,
    fastPlayActive: Boolean,
    gestureOverlayLabel: String?,
    gestureOverlayPercent: Float,
    gestureOverlayIsBrightness: Boolean,
    doubleTapSeekText: String?,
    doubleTapLastDir: Int,
    infoBanner: String?,
    isLocked: Boolean,
    controlsVisible: Boolean,
    onUnlock: () -> Unit,
    onToggleDecodeMode: () -> Unit,
    onClose: () -> Unit
) {
    if (isBuffering && errorMsg.isEmpty() && !isInPip) {
        CircularProgressIndicator(
            color = VlcOrange,
            modifier = Modifier.align(Alignment.Center)
        )
    }

    AnimatedVisibility(
        visible = fastPlayActive && !isInPip,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier.align(Alignment.TopCenter).padding(top = 28.dp)
    ) {
        Surface(
            shape = RoundedCornerShape(999.dp),
            color = VlcHudBg,
            border = BorderStroke(1.dp, VlcOrange)
        ) {
            Text(
                text = "2x  »",
                color = VlcOrange,
                fontWeight = FontWeight.Bold,
                fontSize = 14.sp,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 7.dp)
            )
        }
    }

    AnimatedVisibility(
        visible = gestureOverlayLabel != null && !isInPip,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier.align(Alignment.Center)
    ) {
        Surface(
            shape = RoundedCornerShape(14.dp),
            color = VlcHudBg,
            border = BorderStroke(1.dp, VlcDivider)
        ) {
            Column(
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 12.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    if (gestureOverlayPercent >= 0f) {
                        Icon(
                            painter = painterResource(
                                if (gestureOverlayIsBrightness) R.drawable.ic_vlc_brightness else R.drawable.ic_volume_up
                            ),
                            contentDescription = null,
                            tint = VlcOrange,
                            modifier = Modifier.size(20.dp)
                        )
                    }
                    Text(
                        text = gestureOverlayLabel.orEmpty(),
                        color = Color.White,
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 15.sp,
                        fontFamily = FontFamily.Monospace
                    )
                }
                if (gestureOverlayPercent >= 0f) {
                    LinearProgressIndicator(
                        progress = { gestureOverlayPercent.coerceIn(0f, 1f) },
                        color = VlcOrange,
                        trackColor = Color(0x44FFFFFF),
                        modifier = Modifier.width(140.dp).height(5.dp).clip(RoundedCornerShape(3.dp))
                    )
                }
            }
        }
    }

    AnimatedVisibility(
        visible = doubleTapSeekText != null && !isInPip,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier
            .align(if (doubleTapLastDir < 0) Alignment.CenterStart else Alignment.CenterEnd)
            .padding(horizontal = 36.dp)
    ) {
        Surface(
            shape = CircleShape,
            color = VlcHudBg,
            border = BorderStroke(1.dp, VlcOrange)
        ) {
            Text(
                text = doubleTapSeekText.orEmpty(),
                color = Color.White,
                fontWeight = FontWeight.Bold,
                fontSize = 16.sp,
                modifier = Modifier.padding(horizontal = 20.dp, vertical = 14.dp)
            )
        }
    }

    AnimatedVisibility(
        visible = infoBanner != null && !isInPip && gestureOverlayLabel == null,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier.align(Alignment.TopCenter).padding(top = 74.dp)
    ) {
        Surface(
            shape = RoundedCornerShape(999.dp),
            color = VlcHudBg,
            border = BorderStroke(1.dp, VlcDivider)
        ) {
            Text(
                text = infoBanner.orEmpty(),
                color = Color.White,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp)
            )
        }
    }

    if (errorMsg.isNotEmpty() && !isInPip) {
        Surface(
            shape = RoundedCornerShape(14.dp),
            color = VlcSheetBg,
            border = BorderStroke(1.dp, VlcDivider),
            modifier = Modifier.align(Alignment.Center).padding(horizontal = 24.dp)
        ) {
            Column(
                modifier = Modifier.padding(20.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(12.dp)
            ) {
                Text(errorMsg, color = Color.White, fontSize = 14.5.sp)
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Button(
                        onClick = onToggleDecodeMode,
                        colors = ButtonDefaults.buttonColors(containerColor = VlcOrange, contentColor = Color.Black)
                    ) { Text("Try ${if (hwAccelEnabled) "SW" else "HW"} Decode") }
                    OutlinedButton(
                        onClick = onClose,
                        border = BorderStroke(1.dp, VlcDivider)
                    ) { Text("Close", color = Color.White) }
                }
            }
        }
    }

    AnimatedVisibility(
        visible = isLocked && controlsVisible && !isInPip,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 36.dp)
    ) {
        Surface(
            shape = RoundedCornerShape(999.dp),
            color = VlcHudBg,
            border = BorderStroke(1.dp, VlcOrange),
            modifier = Modifier.clickable(onClick = onUnlock)
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 18.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_vlc_unlock),
                    contentDescription = "Unlock",
                    tint = VlcOrange,
                    modifier = Modifier.size(20.dp)
                )
                Text("Tap to unlock", color = Color.White, fontWeight = FontWeight.Medium, fontSize = 13.5.sp)
            }
        }
    }
}

@Composable
internal fun BoxScope.VlcPlayerTopBar(
    visible: Boolean,
    mediaTitle: String,
    canPip: Boolean,
    isAudioMode: Boolean,
    clockText: String,
    playbackRate: Float,
    sleepRemainingLabel: String?,
    audioDelayUs: Long,
    spuDelayUs: Long,
    eqEnabled: Boolean,
    onBack: () -> Unit,
    onEnterPip: () -> Unit,
    onOpenSheet: (VlcOverlaySheet) -> Unit
) {
    AnimatedVisibility(
        visible = visible,
        enter = fadeIn(),
        exit = fadeOut(),
        modifier = Modifier.align(Alignment.TopCenter)
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .background(Brush.verticalGradient(listOf(Color(0xD9000000), Color.Transparent)))
                .statusBarsPadding()
                .padding(horizontal = 8.dp, vertical = 6.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically
            ) {
                IconButton(onClick = onBack) {
                    Icon(
                        painter = painterResource(R.drawable.ic_vlc_back),
                        contentDescription = "Back",
                        tint = Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }
                Text(
                    text = mediaTitle,
                    color = Color.White,
                    fontSize = 16.5.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f)
                )
                if (canPip && !isAudioMode) {
                    IconButton(onClick = onEnterPip) {
                        Icon(
                            painter = painterResource(R.drawable.ic_vlc_pip),
                            contentDescription = "Picture-in-Picture",
                            tint = Color.White,
                            modifier = Modifier.size(21.dp)
                        )
                    }
                }
                Text(
                    text = clockText,
                    color = Color.White,
                    fontSize = 13.5.sp,
                    modifier = Modifier.padding(end = 10.dp)
                )
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 10.dp, vertical = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                if (playbackRate != 1.0f) {
                    VlcHudChip(VlcPlayerCore.formatRateString(playbackRate)) {
                        onOpenSheet(VlcOverlaySheet.SPEED)
                    }
                }
                if (sleepRemainingLabel != null) {
                    VlcHudChip("Sleep: $sleepRemainingLabel") {
                        onOpenSheet(VlcOverlaySheet.SLEEP_TIMER)
                    }
                }
                if (audioDelayUs != 0L) {
                    VlcHudChip("Audio: ${audioDelayUs / 1000L}ms") {
                        onOpenSheet(VlcOverlaySheet.AUDIO_DELAY)
                    }
                }
                if (spuDelayUs != 0L) {
                    VlcHudChip("Sub: ${spuDelayUs / 1000L}ms") {
                        onOpenSheet(VlcOverlaySheet.SUB_DELAY)
                    }
                }
                if (eqEnabled) {
                    VlcHudChip("EQ") {
                        onOpenSheet(VlcOverlaySheet.EQUALIZER)
                    }
                }
            }
        }
    }
}

@Composable
internal fun BoxScope.VlcPlayerBottomBar(
    visible: Boolean,
    isScrubbing: Boolean,
    scrubFraction: Float,
    positionMs: Long,
    durationMs: Long,
    isSeekable: Boolean,
    showRemaining: Boolean,
    isPlaying: Boolean,
    isEnded: Boolean,
    isAudioMode: Boolean,
    abRepeat: AbRepeatState,
    onSetScrubbing: (Boolean, Float) -> Unit,
    onSeekToMs: (Long) -> Unit,
    onToggleRemaining: () -> Unit,
    onUpdateAbRepeat: (AbRepeatState) -> Unit,
    onLock: () -> Unit,
    onOpenTracks: () -> Unit,
    onTogglePlayPause: () -> Unit,
    onCycleScaleOrEq: () -> Unit,
    onOpenOptions: () -> Unit,
    onInteraction: () -> Unit
) {
    AnimatedVisibility(
        visible = visible,
        enter = fadeIn(),
        exit = fadeOut(),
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
                .background(Brush.verticalGradient(listOf(Color.Transparent, Color(0xE0000000))))
                .navigationBarsPadding()
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            if (abRepeat.active) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.padding(bottom = 4.dp)
                ) {
                    Surface(
                        color = VlcOrange,
                        shape = RoundedCornerShape(999.dp),
                        modifier = Modifier.clickable {
                            onUpdateAbRepeat(abRepeat.setNextMarker(positionMs))
                            onInteraction()
                        }
                    ) {
                        Text(
                            text = when {
                                abRepeat.startMs < 0L -> "Set A"
                                abRepeat.stopMs < 0L -> "Set B (${VlcPlayerCore.millisToString(abRepeat.startMs)})"
                                else -> "A ${VlcPlayerCore.millisToString(abRepeat.startMs)} – B ${VlcPlayerCore.millisToString(abRepeat.stopMs)}"
                            },
                            color = Color.Black,
                            fontWeight = FontWeight.Bold,
                            fontSize = 12.sp,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 5.dp)
                        )
                    }
                    TextButton(
                        onClick = { onUpdateAbRepeat(abRepeat.resetMarkers()) },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                    ) { Text("Reset", color = Color.White, fontSize = 12.sp) }
                    TextButton(
                        onClick = { onUpdateAbRepeat(abRepeat.disable()) },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)
                    ) { Text("Off", color = VlcTextMuted, fontSize = 12.sp) }
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Text(
                    text = VlcPlayerCore.millisToString(displayedPos),
                    color = Color.White,
                    fontSize = 12.5.sp,
                    fontFamily = FontFamily.Monospace
                )
                Text(
                    text = VlcPlayerCore.formatLengthDisplay(displayedPos, durationMs, showRemaining),
                    color = Color.White,
                    fontSize = 12.5.sp,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.clickable {
                        onToggleRemaining()
                        onInteraction()
                    }
                )
            }

            Box(modifier = Modifier.fillMaxWidth()) {
                Slider(
                    value = sliderVal,
                    enabled = isSeekable && durationMs > 0L,
                    onValueChange = { f ->
                        onSetScrubbing(true, f)
                        onInteraction()
                    },
                    onValueChangeFinished = {
                        if (durationMs > 0L) {
                            onSeekToMs((scrubFraction * durationMs).toLong())
                        }
                        onSetScrubbing(false, scrubFraction)
                        onInteraction()
                    },
                    colors = SliderDefaults.colors(
                        thumbColor = VlcOrange,
                        activeTrackColor = VlcOrange,
                        inactiveTrackColor = Color(0x55FFFFFF)
                    ),
                    modifier = Modifier.fillMaxWidth()
                )
                val aFrac = abRepeat.startFraction(durationMs)
                val bFrac = abRepeat.stopFraction(durationMs)
                if (aFrac >= 0f || bFrac >= 0f) {
                    BoxWithConstraints(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(10.dp)
                            .align(Alignment.TopCenter)
                            .padding(horizontal = 8.dp)
                    ) {
                        if (aFrac >= 0f) {
                            Box(
                                modifier = Modifier
                                    .offset(x = maxWidth * aFrac)
                                    .width(3.dp)
                                    .height(10.dp)
                                    .background(VlcOrange)
                            )
                        }
                        if (bFrac >= 0f) {
                            Box(
                                modifier = Modifier
                                    .offset(x = maxWidth * bFrac)
                                    .width(3.dp)
                                    .height(10.dp)
                                    .background(VlcOrange)
                            )
                        }
                    }
                }
            }

            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                IconButton(onClick = onLock) {
                    Icon(
                        painter = painterResource(R.drawable.ic_vlc_lock),
                        contentDescription = "Lock controls",
                        tint = Color.White,
                        modifier = Modifier.size(21.dp)
                    )
                }
                IconButton(onClick = onOpenTracks) {
                    Icon(
                        painter = painterResource(R.drawable.ic_vlc_tracks),
                        contentDescription = "Audio and Subtitles",
                        tint = Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }
                IconButton(onClick = { onSeekToMs(positionMs - HUD_JUMP_MS); onInteraction() }) {
                    Icon(
                        painter = painterResource(R.drawable.ic_replay_10),
                        contentDescription = "Rewind 10 seconds",
                        tint = Color.White,
                        modifier = Modifier.size(26.dp)
                    )
                }
                Box(
                    modifier = Modifier
                        .size(56.dp)
                        .clip(CircleShape)
                        .background(VlcOrange)
                        .clickable {
                            onTogglePlayPause()
                            onInteraction()
                        },
                    contentAlignment = Alignment.Center
                ) {
                    Icon(
                        painter = painterResource(
                            if (isPlaying && !isEnded) R.drawable.ic_pause else R.drawable.ic_play
                        ),
                        contentDescription = if (isPlaying && !isEnded) "Pause" else "Play",
                        tint = Color.Black,
                        modifier = Modifier.size(28.dp)
                    )
                }
                IconButton(onClick = { onSeekToMs(positionMs + HUD_JUMP_MS); onInteraction() }) {
                    Icon(
                        painter = painterResource(R.drawable.ic_forward_10),
                        contentDescription = "Forward 10 seconds",
                        tint = Color.White,
                        modifier = Modifier.size(26.dp)
                    )
                }
                IconButton(onClick = onCycleScaleOrEq) {
                    Icon(
                        painter = painterResource(
                            if (isAudioMode) R.drawable.ic_vlc_equalizer else R.drawable.ic_aspect_fit
                        ),
                        contentDescription = if (isAudioMode) "Equalizer" else "Aspect ratio",
                        tint = Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }
                IconButton(onClick = onOpenOptions) {
                    Icon(
                        painter = painterResource(R.drawable.ic_vlc_more),
                        contentDescription = "More options",
                        tint = Color.White,
                        modifier = Modifier.size(22.dp)
                    )
                }
            }
        }
    }
}

@Composable
internal fun VlcHudChip(text: String, onClick: () -> Unit) {
    Surface(
        shape = RoundedCornerShape(999.dp),
        color = VlcHudBg,
        border = BorderStroke(1.dp, VlcOrange.copy(alpha = 0.65f)),
        modifier = Modifier.clickable(onClick = onClick)
    ) {
        Text(
            text = text,
            color = VlcOrange,
            fontSize = 11.5.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp)
        )
    }
}
