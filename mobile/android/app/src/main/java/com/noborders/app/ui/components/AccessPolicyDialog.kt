package com.noborders.app.ui.components

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.noborders.app.storage.AccessPolicy
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun AccessControlTree(
    policy: AccessPolicy,
    loadChildren: (String) -> List<Triple<String, String, Boolean>>,
    onPolicyChange: (AccessPolicy) -> Unit,
    modifier: Modifier = Modifier
) {
    val scope = rememberCoroutineScope()
    var expanded by remember { mutableStateOf(setOf<String>()) }
    var loadingRoots by remember { mutableStateOf(true) }
    var rootEntries by remember { mutableStateOf<List<Triple<String, String, Boolean>>>(emptyList()) }
    val allRootIds = remember(rootEntries) { rootEntries.map { it.second } }
    val childrenCache = remember { mutableStateMapOf<String, List<Triple<String, String, Boolean>>>() }
    var loadingPaths by remember { mutableStateOf(setOf<String>()) }

    LaunchedEffect(Unit) {
        loadingRoots = true
        rootEntries = runCatching {
            withContext(Dispatchers.IO) { loadChildren("") }
        }.getOrDefault(emptyList())
        loadingRoots = false
    }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp), modifier = modifier) {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(
                onClick = { onPolicyChange(policy.copy(readonly = true)) },
                shape = RoundedCornerShape(8.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = if (policy.readonly) NbBrown else NbLinen,
                    contentColor = if (policy.readonly) NbWhite else NbInk
                ),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                modifier = Modifier.weight(1f)
            ) {
                Text("View Only", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
            Button(
                onClick = { onPolicyChange(policy.copy(readonly = false)) },
                shape = RoundedCornerShape(8.dp),
                colors = ButtonDefaults.buttonColors(
                    containerColor = if (!policy.readonly) NbBrown else NbLinen,
                    contentColor = if (!policy.readonly) NbWhite else NbInk
                ),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp),
                modifier = Modifier.weight(1f)
            ) {
                Text("Full Access", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, softWrap = false)
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(
                onClick = { onPolicyChange(AccessPolicy(null, null, emptyList(), policy.readonly)) },
                shape = RoundedCornerShape(8.dp),
                border = BorderStroke(1.dp, NbBorder),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp)
            ) {
                Text("Allow All", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = NbInk, maxLines = 1, softWrap = false)
            }
            OutlinedButton(
                onClick = { onPolicyChange(AccessPolicy(emptyList(), emptyList(), emptyList(), policy.readonly)) },
                shape = RoundedCornerShape(8.dp),
                border = BorderStroke(1.dp, NbDanger.copy(alpha = 0.35f)),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 6.dp)
            ) {
                Text("Block All", fontSize = 12.sp, fontWeight = FontWeight.SemiBold, color = NbDanger, maxLines = 1, softWrap = false)
            }
        }

        val flatRows = mutableListOf<Triple<Triple<String, String, Boolean>, Int, Boolean>>()
        fun addKids(parent: String, depth: Int) {
            val kids = childrenCache[parent] ?: return
            for (k in kids) {
                flatRows.add(Triple(k, depth, false))
                if (k.third && k.second in expanded) addKids(k.second, depth + 1)
            }
        }
        for (r in rootEntries) {
            flatRows.add(Triple(r, 0, true))
            if (r.third && r.second in expanded) addKids(r.second, 1)
        }

        Column(
            modifier = Modifier
                .fillMaxWidth()
                .heightIn(max = 300.dp)
                .clip(RoundedCornerShape(10.dp))
                .background(NbWhite)
                .verticalScroll(rememberScrollState())
                .padding(6.dp),
            verticalArrangement = Arrangement.spacedBy(2.dp)
        ) {
            if (loadingRoots) {
                Text(
                    text = "Loading folders…",
                    fontSize = 12.5.sp,
                    color = NbMuted,
                    modifier = Modifier.padding(10.dp)
                )
            }
            for ((entry, depth, isRoot) in flatRows) {
                val (name, vp, isDir) = entry
                val allowed = policy.isPathAllowed(vp)
                val partial = isDir && allowed && policy.hasDeniedDescendant(vp)
                val mark = when {
                    partial -> "◐"
                    allowed -> "☑"
                    else -> "☐"
                }
                val stateLabel = when {
                    partial -> "Partial"
                    allowed -> "Allow"
                    else -> "Deny"
                }
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = 36.dp)
                        .padding(start = (depth * 16).dp, top = 2.dp, bottom = 2.dp)
                ) {
                    if (isDir) {
                        val isExpanded = vp in expanded
                        val isLoading = vp in loadingPaths
                        Text(
                            text = if (isLoading) "…" else if (isExpanded) "▾" else "▸",
                            fontSize = 14.sp,
                            color = NbMuted,
                            modifier = Modifier
                                .width(24.dp)
                                .semantics {
                                    role = Role.Button
                                    contentDescription = if (isExpanded) "Collapse $name" else "Expand $name"
                                }
                                .clickable {
                                    if (isExpanded) {
                                        expanded = expanded - vp
                                    } else if (vp in childrenCache) {
                                        expanded = expanded + vp
                                    } else if (!isLoading) {
                                        loadingPaths = loadingPaths + vp
                                        scope.launch {
                                            val kids = runCatching {
                                                withContext(Dispatchers.IO) { loadChildren(vp) }
                                            }.getOrDefault(emptyList())
                                            childrenCache[vp] = kids
                                            loadingPaths = loadingPaths - vp
                                            expanded = expanded + vp
                                        }
                                    }
                                }
                        )
                    } else {
                        Spacer(Modifier.width(24.dp))
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        modifier = Modifier
                            .weight(1f)
                            .semantics {
                                role = Role.Checkbox
                                contentDescription = "$name access: $stateLabel"
                            }
                            .clickable { onPolicyChange(policy.toggle(vp, isRoot, allRootIds)) }
                    ) {
                        Text(
                            text = "$mark  $name",
                            fontSize = 13.sp,
                            fontWeight = if (isRoot) FontWeight.SemiBold else FontWeight.Normal,
                            color = if (allowed) NbInk else NbMuted,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f)
                        )
                        Surface(
                            shape = RoundedCornerShape(999.dp),
                            color = if (partial) NbBrownSoft else if (allowed) NbLinen else NbIvory,
                            border = BorderStroke(1.dp, NbBorder)
                        ) {
                            Text(
                                text = stateLabel,
                                fontSize = 10.sp,
                                fontWeight = FontWeight.SemiBold,
                                color = if (partial) NbBrown else if (allowed) NbOk else NbDanger,
                                maxLines = 1,
                                softWrap = false,
                                modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp)
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
fun AccessPolicyDialog(
    title: String,
    initialPolicy: AccessPolicy,
    loadChildren: (String) -> List<Triple<String, String, Boolean>>,
    onDismiss: () -> Unit,
    onSave: (AccessPolicy) -> Unit
) {
    var draft by remember { mutableStateOf(initialPolicy) }

    AlertDialog(
        onDismissRequest = onDismiss,
        containerColor = NbIvory,
        titleContentColor = NbInk,
        textContentColor = NbInk,
        title = { Text(title, fontWeight = FontWeight.Bold, fontSize = 16.sp) },
        text = {
            AccessControlTree(
                policy = draft,
                loadChildren = loadChildren,
                onPolicyChange = { draft = it }
            )
        },
        dismissButton = {
            TextButton(onClick = onDismiss) { Text("Cancel", color = NbMuted) }
        },
        confirmButton = {
            Button(
                onClick = { onSave(draft) },
                colors = ButtonDefaults.buttonColors(containerColor = NbBrown, contentColor = NbWhite)
            ) { Text("Save") }
        }
    )
}
