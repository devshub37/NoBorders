package com.noborders.app.ui.player

import java.util.Locale
import kotlin.math.abs
import kotlin.math.ln
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.sign

/**
 * Pure Kotlin formulas and state helpers faithfully ported from videolan/vlc-android
 * (VideoTouchDelegate, PlaybackSpeedDialog, VideoDelayDelegate, VideoPlayerResizeDelegate,
 * VideoPlayerOrientationDelegate, and Tools.millisToString).
 */
object VlcPlayerCore {

    const val MIN_SPEED = 0.25f
    const val MAX_SPEED = 8.0f
    const val DELAY_STEP_US = 50_000L
    const val RESUME_MIN_MS = 5_000L
    const val RESUME_END_MARGIN_MS = 5_000L

    /** Matches VLC Tools.millisToString(). */
    fun millisToString(millis: Long, text: Boolean = false): String {
        val negative = millis < 0L
        var value = abs(millis) / 1000L
        val sec = (value % 60L).toInt()
        value /= 60L
        val min = (value % 60L).toInt()
        value /= 60L
        val hours = value.toInt()
        val prefix = if (negative) "-" else ""
        return if (text) {
            when {
                hours > 0 -> "${prefix}${hours}h${min}min"
                min > 0 -> "${prefix}${min}min"
                else -> "${prefix}${sec}s"
            }
        } else {
            when {
                hours > 0 -> String.format(Locale.US, "%s%d:%02d:%02d", prefix, hours, min, sec)
                else -> String.format(Locale.US, "%s%02d:%02d", prefix, min, sec)
            }
        }
    }

    /** Formats right-hand HUD clock matching VLC player.toggleTimeDisplay(). */
    fun formatLengthDisplay(timeMs: Long, lengthMs: Long, showRemaining: Boolean): String {
        if (lengthMs <= 0L) return "--:--"
        return if (showRemaining) {
            val rem = (lengthMs - timeMs).coerceAtLeast(0L)
            "-${millisToString(rem)}"
        } else {
            millisToString(lengthMs)
        }
    }

    /**
     * Exact bi-cubic swipe seek formula from VLC VideoTouchDelegate.doSeekTouch().
     * Max jump is 10 minutes (600000 ms) for an 8 cm horizontal drag.
     */
    fun computeSwipeSeekJumpMs(
        gestureSizeCm: Float,
        verticalCoef: Int,
        currentTimeMs: Long,
        lengthMs: Long
    ): Int {
        if (lengthMs <= 0L || abs(gestureSizeCm) < 1f) return 0
        val realCoef = if (verticalCoef <= 0) 1 else verticalCoef
        val raw = (sign(gestureSizeCm.toDouble()) *
            (600_000.0 * (gestureSizeCm / 8.0).pow(4.0) + 3_000.0) / realCoef).toInt()
        var jump = raw
        if (jump > 0 && currentTimeMs + jump > lengthMs) {
            jump = (lengthMs - currentTimeMs).toInt()
        }
        if (jump < 0 && currentTimeMs + jump < 0) {
            jump = (-currentTimeMs).toInt()
        }
        return jump
    }

    /** Exact non-linear slider conversion from VLC PlaybackSpeedDialog.kt. */
    fun speedProgressToRate(progress: Int): Float {
        val p = progress.coerceIn(0, 200)
        val coef = if (p < 100) 4.0 else 8.0
        val raw = coef.pow(p.toDouble() / 100.0 - 1.0).toFloat()
        return raw.coerceIn(MIN_SPEED, MAX_SPEED)
    }

    /** Inverse of speedProgressToRate matching VLC PlaybackSpeedDialog.setRateProgress(). */
    fun rateToSpeedProgress(rate: Float): Int {
        val clamped = rate.coerceIn(MIN_SPEED, MAX_SPEED).toDouble()
        val coef = if (clamped < 1.0) 4.0 else 8.0
        val progress = 100.0 * (1.0 + ln(clamped) / ln(coef))
        return progress.roundToInt().coerceIn(0, 200)
    }

    fun formatRateString(rate: Float): String {
        val formatted = String.format(Locale.US, "%.2f", rate)
            .trimEnd('0')
            .trimEnd('.')
        return "${formatted}x"
    }

    /** Exact delay rounding logic from VLC VideoDelayDelegate.delayAudioOrSpu(). */
    fun computeDelayStepUs(
        currentDelayUs: Long,
        deltaUs: Long,
        fromCustom: Boolean = false
    ): Long {
        if (deltaUs == 0L) return currentDelayUs
        return currentDelayUs + when {
            !fromCustom && currentDelayUs % deltaUs != 0L -> deltaUs - (currentDelayUs % deltaUs)
            else -> deltaUs
        }
    }

