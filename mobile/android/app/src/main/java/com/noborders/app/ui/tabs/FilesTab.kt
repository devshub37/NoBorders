package com.noborders.app.ui.tabs

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.R
import com.noborders.app.network.ConnectionState
import com.noborders.app.ui.components.NbBorder
import com.noborders.app.ui.components.NbBrown
import com.noborders.app.ui.components.NbBrownSoft
import com.noborders.app.ui.components.NbInk
import com.noborders.app.ui.components.NbMuted
import com.noborders.app.ui.components.NbWhite
import com.noborders.app.ui.components.openConnectedDeviceInFiles

@Composable
fun FilesTab(
    connState: ConnectionState,
    onPickPlayMedia: () -> Unit
) {
    val ctx = LocalContext.current

    Box(
        modifier = Modifier.fillMaxSize(),
        contentAlignment = Alignment.Center
    ) {
        Surface(
            shape = RoundedCornerShape(18.dp),
            color = NbWhite,
            border = BorderStroke(1.dp, NbBorder),
            modifier = Modifier.fillMaxWidth()
        ) {
            Column(
                modifier = Modifier.padding(28.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(14.dp)
            ) {
                Box(
                    modifier = Modifier
                        .size(64.dp)
                        .clip(CircleShape)
                        .background(NbBrownSoft),
                    contentAlignment = Alignment.Center
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_play),
                        contentDescription = null,
                        tint = NbBrown,
                        modifier = Modifier.size(28.dp)
                    )
                }
                Text(
                    text = "Play Media",
                    fontWeight = FontWeight.Bold,
                    fontSize = 20.sp,
                    color = NbInk
                )
                Text(
                    text = "Choose a video or voice recording from your phone or connected device.",
                    fontSize = 13.5.sp,
                    color = NbMuted,
                    textAlign = TextAlign.Center
                )
                Spacer(Modifier.height(4.dp))
                Button(
                    onClick = onPickPlayMedia,
                    shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(
                        containerColor = NbBrown,
                        contentColor = NbWhite
                    ),
                    modifier = Modifier.fillMaxWidth().height(54.dp)
                ) {
                    Icon(
                        painter = painterResource(R.drawable.ic_play),
                        contentDescription = null,
                        modifier = Modifier.size(20.dp)
                    )
                    Spacer(Modifier.width(10.dp))
                    Text("Play", fontWeight = FontWeight.Bold, fontSize = 16.sp)
                }

                if (connState.paired && connState.macId.isNotBlank()) {
                    OutlinedButton(
                        onClick = { openConnectedDeviceInFiles(ctx, connState.macId) },
                        shape = RoundedCornerShape(12.dp),
                        border = BorderStroke(1.dp, NbBorder),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk),
                        modifier = Modifier.fillMaxWidth().height(46.dp)
                    ) {
                        Icon(
                            painter = painterResource(R.drawable.ic_folder),
                            contentDescription = null,
                            modifier = Modifier.size(18.dp)
                        )
                        Spacer(Modifier.width(8.dp))
                        Text("Open Files App", fontWeight = FontWeight.SemiBold, fontSize = 13.5.sp)
                    }
                }
            }
        }
    }
}
