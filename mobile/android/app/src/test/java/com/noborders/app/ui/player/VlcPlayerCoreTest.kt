package com.noborders.app.ui.player

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class VlcPlayerCoreTest {

    @Test
    fun millisToStringAndRemainingDisplayMatchVlc() {
        assertEquals("00:00", VlcPlayerCore.millisToString(0L))
        assertEquals("01:05", VlcPlayerCore.millisToString(65_000L))
        assertEquals("1:02:03", VlcPlayerCore.millisToString(3_723_000L))
        assertEquals("-00:30", VlcPlayerCore.millisToString(-30_000L))
        assertEquals("1h2min", VlcPlayerCore.millisToString(3_723_000L, text = true))
        assertEquals("5min", VlcPlayerCore.millisToString(300_000L, text = true))
        assertEquals("12s", VlcPlayerCore.millisToString(12_000L, text = true))

        assertEquals("02:00", VlcPlayerCore.formatLengthDisplay(30_000L, 120_000L, showRemaining = false))
        assertEquals("-01:30", VlcPlayerCore.formatLengthDisplay(30_000L, 120_000L, showRemaining = true))
        assertEquals("--:--", VlcPlayerCore.formatLengthDisplay(0L, 0L, showRemaining = true))
    }

    @Test
    fun swipeSeekUsesBicubicFormulaAndClampsBounds() {
        // Under 1cm deadzone returns 0
        assertEquals(0, VlcPlayerCore.computeSwipeSeekJumpMs(0.8f, 1, 10_000L, 600_000L))
        // Forward 4cm jump = (600000 * 0.5^4 + 3000) = 40500ms
        assertEquals(40_500, VlcPlayerCore.computeSwipeSeekJumpMs(4f, 1, 10_000L, 600_000L))
        // Vertical precision coefficient halves jump
        assertEquals(20_250, VlcPlayerCore.computeSwipeSeekJumpMs(4f, 2, 10_000L, 600_000L))
        // Clamp near end and start
        assertEquals(5_000, VlcPlayerCore.computeSwipeSeekJumpMs(8f, 1, 595_000L, 600_000L))
        assertEquals(-4_000, VlcPlayerCore.computeSwipeSeekJumpMs(-8f, 1, 4_000L, 600_000L))
    }

    @Test
    fun speedSliderAndRateRoundTrip() {
        assertEquals(0, VlcPlayerCore.rateToSpeedProgress(0.25f))
        assertEquals(100, VlcPlayerCore.rateToSpeedProgress(1.0f))
        assertEquals(200, VlcPlayerCore.rateToSpeedProgress(8.0f))

        assertEquals(0.25f, VlcPlayerCore.speedProgressToRate(0), 0.001f)
        assertEquals(1.0f, VlcPlayerCore.speedProgressToRate(100), 0.001f)
        assertEquals(8.0f, VlcPlayerCore.speedProgressToRate(200), 0.001f)

        for (target in listOf(0.5f, 1.0f, 1.25f, 1.5f, 2.0f, 4.0f)) {
            val back = VlcPlayerCore.speedProgressToRate(VlcPlayerCore.rateToSpeedProgress(target))
            assertEquals(target, back, 0.05f)
        }

        assertEquals("1x", VlcPlayerCore.formatRateString(1.0f))
        assertEquals("1.25x", VlcPlayerCore.formatRateString(1.25f))
        assertEquals("0.5x", VlcPlayerCore.formatRateString(0.5f))
    }

    @Test
    fun delayStepRoundsAndVolumeBoostCapsAt200Percent() {
        assertEquals(50_000L, VlcPlayerCore.computeDelayStepUs(0L, 50_000L))
        assertEquals(50_000L, VlcPlayerCore.computeDelayStepUs(20_000L, 50_000L))
        assertEquals(70_000L, VlcPlayerCore.computeDelayStepUs(20_000L, 50_000L, fromCustom = true))

        // Boost enabled caps at 2 * audioMax (30)
        assertEquals(30f, VlcPlayerCore.computeNextVolume(28f, -500f, 1000, 15, boostEnabled = true), 0.01f)
        // Boost disabled caps at 1 * audioMax (15)
        assertEquals(15f, VlcPlayerCore.computeNextVolume(14f, -500f, 1000, 15, boostEnabled = false), 0.01f)
        // Floor at 0
        assertEquals(0f, VlcPlayerCore.computeNextVolume(2f, 500f, 1000, 15, boostEnabled = true), 0.01f)
    }

    @Test
    fun abRepeatStateMachineAndResumeChecks() {
        var ab = AbRepeatState()
        assertFalse(ab.active)
        ab = ab.enable().setNextMarker(10_000L)
        assertEquals(10_000L, ab.startMs)
        assertEquals(-1L, ab.stopMs)
        assertFalse(ab.shouldLoopToStart(15_000L))

        ab = ab.setNextMarker(30_000L)
        assertEquals(30_000L, ab.stopMs)
        assertFalse(ab.shouldLoopToStart(29_999L))
        assertTrue(ab.shouldLoopToStart(30_000L))
        assertEquals(0.1f, ab.startFraction(100_000L), 0.001f)
        assertEquals(0.3f, ab.stopFraction(100_000L), 0.001f)

        ab = ab.resetMarkers()
        assertTrue(ab.active)
        assertEquals(-1L, ab.startMs)
        ab = ab.disable()
        assertFalse(ab.active)

        assertFalse(VlcPlayerCore.shouldResumeFromPosition(2_000L, 120_000L))
        assertTrue(VlcPlayerCore.shouldResumeFromPosition(20_000L, 120_000L))
        assertFalse(VlcPlayerCore.shouldResumeFromPosition(118_000L, 120_000L))
    }

    @Test
    fun parseJumpToTimeAndEqLabelFormatting() {
        assertEquals(3_723_000L, VlcPlayerCore.parseJumpToTimeMs("1", "2", "3"))
        assertEquals(90_000L, VlcPlayerCore.parseJumpToTimeMs("", "1", "30"))
        assertNotNull(VlcPlayerCore.parseJumpToTimeMs("0", "0", "0"))
        assertNull(VlcPlayerCore.parseJumpToTimeMs("-1", "0", "0"))
        assertNull(VlcPlayerCore.parseJumpToTimeMs("abc", "0", "0"))

        assertEquals("60Hz", VlcPlayerCore.formatEqBandFrequency(60f))
        assertEquals("1kHz", VlcPlayerCore.formatEqBandFrequency(1000f))
        assertEquals("16kHz", VlcPlayerCore.formatEqBandFrequency(16000f))
    }
}