    /** Volume drag math matching VLC VideoTouchDelegate.doVolumeTouch() with optional 200% boost. */
    fun computeNextVolume(
        currentVolume: Float,
        yChangedPx: Float,
        yRangePx: Int,
        audioMax: Int,
        boostEnabled: Boolean
    ): Float {
        if (yRangePx <= 0 || audioMax <= 0) return currentVolume
        val delta = -(yChangedPx / yRangePx.toFloat() * audioMax * 1.25f)
        val cap = audioMax * (if (boostEnabled) 2 else 1)
        return (currentVolume + delta).coerceIn(0f, cap.toFloat())
    }

    fun shouldResumeFromPosition(savedMs: Long, durationMs: Long): Boolean {
        if (savedMs < RESUME_MIN_MS) return false
        if (durationMs > 0L && savedMs >= durationMs - RESUME_END_MARGIN_MS) return false
        return true
    }

    fun formatBitrate(kbpsOrBytes: Float): String {
        val bps = kbpsOrBytes * 8f * 1024f
        return when {
            bps >= 1_000_000f -> String.format(Locale.US, "%.2f Mbps", bps / 1_000_000f)
            bps >= 1_000f -> String.format(Locale.US, "%.0f kbps", bps / 1_000f)
            else -> String.format(Locale.US, "%.0f bps", bps.coerceAtLeast(0f))
        }
    }

    fun formatBytes(bytes: Long): String {
        if (bytes <= 0L) return "0 B"
        val units = arrayOf("B", "KB", "MB", "GB")
        var v = bytes.toDouble()
        var idx = 0
        while (v >= 1024.0 && idx < units.lastIndex) {
            v /= 1024.0
            idx++
        }
        return if (idx == 0) "$bytes B" else String.format(Locale.US, "%.1f %s", v, units[idx])
    }

    fun formatEqBandFrequency(freqHz: Float): String {
        return if (freqHz >= 1000f) {
            val khz = freqHz / 1000f
            val txt = if (khz % 1f == 0f) khz.toInt().toString() else String.format(Locale.US, "%.1f", khz)
            "${txt}kHz"
        } else {
            "${freqHz.roundToInt()}Hz"
        }
    }

    fun parseJumpToTimeMs(hours: String, minutes: String, seconds: String): Long? {
        val h = hours.trim().ifEmpty { "0" }.toLongOrNull() ?: return null
        val m = minutes.trim().ifEmpty { "0" }.toLongOrNull() ?: return null
        val s = seconds.trim().ifEmpty { "0" }.toLongOrNull() ?: return null
        if (h < 0L || m < 0L || s < 0L) return null
        return ((h * 3600L) + (m * 60L) + s) * 1000L
    }
}

/** A–B Repeat state machine matching VLC PlaylistManager A–B repeat markers. */
data class AbRepeatState(
    val active: Boolean = false,
    val startMs: Long = -1L,
    val stopMs: Long = -1L
) {
    fun enable(): AbRepeatState = copy(active = true)

    fun setNextMarker(currentTimeMs: Long): AbRepeatState {
        val t = currentTimeMs.coerceAtLeast(0L)
        return when {
            !active -> AbRepeatState(active = true, startMs = t, stopMs = -1L)
            startMs < 0L -> copy(startMs = t, stopMs = -1L)
            stopMs < 0L -> {
                if (t > startMs) copy(stopMs = t)
                else AbRepeatState(active = true, startMs = t, stopMs = startMs)
            }
            else -> AbRepeatState(active = true, startMs = t, stopMs = -1L)
        }
    }

    fun resetMarkers(): AbRepeatState = copy(startMs = -1L, stopMs = -1L)

    fun disable(): AbRepeatState = AbRepeatState()

    fun shouldLoopToStart(positionMs: Long): Boolean =
        active && startMs >= 0L && stopMs > startMs && positionMs >= stopMs

    fun startFraction(lengthMs: Long): Float =
        if (active && startMs >= 0L && lengthMs > 0L) (startMs.toFloat() / lengthMs.toFloat()).coerceIn(0f, 1f) else -1f

    fun stopFraction(lengthMs: Long): Float =
        if (active && stopMs >= 0L && lengthMs > 0L) (stopMs.toFloat() / lengthMs.toFloat()).coerceIn(0f, 1f) else -1f
}

/** Orientation modes ported from VLC VideoPlayerOrientationDelegate.kt. */
enum class VlcOrientationMode(val title: String, val activityOrientation: Int) {
    SENSOR("Automatic (sensor)", -1),
    PORTRAIT("Portrait", 1),
    PORTRAIT_REVERSE("Reverse portrait", 9),
    LANDSCAPE("Landscape", 0),
    LANDSCAPE_REVERSE("Reverse landscape", 8),
    LANDSCAPE_SENSOR("Sensor landscape", 6)
}

/** Active modal / sheet overlay shown over the VLC player. */
enum class VlcOverlaySheet {
    NONE,
    OPTIONS,
    TRACKS,
    SPEED,
    RESIZE,
    ORIENTATION,
    EQUALIZER,
    SLEEP_TIMER,
    JUMP_TO_TIME,
    CHAPTERS,
    STATS,
    AUDIO_DELAY,
    SUB_DELAY
}
