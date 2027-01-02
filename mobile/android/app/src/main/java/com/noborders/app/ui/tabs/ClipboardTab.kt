package com.noborders.app.ui.tabs

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.graphics.Bitmap
import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.network.ClipboardItem
import com.noborders.app.network.ConnectionState
import com.noborders.app.network.HybridConnectionManager
import com.noborders.app.ui.components.AnimatedCheckDraw
import com.noborders.app.ui.components.NbBorder
import com.noborders.app.ui.components.NbBrown
import com.noborders.app.ui.components.NbInk
import com.noborders.app.ui.components.NbIvory
import com.noborders.app.ui.components.NbMuted
import com.noborders.app.ui.components.NbObsidian
import com.noborders.app.ui.components.NbOk
import com.noborders.app.ui.components.NbPulseButton
import com.noborders.app.ui.components.NbWhite
import com.noborders.app.ui.components.SettingsCard
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun ClipboardTab(
    manager: HybridConnectionManager,
    connState: ConnectionState,
    clipHistory: List<ClipboardItem>,
    onPickImage: () -> Unit
) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var draft by remember { mutableStateOf("") }

    Column(modifier = Modifier.fillMaxSize()) {
        SettingsCard {
            OutlinedTextField(
                value = draft,
                onValueChange = { draft = it },
                placeholder = { Text("Send text to connected device…", color = NbMuted) },
                minLines = 2,
                maxLines = 4,
                shape = RoundedCornerShape(10.dp),
                colors = OutlinedTextFieldDefaults.colors(
                    focusedBorderColor = NbBrown,
                    unfocusedBorderColor = NbBorder,
                    focusedContainerColor = NbIvory,
                    unfocusedContainerColor = NbIvory,
                ),
                modifier = Modifier.fillMaxWidth()
            )
            Row(
                horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.End),
                modifier = Modifier.fillMaxWidth()
            ) {
                OutlinedButton(
                    onClick = onPickImage,
                    enabled = connState.connected,
                    shape = RoundedCornerShape(9.dp),
                    border = BorderStroke(1.dp, NbBorder),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = NbBrown)
                ) { Text("Photo") }
                OutlinedButton(
                    onClick = {
                        val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                        val txt = cm.primaryClip?.getItemAt(0)?.coerceToText(ctx)?.toString().orEmpty()
                        if (txt.isNotBlank()) draft = txt
                    },
                    shape = RoundedCornerShape(9.dp),
                    border = BorderStroke(1.dp, NbBorder),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk)
                ) { Text("Paste") }
                NbPulseButton(
                    text = "Send",
                    confirmedText = "Sent",
                    enabled = connState.connected && draft.isNotBlank(),
                    containerColor = NbBrown,
                    contentColor = NbWhite,
                    shape = RoundedCornerShape(9.dp)
                ) {
                    if (draft.isNotBlank()) {
                        val ok = manager.pushClipboard(draft)
                        if (ok) {
                            draft = ""
                            Toast.makeText(ctx, "Sent to device", Toast.LENGTH_SHORT).show()
                        } else {
                            Toast.makeText(ctx, "Unable to send — check connection or length", Toast.LENGTH_SHORT).show()
                        }
                        ok
                    } else {
                        false
                    }
                }
            }
        }

        Spacer(Modifier.height(12.dp))

        if (clipHistory.isEmpty()) {
            Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("Clipboard history appears here", color = NbMuted, fontSize = 13.sp)
            }
        } else {
            LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxSize()) {
                items(clipHistory) { item ->
                    if (item.kind == "image" && !item.imageB64.isNullOrBlank()) {
                        var bmp by remember(item.imageB64) { mutableStateOf<Bitmap?>(null) }
                        LaunchedEffect(item.imageB64) {
                            bmp = withContext(Dispatchers.IO) {
                                manager.decodeClipboardBitmap(item.imageB64)
                            }
                        }
                        Surface(
                            shape = RoundedCornerShape(11.dp),
                            color = NbWhite,
                            border = BorderStroke(1.dp, NbBorder),
                            modifier = Modifier.fillMaxWidth()
                        ) {
                            Column(
                                modifier = Modifier.padding(12.dp),
                                verticalArrangement = Arrangement.spacedBy(8.dp)
                            ) {
                                if (bmp != null) {
                                    Image(
                                        bitmap = bmp!!.asImageBitmap(),
                                        contentDescription = item.text.ifBlank { "Clipboard image" },
                                        contentScale = ContentScale.Fit,
                                        modifier = Modifier
                                            .fillMaxWidth()
                                            .heightIn(max = 180.dp)
                                            .clip(RoundedCornerShape(8.dp))
                                            .background(NbIvory)
                                    )
                                }
                                Row(
                                    verticalAlignment = Alignment.CenterVertically,
                                    horizontalArrangement = Arrangement.SpaceBetween,
                                    modifier = Modifier.fillMaxWidth()
                                ) {
                                    Text(
                                        item.text.ifBlank { "Shared Image" },
                                        color = NbMuted,
                                        fontSize = 12.sp,
                                        maxLines = 1,
                                        overflow = TextOverflow.Ellipsis,
                                        modifier = Modifier.weight(1f).padding(end = 8.dp)
                                    )
                                    Button(
                                        onClick = {
                                            scope.launch {
                                                manager.saveClipboardImageToPhone(item).onSuccess { f ->
                                                    Toast.makeText(
                                                        ctx,
                                                        "Saved to Downloads/NoBorders/${f.name}",
                                                        Toast.LENGTH_LONG
                                                    ).show()
                                                }.onFailure { err ->
                                                    Toast.makeText(
                                                        ctx,
                                                        err.message ?: "Save failed",
                                                        Toast.LENGTH_LONG
                                                    ).show()
                                                }
                                            }
                                        },
                                        shape = RoundedCornerShape(8.dp),
                                        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 6.dp),
                                        colors = ButtonDefaults.buttonColors(
                                            containerColor = NbObsidian,
                                            contentColor = NbWhite
                                        )
                                    ) { Text("Save Image", fontSize = 12.sp) }
                                }
                            }
                        }
                    } else {
                        var rowCopied by remember(item.text) { mutableStateOf(false) }
                        LaunchedEffect(rowCopied) {
                            if (rowCopied) {
                                delay(1400)
                                rowCopied = false
                            }
                        }
                        val cardBorder by animateColorAsState(
                            targetValue = if (rowCopied) NbOk else NbBorder,
                            animationSpec = tween(180),
                            label = "clipCardBorder"
                        )
                        val cardScale by animateFloatAsState(
                            targetValue = if (rowCopied) 1.015f else 1f,
                            animationSpec = spring(dampingRatio = Spring.DampingRatioMediumBouncy),
                            label = "clipCardScale"
                        )
                        val rowCheckProg by animateFloatAsState(
                            targetValue = if (rowCopied) 1f else 0f,
                            animationSpec = tween(260),
                            label = "clipCheckProg"
                        )
                        Surface(
                            shape = RoundedCornerShape(11.dp),
                            color = NbWhite,
                            border = BorderStroke(1.dp, cardBorder),
                            modifier = Modifier
                                .fillMaxWidth()
                                .scale(cardScale)
                                .semantics {
                                    role = Role.Button
                                    contentDescription = "Copy clipboard item: ${item.text.take(80)}"
                                }
                                .clickable {
                                    val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
                                    cm.setPrimaryClip(ClipData.newPlainText("NoBorders", item.text))
                                    rowCopied = true
                                    Toast.makeText(ctx, "Copied", Toast.LENGTH_SHORT).show()
                                }
                        ) {
                            Column(Modifier.padding(12.dp)) {
                                Text(item.text, color = NbInk, fontSize = 13.5.sp, maxLines = 4, overflow = TextOverflow.Ellipsis)
                                Spacer(Modifier.height(4.dp))
                                AnimatedContent(
                                    targetState = rowCopied,
                                    transitionSpec = { fadeIn(tween(160)).togetherWith(fadeOut(tween(120))) },
                                    label = "tapCopyLabel"
                                ) { ok ->
                                    if (ok) {
                                        Row(
                                            verticalAlignment = Alignment.CenterVertically,
                                            horizontalArrangement = Arrangement.spacedBy(4.dp)
                                        ) {
                                            AnimatedCheckDraw(color = NbOk, progress = rowCheckProg, modifier = Modifier.size(12.dp))
                                            Text("Copied", color = NbOk, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                        }
                                    } else {
                                        Text("Tap to copy", color = NbBrown, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}
