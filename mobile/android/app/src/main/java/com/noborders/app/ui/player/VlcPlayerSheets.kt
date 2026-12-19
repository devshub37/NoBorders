package com.noborders.app.ui.player

import androidx.annotation.DrawableRes
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.R
import org.videolan.libvlc.MediaPlayer
import java.util.Locale
import kotlin.math.roundToInt

// Official VLC-Android player palette (from application/resources/src/main/res/values/colors.xml)
val VlcOrange = Color(0xFFFF8800)
val VlcOrangeSoft = Color(0x33FF8800)
val VlcHudBg = Color(0xC0141414)
val VlcSheetBg = Color(0xF01C1C1C)
val VlcCardBg = Color(0xFF282828)
val VlcDivider = Color(0x28FFFFFF)
val VlcTextMuted = Color(0xFFB8B8B8)
val VlcStatsBlue = Color(0xFF42A5F5)
val VlcStatsPink = Color(0xFFEC407A)

data class VlcTrackUi(
    val id: Int,
    val name: String
)

data class VlcChapterUi(
    val index: Int,
    val name: String,
    val timeOffsetMs: Long,
    val durationMs: Long
)

data class VlcStatsSnapshot(
    val inputBitrateSamples: List<Float> = emptyList(),
    val demuxBitrateSamples: List<Float> = emptyList(),
    val currentInputBitrate: Float = 0f,
    val currentDemuxBitrate: Float = 0f,
    val readBytes: Long = 0L,
    val demuxReadBytes: Long = 0L,
    val decodedVideo: Int = 0,
    val displayedPictures: Int = 0,
    val lostPictures: Int = 0,
    val decodedAudio: Int = 0,
    val lostAbuffers: Int = 0,
    val demuxCorrupted: Int = 0,
    val tracks: List<VlcTrackInfoUi> = emptyList()
)

data class VlcTrackInfoUi(
    val typeLabel: String,
    val details: List<Pair<String, String>>
)

data class VlcScaleEntry(
    val type: MediaPlayer.ScaleType,
    val label: String
)

val VlcAllScaleEntries: List<VlcScaleEntry> = listOf(
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_BEST_FIT, "Best fit"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_FIT_SCREEN, "Fit screen"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_FILL, "Fill"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_16_9, "16:9"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_4_3, "4:3"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_16_10, "16:10"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_2_1, "2:1"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_221_1, "2.21:1"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_235_1, "2.35:1"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_239_1, "2.39:1"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_5_4, "5:4"),
    VlcScaleEntry(MediaPlayer.ScaleType.SURFACE_ORIGINAL, "Center")
)

fun vlcScaleLabel(scale: MediaPlayer.ScaleType): String =
    VlcAllScaleEntries.firstOrNull { it.type == scale }?.label ?: "Best fit"

@Composable
private fun VlcSheetContainer(
    title: String,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit
) {
    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(Color(0x66000000))
            .clickable(onClick = onDismiss),
        contentAlignment = Alignment.BottomCenter
    ) {
        Surface(
            color = VlcSheetBg,
            shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp),
            border = BorderStroke(1.dp, VlcDivider),
            modifier = modifier
                .fillMaxWidth()
                .widthIn(max = 560.dp)
                .heightIn(max = 520.dp)
                .clickable(enabled = false) {}
        ) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .navigationBarsPadding()
                    .padding(horizontal = 18.dp, vertical = 14.dp)
            ) {
                Box(
                    modifier = Modifier
                        .align(Alignment.CenterHorizontally)
                        .width(38.dp)
                        .height(4.dp)
                        .clip(RoundedCornerShape(2.dp))
                        .background(Color(0x55FFFFFF))
                )
                Spacer(Modifier.height(10.dp))
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(
                        text = title,
                        color = Color.White,
                        fontSize = 17.sp,
                        fontWeight = FontWeight.SemiBold
                    )
                    IconButton(onClick = onDismiss, modifier = Modifier.size(32.dp)) {
                        Icon(
                            painter = painterResource(R.drawable.ic_vlc_close),
                            contentDescription = "Close",
                            tint = VlcTextMuted,
                            modifier = Modifier.size(18.dp)
                        )
                    }
                }
                Spacer(Modifier.height(8.dp))
                HorizontalDivider(color = VlcDivider)
                Spacer(Modifier.height(10.dp))
                content()
            }
        }
    }
}

