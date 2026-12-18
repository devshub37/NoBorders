package com.noborders.app.network

import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.PlaybackException
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.BaseDataSource
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSourceException
import androidx.media3.datasource.DataSpec
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.io.InterruptedIOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.channels.FileChannel
import java.security.MessageDigest
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger

data class RemoteMediaStat(
    val size: Long,
    val mtime: Double = 0.0,
    val mime: String = "application/octet-stream"
)

interface RemoteByteSource {
    fun isLanAvailable(): Boolean
    suspend fun stat(vpath: String): RemoteMediaStat
    suspend fun streamLanRange(
        vpath: String,
        startOffset: Long,
        endInclusive: Long,
        blockSize: Int,
        onBlock: suspend (blockIndex: Int, data: ByteArray) -> Unit
    )

    suspend fun readRelayChunk(vpath: String, offset: Long, length: Int): ByteArray
}

internal class BlockDiskCache(
    private val cacheRoot: File,
    private val sessionKey: String,
    private val maxTotalBytes: Long = 160L * 1024L * 1024L
) {
    private val sessionDir = File(cacheRoot, sessionKey).apply { mkdirs() }
    private val writeCount = AtomicInteger(0)
    private val tmpSeq = AtomicInteger(0)

    fun hasBlock(blockIndex: Int, expectedLength: Int): Boolean {
        if (expectedLength <= 0) return false
        val f = File(sessionDir, "blk_$blockIndex.bin")
        return f.isFile && f.length() == expectedLength.toLong()
    }

    fun readBlock(blockIndex: Int, expectedLength: Int): ByteArray? {
        val f = File(sessionDir, "blk_$blockIndex.bin")
        if (!f.isFile) return null
        val len = f.length()
        if (len != expectedLength.toLong() || len <= 0L) {
            runCatching { f.delete() }
            return null
        }
        return try {
            val bytes = f.readBytes()
            if (bytes.size != expectedLength) {
                runCatching { f.delete() }
                null
            } else {
                runCatching { f.setLastModified(System.currentTimeMillis()) }
                bytes
            }
        } catch (_: Exception) {
            null
        }
    }

    fun writeBlock(blockIndex: Int, data: ByteArray) {
        if (data.isEmpty()) return
        try {
            if (!sessionDir.exists()) sessionDir.mkdirs()
            val target = File(sessionDir, "blk_$blockIndex.bin")
            if (target.isFile && target.length() == data.size.toLong()) return
            val tmp = File(sessionDir, "blk_${blockIndex}.tmp.${tmpSeq.incrementAndGet()}")
            FileOutputStream(tmp).use { fos ->
                fos.write(data)
                fos.flush()
            }
            if (target.exists()) target.delete()
            if (!tmp.renameTo(target)) {
                tmp.copyTo(target, overwrite = true)
                tmp.delete()
            }
            if (writeCount.incrementAndGet() % 16 == 0) {
                pruneRootIfNeeded()
            }
        } catch (_: Exception) {
        }
    }

    fun pruneRootIfNeeded() {
        try {
            val allFiles = cacheRoot.walkTopDown().filter { it.isFile }.toList()
            val now = System.currentTimeMillis()
            for (f in allFiles) {
                if (f.name.contains(".tmp.") && now - f.lastModified() > 15_000L) {
                    f.delete()
                }
            }
            val blockFiles = allFiles.filter { it.name.startsWith("blk_") && it.name.endsWith(".bin") }
            var total = blockFiles.sumOf { it.length() }
            if (total <= maxTotalBytes) return
            val targetTotal = (maxTotalBytes * 3L) / 4L
            val ordered = blockFiles.sortedWith(
                compareBy<File> { it.parentFile == sessionDir }
                    .thenBy { it.lastModified() }
            )
            for (f in ordered) {
                if (total <= targetTotal) break
                val sz = f.length()
                if (f.delete()) {
                    total -= sz
                }
            }
            cacheRoot.listFiles()?.forEach { dir ->
                if (dir.isDirectory && dir != sessionDir && dir.listFiles().isNullOrEmpty()) {
                    dir.delete()
                }
            }
        } catch (_: Exception) {
        }
    }
}

