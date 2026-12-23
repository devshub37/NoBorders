package com.noborders.app.network

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdateDecisionTest {

    @Test
    fun isNewerVersionComparesSemverAndPrerelease() {
        assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "99.0.1"))
        assertTrue(HybridConnectionManager.isNewerVersion("99.0.0", "v99.2.0"))
        assertTrue(HybridConnectionManager.isNewerVersion("99.0.1-beta.1", "99.0.1"))
        assertFalse(HybridConnectionManager.isNewerVersion("99.0.0", "99.0.0"))
        assertFalse(HybridConnectionManager.isNewerVersion("99.0.0", "99.0.0-rc.1"))
        assertFalse(HybridConnectionManager.isNewerVersion("99.0.1", "99.0.0"))
    }

    @Test
    fun shouldNotifyUpdateTriggersOncePerPublishedVersionAndRespectsSkip() {
        assertTrue(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "99.0.1",
                skippedVersion = null,
                lastNotifiedVersion = null,
            )
        )
        assertFalse(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "99.0.1",
                skippedVersion = null,
                lastNotifiedVersion = "99.0.1",
            )
        )
        assertFalse(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "99.0.1",
                skippedVersion = "99.0.1",
                lastNotifiedVersion = null,
            )
        )
        // New release v99.0.2 notifies even if v99.0.1 was skipped or previously notified
        assertTrue(
            HybridConnectionManager.shouldNotifyUpdate(
                latestVersion = "99.0.2",
                skippedVersion = "99.0.1",
                lastNotifiedVersion = "99.0.1",
            )
        )
    }

    @Test
    fun shouldSurfaceUpdateDialogRespectsChoiceAndAllowsManualCheck() {
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "99.0.1",
                force = false,
                skippedVersion = null,
                dismissedPromptVersion = null,
            )
        )
        // Choosing "Later" or "Skip" suppresses automatic modal popup for that same release
        assertFalse(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "99.0.1",
                force = false,
                skippedVersion = null,
                dismissedPromptVersion = "99.0.1",
            )
        )
        assertFalse(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "99.0.1",
                force = false,
                skippedVersion = "99.0.1",
                dismissedPromptVersion = null,
            )
        )
        // Manual "Check for Updates" still offers the dialog for user decision
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "99.0.1",
                force = true,
                skippedVersion = "99.0.1",
                dismissedPromptVersion = "99.0.1",
            )
        )
        // Next published version surfaces automatically again
        assertTrue(
            HybridConnectionManager.shouldSurfaceUpdateDialog(
                latestVersion = "99.0.2",
                force = false,
                skippedVersion = "99.0.1",
                dismissedPromptVersion = "99.0.1",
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