@Composable
private fun VlcOptionRow(
    @DrawableRes iconRes: Int,
    label: String,
    subtitle: String? = null,
    active: Boolean = false,
    onClick: () -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(if (active) VlcOrangeSoft else Color.Transparent)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(14.dp)
    ) {
        Icon(
            painter = painterResource(iconRes),
            contentDescription = null,
            tint = if (active) VlcOrange else Color.White,
            modifier = Modifier.size(22.dp)
        )
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = label,
                color = if (active) VlcOrange else Color.White,
                fontSize = 14.5.sp,
                fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal
            )
            if (!subtitle.isNullOrBlank()) {
                Text(
                    text = subtitle,
                    color = VlcTextMuted,
                    fontSize = 12.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis
                )
            }
        }
    }
}

/** VLC Advanced Options Sheet (player_options.xml). */
@Composable
fun VlcOptionsSheet(
    isAudioMode: Boolean,
    hasChapters: Boolean,
    playbackRate: Float,
    repeatOne: Boolean,
    abRepeatActive: Boolean,
    sleepTimerLabel: String?,
    hwAccelEnabled: Boolean,
    audioBoostEnabled: Boolean,
    eqEnabled: Boolean,
    canPip: Boolean,
    onDismiss: () -> Unit,
    onOpenSpeed: () -> Unit,
    onOpenEqualizer: () -> Unit,
    onOpenSleepTimer: () -> Unit,
    onOpenJumpToTime: () -> Unit,
    onToggleAbRepeat: () -> Unit,
    onOpenChapters: () -> Unit,
    onToggleRepeat: () -> Unit,
    onOpenAudioDelay: () -> Unit,
    onOpenSubDelay: () -> Unit,
    onPickSubtitle: () -> Unit,
    onToggleAudioOnly: () -> Unit,
    onToggleHwAccel: () -> Unit,
    onToggleAudioBoost: () -> Unit,
    onEnterPip: () -> Unit,
    onOpenStats: () -> Unit,
    onLockControls: () -> Unit,
    onOpenOrientation: () -> Unit,
    onOpenResize: () -> Unit
) {
    VlcSheetContainer(title = "Playback options", onDismiss = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_speed,
                label = "Playback speed",
                subtitle = VlcPlayerCore.formatRateString(playbackRate),
                active = playbackRate != 1.0f,
                onClick = onOpenSpeed
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_equalizer,
                label = "Equalizer",
                subtitle = if (eqEnabled) "Active" else "Off",
                active = eqEnabled,
                onClick = onOpenEqualizer
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_sleep,
                label = "Sleep timer",
                subtitle = sleepTimerLabel ?: "Off",
                active = sleepTimerLabel != null,
                onClick = onOpenSleepTimer
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_jump,
                label = "Jump to time",
                onClick = onOpenJumpToTime
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_repeat,
                label = "A–B repeat",
                subtitle = if (abRepeatActive) "Active (tap to disable)" else "Loop a custom segment",
                active = abRepeatActive,
                onClick = onToggleAbRepeat
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_repeat,
                label = "Repeat mode",
                subtitle = if (repeatOne) "Repeat current media" else "Off",
                active = repeatOne,
                onClick = onToggleRepeat
            )
            if (hasChapters) {
                VlcOptionRow(
                    iconRes = R.drawable.ic_vlc_chapters,
                    label = "Chapters",
                    onClick = onOpenChapters
                )
            }
            HorizontalDivider(color = VlcDivider, modifier = Modifier.padding(vertical = 6.dp))
            VlcOptionRow(
                iconRes = R.drawable.ic_volume_up,
                label = "Audio delay",
                onClick = onOpenAudioDelay
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_tracks,
                label = "Subtitle delay",
                onClick = onOpenSubDelay
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_folder,
                label = "Select subtitle file",
                subtitle = ".srt, .ass, .ssa, .vtt, .sub",
                onClick = onPickSubtitle
            )
            HorizontalDivider(color = VlcDivider, modifier = Modifier.padding(vertical = 6.dp))
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_headphones,
                label = if (isAudioMode) "Return to video view" else "Play as audio",
                subtitle = if (isAudioMode) "Audio-only mode active" else "Listen with screen dimmed",
                active = isAudioMode,
                onClick = onToggleAudioOnly
            )
            if (!isAudioMode) {
                VlcOptionRow(
                    iconRes = R.drawable.ic_aspect_fit,
                    label = "Aspect ratio / Zoom",
                    onClick = onOpenResize
                )
                VlcOptionRow(
                    iconRes = R.drawable.ic_vlc_rotate,
                    label = "Orientation",
                    onClick = onOpenOrientation
                )
            }
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_hw,
                label = "Hardware acceleration",
                subtitle = if (hwAccelEnabled) "Enabled (auto)" else "Disabled (software decode)",
                active = hwAccelEnabled,
                onClick = onToggleHwAccel
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_volume_up,
                label = "Audio boost up to 200%",
                subtitle = if (audioBoostEnabled) "Enabled" else "Limited to 100%",
                active = audioBoostEnabled,
                onClick = onToggleAudioBoost
            )
            if (canPip && !isAudioMode) {
                VlcOptionRow(
                    iconRes = R.drawable.ic_vlc_pip,
                    label = "Picture-in-Picture",
                    onClick = onEnterPip
                )
            }
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_lock,
                label = "Lock controls",
                onClick = onLockControls
            )
            VlcOptionRow(
                iconRes = R.drawable.ic_vlc_info,
                label = "Playback information",
                subtitle = "Codecs, bitrate graph & stats",
                onClick = onOpenStats
            )
            Spacer(Modifier.height(8.dp))
        }
    }
}