class MediaStreamBlockSession(
    val sessionKey: String,
    val vpath: String,
    initialSize: Long,
    initialMtime: Double,
    initialMime: String,
    private val localCompleteFile: File?,
    private val remoteSource: RemoteByteSource,
    diskCacheRoot: File?,
    val blockSize: Int = DEFAULT_BLOCK_SIZE,
    ramCacheMaxBytes: Int = DEFAULT_RAM_CACHE_BYTES,
    diskCacheMaxBytes: Long = DEFAULT_DISK_CACHE_BYTES,
    ioDispatcher: CoroutineDispatcher = Dispatchers.IO
) {
    companion object {
        const val DEFAULT_BLOCK_SIZE = 262_144
        const val DEFAULT_RAM_CACHE_BYTES = 16 * 1024 * 1024
        const val DEFAULT_DISK_CACHE_BYTES = 160L * 1024L * 1024L

        private const val LAN_PROBE_BLOCKS = 2
        private const val LAN_COALESCED_BLOCKS = 12
        private const val LAN_PREFETCH_AHEAD_BLOCKS = 10
        private const val LAN_REFILL_THRESHOLD_BLOCKS = 5

        private const val RELAY_PREFETCH_AHEAD_BLOCKS = 6
        private const val RELAY_REFILL_THRESHOLD_BLOCKS = 4
        private const val RELAY_CHUNK_BLOCKS = 2
        private const val RELAY_PREFETCH_CONCURRENCY = 3
        private const val MAX_CHUNK_RETRIES = 2
    }

    private val scope = CoroutineScope(SupervisorJob() + ioDispatcher)
    private val statMutex = Mutex()
    private val localFileLock = Any()
    private val cacheLock = Any()
    private val fetchLock = Any()
    private val ramMaxBytes = maxOf(blockSize * 4, ramCacheMaxBytes)
    private val ramCache = object : LinkedHashMap<Int, ByteArray>(64, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<Int, ByteArray>?): Boolean = false
    }
    private var ramUsedBytes = 0L

    private var localRaf: RandomAccessFile? = null
    private var localChannel: FileChannel? = null

    private val diskCache = if (localCompleteFile == null && diskCacheRoot != null) {
        BlockDiskCache(diskCacheRoot, sessionKey, diskCacheMaxBytes).also {
            scope.launch { it.pruneRootIfNeeded() }
        }
    } else {
        null
    }

    private val inFlight = HashMap<Int, CompletableDeferred<ByteArray>>()
    private var lastDemandBlock = -1
    private var sequentialStreak = 0
    private var prefetchJob: Job? = null
    private var prefetchWindowEnd = -1
    private val released = AtomicBoolean(false)

    @Volatile var totalSize: Long = initialSize
        private set
    @Volatile var mtime: Double = initialMtime
        private set
    @Volatile var mime: String = initialMime.ifBlank { "application/octet-stream" }
        private set

    private val _transportBadge = MutableStateFlow(
        when {
            localCompleteFile != null -> "Cached"
            remoteSource.isLanAvailable() -> "LAN Direct"
            else -> "Relay"
        }
    )
    val transportBadge: StateFlow<String> = _transportBadge

    private fun ensureLocalChannel(): FileChannel? {
        val file = localCompleteFile ?: return null
        if (!file.isFile) return null
        synchronized(localFileLock) {
            if (localChannel?.isOpen == true) return localChannel
            return runCatching {
                val raf = RandomAccessFile(file, "r")
                localRaf = raf
                raf.channel.also { localChannel = it }
            }.getOrNull()
        }
    }

    suspend fun ensureSize(): Long {
        if (localCompleteFile != null && localCompleteFile.isFile) {
            totalSize = localCompleteFile.length()
            _transportBadge.value = "Cached"
            return totalSize
        }
        if (totalSize > 0L) return totalSize
        return statMutex.withLock {
            if (totalSize > 0L) return@withLock totalSize
            val st = remoteSource.stat(vpath)
            totalSize = st.size.coerceAtLeast(0L)
            if (st.mtime > 0.0) mtime = st.mtime
            if (st.mime.isNotBlank()) mime = st.mime
            totalSize
        }
    }

    fun ensureSizeBlocking(): Long = runBlocking {
        ensureSize()
    }

    private fun expectedBlockLength(blockIndex: Int, size: Long): Int {
        if (size <= 0L) return 0
        val start = blockIndex.toLong() * blockSize.toLong()
        if (start >= size) return 0
        return minOf(blockSize.toLong(), size - start).toInt()
    }

    private fun getFromRam(blockIndex: Int): ByteArray? = synchronized(cacheLock) {
        ramCache[blockIndex]
    }

    private fun putIntoRam(blockIndex: Int, data: ByteArray) {
        if (data.isEmpty()) return
        synchronized(cacheLock) {
            val prev = ramCache.put(blockIndex, data)
            if (prev != null) {
                ramUsedBytes -= prev.size
            }
            ramUsedBytes += data.size
            val iter = ramCache.entries.iterator()
            while (ramUsedBytes > ramMaxBytes && iter.hasNext()) {
                val eldest = iter.next()
                if (eldest.key == blockIndex) continue
                ramUsedBytes -= eldest.value.size
                iter.remove()
            }
        }
    }

    private fun getCachedBlock(blockIndex: Int, expectedLen: Int): ByteArray? {
        getFromRam(blockIndex)?.let { cached ->
            if (cached.size == expectedLen) return cached
        }
        val diskBytes = diskCache?.readBlock(blockIndex, expectedLen)
        if (diskBytes != null) {
            putIntoRam(blockIndex, diskBytes)
            return diskBytes
        }
        return null
    }

    private fun isBlockCached(blockIndex: Int, size: Long): Boolean {
        val exp = expectedBlockLength(blockIndex, size)
        if (exp <= 0) return false
        if (getFromRam(blockIndex)?.size == exp) return true
        return diskCache?.hasBlock(blockIndex, exp) == true
    }

    private fun storeBlock(blockIndex: Int, data: ByteArray) {
        putIntoRam(blockIndex, data)
        diskCache?.writeBlock(blockIndex, data)
    }

    suspend fun readAt(position: Long, dest: ByteArray, destOffset: Int, length: Int): Int {
        if (length <= 0) return 0
        val size = ensureSize()
        if (position < 0L || position >= size) return -1

        ensureLocalChannel()?.let { ch ->
            _transportBadge.value = "Cached"
            val toRead = minOf(length.toLong(), size - position).toInt()
            val bb = ByteBuffer.wrap(dest, destOffset, toRead)
            val n = ch.read(bb, position)
            return if (n <= 0) -1 else n
        }

        val blockIndex = (position / blockSize.toLong()).toInt()
        val inBlockOffset = (position % blockSize.toLong()).toInt()
        val block = obtainBlock(blockIndex, size)
        if (inBlockOffset >= block.size) return -1
        val available = block.size - inBlockOffset
        val copyLen = minOf(length, available)
        System.arraycopy(block, inBlockOffset, dest, destOffset, copyLen)
        return copyLen
    }

    fun readBlocking(position: Long, dest: ByteArray, destOffset: Int, length: Int): Int {
        return try {
            runBlocking {
                readAt(position, dest, destOffset, length)
            }
        } catch (ie: InterruptedException) {
            Thread.currentThread().interrupt()
            throw InterruptedIOException("Media read interrupted").apply { initCause(ie) }
        } catch (ce: CancellationException) {
            throw InterruptedIOException("Media read cancelled").apply { initCause(ce) }
        } catch (ioe: IOException) {
            throw ioe
        } catch (e: Exception) {
            throw IOException(e.message ?: "Failed to stream media chunk", e)
        }
    }

    private suspend fun obtainBlock(blockIndex: Int, size: Long): ByteArray {
        val expectedLen = expectedBlockLength(blockIndex, size)
        if (expectedLen <= 0) return ByteArray(0)

        val prevDemand: Int
        val isSeq: Boolean
        synchronized(fetchLock) {
            prevDemand = lastDemandBlock
            isSeq = prevDemand >= 0 && (blockIndex == prevDemand + 1 || blockIndex == prevDemand)
            sequentialStreak = if (isSeq) (sequentialStreak + 1).coerceAtMost(100) else 0
            lastDemandBlock = blockIndex
        }

        repeat(3) { attempt ->
            currentCoroutineContext().ensureActive()
            getCachedBlock(blockIndex, expectedLen)?.let { cached ->
                if (isSeq || sequentialStreak >= 1) {
                    maybeSchedulePrefetch(blockIndex + 1, size)
                }
                return cached
            }

            val deferred = synchronized(fetchLock) {
                if (!isSeq && blockIndex > prefetchWindowEnd) {
                    prefetchJob?.cancel()
                    prefetchJob = null
                    prefetchWindowEnd = -1
                } else if (!isSeq && prevDemand >= 0 && blockIndex < prevDemand - 2) {
                    prefetchJob?.cancel()
                    prefetchJob = null
                    prefetchWindowEnd = -1
                }

                inFlight[blockIndex]?.let { existing ->
                    return@synchronized existing
                }

                val def = CompletableDeferred<ByteArray>()
                inFlight[blockIndex] = def
                launchDemandFetch(blockIndex, size, sequentialStreak, def)
                def
            }

            try {
                val result = deferred.await()
                if (sequentialStreak >= 1) {
                    maybeSchedulePrefetch(blockIndex + 1, size)
                }
                return result
            } catch (ce: CancellationException) {
                currentCoroutineContext().ensureActive()
                if (released.get() || attempt >= 2) throw ce
                // A background batch deferred was cancelled; retry on demand while caller is still active.
            }
        }
        return ByteArray(0)
    }

    private fun launchDemandFetch(
        startBlock: Int,
        size: Long,
        streak: Int,
        primaryDeferred: CompletableDeferred<ByteArray>
    ) {
        val totalBlocks = ((size + blockSize.toLong() - 1L) / blockSize.toLong()).toInt()
        scope.launch {
            val lanNow = remoteSource.isLanAvailable()
            if (lanNow) {
                _transportBadge.value = "LAN Direct"
                val windowSize = if (streak >= 1) LAN_COALESCED_BLOCKS else LAN_PROBE_BLOCKS
                val rangeEndBlock = computeContiguousUncachedEnd(startBlock, windowSize, totalBlocks, size)
                val targets = registerBatchDeferreds(startBlock, rangeEndBlock, primaryDeferred)
                val startByte = startBlock.toLong() * blockSize.toLong()
                val endByte = minOf(size - 1L, (rangeEndBlock.toLong() + 1L) * blockSize.toLong() - 1L)
                var lanSucceededPrimary = false
                try {
                    remoteSource.streamLanRange(vpath, startByte, endByte, blockSize) { bIdx, data ->
                        storeBlock(bIdx, data)
                        synchronized(fetchLock) {
                            inFlight.remove(bIdx)
                        }?.complete(data)
                        if (bIdx == startBlock) {
                            lanSucceededPrimary = true
                        }
                    }
                    for (bIdx in startBlock..rangeEndBlock) {
                        val rem = synchronized(fetchLock) { inFlight.remove(bIdx) }
                        if (rem != null && !rem.isCompleted) {
                            val cached = getFromRam(bIdx)
                            if (cached != null) {
                                rem.complete(cached)
                            } else if (bIdx != startBlock) {
                                rem.cancel()
                            }
                        }
                    }
                    if (lanSucceededPrimary || primaryDeferred.isCompleted) {
                        return@launch
                    }
                } catch (ce: CancellationException) {
                    cleanupUncompletedTargets(targets)
                    throw ce
                } catch (_: Exception) {
                    for ((bIdx, def) in targets) {
                        if (bIdx != startBlock) {
                            synchronized(fetchLock) {
                                if (inFlight[bIdx] === def) inFlight.remove(bIdx)
                            }
                            if (!def.isCompleted) def.cancel()
                        }
                    }
                }
            }

            // Relay WebSocket RPC fallback (or primary when not on LAN)
            _transportBadge.value = "Relay"
            try {
                val len = expectedBlockLength(startBlock, size)
                val off = startBlock.toLong() * blockSize.toLong()
                val data = fetchRelayWithRetry(off, len)
                storeBlock(startBlock, data)
                synchronized(fetchLock) {
                    if (inFlight[startBlock] === primaryDeferred) {
                        inFlight.remove(startBlock)
                    }
                }
                primaryDeferred.complete(data)
            } catch (ce: CancellationException) {
                synchronized(fetchLock) {
                    if (inFlight[startBlock] === primaryDeferred) {
                        inFlight.remove(startBlock)
                    }
                }
                primaryDeferred.cancel(ce)
                throw ce
            } catch (t: Throwable) {
                synchronized(fetchLock) {
                    if (inFlight[startBlock] === primaryDeferred) {
                        inFlight.remove(startBlock)
                    }
                }
                primaryDeferred.completeExceptionally(t)
            }
        }
    }

    private fun computeContiguousUncachedEnd(
        startBlock: Int,
        maxCount: Int,
        totalBlocks: Int,
        size: Long
    ): Int {
        var end = startBlock
        val limit = minOf(totalBlocks - 1, startBlock + maxCount - 1)
        while (end + 1 <= limit) {
            val next = end + 1
            val alreadyCachedOrFetching = synchronized(fetchLock) {
                inFlight.containsKey(next)
            } || isBlockCached(next, size)
            if (alreadyCachedOrFetching) break
            end = next
        }
        return end
    }

    private fun registerBatchDeferreds(
        startBlock: Int,
        endBlock: Int,
        primaryDeferred: CompletableDeferred<ByteArray>
    ): List<Pair<Int, CompletableDeferred<ByteArray>>> {
        val list = ArrayList<Pair<Int, CompletableDeferred<ByteArray>>>(endBlock - startBlock + 1)
        synchronized(fetchLock) {
            for (b in startBlock..endBlock) {
                val def = if (b == startBlock) {
                    primaryDeferred
                } else {
                    inFlight[b] ?: CompletableDeferred<ByteArray>().also { inFlight[b] = it }
                }
                list.add(b to def)
            }
        }
        return list
    }

    private fun cleanupUncompletedTargets(targets: List<Pair<Int, CompletableDeferred<ByteArray>>>) {
        synchronized(fetchLock) {
            for ((bIdx, def) in targets) {
                if (inFlight[bIdx] === def) {
                    inFlight.remove(bIdx)
                }
                if (!def.isCompleted) {
                    def.cancel()
                }
            }
        }
    }

    private fun maybeSchedulePrefetch(fromBlock: Int, size: Long) {
        if (released.get() || size <= 0L) return
        val totalBlocks = ((size + blockSize.toLong() - 1L) / blockSize.toLong()).toInt()
        if (fromBlock >= totalBlocks) return

        val lanNow = remoteSource.isLanAvailable()
        val aheadTarget = if (lanNow) LAN_PREFETCH_AHEAD_BLOCKS else RELAY_PREFETCH_AHEAD_BLOCKS
        val refillThreshold = if (lanNow) LAN_REFILL_THRESHOLD_BLOCKS else RELAY_REFILL_THRESHOLD_BLOCKS
        val windowEnd = minOf(totalBlocks - 1, fromBlock + aheadTarget - 1)

        var readyRunway = 0
        for (b in fromBlock..windowEnd) {
            val ready = synchronized(fetchLock) { inFlight.containsKey(b) } || isBlockCached(b, size)
            if (ready) readyRunway++ else break
        }
        if (readyRunway >= refillThreshold || fromBlock + readyRunway > windowEnd) return

        synchronized(fetchLock) {
            if (prefetchJob?.isActive == true && prefetchWindowEnd >= windowEnd) {
                return
            }
            prefetchJob?.cancel()
            prefetchWindowEnd = windowEnd
            val firstUncached = (fromBlock..windowEnd).firstOrNull { b ->
                !inFlight.containsKey(b) && !isBlockCached(b, size)
            } ?: return

            prefetchJob = scope.launch {
                if (remoteSource.isLanAvailable()) {
                    _transportBadge.value = "LAN Direct"
                    prefetchLanRange(firstUncached, windowEnd, totalBlocks, size)
                } else {
                    _transportBadge.value = "Relay"
                    prefetchRelayWindow(firstUncached, windowEnd, size)
                }
            }
        }
    }

    private suspend fun prefetchLanRange(
        startBlock: Int,
        windowEnd: Int,
        totalBlocks: Int,
        size: Long
    ) {
        var cur = startBlock
        while (cur <= windowEnd) {
            currentCoroutineContext().ensureActive()
            val alreadyDone = synchronized(fetchLock) { inFlight.containsKey(cur) } || isBlockCached(cur, size)
            if (alreadyDone) {
                cur++
                continue
            }
            val batchEnd = computeContiguousUncachedEnd(cur, LAN_COALESCED_BLOCKS, totalBlocks, size)
            val targets = synchronized(fetchLock) {
                val list = mutableListOf<Pair<Int, CompletableDeferred<ByteArray>>>()
                for (b in cur..batchEnd) {
                    if (!inFlight.containsKey(b) && !isBlockCached(b, size)) {
                        val d = CompletableDeferred<ByteArray>()
                        inFlight[b] = d
                        list.add(b to d)
                    }
                }
                list
            }
            if (targets.isEmpty()) {
                cur = batchEnd + 1
                continue
            }
            val firstIdx = targets.first().first
            val lastIdx = targets.last().first
            val byteStart = firstIdx.toLong() * blockSize.toLong()
            val byteEnd = minOf(size - 1L, (lastIdx.toLong() + 1L) * blockSize.toLong() - 1L)
            try {
                remoteSource.streamLanRange(vpath, byteStart, byteEnd, blockSize) { bIdx, data ->
                    storeBlock(bIdx, data)
                    synchronized(fetchLock) { inFlight.remove(bIdx) }?.complete(data)
                }
            } catch (ce: CancellationException) {
                cleanupUncompletedTargets(targets)
                throw ce
            } catch (_: Exception) {
                cleanupUncompletedTargets(targets)
                return
            } finally {
                cleanupUncompletedTargets(targets)
            }
            cur = lastIdx + 1
        }
    }

    private suspend fun prefetchRelayWindow(
        startBlock: Int,
        windowEnd: Int,
        size: Long
    ) {
        val jobs = ArrayDeque<Pair<List<Pair<Int, CompletableDeferred<ByteArray>>>, Job>>()
        try {
            var cur = startBlock
            while (cur <= windowEnd || jobs.isNotEmpty()) {
                currentCoroutineContext().ensureActive()
                while (cur <= windowEnd && jobs.size < RELAY_PREFETCH_CONCURRENCY) {
                    val alreadyDone = synchronized(fetchLock) { inFlight.containsKey(cur) } || isBlockCached(cur, size)
                    if (alreadyDone) {
                        cur++
                        continue
                    }
                    val targetBlocks = mutableListOf<Int>()
                    for (offsetIdx in 0 until RELAY_CHUNK_BLOCKS) {
                        val cand = cur + offsetIdx
                        if (cand > windowEnd) break
                        val avail = synchronized(fetchLock) { !inFlight.containsKey(cand) } && !isBlockCached(cand, size)
                        if (!avail) break
                        targetBlocks.add(cand)
                    }
                    if (targetBlocks.isEmpty()) {
                        cur++
                        continue
                    }
                    val registered = synchronized(fetchLock) {
                        targetBlocks.map { b ->
                            val d = CompletableDeferred<ByteArray>()
                            inFlight[b] = d
                            b to d
                        }
                    }
                    val firstB = targetBlocks.first()
                    val lastB = targetBlocks.last()
                    val byteStart = firstB.toLong() * blockSize.toLong()
                    val byteEnd = minOf(size - 1L, (lastB.toLong() + 1L) * blockSize.toLong() - 1L)
                    val totalLen = (byteEnd - byteStart + 1L).toInt()
                    val job = scope.async {
                        try {
                            val combined = fetchRelayWithRetry(byteStart, totalLen)
                            var pos = 0
                            for ((bIdx, _) in registered) {
                                val exp = expectedBlockLength(bIdx, size)
                                val avail = minOf(exp, combined.size - pos).coerceAtLeast(0)
                                val slice = if (avail > 0) combined.copyOfRange(pos, pos + avail) else ByteArray(0)
                                pos += avail
                                if (slice.isNotEmpty()) {
                                    storeBlock(bIdx, slice)
                                    synchronized(fetchLock) { inFlight.remove(bIdx) }?.complete(slice)
                                } else {
                                    synchronized(fetchLock) { inFlight.remove(bIdx) }?.cancel()
                                }
                            }
                        } catch (ce: CancellationException) {
                            cleanupUncompletedTargets(registered)
                            throw ce
                        } catch (_: Throwable) {
                            cleanupUncompletedTargets(registered)
                        }
                    }
                    jobs.addLast(registered to job)
                    cur = lastB + 1
                }
                if (jobs.isNotEmpty()) {
                    val (_, headJob) = jobs.removeFirst()
                    headJob.join()
                }
            }
        } finally {
            while (jobs.isNotEmpty()) {
                val (registered, job) = jobs.removeFirst()
                if (!job.isCompleted) {
                    job.cancel()
                    cleanupUncompletedTargets(registered)
                }
            }
        }
    }

    private suspend fun fetchRelayWithRetry(offset: Long, length: Int): ByteArray {
        var lastErr: Throwable? = null
        for (attempt in 0..MAX_CHUNK_RETRIES) {
            currentCoroutineContext().ensureActive()
            try {
                return remoteSource.readRelayChunk(vpath, offset, length)
            } catch (ce: CancellationException) {
                throw ce
            } catch (t: Throwable) {
                lastErr = t
                if (attempt < MAX_CHUNK_RETRIES) {
                    delay(140L * (attempt + 1))
                }
            }
        }
        throw lastErr ?: IOException("Relay chunk read failed")
    }

    fun pauseBackgroundWork() {
        synchronized(fetchLock) {
            prefetchJob?.cancel()
            prefetchJob = null
            prefetchWindowEnd = -1
        }
    }

    fun clearMemory() {
        pauseBackgroundWork()
        synchronized(cacheLock) {
            ramCache.clear()
            ramUsedBytes = 0L
        }
    }

    fun release() {
        if (released.compareAndSet(false, true)) {
            pauseBackgroundWork()
            synchronized(fetchLock) {
                for (def in inFlight.values) {
                    if (!def.isCompleted) def.cancel()
                }
                inFlight.clear()
            }
            scope.cancel()
            synchronized(cacheLock) {
                ramCache.clear()
                ramUsedBytes = 0L
            }
            synchronized(localFileLock) {
                runCatching { localChannel?.close() }
                runCatching { localRaf?.close() }
                localChannel = null
                localRaf = null
            }
        }
    }
}

