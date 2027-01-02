package com.noborders.app.ui.components

import android.animation.ValueAnimator
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.DocumentsContract
import android.provider.OpenableColumns
import android.provider.Settings
import android.widget.Toast
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.scaleIn
import androidx.compose.animation.scaleOut
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.scale
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.storage.NoBordersDocumentsProvider
import kotlinx.coroutines.delay
import java.util.Locale

val NbObsidian = Color(0xFF110F0D)
val NbCharcoal = Color(0xFF1E1A16)
val NbWhite = Color(0xFFFFFFFF)
val NbIvory = Color(0xFFF8F5F0)
val NbLinen = Color(0xFFEFEAE2)
val NbBorder = Color(0xFFE4DDD3)
val NbInk = Color(0xFF14110E)
val NbMuted = Color(0xFF6F6256)
val NbBrown = Color(0xFF7D4E2D)
val NbBrownLight = Color(0xFFC69A72)
val NbBrownSoft = Color(0x1A7D4E2D)
val NbDanger = Color(0xFF9B2C2C)
val NbOk = Color(0xFF2D6A4F)
val NbOnlineGreen = Color(0xFF22C55E)

val NoBordersColorScheme = lightColorScheme(
    primary = NbBrown,
    onPrimary = NbWhite,
    secondary = NbObsidian,
    onSecondary = NbWhite,
    background = NbIvory,
    onBackground = NbInk,
    surface = NbWhite,
    onSurface = NbInk,
    surfaceVariant = NbLinen,
    onSurfaceVariant = NbMuted,
    outline = NbBorder,
    error = NbDanger,
    onError = NbWhite,
)

enum class NbActionVariant {
    BLACK,
    BROWN,
    OUTLINE,
    DANGER
}

@Composable
fun SettingsCard(
    modifier: Modifier = Modifier,
    content: @Composable ColumnScope.() -> Unit
) {
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = NbWhite,
        border = BorderStroke(1.dp, NbBorder),
        shadowElevation = 0.75.dp,
        modifier = modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
            content = content
        )
    }
}

@Composable
fun LivePulseDot(
    isLive: Boolean,
    modifier: Modifier = Modifier,
    color: Color = NbOnlineGreen,
    inactiveColor: Color = NbMuted,
    size: Dp = 8.dp
) {
    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    if (isLive && animatorsEnabled) {
        val transition = rememberInfiniteTransition(label = "livePulse")
        val ringScale by transition.animateFloat(
            initialValue = 1f,
            targetValue = 2.4f,
            animationSpec = infiniteRepeatable(
                animation = tween(durationMillis = 1700, easing = FastOutSlowInEasing),
                repeatMode = RepeatMode.Restart
            ),
            label = "livePulseScale"
        )
        val ringAlpha by transition.animateFloat(
            initialValue = 0.62f,
            targetValue = 0f,
            animationSpec = infiniteRepeatable(
                animation = tween(durationMillis = 1700, easing = FastOutSlowInEasing),
                repeatMode = RepeatMode.Restart
            ),
            label = "livePulseAlpha"
        )
        Canvas(modifier = modifier.size(size)) {
            val baseRadius = this.size.minDimension / 2f
            drawCircle(
                color = color.copy(alpha = ringAlpha),
                radius = baseRadius * ringScale,
                style = Stroke(width = 1.5.dp.toPx())
            )
            drawCircle(
                color = color,
                radius = baseRadius
            )
        }
    } else {
        val dotColor = if (isLive) color else inactiveColor
        Canvas(modifier = modifier.size(size)) {
            drawCircle(
                color = dotColor,
                radius = this.size.minDimension / 2f
            )
        }
    }
}