/** VLC Audio / Video / Subtitle Tracks Sheet (VideoTracksDialog.kt). */
@Composable
fun VlcTracksSheet(
    audioTracks: List<VlcTrackUi>,
    selectedAudioId: Int,
    spuTracks: List<VlcTrackUi>,
    selectedSpuId: Int,
    videoTracks: List<VlcTrackUi>,
    selectedVideoId: Int,
    onSelectAudio: (Int) -> Unit,
    onSelectSpu: (Int) -> Unit,
    onSelectVideo: (Int) -> Unit,
    onOpenAudioDelay: () -> Unit,
    onOpenSubDelay: () -> Unit,
    onPickSubtitle: () -> Unit,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Audio & Subtitles", onDismiss = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            // Audio Tracks
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text("Audio track", color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
                TextButton(onClick = onOpenAudioDelay, contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)) {
                    Text("Delay", color = VlcTextMuted, fontSize = 12.sp)
                }
            }
            if (audioTracks.isEmpty()) {
                Text("No audio tracks found", color = VlcTextMuted, fontSize = 13.sp, modifier = Modifier.padding(start = 8.dp))
            } else {
                audioTracks.forEach { t ->
                    VlcTrackRow(
                        name = t.name,
                        selected = t.id == selectedAudioId,
                        onClick = { onSelectAudio(t.id) }
                    )
                }
            }

            HorizontalDivider(color = VlcDivider, modifier = Modifier.padding(vertical = 4.dp))

            // Subtitle Tracks
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Text("Subtitles", color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
                Row {
                    TextButton(onClick = onOpenSubDelay, contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)) {
                        Text("Delay", color = VlcTextMuted, fontSize = 12.sp)
                    }
                    TextButton(onClick = onPickSubtitle, contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp)) {
                        Text("Select file", color = VlcOrange, fontSize = 12.sp)
                    }
                }
            }
            if (spuTracks.isEmpty()) {
                Text("No embedded subtitles", color = VlcTextMuted, fontSize = 13.sp, modifier = Modifier.padding(start = 8.dp))
            } else {
                spuTracks.forEach { t ->
                    VlcTrackRow(
                        name = t.name,
                        selected = t.id == selectedSpuId,
                        onClick = { onSelectSpu(t.id) }
                    )
                }
            }

            // Video Tracks (when multiple exist)
            if (videoTracks.size > 2) {
                HorizontalDivider(color = VlcDivider, modifier = Modifier.padding(vertical = 4.dp))
                Text("Video track", color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
                videoTracks.forEach { t ->
                    VlcTrackRow(
                        name = t.name,
                        selected = t.id == selectedVideoId,
                        onClick = { onSelectVideo(t.id) }
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
        }
    }
}

@Composable
private fun VlcTrackRow(name: String, selected: Boolean, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(8.dp))
            .background(if (selected) VlcOrangeSoft else Color.Transparent)
            .clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.SpaceBetween
    ) {
        Text(
            text = name,
            color = if (selected) VlcOrange else Color.White,
            fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
            fontSize = 14.sp,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.weight(1f)
        )
        if (selected) {
            Box(
                modifier = Modifier
                    .size(9.dp)
                    .clip(CircleShape)
                    .background(VlcOrange)
            )
        }
    }
}

