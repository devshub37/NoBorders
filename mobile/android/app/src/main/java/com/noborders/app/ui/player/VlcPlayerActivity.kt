package com.noborders.app.ui.player

import android.app.PictureInPictureParams
import android.content.Context
import android.content.Intent
import android.content.pm.ActivityInfo
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.OpenableColumns
import android.provider.Settings
import android.util.Rational
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.OnBackPressedCallback
import androidx.activity.compose.setContent
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.ui.graphics.Color
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import androidx.lifecycle.lifecycleScope
import org.videolan.libvlc.MediaPlayer
import java.security.MessageDigest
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
        private const val KEY_UNDER_NOTCH = "display_under_notch"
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

    private val prefs by lazy { getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) }
    private lateinit var audioFocusHelper: VlcAudioFocusHelper
    private lateinit var controller: VlcEngineController

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        audioFocusHelper = VlcAudioFocusHelper(this)
        controller = VlcEngineController(
            appContext = applicationContext,
            prefs = prefs,
            scope = lifecycleScope,
            audioFocusHelper = audioFocusHelper
        )

        controller.hwAccelEnabled = prefs.getBoolean(VlcEngineController.KEY_HW_ACCEL, true)
        controller.audioBoostEnabled = prefs.getBoolean(KEY_AUDIO_BOOST, true)
        controller.showRemaining = prefs.getBoolean(KEY_SHOW_REMAINING, false)
        controller.displayUnderNotch = prefs.getBoolean(KEY_UNDER_NOTCH, true)
        val scaleOrd = prefs.getInt(VlcEngineController.KEY_SCALE_ORDINAL, MediaPlayer.ScaleType.SURFACE_BEST_FIT.ordinal)
        controller.currentScale = MediaPlayer.ScaleType.entries.getOrElse(scaleOrd) { MediaPlayer.ScaleType.SURFACE_BEST_FIT }
        val orientOrd = prefs.getInt(KEY_ORIENTATION, VlcOrientationMode.SENSOR.ordinal)
        controller.orientationMode = VlcOrientationMode.entries.getOrElse(orientOrd) { VlcOrientationMode.SENSOR }

        applyNotchMode(controller.displayUnderNotch)
        applyOrientation(controller.orientationMode)
        hideSystemBars()

        val incomingUri = intent?.data
        if (incomingUri == null) {
            Toast.makeText(this, "No media selected", Toast.LENGTH_SHORT).show()
            finish()
            return
        }
        controller.mediaUri = incomingUri
        resolveMediaMeta(incomingUri)
        controller.mediaKey = hashKey("$incomingUri|${controller.mediaTitle}")
        controller.pendingResumeMs = prefs.getLong("pos_${controller.mediaKey}", 0L)

        onBackPressedDispatcher.addCallback(this, object : OnBackPressedCallback(true) {
            override fun handleOnBackPressed() {
                when {
                    controller.activeSheet != VlcOverlaySheet.NONE -> controller.activeSheet = VlcOverlaySheet.NONE
                    controller.isLocked -> controller.showTransientInfo("Tap unlock to exit")
                    else -> finish()
                }
            }
        })

        audioFocusHelper.registerNoisyReceiver { controller.pauseIfPlaying() }
        controller.initVlcEngine()

        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = VlcOrange, background = Color.Black)) {
                VlcPlayerScreen(
                    controller = controller,
                    canUsePip = canUsePip(),
                    onBack = { finish() },
                    onEnterPip = { enterPip() },
                    onKeepScreenOn = { keepOn ->
                        if (keepOn) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                    },
                    onAdjustBrightness = { dy, range -> adjustBrightnessByDelta(dy, range) },
                    onAdjustVolume = { dy, range -> adjustVolumeByDelta(dy, range) },
                    onToggleNotch = { applyNotchMode(it) },
                    onSelectOrientation = { applyOrientation(it) },
                    onSaveShowRemaining = { prefs.edit().putBoolean(KEY_SHOW_REMAINING, it).apply() },
                    onSaveAudioBoost = { prefs.edit().putBoolean(KEY_AUDIO_BOOST, it).apply() }
                )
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
        controller.mediaTitle = name
        val explicitAudio = if (intent?.hasExtra(EXTRA_IS_AUDIO) == true) {
            intent.getBooleanExtra(EXTRA_IS_AUDIO, false)
        } else {
            null
        }
        val mime = runCatching { contentResolver.getType(uri) }.getOrNull().orEmpty().lowercase(Locale.ROOT)
        val ext = name.substringAfterLast('.', "").lowercase(Locale.ROOT)
        controller.isAudioMode = explicitAudio
            ?: (mime.startsWith("audio/") || mime == "application/ogg" || (!mime.startsWith("video/") && ext in audioExtensions))
    }

    private fun applyOrientation(mode: VlcOrientationMode) {
        controller.orientationMode = mode
        prefs.edit().putInt(KEY_ORIENTATION, mode.ordinal).apply()
        requestedOrientation = when (mode) {
            VlcOrientationMode.SENSOR -> ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED
            else -> mode.activityOrientation
        }
    }

    private fun applyNotchMode(underNotch: Boolean) {
        controller.displayUnderNotch = underNotch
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

    private fun canUsePip(): Boolean =
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.O &&
            packageManager.hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)

    private fun enterPip() {
        if (!canUsePip() || controller.isAudioMode) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val w = controller.videoWidth
            val h = controller.videoHeight
            val ratio = if (w > 0 && h > 0) {
                val r = w.toFloat() / h.toFloat()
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
        controller.isInPip = isInPictureInPictureMode
        if (isInPictureInPictureMode) {
            controller.activeSheet = VlcOverlaySheet.NONE
        } else {
            hideSystemBars()
        }
    }

    override fun onUserLeaveHint() {
        super.onUserLeaveHint()
        if (!controller.isAudioMode && controller.isPlaying && canUsePip()) {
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
        controller.gestureOverlayIsBrightness = true
        controller.gestureOverlayPercent = next
        controller.gestureOverlayLabel = "Brightness ${(next * 100).toInt()}%"
    }

    private fun adjustVolumeByDelta(deltaY: Float, yRangePx: Int) {
        val res = audioFocusHelper.adjustVolumeByDelta(
            deltaY = deltaY,
            yRangePx = yRangePx,
            currentPlayerVolumePct = controller.currentPlayerVolume(),
            audioBoostEnabled = controller.audioBoostEnabled,
            setPlayerVolumePct = { controller.setPlayerVolume(it) }
        )
        if (res.boostedNow) {
            controller.showTransientInfo("Audio boost enabled (above 100%)")
        }
        controller.gestureOverlayIsBrightness = false
        controller.gestureOverlayPercent = res.normalizedSliderFraction
        controller.gestureOverlayLabel = res.displayPercentText
    }

    override fun onStop() {
        super.onStop()
        controller.savePlaybackPosition(controller.positionMs)
        if (!controller.isInPip && !controller.isAudioMode && controller.isCurrentlyPlaying()) {
            controller.pauseIfPlaying()
        }
    }

    override fun onDestroy() {
        controller.savePlaybackPosition(controller.positionMs)
        audioFocusHelper.unregisterNoisyReceiver()
        audioFocusHelper.abandonAudioFocus()
        controller.releaseVlcEngine()
        super.onDestroy()
    }
}
