package com.noborders.app.network

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdateDecisionTest {

    @Test
    fun isNewerVersionComparesSemverAndPrerelease() {
        assertTrue(HybridConnectionManager.isNewerVersion("0.3.2", "0.3.3"))
        assertTrue(HybridConnectionManager.isNewerVersion("0.3.2", "v0.4.2"))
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

    @Test
    fun isSigningDigestCompatibleChecksNormalizedSha256Sets() {
        val persistent = "FC:BE:42:B0:CE:6A:9F:61:9A:F4:4E:95:70:84:EC:B7:E1:DD:F5:FE:5B:70:CA:00:2E:F6:17:59:81:7E:D4:C6"
        val persistentLower = "fcbe42b0ce6a9f619af44e957084ecb7e1ddf5fe5b70ca002ef61759817ed4c6"
        val randomOld = "6a132f54973435b9307c531fb279791c804a10b597eb905a2c90447e312ab10c"

        assertTrue(HybridConnectionManager.isSigningDigestCompatible(setOf(persistent), setOf(persistentLower)))
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(setOf(randomOld), setOf(persistentLower)))
        assertTrue(HybridConnectionManager.isSigningDigestCompatible(emptySet(), setOf(persistentLower)))
        assertTrue(HybridConnectionManager.isSigningDigestCompatible(setOf(persistentLower), emptySet()))
    }
}