@Composable
fun CompactActionButton(
    text: String,
    modifier: Modifier = Modifier,
    variant: NbActionVariant = NbActionVariant.OUTLINE,
    compact: Boolean = true,
    enabled: Boolean = true,
    onClick: () -> Unit
) {
    val shape = RoundedCornerShape(if (compact) 8.dp else 9.dp)
    val contentPadding = if (compact) {
        PaddingValues(horizontal = 10.dp, vertical = 6.dp)
    } else {
        PaddingValues(horizontal = 14.dp, vertical = 8.dp)
    }
    val interactionSource = remember { MutableInteractionSource() }
    val isPressed by interactionSource.collectIsPressedAsState()
    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    val pressScale by animateFloatAsState(
        targetValue = if (isPressed && enabled && animatorsEnabled) 0.965f else 1f,
        animationSpec = spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessHigh),
        label = "compactBtnPress"
    )
    val minMod = modifier
        .scale(pressScale)
        .defaultMinSize(minWidth = 1.dp, minHeight = if (compact) 34.dp else 40.dp)

    when (variant) {
        NbActionVariant.BLACK -> {
            Button(
                onClick = onClick,
                enabled = enabled,
                shape = shape,
                colors = ButtonDefaults.buttonColors(containerColor = NbObsidian, contentColor = NbWhite),
                contentPadding = contentPadding,
                interactionSource = interactionSource,
                modifier = minMod
            ) {
                Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
        }
        NbActionVariant.BROWN -> {
            Button(
                onClick = onClick,
                enabled = enabled,
                shape = shape,
                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite),
                contentPadding = contentPadding,
                interactionSource = interactionSource,
                modifier = minMod
            ) {
                Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
        }
        NbActionVariant.OUTLINE -> {
            OutlinedButton(
                onClick = onClick,
                enabled = enabled,
                shape = shape,
                border = BorderStroke(1.dp, NbBorder),
                colors = ButtonDefaults.outlinedButtonColors(contentColor = NbInk),
                contentPadding = contentPadding,
                interactionSource = interactionSource,
                modifier = minMod
            ) {
                Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
        }
        NbActionVariant.DANGER -> {
            OutlinedButton(
                onClick = onClick,
                enabled = enabled,
                shape = shape,
                border = BorderStroke(1.dp, NbDanger.copy(alpha = 0.35f)),
                colors = ButtonDefaults.outlinedButtonColors(contentColor = NbDanger),
                contentPadding = contentPadding,
                interactionSource = interactionSource,
                modifier = minMod
            ) {
                Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
        }
    }
}

@Composable
fun AnimatedCheckDraw(
    color: Color,
    progress: Float,
    modifier: Modifier = Modifier.size(14.dp)
) {
    Canvas(modifier = modifier) {
        val w = size.width
        val h = size.height
        val p1 = Offset(w * 0.18f, h * 0.54f)
        val p2 = Offset(w * 0.43f, h * 0.78f)
        val p3 = Offset(w * 0.84f, h * 0.24f)
        val strokeW = (w * 0.16f).coerceAtLeast(2f)
        val firstLeg = (progress / 0.42f).coerceIn(0f, 1f)
        if (firstLeg > 0f) {
            drawLine(
                color = color,
                start = p1,
                end = Offset(p1.x + (p2.x - p1.x) * firstLeg, p1.y + (p2.y - p1.y) * firstLeg),
                strokeWidth = strokeW,
                cap = StrokeCap.Round
            )
        }
        val secondLeg = ((progress - 0.42f) / 0.58f).coerceIn(0f, 1f)
        if (secondLeg > 0f) {
            drawLine(
                color = color,
                start = p2,
                end = Offset(p2.x + (p3.x - p2.x) * secondLeg, p2.y + (p3.y - p2.y) * secondLeg),
                strokeWidth = strokeW,
                cap = StrokeCap.Round
            )
        }
    }
}

@Composable
fun NbPulseButton(
    text: String,
    modifier: Modifier = Modifier,
    confirmedText: String = "Copied",
    enabled: Boolean = true,
    containerColor: Color = NbBrown,
    contentColor: Color = NbWhite,
    shape: RoundedCornerShape = RoundedCornerShape(9.dp),
    contentPadding: PaddingValues = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
    onClick: () -> Boolean
) {
    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    var confirmed by remember { mutableStateOf(false) }
    var pulseSeq by remember { mutableIntStateOf(0) }
    LaunchedEffect(pulseSeq) {
        if (pulseSeq > 0) {
            confirmed = true
            delay(1400)
            confirmed = false
        }
    }
    val bg by animateColorAsState(
        targetValue = if (confirmed) NbOk else containerColor,
        animationSpec = tween(if (animatorsEnabled) 180 else 0),
        label = "confirmBg"
    )
    val scale by animateFloatAsState(
        targetValue = if (confirmed && animatorsEnabled) 1.04f else 1f,
        animationSpec = if (animatorsEnabled) {
            spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessMedium)
        } else {
            tween(0)
        },
        label = "confirmScale"
    )
    val checkProgress by animateFloatAsState(
        targetValue = if (confirmed) 1f else 0f,
        animationSpec = tween(durationMillis = if (!animatorsEnabled) 0 else if (confirmed) 260 else 120),
        label = "checkDraw"
    )
    Button(
        onClick = {
            if (onClick()) {
                pulseSeq++
            }
        },
        enabled = enabled,
        shape = shape,
        colors = ButtonDefaults.buttonColors(containerColor = bg, contentColor = contentColor),
        contentPadding = contentPadding,
        modifier = modifier.scale(scale)
    ) {
        AnimatedContent(
            targetState = confirmed,
            transitionSpec = {
                (fadeIn(tween(180)) + scaleIn(initialScale = 0.8f, animationSpec = tween(180)))
                    .togetherWith(fadeOut(tween(140)) + scaleOut(targetScale = 0.8f, animationSpec = tween(140)))
            },
            label = "confirmContent"
        ) { isOk ->
            if (isOk) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp)
                ) {
                    AnimatedCheckDraw(color = contentColor, progress = checkProgress)
                    Text(confirmedText, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold)
                }
            } else {
                Text(text, fontSize = 12.5.sp, fontWeight = FontWeight.SemiBold)
            }
        }
    }
}

