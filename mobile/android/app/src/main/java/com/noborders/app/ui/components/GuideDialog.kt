package com.noborders.app.ui.components

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun GuideDialog(onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = NbIvory,
        shape = RoundedCornerShape(16.dp),
        title = {
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text("Quick Guide", fontWeight = FontWeight.Bold, fontSize = 18.sp, color = NbInk)
                Text("How to connect & what NoBorders can do", fontSize = 12.sp, color = NbMuted)
            }
        },
        text = {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .heightIn(max = 420.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(10.dp)
            ) {
                GuideSection("How to Connect") {
                    GuideStep("1. Open NoBorders on your host PC or Mac.")
                    GuideStep("2. Scan the QR code or enter the 6-digit PIN.")
                    GuideStep("3. Allow folder prompts once — it appears in Linked Devices.")
                }
                GuideSection("Ways to Connect") {
                    GuideRow("Same Wi-Fi / Hotspot", "Fastest direct local link, no internet needed.")
                    GuideRow("Private Relay", "Encrypted tunnel across different networks.")
                    GuideRow("Web Browser / Safari", "Open the host link — no app install needed.")
                    GuideRow("Termux CLI", "Headless Android agent from Connect / QR.")
                }
                GuideSection("Features") {
                    GuideRow("Files & Streaming", "Browse, upload, download, ZIP & edit text.")
                    GuideRow("View Only Default", "New devices are read-only; adjust via Access ▾.")
                    GuideRow("Native Mount", "Opens in Finder, File Explorer, or Files app.")
                    GuideRow("Clipboard Sync", "Instant text & image sharing across devices.")
                    GuideRow("Media Player", "Built-in video & audio streaming player.")
                    GuideRow("Devices & Updates", "One entry per device & optional update checks.")
                }
            }
        },
        confirmButton = {
            Button(
                onClick = onDismiss,
                colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite)
            ) { Text("Close") }
        }
    )
}

@Composable
private fun GuideSection(title: String, content: @Composable () -> Unit) {
    Column(
        modifier = Modifier.fillMaxWidth(),
        verticalArrangement = Arrangement.spacedBy(5.dp)
    ) {
        Text(title, fontWeight = FontWeight.Bold, fontSize = 13.5.sp, color = NbBrown)
        content()
    }
}

@Composable
private fun GuideStep(text: String) {
    Text(text, fontSize = 12.5.sp, color = NbInk, lineHeight = 17.sp)
}

@Composable
private fun GuideRow(title: String, detail: String) {
    Column(verticalArrangement = Arrangement.spacedBy(1.dp)) {
        Text(title, fontWeight = FontWeight.SemiBold, fontSize = 12.5.sp, color = NbInk)
        Text(detail, fontSize = 11.5.sp, color = NbMuted, lineHeight = 16.sp)
    }
}
