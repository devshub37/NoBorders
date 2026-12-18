package com.noborders.app.network

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdateDecisionTest {

    @Test
    fun isNewerVersionComparesSemverAndPrerelease() {
        assertTrue(HybridConnectionManager.isNewerVersion("0.3.2", "0.3.3"))
        assertTrue(HybridConnectionManager.isNewerVersion("0.3.2", "v0.4.0"))
        assertTrue(HybridConnectionManager.isNewerVersion("0.3.3-beta.1", "0.3.3"))
        assertFalse(HybridConnectionManager.isNewerVersion("0.3.2", "0.3.2"))
        assertFalse(HybridConnectionManager.isNewerVersion("0.3.2", "0.3.2-rc.1"))
        assertFalse(HybridConnectionManager.isNewerVersion("0.3.2", "0.3.1"))
    }

    @Test
    fun shouldNotifyUpdateTriggersOncePerPublishedVersionAndRespectsSkip() {
        assertTrue(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "0.3.3",
                skippedVersion = null,
                lastNotifiedVersion = null,
            )
        )
        assertFalse(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "0.3.3",
                skippedVersion = null,
                lastNotifiedVersion = "0.3.3",
            )
        )
        assertFalse(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "0.3.3",
                skippedVersion = "0.3.3",
                lastNotifiedVersion = null,
            )
        )
        // New release v0.3.4 notifies even if v0.3.3 was skipped or previously notified
        assertTrue(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "0.3.4",
                skippedVersion = "0.3.3",
                lastNotifiedVersion = "0.3.3",
            )
        )
    }

    @Test
    fun shouldSurfaceUpdateDialogRespectsChoiceAndAllowsManualCheck() {
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "0.3.3",
                force = false,
                skippedVersion = null,
                dismissedPromptVersion = null,
            )
        )
        // Choosing "Later" or "Skip" suppresses automatic modal popup for that same release
        assertFalse(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "0.3.3",
                force = false,
                skippedVersion = null,
                dismissedPromptVersion = "0.3.3",
            )
        )
        assertFalse(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "0.3.3",
                force = false,
                skippedVersion = "0.3.3",
                dismissedPromptVersion = null,
            )
        )
        // Manual "Check for Updates" still offers the dialog for user decision
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "0.3.3",
                force = true,
                skippedVersion = "0.3.3",
                dismissedPromptVersion = "0.3.3",
            )
        )
        // Next published version surfaces automatically again
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "0.3.4",
                force = false,
                skippedVersion = "0.3.3",
                dismissedPromptVersion = "0.3.3",
            )
        )
    }
}
