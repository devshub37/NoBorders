package com.noborders.app.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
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
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(emptySet(), setOf(persistentLower)))
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(setOf(persistentLower), emptySet()))
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(emptySet(), emptySet()))
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(setOf("  ", ":::"), setOf(persistentLower)))
        assertFalse(HybridConnectionManager.isSigningDigestCompatible(setOf(persistentLower), setOf("")))
    }

    @Test
    fun sha256VerificationRequiresValid64HexDigest() {
        val valid = "FCBE42B0CE6A9F619AF44E957084ECB7E1DDF5FE5B70CA002EF61759817ED4C6"
        assertTrue(AppUpdater.isValidSha256Hex(valid))
        assertTrue(AppUpdater.isValidSha256Hex(" $valid ".lowercase()))
        assertFalse(AppUpdater.isValidSha256Hex(null))
        assertFalse(AppUpdater.isValidSha256Hex(""))
        assertFalse(AppUpdater.isValidSha256Hex("   "))
        assertFalse(AppUpdater.isValidSha256Hex("deadbeef"))
        assertFalse(AppUpdater.isValidSha256Hex("g".repeat(64)))
    }

    @Test
    fun selectPreferredAbiMatchesPriorityAndReturnsNullWhenUnavailable() {
        val available = setOf("arm64-v8a", "armeabi-v7a")
        assertEquals("arm64-v8a", AppUpdater.selectPreferredAbi(listOf("arm64-v8a", "armeabi-v7a"), available))
        assertEquals("armeabi-v7a", AppUpdater.selectPreferredAbi(listOf("armeabi-v7a", "armeabi"), available))
        assertEquals("arm64-v8a", AppUpdater.selectPreferredAbi(listOf(" ARM64-V8A "), available))
        assertNull(AppUpdater.selectPreferredAbi(listOf("x86_64", "x86"), available))
        assertNull(AppUpdater.selectPreferredAbi(emptyList(), available))
        assertNull(AppUpdater.selectPreferredAbi(listOf("arm64-v8a"), emptySet()))
    }

    @Test
    fun pickAndroidAssetPrefersMatchingValidAbiAndFallsBackToUniversal() {
        val uniSha = "a".repeat(64)
        val arm64Sha = "b".repeat(64)
        val armv7Sha = "c".repeat(64)
        val universal = Triple("https://github.com/devshub37/NoBorders/releases/download/v1.0.0/NoBorders.apk", uniSha, 10000L)
        val abis = mapOf(
            "arm64-v8a" to Triple("https://github.com/devshub37/NoBorders/releases/download/v1.0.0/NoBorders-arm64-v8a.apk", arm64Sha, null),
            "armeabi-v7a" to Triple("https://github.com/devshub37/NoBorders/releases/download/v1.0.0/NoBorders-armeabi-v7a.apk", armv7Sha, 10000L),
        )

        // Matching arm64-v8a inherits universal version_code when omitted
        val pickedArm64 = AppUpdater.pickAndroidAsset(universal, abis, listOf("arm64-v8a", "armeabi-v7a"))
        assertEquals(abis["arm64-v8a"]!!.first, pickedArm64.first)
        assertEquals(arm64Sha, pickedArm64.second)
        assertEquals(10000L, pickedArm64.third)

        // Matching 32-bit device gets armeabi-v7a
        val pickedV7 = AppUpdater.pickAndroidAsset(universal, abis, listOf("armeabi-v7a"))
        assertEquals(abis["armeabi-v7a"]!!.first, pickedV7.first)
        assertEquals(armv7Sha, pickedV7.second)

        // Unmatched ABI falls back to universal APK
        assertEquals(universal, AppUpdater.pickAndroidAsset(universal, abis, listOf("x86_64")))

        // ABI missing valid URL or SHA-256 falls back to universal APK
        val badShaAbis = mapOf(
            "arm64-v8a" to Triple("https://github.com/devshub37/NoBorders/releases/download/v1.0.0/NoBorders-arm64-v8a.apk", "", 10000L),
        )
        assertEquals(universal, AppUpdater.pickAndroidAsset(universal, badShaAbis, listOf("arm64-v8a")))

        val badUrlAbis = mapOf(
            "arm64-v8a" to Triple(null, arm64Sha, 10000L),
        )
        assertEquals(universal, AppUpdater.pickAndroidAsset(universal, badUrlAbis, listOf("arm64-v8a")))
    }

    @Test
    fun allowedOfficialHttpsHostsAcceptsOfficialAndRejectsUntrusted() {
        assertTrue(AppUpdater.isAllowedOfficialHttpsHost("github.com"))
        assertTrue(AppUpdater.isAllowedOfficialHttpsHost("objects.githubusercontent.com"))
        assertTrue(AppUpdater.isAllowedOfficialHttpsHost("noborders-beta.vercel.app"))
        assertFalse(AppUpdater.isAllowedOfficialHttpsHost("evil-github.com"))
        assertFalse(AppUpdater.isAllowedOfficialHttpsHost("example.com"))
        assertFalse(AppUpdater.isAllowedOfficialHttpsHost(""))
    }
}
