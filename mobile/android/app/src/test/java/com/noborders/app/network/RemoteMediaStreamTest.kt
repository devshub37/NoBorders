package com.noborders.app.network

import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.io.IOException
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.atomic.AtomicInteger

class RemoteMediaStreamTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    private fun deterministicData(size: Int): ByteArray = ByteArray(size) { idx ->
        ((idx * 31 + 7) and 0xFF).toByte()
    }

    private fun readFullRange(session: MediaStreamBlockSession, start: Long, length: Int): ByteArray {
        val out = ByteArray(length)
        var offset = 0
        while (offset < length) {
            val n = session.readBlocking(start + offset, out, offset, length - offset)
            if (n <= 0) break
            offset += n
        }
        return if (offset == length) out else out.copyOf(offset)
    }

    private class FakeRemoteByteSource(
        private val data: ByteArray,
        var lanEnabled: Boolean = true,
        var failLanTimes: Int = 0,
        var failRelayTimes: Int = 0,
        var relayDelayMs: Long = 0L,
        var lanDelayMs: Long = 0L
    ) : RemoteByteSource {
        val lanCalls = CopyOnWriteArrayList<Pair<Long, Long>>()
        val relayCalls = CopyOnWriteArrayList<Pair<Long, Int>>()
        val statCalls = AtomicInteger(0)

        override fun isLanAvailable(): Boolean = lanEnabled

        override suspend fun stat(vpath: String): RemoteMediaStat {
            statCalls.incrementAndGet()
            return RemoteMediaStat(size = data.size.toLong(), mtime = 1234.5, mime = "video/mp4")
        }

        override suspend fun streamLanRange(
            vpath: String,
            startOffset: Long,
            endInclusive: Long,
            blockSize: Int,
            onBlock: suspend (blockIndex: Int, data: ByteArray) -> Unit
        ) {
            lanCalls.add(startOffset to endInclusive)
            if (failLanTimes > 0) {
                failLanTimes--
                throw IOException("Simulated LAN drop")
            }
            if (lanDelayMs > 0) delay(lanDelayMs)

            var pos = startOffset.toInt()
            val end = minOf(endInclusive.toInt(), data.size - 1)
            var blockIdx = (startOffset / blockSize.toLong()).toInt()
            while (pos <= end) {
                val len = minOf(blockSize, end - pos + 1)
                onBlock(blockIdx++, data.copyOfRange(pos, pos + len))
                pos += len
            }
        }

        override suspend fun readRelayChunk(vpath: String, offset: Long, length: Int): ByteArray {
            relayCalls.add(offset to length)
            if (failRelayTimes > 0) {
                failRelayTimes--
                throw IOException("Simulated Relay glitch")
            }
            if (relayDelayMs > 0) delay(relayDelayMs)
            val start = offset.toInt().coerceAtLeast(0)
            if (start >= data.size) return ByteArray(0)
            val end = minOf(data.size, start + length)
            return data.copyOfRange(start, end)
        }
    }

    @Test
    fun lanCoalescesSequentialReadsAndCachesBackSeeks() {
        val blockSize = 4096
        val total = blockSize * 8 + 333
        val payload = deterministicData(total)
        val source = FakeRemoteByteSource(payload, lanEnabled = true)
        val cacheDir = tempFolder.newFolder("cache_lan")

        val session = MediaStreamBlockSession(
            sessionKey = "lan_test",
            vpath = "movies/demo.mp4",
            initialSize = total.toLong(),
            initialMtime = 100.0,
            initialMime = "video/mp4",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = cacheDir,
            blockSize = blockSize,
            ramCacheMaxBytes = blockSize * 16
        )

        try {
            val fullRead = readFullRange(session, 0L, total)
            assertArrayEquals(payload, fullRead)
            val callsAfterFirstPass = source.lanCalls.size
            assertTrue("Expected coalesced LAN requests (< 6 calls for 9 blocks), got $callsAfterFirstPass", callsAfterFirstPass < 6)
            assertEquals(0, source.relayCalls.size)

            // Back-seek to start should hit RAM cache with zero extra LAN requests
            val replayRead = readFullRange(session, 0L, total)
            assertArrayEquals(payload, replayRead)
            assertEquals(callsAfterFirstPass, source.lanCalls.size)
        } finally {
            session.release()
        }
    }

    @Test
    fun relayProbesMoovWithoutWastingBandwidthAndReadsExactPartialTail() {
        val blockSize = 4096
        val total = blockSize * 10 + 777
        val payload = deterministicData(total)
        val source = FakeRemoteByteSource(payload, lanEnabled = false)
        val cacheDir = tempFolder.newFolder("cache_relay")

        val session = MediaStreamBlockSession(
            sessionKey = "relay_probe_test",
            vpath = "videos/non_faststart.mp4",
            initialSize = total.toLong(),
            initialMtime = 200.0,
            initialMime = "video/mp4",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = cacheDir,
            blockSize = blockSize,
            ramCacheMaxBytes = blockSize * 16
        )

        try {
            // 1. Header probe (ftyp) at byte 0 -> fetches only 1 block
            val head = readFullRange(session, 0L, 64)
            assertArrayEquals(payload.copyOfRange(0, 64), head)

            // 2. Tail probe (moov) near EOF -> fetches only tail block
            val tailStart = (total - 500).toLong()
            val tail = readFullRange(session, tailStart, 500)
            assertArrayEquals(payload.copyOfRange(tailStart.toInt(), total), tail)

            assertEquals("Expected exactly 2 single-block probe RPCs", 2, source.relayCalls.size)
            assertEquals(0L to blockSize, source.relayCalls[0])
            assertEquals((blockSize * 10).toLong() to 777, source.relayCalls[1])

            // 3. Re-open at byte 32 -> hits cached block 0 immediately
            val firstSamples = readFullRange(session, 32L, 128)
            assertArrayEquals(payload.copyOfRange(32, 160), firstSamples)
            assertEquals(2, source.relayCalls.size)
        } finally {
            session.release()
        }
    }

    @Test
    fun concurrentReadersDeduplicateSingleFlightBlockFetch() = runBlocking {
        val blockSize = 4096
        val total = blockSize * 4
        val payload = deterministicData(total)
        val source = FakeRemoteByteSource(payload, lanEnabled = false, relayDelayMs = 60L)
        val cacheDir = tempFolder.newFolder("cache_dedup")

        val session = MediaStreamBlockSession(
            sessionKey = "dedup_test",
            vpath = "videos/clip.mp4",
            initialSize = total.toLong(),
            initialMtime = 300.0,
            initialMime = "video/mp4",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = cacheDir,
            blockSize = blockSize
        )

        try {
            val reads = (0 until 6).map { idx ->
                async {
                    val buf = ByteArray(128)
                    val pos = (idx * 64).toLong()
                    val n = session.readAt(pos, buf, 0, buf.size)
                    assertEquals(128, n)
                    pos to buf
                }
            }.awaitAll()

            for ((pos, buf) in reads) {
                assertArrayEquals(payload.copyOfRange(pos.toInt(), pos.toInt() + 128), buf)
            }
            assertEquals("Expected single-flight deduplication to fetch block 0 once", 1, source.relayCalls.size)
        } finally {
            session.release()
        }
    }

    @Test
    fun lanDropFallsBackSeamlesslyToRelayWithRetry() {
        val blockSize = 4096
        val total = blockSize * 3 + 100
        val payload = deterministicData(total)
        val source = FakeRemoteByteSource(
            data = payload,
            lanEnabled = true,
            failLanTimes = 10,
            failRelayTimes = 2
        )
        val cacheDir = tempFolder.newFolder("cache_fallback")

        val session = MediaStreamBlockSession(
            sessionKey = "fallback_test",
            vpath = "videos/mobile.mov",
            initialSize = -1L, // forces stat() lookup
            initialMtime = 0.0,
            initialMime = "",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = cacheDir,
            blockSize = blockSize
        )

        try {
            val actual = readFullRange(session, 0L, total)
            assertArrayEquals(payload, actual)
            assertEquals(1, source.statCalls.get())
            assertTrue(source.relayCalls.size >= 3)
            assertEquals("Relay", session.transportBadge.value)
        } finally {
            session.release()
        }
    }

    @Test
    fun diskCachePersistsAcrossRamClearAndLocalFileBypassesNetwork() {
        val blockSize = 4096
        val total = blockSize * 2 + 512
        val payload = deterministicData(total)
        val source = FakeRemoteByteSource(payload, lanEnabled = false)
        val cacheDir = tempFolder.newFolder("cache_disk")

        val session = MediaStreamBlockSession(
            sessionKey = "disk_test",
            vpath = "audio/track.flac",
            initialSize = total.toLong(),
            initialMtime = 500.0,
            initialMime = "audio/flac",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = cacheDir,
            blockSize = blockSize
        )

        try {
            assertArrayEquals(payload, readFullRange(session, 0L, total))
            val callsBeforeClear = source.relayCalls.size
            assertTrue(callsBeforeClear >= 2)

            // Clear RAM cache and verify disk block cache serves the full file with zero network calls
            session.clearMemory()
            assertArrayEquals(payload, readFullRange(session, 0L, total))
            assertEquals(callsBeforeClear, source.relayCalls.size)
        } finally {
            session.release()
        }

        // Now verify complete local preview file bypasses network completely
        val localFile = File(tempFolder.root, "cached_local.mp4").apply { writeBytes(payload) }
        val neverCalledSource = FakeRemoteByteSource(payload, lanEnabled = false)
        val localSession = MediaStreamBlockSession(
            sessionKey = "local_test",
            vpath = "videos/local.mp4",
            initialSize = total.toLong(),
            initialMtime = 600.0,
            initialMime = "video/mp4",
            localCompleteFile = localFile,
            remoteSource = neverCalledSource,
            diskCacheRoot = cacheDir,
            blockSize = blockSize
        )
        try {
            assertArrayEquals(payload, readFullRange(localSession, 0L, total))
            assertEquals(0, neverCalledSource.relayCalls.size)
            assertEquals(0, neverCalledSource.lanCalls.size)
            assertEquals("Cached", localSession.transportBadge.value)
        } finally {
            localSession.release()
        }
    }

    @Test
    fun outOfRangeReadReturnsMinusOne() {
        val payload = deterministicData(1024)
        val source = FakeRemoteByteSource(payload, lanEnabled = true)
        val session = MediaStreamBlockSession(
            sessionKey = "eof_test",
            vpath = "audio/short.mp3",
            initialSize = 1024L,
            initialMtime = 1.0,
            initialMime = "audio/mpeg",
            localCompleteFile = null,
            remoteSource = source,
            diskCacheRoot = tempFolder.newFolder("cache_eof"),
            blockSize = 4096
        )
        try {
            val buf = ByteArray(16)
            assertEquals(-1, session.readBlocking(1024L, buf, 0, buf.size))
            assertEquals(-1, session.readBlocking(-1L, buf, 0, buf.size))
        } finally {
            session.release()
        }
    }

    @Test
    fun managerRefCountsAndReusesWarmIdleSessions() {
        val payload = deterministicData(8192)
        val source = FakeRemoteByteSource(payload, lanEnabled = true)
        val rootDir = tempFolder.newFolder("mgr_root")
        val mgr = RemoteMediaStreamManager(
            cacheRootDir = rootDir,
            remoteSource = source,
            localPreviewLookup = { _, _, _ -> null }
        )

        val s1 = mgr.acquireSession("mac1", "v/a.mp4", "a.mp4", 8192L, 10.0, "video/mp4")
        val s2 = mgr.acquireSession("mac1", "v/a.mp4", "a.mp4", 8192L, 10.0, "video/mp4")
        assertTrue(s1 === s2)
        mgr.releaseSession(s1)
        mgr.releaseSession(s2)

        // Re-acquiring warm session should reuse it
        val s3 = mgr.acquireSession("mac1", "v/a.mp4", "a.mp4", 8192L, 10.0, "video/mp4")
        assertTrue(s1 === s3)
        mgr.releaseSession(s3)
        mgr.clearAll()
    }
}
