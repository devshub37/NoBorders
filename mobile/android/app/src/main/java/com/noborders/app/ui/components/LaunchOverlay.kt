package com.noborders.app.ui.components

import android.animation.ValueAnimator
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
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
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.R
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * Branded launch overlay combining Echo Ring (#06), Split Text Reveal (#47 / seq #45),
 * and Preloader Counter hairline (#50 / seq #48).
 *
 * Respects ValueAnimator.areAnimatorsEnabled(), supports tap-to-dismiss, and invokes
 * [onFinished] when complete so the caller removes it from composition entirely.
 */
@Composable
fun LaunchOverlay(
    onFinished: () -> Unit,
    modifier: Modifier = Modifier
) {
    val animatorsEnabled = remember { ValueAnimator.areAnimatorsEnabled() }
    val scope = rememberCoroutineScope()
    val interactionSource = remember { MutableInteractionSource() }

    val ringOne = remember { Animatable(0f) }
    val ringTwo = remember { Animatable(0f) }
    val titleReveal = remember { Animatable(0f) }
    val subtitleReveal = remember { Animatable(0f) }
    val progress = remember { Animatable(0f) }
    val overlayAlpha = remember { Animatable(1f) }

    var didComplete by remember { mutableStateOf(false) }

    fun finishOnce() {
        if (!didComplete) {
            didComplete = true
            onFinished()
        }
    }

    fun dismissEarly() {
        if (didComplete) return
        if (!animatorsEnabled) {
            finishOnce()
            return
        }
        scope.launch {
            overlayAlpha.animateTo(0f, animationSpec = tween(140, easing = FastOutSlowInEasing))
            finishOnce()
        }
    }

    LaunchedEffect(Unit) {
        if (!animatorsEnabled) {
            finishOnce()
            return@LaunchedEffect
        }

        launch {
            ringOne.animateTo(1f, animationSpec = tween(600, easing = FastOutSlowInEasing))
        }
        launch {
            delay(120)
            ringTwo.animateTo(1f, animationSpec = tween(540, easing = FastOutSlowInEasing))
        }
        launch {
            titleReveal.animateTo(1f, animationSpec = tween(380, easing = FastOutSlowInEasing))
        }
        launch {
            delay(70)
            subtitleReveal.animateTo(1f, animationSpec = tween(360, easing = FastOutSlowInEasing))
        }

        progress.animateTo(1f, animationSpec = tween(500, easing = FastOutSlowInEasing))
        delay(50)
        overlayAlpha.animateTo(0f, animationSpec = tween(150, easing = FastOutSlowInEasing))
        finishOnce()
    }

    val pct = (progress.value * 100f).toInt().coerceIn(0, 100)

    Box(
        modifier = modifier
            .fillMaxSize()
            .graphicsLayer { alpha = overlayAlpha.value }
            .background(NbObsidian)
            .background(
                Brush.radialGradient(
                    colors = listOf(
                        NbBrown.copy(alpha = 0.28f),
                        NbObsidian
                    )
                )
            )
            .clickable(
                interactionSource = interactionSource,
                indication = null,
                role = Role.Button,
                onClickLabel = "Dismiss launch animation",
                onClick = { dismissEarly() }
            ),
        contentAlignment = Alignment.Center
    ) {
        Column(
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(20.dp),
            modifier = Modifier.padding(24.dp)
        ) {
            // Centered rounded badge with Echo Ring (#06)
            Box(
                modifier = Modifier.size(110.dp),
                contentAlignment = Alignment.Center
            ) {
                Surface(
                    shape = RoundedCornerShape(20.dp),
                    color = androidx.compose.ui.graphics.Color.Transparent,
                    border = BorderStroke(1.5.dp, NbBrownLight.copy(alpha = (1f - ringOne.value) * 0.65f)),
                    modifier = Modifier
                        .size(68.dp)
                        .graphicsLayer {
                            val s = 1f + ringOne.value * 0.56f
                            scaleX = s
                            scaleY = s
                        }
                ) {}

                Surface(
                    shape = RoundedCornerShape(20.dp),
                    color = androidx.compose.ui.graphics.Color.Transparent,
                    border = BorderStroke(1.5.dp, NbBrown.copy(alpha = (1f - ringTwo.value) * 0.58f)),
                    modifier = Modifier
                        .size(68.dp)
                        .graphicsLayer {
                            val s = 1f + ringTwo.value * 0.46f
                            scaleX = s
                            scaleY = s
                        }
                ) {}

                Surface(
                    shape = RoundedCornerShape(18.dp),
                    color = NbObsidian,
                    border = BorderStroke(1.dp, NbBrown.copy(alpha = 0.45f)),
                    modifier = Modifier.size(68.dp)
                ) {
                    Image(
                        painter = painterResource(R.drawable.nb_brand_icon),
                        contentDescription = null,
                        contentScale = ContentScale.Crop,
                        modifier = Modifier.fillMaxSize()
                    )
                }
            }

            // Clipped vertical Split Text Reveal (#47 / seq #45)
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(4.dp)
            ) {
                Box(modifier = Modifier.clipToBounds()) {
                    Text(
                        text = "NoBorders",
                        color = NbWhite,
                        fontSize = 26.sp,
                        fontWeight = FontWeight.Bold,
                        modifier = Modifier.graphicsLayer {
                            alpha = titleReveal.value
                            translationY = (1f - titleReveal.value) * 28.dp.toPx()
                        }
                    )
                }
                Box(modifier = Modifier.clipToBounds()) {
                    Text(
                        text = "Wireless Files & Clipboard",
                        color = NbBrownLight,
                        fontSize = 13.sp,
                        fontWeight = FontWeight.Medium,
                        letterSpacing = 0.4.sp,
                        modifier = Modifier.graphicsLayer {
                            alpha = subtitleReveal.value
                            translationY = (1f - subtitleReveal.value) * 20.dp.toPx()
                        }
                    )
                }
            }

            // Preloader Counter hairline (#50 / seq #48)
            Column(
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(7.dp)
            ) {
                Box(
                    modifier = Modifier
                        .width(156.dp)
                        .height(2.dp)
                        .clip(CircleShape)
                        .background(NbWhite.copy(alpha = 0.14f))
                ) {
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .graphicsLayer {
                                scaleX = progress.value.coerceAtLeast(0.02f)
                                transformOrigin = TransformOrigin(0f, 0.5f)
                            }
                            .background(NbBrownLight)
                    )
                }
                Spacer(modifier = Modifier.height(1.dp))
                Text(
                    text = "$pct%",
                    color = NbBrownLight.copy(alpha = 0.88f),
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    style = TextStyle(fontFeatureSettings = "tnum")
                )
            }
        }
    }
}
