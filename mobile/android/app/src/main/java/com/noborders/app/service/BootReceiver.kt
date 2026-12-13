package com.noborders.app.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) {
            return
        }
        val prefs = context.getSharedPreferences("noborders_pairing", Context.MODE_PRIVATE)
        val hasSavedHosts = runCatching {
            val arr = org.json.JSONArray(prefs.getString("saved_hosts_json", "[]") ?: "[]")
            arr.length() > 0
        }.getOrDefault(false)
        if (!hasSavedHosts && prefs.getString("auth_token", null).isNullOrBlank()) {
            return
        }
        try {
            val svc = Intent(context, NoBordersForegroundService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(svc)
            } else {
                context.startService(svc)
            }
        } catch (_: Exception) {
            // Android 12+ may restrict background FGS start on certain triggers
        }
    }
}
