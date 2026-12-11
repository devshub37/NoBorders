package com.noborders.app.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import androidx.core.app.ServiceCompat
import com.noborders.app.network.HybridConnectionManager

class NoBordersForegroundService : Service() {

    private lateinit var manager: HybridConnectionManager

    override fun onCreate() {
        super.onCreate()
        manager = HybridConnectionManager.get(applicationContext)
        try {
            createChannel()
            val notif = buildNotification("Sharing phone storage & clipboard with Mac")
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                ServiceCompat.startForeground(
                    this,
                    1001,
                    notif,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC
                )
            } else {
                startForeground(1001, notif)
            }
        } catch (_: Exception) {
            // Do not crash if OEM background restrictions block foreground notification
        }
        manager.start()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        manager.start()
        return START_STICKY
    }

    override fun onDestroy() {
        manager.stop()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val ch = NotificationChannel("noborders_sync", "NoBorders Link", NotificationManager.IMPORTANCE_LOW)
            getSystemService(NotificationManager::class.java).createNotificationChannel(ch)
        }
    }

    private fun buildNotification(text: String): Notification {
        val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            Notification.Builder(this, "noborders_sync")
        } else {
            @Suppress("DEPRECATION")
            Notification.Builder(this)
        }
        return builder
            .setContentTitle("NoBorders Active")
            .setContentText(text)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .build()
    }
}
