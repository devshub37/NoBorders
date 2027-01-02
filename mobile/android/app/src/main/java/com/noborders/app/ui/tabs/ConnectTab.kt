package com.noborders.app.ui.tabs

import android.animation.ValueAnimator
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.R
import com.noborders.app.network.ConnectionState
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.network.SavedHost
import com.noborders.app.ui.components.CompactActionButton
import com.noborders.app.ui.components.LinkedDeviceCard
import com.noborders.app.ui.components.NbActionVariant
import com.noborders.app.ui.components.NbBrown
import com.noborders.app.ui.components.NbBrownLight
import com.noborders.app.ui.components.NbBorder
import com.noborders.app.ui.components.NbDanger
import com.noborders.app.ui.components.NbInk
import com.noborders.app.ui.components.NbIvory
import com.noborders.app.ui.components.NbMuted
import com.noborders.app.ui.components.NbObsidian
import com.noborders.app.ui.components.NbOk
import com.noborders.app.ui.components.NbWhite
import com.noborders.app.ui.components.SettingsCard
import com.noborders.app.ui.components.ViewOnlyBadge
import com.noborders.app.ui.components.openConnectedDeviceInFiles
import kotlinx.coroutines.launch

@Composable
fun ConnectTab(
    manager: HybridConnectionManager,
    connState: ConnectionState,
    savedHosts: List<SavedHost>,
    hasPerm: Boolean,
    batteryOk: Boolean,
    onOpenSettingsTab: () -> Unit,
    onScanQr: () -> Unit,
    onOpenAccessDialog: (macId: String, title: String) -> Unit,
    skipEntranceAnimation: Boolean = false,
    onEntranceAnimated: () -> Unit = {}
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var pin by remember { mutableStateOf("") }
    var macUrl by remember { mutableStateOf("") }
    var relayUrl by remember { mutableStateOf("") }
    var macId by remember { mutableStateOf("") }
    var showManual by remember { mutableStateOf(false) }
    var pairingInFlight by remember { mutableStateOf(false) }
    var pairMsg by remember { mutableStateOf("") }
    var pairIsError by remember { mutableStateOf(false) }

    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    var entered by rememberSaveable {
        mutableStateOf(skipEntranceAnimation || !animatorsEnabled)
    }
    LaunchedEffect(Unit) {
        if (!entered) {
            entered = true
            onEntranceAnimated()
        }
    }

    Column(
        verticalArrangement = Arrangement.spacedBy(12.dp),
        modifier = Modifier.fillMaxSize().verticalScroll(rememberScrollState())
    ) {
        // Active device status card
        ConnectSectionSlideIn(index = 0, entered = entered) {
            Surface(
                shape = RoundedCornerShape(14.dp),
                color = NbObsidian,
                modifier = Modifier.fillMaxWidth()
            ) {
                Column(
                    modifier = Modifier.padding(16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp)
                ) {
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                            Row(
                                modifier = Modifier.fillMaxWidth(),
                                verticalAlignment = Alignment.CenterVertically,
                                horizontalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                Text(
                                    text = if (connState.paired) {
                                        connState.macName.ifBlank { "Device Linked" }
                                    } else if (connState.statusText.startsWith("Disconnected")) {
                                        "Disconnected"
                                    } else {
                                        "No Device Linked"
                                    },
                                    color = NbWhite,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 16.sp,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                    modifier = Modifier.weight(1f, fill = false)
                                )
                                if (connState.paired && connState.readonly) {
                                    ViewOnlyBadge(darkSurface = true)
                                }
                            }
                            Spacer(Modifier.height(2.dp))
                            Text(
                                text = if (connState.paired) {
                                    "${connState.statusText} · Shown in Files app"
                                } else {
                                    "Link a device to mount its storage in your Files app"
                                },
                                color = NbBrownLight,
                                fontSize = 12.sp
                            )
                        }
                        if (connState.paired) {
                            OutlinedButton(
                                onClick = {
                                    pairMsg = ""
                                    manager.unpair()
                                },
                                shape = RoundedCornerShape(8.dp),
                                border = BorderStroke(1.dp, Color(0xFF473A2E)),
                                contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                colors = ButtonDefaults.outlinedButtonColors(contentColor = NbWhite),
                                modifier = Modifier.defaultMinSize(minWidth = 1.dp, minHeight = 34.dp)
                            ) { Text("Unlink", fontSize = 12.sp, maxLines = 1, softWrap = false) }
                        }
                    }

                    if (connState.paired && connState.macId.isNotBlank()) {
                        Button(
                            onClick = { openConnectedDeviceInFiles(ctx, connState.macId) },
                            shape = RoundedCornerShape(9.dp),
                            colors = ButtonDefaults.buttonColors(
                                containerColor = NbBrown,
                                contentColor = NbWhite
                            ),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Icon(
                                painter = painterResource(R.drawable.ic_folder),
                                contentDescription = null,
                                modifier = Modifier.size(17.dp)
                            )
                            Spacer(Modifier.width(8.dp))
                            Text(
                                "Open Device Storage in Files App",
                                fontWeight = FontWeight.SemiBold,
                                fontSize = 13.5.sp
                            )
                        }
                    }
                }
            }
        }

        // Compact banner if permissions are missing — full controls live in Settings
        if (!hasPerm || !batteryOk) {
            ConnectSectionSlideIn(index = 1, entered = entered) {
                Surface(
                    shape = RoundedCornerShape(12.dp),
                    color = NbWhite,
                    border = BorderStroke(1.dp, NbBrown),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween
                    ) {
                        Column(modifier = Modifier.weight(1f).padding(end = 10.dp)) {
                            Text("Finish permissions setup", fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp, color = NbInk)
                            Text(
                                if (!hasPerm) "All Files Access needed to share phone folders" else "Unrestricted battery keeps sync alive",
                                fontSize = 11.5.sp,
                                color = NbMuted
                            )
                        }
                        CompactActionButton(
                            text = "Settings",
                            variant = NbActionVariant.BROWN,
                            compact = true,
                            onClick = onOpenSettingsTab
                        )
                    }
                }
            }
        }

        // Saved / linked devices
        if (savedHosts.isNotEmpty()) {
            ConnectSectionSlideIn(index = 2, entered = entered) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(
                        "Linked Devices",
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 13.sp,
                        color = NbMuted
                    )
                    for (host in savedHosts) {
                        val isActive = host.macId == connState.macId
                        val isConnectedActive = isActive && connState.connected
                        LinkedDeviceCard(
                            host = host,
                            isActive = isActive,
                            isConnectedActive = isConnectedActive,
                            transport = connState.transport,
                            onSelect = {
                                pairMsg = ""
                                manager.switchHost(host.macId)
                            },
                            onConfigureAccess = {
                                onOpenAccessDialog(host.macId, "Access for ${host.macName.ifBlank { host.macId }}")
                            },
                            onUnlink = {
                                pairMsg = ""
                                manager.unpair(host.macId)
                            }
                        )
                    }
                }
            }
        }

        // Scan QR pairing
        ConnectSectionSlideIn(index = 3, entered = entered) {
            Button(
                onClick = onScanQr,
                shape = RoundedCornerShape(12.dp),
                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                modifier = Modifier.fillMaxWidth().height(54.dp)
            ) {
                Icon(
                    painter = painterResource(R.drawable.ic_qr),
                    contentDescription = null,
                    modifier = Modifier.size(20.dp)
                )
                Spacer(Modifier.width(10.dp))
                Text("Scan Device QR Code", fontWeight = FontWeight.Bold, fontSize = 15.sp)
            }
        }

        // Manual PIN pairing
        ConnectSectionSlideIn(index = 4, entered = entered) {
            SettingsCard(
                modifier = Modifier.animateContentSize(
                    spring(dampingRatio = Spring.DampingRatioNoBouncy, stiffness = Spring.StiffnessMediumLow)
                )
            ) {
                Text("Or link with 6-digit PIN", fontWeight = FontWeight.SemiBold, fontSize = 14.sp, color = NbInk)
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp)
                ) {
                    OutlinedTextField(
                        value = pin,
                        onValueChange = { if (it.length <= 6) pin = it },
                        placeholder = { Text("123456", color = NbMuted) },
                        singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        shape = RoundedCornerShape(9.dp),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedBorderColor = NbBrown,
                            unfocusedBorderColor = NbBorder,
                            focusedContainerColor = NbIvory,
                            unfocusedContainerColor = NbIvory,
                        ),
                        modifier = Modifier.weight(1f)
                    )
                    Button(
                        onClick = {
                            if (pairingInFlight || pin.trim().length < 6) return@Button
                            pairingInFlight = true
                            pairMsg = ""
                            pairIsError = false
                            scope.launch {
                                try {
                                    val r = manager.pairWithPin(
                                        pin,
                                        macUrl.ifBlank { null },
                                        relayUrl.ifBlank { null },
                                        macId.ifBlank { null }
                                    )
                                    r.fold(
                                        onSuccess = {
                                            pairIsError = false
                                            pairMsg = "Connected — storage now in Files app"
                                        },
                                        onFailure = {
                                            pairIsError = true
                                            pairMsg = it.message ?: "Pairing failed"
                                        }
                                    )
                                } finally {
                                    pairingInFlight = false
                                }
                            }
                        },
                        enabled = !pairingInFlight && pin.trim().length >= 6,
                        shape = RoundedCornerShape(9.dp),
                        colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                        modifier = Modifier.height(52.dp)
                    ) { Text(if (pairingInFlight) "Pairing…" else "Connect") }
                }

                TextButton(
                    onClick = { showManual = !showManual },
                    contentPadding = PaddingValues(0.dp),
                    colors = ButtonDefaults.textButtonColors(contentColor = NbBrown)
                ) {
                    Text(if (showManual) "Hide manual options" else "Enter address manually")
                }

                if (showManual) {
                    OutlinedTextField(
                        value = macUrl,
                        onValueChange = { macUrl = it },
                        label = { Text("Device URL (optional)") },
                        singleLine = true,
                        shape = RoundedCornerShape(9.dp),
                        modifier = Modifier.fillMaxWidth()
                    )
                    OutlinedTextField(
                        value = relayUrl,
                        onValueChange = { relayUrl = it },
                        label = { Text("Relay URL (different Wi-Fi)") },
                        singleLine = true,
                        shape = RoundedCornerShape(9.dp),
                        modifier = Modifier.fillMaxWidth()
                    )
                    OutlinedTextField(
                        value = macId,
                        onValueChange = { macId = it },
                        label = { Text("Device ID") },
                        singleLine = true,
                        shape = RoundedCornerShape(9.dp),
                        modifier = Modifier.fillMaxWidth()
                    )
                }

                if (pairMsg.isNotEmpty()) {
                    Text(
                        pairMsg,
                        color = if (pairIsError) NbDanger else NbOk,
                        fontSize = 13.sp
                    )
                }
            }
        }

        Spacer(Modifier.height(6.dp))
    }
}

@Composable
private fun ConnectSectionSlideIn(
    index: Int,
    entered: Boolean,
    content: @Composable () -> Unit
) {
    val delayMs = (index * 45).coerceAtMost(180)
    val alpha by animateFloatAsState(
        targetValue = if (entered) 1f else 0f,
        animationSpec = tween(
            durationMillis = if (entered) 280 else 0,
            delayMillis = if (entered) delayMs else 0,
            easing = FastOutSlowInEasing
        ),
        label = "connectSectionAlpha$index"
    )
    val offsetY by animateFloatAsState(
        targetValue = if (entered) 0f else 18f,
        animationSpec = tween(
            durationMillis = if (entered) 280 else 0,
            delayMillis = if (entered) delayMs else 0,
            easing = FastOutSlowInEasing
        ),
        label = "connectSectionOffset$index"
    )
    Box(
        modifier = Modifier.graphicsLayer {
            this.alpha = alpha
            this.translationY = offsetY.dp.toPx()
        }
    ) {
        content()
    }
}
