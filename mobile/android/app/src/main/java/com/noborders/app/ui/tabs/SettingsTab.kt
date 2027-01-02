package com.noborders.app.ui.tabs

import android.content.ClipData
import android.content.ClipDescription
import android.content.ClipboardManager
import android.content.Context
import android.os.Build
import android.os.PersistableBundle
import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.network.AppUpdateState
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.ui.components.AnimatedCheckDraw
import com.noborders.app.ui.components.NbBorder
import com.noborders.app.ui.components.NbBrown
import com.noborders.app.ui.components.NbBrownSoft
import com.noborders.app.ui.components.NbDanger
import com.noborders.app.ui.components.NbInk
import com.noborders.app.ui.components.NbMuted
import com.noborders.app.ui.components.NbObsidian
import com.noborders.app.ui.components.NbOk
import com.noborders.app.ui.components.NbWhite
import com.noborders.app.ui.components.SettingsCard
import com.noborders.app.ui.components.openAppBatteryDetails
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

@Composable
fun SettingsTab(
    manager: HybridConnectionManager,
    updateState: AppUpdateState,
    hasPerm: Boolean,
    batteryOk: Boolean,
    notifOk: Boolean,
    cameraOk: Boolean,
    recentTick: Int,
    onBumpRecentTick: () -> Unit,
    onOpenDefaultAccessDialog: () -> Unit,
    onRequestPermissions: () -> Unit,
    onRunManualUpdateCheck: () -> Unit
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val recentItems = remember(recentTick) { manager.getRecentOptions() }
    var nameDraft by remember { mutableStateOf(manager.getDeviceName()) }
    var autoClipboardSync by remember { mutableStateOf(manager.isAutoClipboardSyncEnabled()) }
    val defaultPol = remember(recentTick) { manager.getDefaultAccessPolicy() }
    var copyingDebug by remember { mutableStateOf(false) }
    var debugCopied by remember { mutableStateOf(false) }
    var debugCopiedSeq by remember { mutableIntStateOf(0) }

    LaunchedEffect(debugCopiedSeq) {
        if (debugCopiedSeq > 0) {
            debugCopied = true
            delay(1600L)
            debugCopied = false
        }
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(12.dp),
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState())
    ) {
        if (recentItems.isNotEmpty()) {
            SettingsCard {
                Text("Recently Used", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    for (item in recentItems.take(3)) {
                        Surface(
                            onClick = {
                                when (item) {
                                    "Default File Access" -> onOpenDefaultAccessDialog()
                                    "Grant All Permissions" -> onRequestPermissions()
                                    "Check for Updates" -> onRunManualUpdateCheck()
                                    else -> Toast.makeText(ctx, item, Toast.LENGTH_SHORT).show()
                                }
                            },
                            shape = RoundedCornerShape(999.dp),
                            color = NbBrownSoft,
                            border = BorderStroke(1.dp, NbBorder)
                        ) {
                            Text(
                                item,
                                fontSize = 11.5.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = NbBrown,
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis
                            )
                        }
                    }
                }
            }
        }

        SettingsCard {
            Text("Android Setup & Permissions", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
            Text(
                "Files: ${if (hasPerm) "Allowed" else "Needed"} · Battery: ${if (batteryOk) "Unrestricted" else "Optimized"} · Notifications: ${if (notifOk) "Allowed" else "Ask"} · Camera: ${if (cameraOk) "Allowed" else "Ask"}",
                fontSize = 12.sp,
                color = NbMuted
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(
                    onClick = {
                        manager.recordRecentOption("Grant All Permissions")
                        onBumpRecentTick()
                        onRequestPermissions()
                    },
                    shape = RoundedCornerShape(9.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                    modifier = Modifier.weight(1f)
                ) { Text("Grant All") }
                OutlinedButton(
                    onClick = { openAppBatteryDetails(ctx) },
                    shape = RoundedCornerShape(9.dp),
                    border = BorderStroke(1.dp, NbBorder),
                    modifier = Modifier.weight(1f)
                ) { Text("App Battery", color = NbInk) }
            }
        }

        SettingsCard {
            Text("File Access Control", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
            Text(
                "Default access for computers: ${defaultPol.summaryText()}",
                fontSize = 12.5.sp,
                color = NbMuted
            )
            Button(
                onClick = onOpenDefaultAccessDialog,
                shape = RoundedCornerShape(9.dp),
                colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                modifier = Modifier.fillMaxWidth()
            ) { Text("Default Shared Folders & Files ▾") }
        }

        SettingsCard {
            Text("Phone Display Name", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
            OutlinedTextField(
                value = nameDraft,
                onValueChange = { nameDraft = it },
                singleLine = true,
                shape = RoundedCornerShape(9.dp),
                modifier = Modifier.fillMaxWidth()
            )
            Button(
                onClick = {
                    manager.setDeviceName(nameDraft)
                    onBumpRecentTick()
                    Toast.makeText(ctx, "Saved phone name", Toast.LENGTH_SHORT).show()
                },
                shape = RoundedCornerShape(9.dp),
                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                modifier = Modifier.fillMaxWidth()
            ) { Text("Save Name") }
        }

        SettingsCard {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(modifier = Modifier.weight(1f).padding(end = 12.dp)) {
                    Text("Auto-Sync Clipboard", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
                    Text(
                        "Automatically share copied text with your active device and apply incoming clipboard text.",
                        fontSize = 12.sp,
                        color = NbMuted
                    )
                }
                Switch(
                    checked = autoClipboardSync,
                    onCheckedChange = { enabled ->
                        autoClipboardSync = enabled
                        manager.setAutoClipboardSyncEnabled(enabled)
                        onBumpRecentTick()
                    },
                    colors = SwitchDefaults.colors(
                        checkedThumbColor = NbWhite,
                        checkedTrackColor = NbBrown,
                        uncheckedThumbColor = NbMuted,
                        uncheckedTrackColor = NbBorder
                    ),
                    modifier = Modifier.semantics {
                        contentDescription = "Auto-Sync Clipboard"
                    }
                )
            }
        }

        SettingsCard {
            val latestVer = updateState.latestVersion?.takeIf { it.isNotBlank() }
            Text("App Updates · v${updateState.currentVersion}", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
            updateState.errorMessage?.takeIf { it.isNotBlank() }?.let {
                Text(it, fontSize = 12.sp, color = NbDanger)
            } ?: updateState.statusMessage?.takeIf { it.isNotBlank() }?.let {
                Text(it, fontSize = 12.sp, color = NbMuted)
            }
            if (updateState.updateAvailable && !updateState.downloading) {
                Button(
                    onClick = {
                        if (updateState.readyApkPath != null) manager.installDownloadedApk(ctx)
                        else scope.launch { manager.downloadAndInstallUpdate(ctx) }
                    },
                    shape = RoundedCornerShape(10.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                    modifier = Modifier.fillMaxWidth()
                ) { Text(if (updateState.readyApkPath != null) "Install APK" else "Update to v${latestVer ?: ""}") }
            }
            Button(
                onClick = {
                    manager.recordRecentOption("Check for Updates")
                    onBumpRecentTick()
                    onRunManualUpdateCheck()
                },
                enabled = !updateState.checking && !updateState.downloading,
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                modifier = Modifier.fillMaxWidth()
            ) { Text(if (updateState.checking) "Checking…" else "Check for Updates") }
        }

        SettingsCard {
            Text("Diagnostics & About", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = NbInk)
            Text(
                "NoBorders v${updateState.currentVersion} (${updateState.currentVersionCode}) · Copies redacted device, transport, and permission details without tokens or keys.",
                fontSize = 12.sp,
                color = NbMuted
            )
            val copyBg by animateColorAsState(
                targetValue = if (debugCopied) NbOk else NbObsidian,
                animationSpec = tween(180),
                label = "debugCopyBg"
            )
            Button(
                onClick = {
                    if (copyingDebug) return@Button
                    copyingDebug = true
                    scope.launch {
                        try {
                            val bundle = manager.buildRedactedDebugInfo(
                                hasAllFilesPerm = hasPerm,
                                batteryOk = batteryOk,
                                notifOk = notifOk,
                                cameraOk = cameraOk
                            )
                            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as? ClipboardManager
                            val clip = ClipData.newPlainText("NoBorders Debug Info", bundle)
                            val sensitiveKey = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                                ClipDescription.EXTRA_IS_SENSITIVE
                            } else {
                                "android.content.extra.IS_SENSITIVE"
                            }
                            clip.description.extras = PersistableBundle().apply {
                                putBoolean(sensitiveKey, true)
                            }
                            cm?.setPrimaryClip(clip)
                            debugCopiedSeq++
                        } catch (_: Exception) {
                            Toast.makeText(ctx, "Could not copy debug info", Toast.LENGTH_SHORT).show()
                        } finally {
                            copyingDebug = false
                        }
                    }
                },
                enabled = !copyingDebug,
                shape = RoundedCornerShape(10.dp),
                colors = ButtonDefaults.buttonColors(containerColor = copyBg, contentColor = NbWhite),
                modifier = Modifier.fillMaxWidth()
            ) {
                AnimatedContent(
                    targetState = Triple(copyingDebug, debugCopied, Unit),
                    transitionSpec = { fadeIn(tween(150)).togetherWith(fadeOut(tween(120))) },
                    label = "debugCopyContent"
                ) { (isCopying, isCopied, _) ->
                    when {
                        isCopying -> Text("Gathering Debug Info…")
                        isCopied -> Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            AnimatedCheckDraw(color = NbWhite, progress = 1f)
                            Text("Copied Debug Info")
                        }
                        else -> Text("Copy Debug Info")
                    }
                }
            }
        }
        Spacer(Modifier.height(6.dp))
    }
}