/** VLC Playback Speed Sheet (PlaybackSpeedDialog.kt). */
@Composable
fun VlcSpeedSheet(
    currentRate: Float,
    onSetRate: (Float) -> Unit,
    onDismiss: () -> Unit
) {
    val progress = VlcPlayerCore.rateToSpeedProgress(currentRate)
    val presets = remember { listOf(0.5f, 0.8f, 1.0f, 1.25f, 1.5f, 2.0f) }

    VlcSheetContainer(title = "Playback speed", onDismiss = onDismiss) {
        Column(
            modifier = Modifier.fillMaxWidth(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(18.dp)
            ) {
                OutlinedButton(
                    onClick = { onSetRate((currentRate - 0.05f).coerceIn(VlcPlayerCore.MIN_SPEED, VlcPlayerCore.MAX_SPEED)) },
                    border = BorderStroke(1.dp, VlcDivider),
                    shape = CircleShape,
                    contentPadding = PaddingValues(0.dp),
                    modifier = Modifier.size(40.dp)
                ) { Text("−", color = Color.White, fontSize = 20.sp) }

                Text(
                    text = VlcPlayerCore.formatRateString(currentRate),
                    color = VlcOrange,
                    fontSize = 28.sp,
                    fontWeight = FontWeight.Bold,
                    modifier = Modifier.clickable { onSetRate(1.0f) }
                )

                OutlinedButton(
                    onClick = { onSetRate((currentRate + 0.05f).coerceIn(VlcPlayerCore.MIN_SPEED, VlcPlayerCore.MAX_SPEED)) },
                    border = BorderStroke(1.dp, VlcDivider),
                    shape = CircleShape,
                    contentPadding = PaddingValues(0.dp),
                    modifier = Modifier.size(40.dp)
                ) { Text("+", color = Color.White, fontSize = 20.sp) }
            }

            Slider(
                value = progress.toFloat(),
                valueRange = 0f..200f,
                onValueChange = { p ->
                    onSetRate(VlcPlayerCore.speedProgressToRate(p.roundToInt()))
                },
                colors = SliderDefaults.colors(
                    thumbColor = VlcOrange,
                    activeTrackColor = VlcOrange,
                    inactiveTrackColor = Color(0x44FFFFFF)
                ),
                modifier = Modifier.fillMaxWidth()
            )
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text("0.25x", color = VlcTextMuted, fontSize = 11.sp)
                Text("1.0x (tap value to reset)", color = VlcTextMuted, fontSize = 11.sp)
                Text("8.0x", color = VlcTextMuted, fontSize = 11.sp)
            }

            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                presets.forEach { preset ->
                    val active = kotlin.math.abs(currentRate - preset) < 0.02f
                    Surface(
                        color = if (active) VlcOrange else VlcCardBg,
                        shape = RoundedCornerShape(999.dp),
                        modifier = Modifier.clickable { onSetRate(preset) }
                    ) {
                        Text(
                            text = VlcPlayerCore.formatRateString(preset),
                            color = if (active) Color.Black else Color.White,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 13.sp,
                            modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp)
                        )
                    }
                }
            }
            Spacer(Modifier.height(6.dp))
        }
    }
}

