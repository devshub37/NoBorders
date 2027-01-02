package com.noborders.app.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.network.SavedHost

@Composable
fun LinkedDeviceCard(
    host: SavedHost,
    isActive: Boolean,
    isConnectedActive: Boolean,
    transport: String,
    onSelect: () -> Unit,
    onConfigureAccess: () -> Unit,
    onUnlink: () -> Unit,
    modifier: Modifier = Modifier,
    accessSummary: String? = null
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = NbWhite,
        border = BorderStroke(1.dp, if (isActive) NbBrown else NbBorder),
        modifier = modifier
            .fillMaxWidth()
            .semantics {
                role = Role.Button
                contentDescription = "Select device ${host.macName.ifBlank { host.macId }}"
            }
            .clickable(onClick = onSelect)
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .padding(12.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                LivePulseDot(
                    isLive = isConnectedActive,
                    color = NbOnlineGreen,
                    inactiveColor = if (isActive) NbBrownLight else NbBorder,
                    size = 9.dp
                )
                Column(
                    modifier = Modifier.weight(1f),
                    verticalArrangement = Arrangement.spacedBy(2.dp)
                ) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp)
                    ) {
                        Text(
                            text = host.macName.ifBlank { host.macId },
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 14.sp,
                            color = NbInk,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f)
                        )
                        if (host.readonly) {
                            ViewOnlyBadge()
                        }
                    }
                    val statusPart = when {
                        isConnectedActive && transport == "relay" -> "Active · Relay"
                        isConnectedActive -> "Active · Same Wi-Fi"
                        isActive -> "Connecting…"
                        else -> "Tap to switch"
                    }
                    val fullSummary = if (!accessSummary.isNullOrBlank()) "$statusPart · $accessSummary" else statusPart
                    Text(
                        text = fullSummary,
                        fontSize = 11.5.sp,
                        color = NbMuted,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis
                    )
                }
            }
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(1.dp)
                    .background(NbBorder.copy(alpha = 0.7f))
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End)
            ) {
                CompactActionButton(
                    text = "Access ▾",
                    variant = NbActionVariant.OUTLINE,
                    compact = true,
                    onClick = onConfigureAccess
                )
                CompactActionButton(
                    text = "Unlink",
                    variant = NbActionVariant.DANGER,
                    compact = true,
                    onClick = onUnlink
                )
            }
        }
    }
}