class RemoteMediaStreamManager(
    private val cacheRootDir: File,
    private val remoteSource: RemoteByteSource,
    private val localPreviewLookup: (vpath: String, fileName: String, expectedSize: Long) -> File?
) {
    private val lock = Any()
    private val activeRefs = HashMap<String, Pair<MediaStreamBlockSession, Int>>()
    private val idleSessions = object : LinkedHashMap<String, MediaStreamBlockSession>(4, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<String, MediaStreamBlockSession>?): Boolean {
            if (size > 2 && eldest != null) {
                eldest.value.release()
                return true
            }
            return false
        }
    }

    fun buildSessionKey(macId: String, vpath: String, size: Long, mtime: Double): String {
        val raw = "$macId|$vpath|$size|$mtime"
        val digest = MessageDigest.getInstance("SHA-256").digest(raw.toByteArray(Charsets.UTF_8))
        return digest.take(10).joinToString("") { "%02x".format(it) }
    }

    fun acquireSession(
        macId: String,
        vpath: String,
        fileName: String,
        size: Long,
        mtime: Double,
        mime: String
    ): MediaStreamBlockSession {
        val key = buildSessionKey(macId, vpath, size, mtime)
        val localFile = localPreviewLookup(vpath, fileName, size)
        synchronized(lock) {
            val active = activeRefs[key]
            if (active != null) {
                activeRefs[key] = active.first to (active.second + 1)
                return active.first
            }
            val idle = idleSessions.remove(key)
            if (idle != null && (localFile == null || idle.totalSize == size)) {
                activeRefs[key] = idle to 1
                return idle
            }
            val created = MediaStreamBlockSession(
                sessionKey = key,
                vpath = vpath,
                initialSize = size,
                initialMtime = mtime,
                initialMime = mime,
                localCompleteFile = localFile,
                remoteSource = remoteSource,
                diskCacheRoot = File(cacheRootDir, "media_stream_cache")
            )
            activeRefs[key] = created to 1
            return created
        }
    }

    fun releaseSession(session: MediaStreamBlockSession) {
        synchronized(lock) {
            val entry = activeRefs[session.sessionKey] ?: return
            val nextCount = entry.second - 1
            if (nextCount <= 0) {
                activeRefs.remove(session.sessionKey)
                session.pauseBackgroundWork()
                idleSessions[session.sessionKey] = session
            } else {
                activeRefs[session.sessionKey] = entry.first to nextCount
            }
        }
    }

    fun clearAll() {
        synchronized(lock) {
            for ((session, _) in activeRefs.values) {
                session.release()
            }
            activeRefs.clear()
            for (session in idleSessions.values) {
                session.release()
            }
            idleSessions.clear()
        }
    }
}