/** VLC Aspect Ratio / Scale Sheet (VideoPlayerResizeDelegate.kt). */
@Composable
fun VlcResizeSheet(
    currentScale: MediaPlayer.ScaleType,
    displayUnderNotch: Boolean,
    onSelectScale: (MediaPlayer.ScaleType) -> Unit,
    onToggleNotch: (Boolean) -> Unit,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Aspect ratio & size", onDismiss = onDismiss) {
        LazyColumn(modifier = Modifier.fillMaxWidth()) {
            item {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clickable { onToggleNotch(!displayUnderNotch) }
                        .padding(horizontal = 8.dp, vertical = 8.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text("Display under cutout / notch", color = Color.White, fontSize = 14.sp)
                    Switch(
                        checked = displayUnderNotch,
                        onCheckedChange = onToggleNotch,
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = Color.White,
                            checkedTrackColor = VlcOrange
                        )
                    )
                }
                HorizontalDivider(color = VlcDivider, modifier = Modifier.padding(bottom = 6.dp))
            }
            items(VlcAllScaleEntries) { entry ->
                VlcTrackRow(
                    name = entry.label,
                    selected = entry.type == currentScale,
                    onClick = {
                        onSelectScale(entry.type)
                        onDismiss()
                    }
                )
            }
        }
    }
}

/** VLC Orientation Sheet (VideoPlayerOrientationDelegate.kt). */
@Composable
fun VlcOrientationSheet(
    currentMode: VlcOrientationMode,
    onSelectMode: (VlcOrientationMode) -> Unit,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Screen orientation", onDismiss = onDismiss) {
        Column(modifier = Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            VlcOrientationMode.entries.forEach { mode ->
                VlcTrackRow(
                    name = mode.title,
                    selected = mode == currentMode,
                    onClick = {
                        onSelectMode(mode)
                        onDismiss()
                    }
                )
            }
            Spacer(Modifier.height(6.dp))
        }
    }
}

/** VLC Floating Audio / Subtitle Delay Adjuster (VideoDelayDelegate.kt). */
@Composable
fun VlcDelayBar(
    title: String,
    delayUs: Long,
    onAdjustDeltaUs: (Long) -> Unit,
    onReset: () -> Unit,
    onDismiss: () -> Unit,
    modifier: Modifier = Modifier
) {
    Surface(
        color = VlcSheetBg,
        shape = RoundedCornerShape(16.dp),
        border = BorderStroke(1.dp, VlcDivider),
        modifier = modifier.padding(horizontal = 16.dp)
    ) {
        Column(
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween
            ) {
                Text(title, color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                IconButton(onClick = onDismiss, modifier = Modifier.size(28.dp)) {
                    Icon(
                        painter = painterResource(R.drawable.ic_vlc_close),
                        contentDescription = "Close",
                        tint = VlcTextMuted,
                        modifier = Modifier.size(16.dp)
                    )
                }
            }
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(12.dp)
            ) {
                OutlinedButton(
                    onClick = { onAdjustDeltaUs(-VlcPlayerCore.DELAY_STEP_US) },
                    border = BorderStroke(1.dp, VlcDivider),
                    shape = RoundedCornerShape(8.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                ) { Text("−50 ms", color = Color.White, fontSize = 13.sp) }

                Text(
                    text = "${delayUs / 1000L} ms",
                    color = Color.White,
                    fontSize = 18.sp,
                    fontWeight = FontWeight.Bold,
                    fontFamily = FontFamily.Monospace
                )

                OutlinedButton(
                    onClick = { onAdjustDeltaUs(VlcPlayerCore.DELAY_STEP_US) },
                    border = BorderStroke(1.dp, VlcDivider),
                    shape = RoundedCornerShape(8.dp),
                    contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp)
                ) { Text("+50 ms", color = Color.White, fontSize = 13.sp) }

                TextButton(onClick = onReset) {
                    Text("Reset", color = VlcOrange, fontSize = 12.5.sp)
                }
            }
        }
    }
}

