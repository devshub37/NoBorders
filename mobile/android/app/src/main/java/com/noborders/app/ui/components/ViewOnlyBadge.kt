package com.noborders.app.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun ViewOnlyBadge(
    darkSurface: Boolean = false,
    modifier: Modifier = Modifier
) {
    Surface(
        shape = RoundedCornerShape(999.dp),
        color = if (darkSurface) NbCharcoal else NbBrownSoft,
        border = BorderStroke(1.dp, if (darkSurface) Color(0xFF473A2E) else NbBorder),
        modifier = modifier
    ) {
        Text(
            text = "View Only",
            fontSize = 11.sp,
            fontWeight = FontWeight.SemiBold,
            color = if (darkSurface) NbBrownLight else NbBrown,
            maxLines = 1,
            softWrap = false,
            modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp)
        )
    }
}
