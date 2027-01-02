package com.noborders.app.service

import android.app.AlarmManager
import android.app.ForegroundServiceStartNotAllowedException
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import androidx.core.app.ServiceCompat
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.ui.MainActivity
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

class NoBordersForegroundService : Service() {

    companion object {
        const val ACTION_STOP_SERVICE = "com.noborders.app.ACTION_STOP_SERVICE"
        private const val TAG = "NoBordersFGS"
        private const val CHANNEL_ID = "noborders_sync"
        private const val NOTIF_ID = 1001
        private const val WAKE_LOCK_TIMEOUT_MS = 10L * 60L * 1000L
        private const val WAKE_LOCK_RENEW_MS = 8L * 60L * 1000L
    }

    private lateinit var manager: HybridConnectionManager
    private val serviceScope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var wakeLock: PowerManager.WakeLock? = null
    private var wifiLock: WifiManager.WifiLock? = null
    private var wakeRenewJob: Job? = null
    private var stoppedByUser = false
    private var timedOut = false

    override fun onCreate() {
        super.onCreate()
        manager = HybridConnectionManager.get(applicationContext)
        startForegroundSafe("Sharing storage & clipboard with connected device")
        acquireKeepAliveLocks()
        startWakeRenewLoop()
        manager.start()

        serviceScope.launch {
            manager.state.collectLatest { st ->
                if (!st.paired) {
                    releaseKeepAliveLocks()
                    stopForeground(STOP_FOREGROUND_REMOVE)
                    stopSelf()
                    return@collectLatest
                }
                acquireKeepAliveLocks()
                val text = when {
                    st.connected -> "${st.statusText} · Runs in sleep"
                    else -> "${st.macName.ifBlank { "Device" }} · ${st.statusText}"
                }
                updateNotification(text)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP_SERVICE) {
            stoppedByUser = true
            releaseKeepAliveLocks()
            manager.stop()
            stopForeground(STOP_FOREGROUND_REMOVE)
            stopSelf()
            return START_NOT_STICKY
        }
        stoppedByUser = false
        timedOut = false
        acquireKeepAliveLocks()
        manager.start()
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        super.onTaskRemoved(rootIntent)
        if (!stoppedByUser && !timedOut && manager.isPaired()) {
            scheduleRestart()
        }
    }

    override fun onTimeout(startId: Int, fgsType: Int) {
        timedOut = true
        wakeRenewJob?.cancel()
        releaseKeepAliveLocks()
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf(startId)
    }

    override fun onDestroy() {
        wakeRenewJob?.cancel()
        serviceScope.cancel()
        releaseKeepAliveLocks()
        if (!stoppedByUser && !timedOut && manager.isPaired()) {
            scheduleRestart(delayMs = 1500L)
        }
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun startWakeRenewLoop() {
        wakeRenewJob?.cancel()
        wakeRenewJob = serviceScope.launch {
            while (isActive) {
                delay(WAKE_LOCK_RENEW_MS)
                if (!stoppedByUser && !timedOut && manager.isPaired()) {
                    acquireKeepAliveLocks()
                }
            }
        }
    }

    private fun startForegroundSafe(text: String) {
        try {
            createChannel()
            val notif = buildNotification(text)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ServiceCompat.startForeground(
                    this,
                    NOTIF_ID,
                    notif,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
                )
            } else {
                startForeground(NOTIF_ID, notif)
            }
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                Log.w(TAG, "Foreground service start not allowed in current app state", e)
                stopSelf()
            }
        }
    }

    private fun updateNotification(text: String) {
        try {
            val nm = getSystemService(NotificationManager::class.java)
            nm?.notify(NOTIF_ID, buildNotification(text))
        } catch (_: Exception) {
        }
    }

    private fun acquireKeepAliveLocks() {
        if (!manager.isPaired()) return
        try {
            if (wakeLock == null) {
                val pm = applicationContext.getSystemService(Context.POWER_SERVICE) as? PowerManager
                wakeLock = pm?.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "NoBorders::SyncWakeLock")?.apply {
                    setReferenceCounted(false)
                }
            }
            if (wakeLock?.isHeld == false) {
                wakeLock?.acquire(WAKE_LOCK_TIMEOUT_MS)
            } else if (wakeLock?.isHeld == true) {
                wakeLock?.acquire(WAKE_LOCK_TIMEOUT_MS)
            }
        } catch (_: Exception) {
        }

        try {
            if (wifiLock == null) {
                val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as? WifiManager
                // On Android < 14, FULL_HIGH_PERF stays active in background & screen-off.
                // On Android 14+, the platform maps it to LOW_LATENCY, so keep LOW_LATENCY explicitly.
                val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                    WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                } else {
                    @Suppress("DEPRECATION")
                    WifiManager.WIFI_MODE_FULL_HIGH_PERF
                }
                wifiLock = wm?.createWifiLock(mode, "NoBorders::WifiLock")?.apply {
                    setReferenceCounted(false)
                }
            }
            if (wifiLock?.isHeld == false) {
                wifiLock?.acquire()
            }
        } catch (_: Exception) {
        }
    }

    private fun releaseKeepAliveLocks() {
        try {
            if (wakeLock?.isHeld == true) wakeLock?.release()
        } catch (_: Exception) {
        }
        try {
            if (wifiLock?.isHeld == true) wifiLock?.release()
        } catch (_: Exception) {
        }
    }

    private fun scheduleRestart(delayMs: Long = 600L) {
        try {
            val restartIntent = Intent(applicationContext, NoBordersForegroundService::class.java)
            val piFlags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            val pending = PendingIntent.getForegroundService(applicationContext, 2001, restartIntent, piFlags)
            val am = getSystemService(Context.ALARM_SERVICE) as? AlarmManager
            am?.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, SystemClock.elapsedRealtime() + delayMs, pending)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                Log.w(TAG, "Cannot schedule foreground service restart", e)
            }
        }
    }

    private fun createChannel() {
        val ch = NotificationChannel(CHANNEL_ID, "NoBorders Link", NotificationManager.IMPORTANCE_LOW)
        ch.setShowBadge(false)
        getSystemService(NotificationManager::class.java)?.createNotificationChannel(ch)
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = Intent(this, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val openPi = PendingIntent.getActivity(
            this,
            0,
            openIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val stopIntent = Intent(this, NoBordersForegroundService::class.java).apply {
            action = ACTION_STOP_SERVICE
        }
        val stopPi = PendingIntent.getService(
            this,
            1,
            stopIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        val notifBuilder = Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("NoBorders Active")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setCategory(Notification.CATEGORY_SERVICE)
            .setOngoing(true)
            .setContentIntent(openPi)
            .addAction(Notification.Action.Builder(null as android.graphics.drawable.Icon?, "Pause", stopPi).build())
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            notifBuilder.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE)
        }
        return notifBuilder.build()
    }
}