/** VLC 10-Band Equalizer Sheet (EqualizerFragmentDialog.kt backed by LibVLC MediaPlayer.Equalizer). */
@Composable
fun VlcEqualizerSheet(
    enabled: Boolean,
    presetNames: List<String>,
    selectedPreset: Int,
    preAmp: Float,
    bandFreqs: List<Float>,
    bandAmps: List<Float>,
    onToggleEnabled: (Boolean) -> Unit,
    onSelectPreset: (Int) -> Unit,
    onChangePreAmp: (Float) -> Unit,
    onChangeBand: (Int, Float) -> Unit,
    onReset: () -> Unit,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Equalizer", onDismiss = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    Text(if (enabled) "Enabled" else "Disabled", color = Color.White, fontSize = 14.sp)
                    Switch(
                        checked = enabled,
                        onCheckedChange = onToggleEnabled,
                        colors = SwitchDefaults.colors(
                            checkedThumbColor = Color.White,
                            checkedTrackColor = VlcOrange
                        )
                    )
                }
                TextButton(onClick = onReset) {
                    Text("Reset", color = VlcOrange, fontSize = 13.sp)
                }
            }

            if (presetNames.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp)
                ) {
                    presetNames.forEachIndexed { idx, name ->
                        val active = idx == selectedPreset
                        Surface(
                            color = if (active) VlcOrange else VlcCardBg,
                            shape = RoundedCornerShape(999.dp),
                            modifier = Modifier.clickable { onSelectPreset(idx) }
                        ) {
                            Text(
                                text = name,
                                color = if (active) Color.Black else Color.White,
                                fontSize = 12.sp,
                                fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                                modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp)
                            )
                        }
                    }
                }
            }

            // Preamp slider
            Column {
                Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("Preamp", color = VlcTextMuted, fontSize = 12.5.sp)
                    Text(String.format(Locale.US, "%+.1f dB", preAmp), color = VlcOrange, fontSize = 12.5.sp)
                }
                Slider(
                    value = preAmp,
                    valueRange = -20f..20f,
                    enabled = enabled,
                    onValueChange = onChangePreAmp,
                    colors = SliderDefaults.colors(
                        thumbColor = VlcOrange,
                        activeTrackColor = VlcOrange,
                        inactiveTrackColor = Color(0x44FFFFFF)
                    )
                )
            }

            // 10 equalizer bands
            bandFreqs.forEachIndexed { idx, freq ->
                val amp = bandAmps.getOrElse(idx) { 0f }
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    Text(
                        text = VlcPlayerCore.formatEqBandFrequency(freq),
                        color = VlcTextMuted,
                        fontSize = 11.5.sp,
                        fontFamily = FontFamily.Monospace,
                        modifier = Modifier.width(52.dp)
                    )
                    Slider(
                        value = amp,
                        valueRange = -20f..20f,
                        enabled = enabled,
                        onValueChange = { onChangeBand(idx, it) },
                        colors = SliderDefaults.colors(
                            thumbColor = VlcOrange,
                            activeTrackColor = VlcOrange,
                            inactiveTrackColor = Color(0x44FFFFFF)
                        ),
                        modifier = Modifier.weight(1f).height(28.dp)
                    )
                    Text(
                        text = String.format(Locale.US, "%+.0f", amp),
                        color = Color.White,
                        fontSize = 11.5.sp,
                        fontFamily = FontFamily.Monospace,
                        modifier = Modifier.width(34.dp)
                    )
                }
            }
            Spacer(Modifier.height(6.dp))
        }
    }
}