@OptIn(UnstableApi::class)
class NoBordersMediaDataSource(
    private val session: MediaStreamBlockSession
) : BaseDataSource(/* isNetwork = */ true) {

    private var dataSpec: DataSpec? = null
    private var currentUri: Uri? = null
    private var readPosition: Long = 0L
    private var bytesRemaining: Long = 0L
    private var opened: Boolean = false

    override fun open(dataSpec: DataSpec): Long {
        this.dataSpec = dataSpec
        this.currentUri = dataSpec.uri
        transferInitializing(dataSpec)

        val totalSize = try {
            session.ensureSizeBlocking()
        } catch (ie: InterruptedException) {
            Thread.currentThread().interrupt()
            throw InterruptedIOException("Interrupted while probing media size").apply { initCause(ie) }
        } catch (e: Exception) {
            throw IOException("Failed to open remote media: ${e.message}", e)
        }

        if (dataSpec.position > totalSize) {
            throw DataSourceException(PlaybackException.ERROR_CODE_IO_READ_POSITION_OUT_OF_RANGE)
        }

        readPosition = dataSpec.position
        bytesRemaining = if (dataSpec.length != C.LENGTH_UNSET.toLong()) {
            minOf(dataSpec.length, totalSize - readPosition)
        } else {
            totalSize - readPosition
        }
        opened = true
        transferStarted(dataSpec)
        return bytesRemaining
    }

    override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
        if (length == 0) return 0
        if (bytesRemaining == 0L) return C.RESULT_END_OF_INPUT

        val toRead = minOf(length.toLong(), bytesRemaining).toInt()
        val n = session.readBlocking(readPosition, buffer, offset, toRead)
        if (n <= 0) {
            return C.RESULT_END_OF_INPUT
        }
        readPosition += n
        bytesRemaining -= n
        bytesTransferred(n)
        return n
    }

    override fun getUri(): Uri? = currentUri

    override fun close() {
        currentUri = null
        dataSpec = null
        if (opened) {
            opened = false
            transferEnded()
        }
    }

    class Factory(
        private val session: MediaStreamBlockSession
    ) : DataSource.Factory {
        override fun createDataSource(): DataSource = NoBordersMediaDataSource(session)
    }
}
