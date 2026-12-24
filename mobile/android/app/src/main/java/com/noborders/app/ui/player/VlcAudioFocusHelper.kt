package com.noborders.app.ui.player

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build

internal data class VolumeAdjustmentResult(
    val displayPercentText: String,
    val normalizedSliderFraction: Float,
    val boostedNow: Boolean
)

internal class VlcAudioFocusHelper(private val context: Context) {
    private val audioManager: AudioManager =
        context.getSystemService(Context.AUDIO_SERVICE) as AudioManager
    private val audioMax: Int =
        audioManager.getStreamMaxVolume(AudioManager.STREAM_MUSIC).coerceAtLeast(1)

    private var audioFocusRequest: AudioFocusRequest? = null
    private var isAudioFocused = false
    private var noisyReceiverRegistered = false
    private var initialVolumeForBoostWarned = false
    private var onBecomingNoisyCallback: (() -> Unit)? = null

    private val becomingNoisyReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context?, intent: Intent?) {
            if (intent?.action == AudioManager.ACTION_AUDIO_BECOMING_NOISY) {
                onBecomingNoisyCallback?.invoke()
            }
        }
    }

    fun registerNoisyReceiver(onBecomeNoisy: () -> Unit) {
        onBecomingNoisyCallback = onBecomeNoisy
        if (noisyReceiverRegistered) return
        val filter = IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            context.registerReceiver(becomingNoisyReceiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            context.registerReceiver(becomingNoisyReceiver, filter)
        }
        noisyReceiverRegistered = true
    }

    fun unregisterNoisyReceiver() {
        if (!noisyReceiverRegistered) return
        runCatching { context.unregisterReceiver(becomingNoisyReceiver) }
        noisyReceiverRegistered = false
        onBecomingNoisyCallback = null
    }

    fun requestAudioFocus(isAudioMode: Boolean, onFocusLoss: () -> Unit) {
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
                        onFocusLoss()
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

    fun abandonAudioFocus() {
        if (!isAudioFocused) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            audioFocusRequest?.let { audioManager.abandonAudioFocusRequest(it) }
        } else {
            @Suppress("DEPRECATION")
            audioManager.abandonAudioFocus(null)
        }
        isAudioFocused = false
    }

    fun adjustVolumeByDelta(
        deltaY: Float,
        yRangePx: Int,
        currentPlayerVolumePct: Int,
        audioBoostEnabled: Boolean,
        setPlayerVolumePct: (Int) -> Unit
    ): VolumeAdjustmentResult {
        val sysVol = audioManager.getStreamVolume(AudioManager.STREAM_MUSIC).toFloat()
        val mpBoostRatio = (currentPlayerVolumePct / 100f).coerceIn(1f, 2f)
        val effectiveCurrent = if (sysVol >= audioMax) sysVol * mpBoostRatio else sysVol
        val next = VlcPlayerCore.computeNextVolume(effectiveCurrent, deltaY, yRangePx, audioMax, audioBoostEnabled)

        var warnBoost = false
        if (next <= audioMax) {
            initialVolumeForBoostWarned = false
            audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, next.toInt().coerceIn(0, audioMax), 0)
            setPlayerVolumePct(100)
        } else {
            audioManager.setStreamVolume(AudioManager.STREAM_MUSIC, audioMax, 0)
            val pct = ((next / audioMax.toFloat()) * 100f).toInt().coerceIn(100, 200)
            if (!initialVolumeForBoostWarned) {
                initialVolumeForBoostWarned = true
                warnBoost = true
            }
            setPlayerVolumePct(pct)
        }
        val displayPct = ((next / audioMax.toFloat()) * 100f).toInt().coerceIn(0, 200)
        val sliderFrac = (displayPct / (if (audioBoostEnabled) 200f else 100f)).coerceIn(0f, 1f)
        return VolumeAdjustmentResult(
            displayPercentText = "Volume $displayPct%",
            normalizedSliderFraction = sliderFrac,
            boostedNow = warnBoost
        )
    }
}