/** VLC Sleep Timer Sheet (SleepTimerDialog.kt). */
@Composable
fun VlcSleepTimerSheet(
    activeLabel: String?,
    onSetMinutes: (Int) -> Unit,
    onStopAtEnd: () -> Unit,
    onCancelTimer: () -> Unit,
    onDismiss: () -> Unit
) {
    var customMin by remember { mutableStateOf("") }
    VlcSheetContainer(title = "Sleep timer", onDismiss = onDismiss) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (activeLabel != null) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(VlcOrangeSoft)
                        .padding(horizontal = 12.dp, vertical = 10.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Text("Active: $activeLabel", color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
                    TextButton(onClick = { onCancelTimer(); onDismiss() }) {
                        Text("Turn off", color = Color.White, fontSize = 12.5.sp)
                    }
                }
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf(15, 30, 45, 60).forEach { mins ->
                    Surface(
                        color = VlcCardBg,
                        shape = RoundedCornerShape(10.dp),
                        modifier = Modifier
                            .weight(1f)
                            .clickable { onSetMinutes(mins); onDismiss() }
                    ) {
                        Box(
                            modifier = Modifier.padding(vertical = 12.dp),
                            contentAlignment = Alignment.Center
                        ) {
                            Text("${mins}m", color = Color.White, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
                        }
                    }
                }
            }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = customMin,
                    onValueChange = { if (it.length <= 4 && it.all(Char::isDigit)) customMin = it },
                    label = { Text("Custom minutes", color = VlcTextMuted) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = VlcOrange,
                        unfocusedBorderColor = VlcDivider,
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White
                    ),
                    modifier = Modifier.weight(1f)
                )
                Button(
                    onClick = {
                        val m = customMin.toIntOrNull()
                        if (m != null && m > 0) {
                            onSetMinutes(m)
                            onDismiss()
                        }
                    },
                    colors = ButtonDefaults.buttonColors(containerColor = VlcOrange, contentColor = Color.Black),
                    shape = RoundedCornerShape(9.dp),
                    modifier = Modifier.height(52.dp)
                ) { Text("Set", fontWeight = FontWeight.SemiBold) }
            }
            OutlinedButton(
                onClick = { onStopAtEnd(); onDismiss() },
                border = BorderStroke(1.dp, VlcDivider),
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.fillMaxWidth()
            ) {
                Text("Stop at end of current media", color = Color.White)
            }
        }
    }
}

/** VLC Jump to Time Dialog (JumpToTimeDialog.kt). */
@Composable
fun VlcJumpToTimeSheet(
    durationMs: Long,
    currentPosMs: Long,
    onJumpToMs: (Long) -> Unit,
    onDismiss: () -> Unit
) {
    val initSec = (currentPosMs / 1000L).coerceAtLeast(0L)
    var hText by remember { mutableStateOf((initSec / 3600L).toString()) }
    var mText by remember { mutableStateOf(((initSec / 60L) % 60L).toString()) }
    var sText by remember { mutableStateOf((initSec % 60L).toString()) }

    VlcSheetContainer(title = "Jump to time", onDismiss = onDismiss) {
        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
            if (durationMs > 0L) {
                Text("Duration: ${VlcPlayerCore.millisToString(durationMs)}", color = VlcTextMuted, fontSize = 12.5.sp)
            }
            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = hText,
                    onValueChange = { if (it.length <= 2 && it.all(Char::isDigit)) hText = it },
                    label = { Text("H", color = VlcTextMuted) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = VlcOrange,
                        unfocusedBorderColor = VlcDivider,
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White
                    ),
                    modifier = Modifier.weight(1f)
                )
                OutlinedTextField(
                    value = mText,
                    onValueChange = { if (it.length <= 2 && it.all(Char::isDigit)) mText = it },
                    label = { Text("M", color = VlcTextMuted) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = VlcOrange,
                        unfocusedBorderColor = VlcDivider,
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White
                    ),
                    modifier = Modifier.weight(1f)
                )
                OutlinedTextField(
                    value = sText,
                    onValueChange = { if (it.length <= 2 && it.all(Char::isDigit)) sText = it },
                    label = { Text("S", color = VlcTextMuted) },
                    singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    colors = OutlinedTextFieldDefaults.colors(
                        focusedBorderColor = VlcOrange,
                        unfocusedBorderColor = VlcDivider,
                        focusedTextColor = Color.White,
                        unfocusedTextColor = Color.White
                    ),
                    modifier = Modifier.weight(1f)
                )
            }
            Button(
                onClick = {
                    val target = VlcPlayerCore.parseJumpToTimeMs(hText, mText, sText) ?: return@Button
                    val clamped = if (durationMs > 0L) target.coerceIn(0L, durationMs) else target.coerceAtLeast(0L)
                    onJumpToMs(clamped)
                    onDismiss()
                },
                colors = ButtonDefaults.buttonColors(containerColor = VlcOrange, contentColor = Color.Black),
                shape = RoundedCornerShape(10.dp),
                modifier = Modifier.fillMaxWidth().height(48.dp)
            ) {
                Text("Go", fontWeight = FontWeight.Bold, fontSize = 15.sp)
            }
        }
    }
}

