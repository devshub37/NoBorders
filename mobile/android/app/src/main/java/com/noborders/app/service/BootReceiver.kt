package com.noborders.app.service

import android.app.ForegroundServiceStartNotAllowedException
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import com.noborders.app.crypto.SecurePrefs

class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) {
            return
        }
        val prefs = context.getSharedPreferences("noborders_pairing", Context.MODE_PRIVATE)
        val hasSavedHosts = prefs.getBoolean("is_paired_flag", false) || runCatching {
            val securePrefs = SecurePrefs.open(context, "noborders_pairing")
            val rawHosts = securePrefs.getString("saved_hosts_json", null)
            val arr = org.json.JSONArray(rawHosts ?: "[]")
            arr.length() > 0 || !securePrefs.getString("auth_token", null).isNullOrBlank()
        }.getOrDefault(false)
        if (!hasSavedHosts) {
            return
        }
        try {
            val svc = Intent(context, NoBordersForegroundService::class.java)
            context.startForegroundService(svc)
        } catch (e: Exception) {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && e is ForegroundServiceStartNotAllowedException) {
                return
            }
            // Android 12+ may restrict background FGS start on certain triggers
        }
    }
}