fun openConnectedDeviceInFiles(ctx: Context, macId: String) {
    val rootUri = DocumentsContract.buildRootUri(NoBordersDocumentsProvider.AUTHORITY, macId)
    val docUri = DocumentsContract.buildDocumentUri(NoBordersDocumentsProvider.AUTHORITY, "$macId:")
    val attempts = mutableListOf(
        Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(rootUri, DocumentsContract.Root.MIME_TYPE_ITEM)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        },
        Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(docUri, DocumentsContract.Document.MIME_TYPE_DIR)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        }
    )
    val pm = ctx.packageManager
    for (pkg in listOf("com.google.android.documentsui", "com.android.documentsui")) {
        pm.getLaunchIntentForPackage(pkg)?.let { launchIntent ->
            launchIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            attempts.add(launchIntent)
        }
    }
    for (intent in attempts) {
        if (intent.resolveActivity(pm) == null) continue
        try {
            ctx.startActivity(intent)
            return
        } catch (_: ActivityNotFoundException) {
        } catch (_: Exception) {
        }
    }
    Toast.makeText(
        ctx,
        "Open your phone's Files app and pick your linked device from the sidebar.",
        Toast.LENGTH_LONG
    ).show()
}

fun openAppBatteryDetails(ctx: Context) {
    val pkg = ctx.packageName
    val mfg = Build.MANUFACTURER.lowercase(Locale.ROOT)
    val oemIntents = mutableListOf<Intent>()
    if (mfg.contains("vivo") || mfg.contains("iqoo")) {
        oemIntents.add(
            Intent().setClassName(
                "com.iqoo.secure",
                "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager"
            )
        )
        oemIntents.add(
            Intent().setClassName(
                "com.vivo.permissionmanager",
                "com.vivo.permissionmanager.activity.BgStartUpManagerActivity"
            )
        )
    } else if (mfg.contains("xiaomi") || mfg.contains("redmi") || mfg.contains("poco")) {
        oemIntents.add(
            Intent().setClassName(
                "com.miui.securitycenter",
                "com.miui.permcenter.autostart.AutoStartManagementActivity"
            )
        )
    } else if (mfg.contains("oppo") || mfg.contains("realme") || mfg.contains("oneplus")) {
        oemIntents.add(
            Intent().setClassName(
                "com.coloros.safecenter",
                "com.coloros.safecenter.permission.startup.StartupAppListActivity"
            )
        )
    }
    oemIntents.add(
        Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$pkg"))
    )
    for (intent in oemIntents) {
        try {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            ctx.startActivity(intent)
            return
        } catch (_: Exception) {}
    }
}

fun resolveUriDisplayName(ctx: Context, uri: Uri): String {
    try {
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (idx >= 0 && c.moveToFirst()) {
                c.getString(idx)?.takeIf { it.isNotBlank() }?.let { return it }
            }
        }
    } catch (_: Exception) {}
    return uri.lastPathSegment?.substringAfterLast('/')?.takeIf { it.isNotBlank() } ?: "Shared item"
}