/** VLC Chapters Selector (SelectChapterDialog.kt). */
@Composable
fun VlcChaptersSheet(
    chapters: List<VlcChapterUi>,
    currentChapter: Int,
    onSelectChapter: (Int) -> Unit,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Chapters", onDismiss = onDismiss) {
        if (chapters.isEmpty()) {
            Text("No chapters in this media", color = VlcTextMuted, fontSize = 13.5.sp)
        } else {
            LazyColumn(modifier = Modifier.fillMaxWidth()) {
                itemsIndexed(chapters) { idx, ch ->
                    VlcTrackRow(
                        name = "${VlcPlayerCore.millisToString(ch.timeOffsetMs)}  ·  ${ch.name}",
                        selected = idx == currentChapter,
                        onClick = {
                            onSelectChapter(ch.index)
                            onDismiss()
                        }
                    )
                }
            }
        }
    }
}

/** VLC Live Playback Stats & Bitrate Graph Overlay (VideoStatsDelegate.kt). */
@Composable
fun VlcStatsOverlay(
    stats: VlcStatsSnapshot,
    onDismiss: () -> Unit
) {
    VlcSheetContainer(title = "Playback information", onDismiss = onDismiss) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Text("Live bitrate", color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
            Surface(
                color = VlcCardBg,
                shape = RoundedCornerShape(12.dp),
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text("Input: ${VlcPlayerCore.formatBitrate(stats.currentInputBitrate)}", color = VlcStatsPink, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                        Text("Demux: ${VlcPlayerCore.formatBitrate(stats.currentDemuxBitrate)}", color = VlcStatsBlue, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                    }
                    Canvas(modifier = Modifier.fillMaxWidth().height(92.dp)) {
                        val all = stats.inputBitrateSamples + stats.demuxBitrateSamples
                        val maxVal = (all.maxOrNull() ?: 1f).coerceAtLeast(0.1f)
                        val w = size.width
                        val h = size.height
                        // subtle baseline grid
                        for (i in 0..2) {
                            val y = h * i / 2f
                            drawLine(Color(0x22FFFFFF), Offset(0f, y), Offset(w, y), strokeWidth = 1f)
                        }
                        fun drawSeries(samples: List<Float>, color: Color) {
                            if (samples.size < 2) return
                            val path = Path()
                            val step = w / (samples.size - 1).coerceAtLeast(1)
                            samples.forEachIndexed { idx, v ->
                                val x = idx * step
                                val y = h - (v / maxVal).coerceIn(0f, 1f) * (h - 6f) - 3f
                                if (idx == 0) path.moveTo(x, y) else path.lineTo(x, y)
                            }
                            drawPath(path, color = color, style = Stroke(width = 3f, cap = StrokeCap.Round))
                        }
                        drawSeries(stats.demuxBitrateSamples, VlcStatsBlue)
                        drawSeries(stats.inputBitrateSamples, VlcStatsPink)
                    }
                }
            }

            // Counters
            Surface(color = VlcCardBg, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    StatLine("Read bytes", VlcPlayerCore.formatBytes(stats.readBytes))
                    StatLine("Demux bytes", VlcPlayerCore.formatBytes(stats.demuxReadBytes))
                    StatLine("Video decoded / displayed", "${stats.decodedVideo} / ${stats.displayedPictures}")
                    StatLine("Video lost frames", stats.lostPictures.toString())
                    StatLine("Audio decoded / lost", "${stats.decodedAudio} / ${stats.lostAbuffers}")
                    StatLine("Demux corrupted", stats.demuxCorrupted.toString())
                }
            }

            stats.tracks.forEach { track ->
                Surface(color = VlcCardBg, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                    Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Text(track.typeLabel, color = VlcOrange, fontWeight = FontWeight.SemiBold, fontSize = 13.sp)
                        track.details.forEach { (k, v) ->
                            StatLine(k, v)
                        }
                    }
                }
            }
            Spacer(Modifier.height(6.dp))
        }
    }
}

@Composable
private fun StatLine(label: String, value: String) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text(label, color = VlcTextMuted, fontSize = 12.sp)
        Text(value, color = Color.White, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
    }
}
