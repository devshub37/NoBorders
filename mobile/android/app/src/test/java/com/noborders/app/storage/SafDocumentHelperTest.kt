package com.noborders.app.storage

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class SafDocumentHelperTest {

    @Test
    fun encodeAndParseDocIdRoundTripAndRejectsTraversal() {
        val rootId = SafDocumentHelper.encodeDocId("mac1", "")
        assertEquals("mac1:", rootId)
        val parsedRoot = SafDocumentHelper.parseDocId(rootId)
        assertNotNull(parsedRoot)
        assertEquals("mac1", parsedRoot?.macId)
        assertEquals("", parsedRoot?.vpath)

        val fileId = SafDocumentHelper.encodeDocId("mac1", "/Movies/clip.mkv")
        assertEquals("mac1:Movies/clip.mkv", fileId)
        val parsedFile = SafDocumentHelper.parseDocId(fileId)
        assertNotNull(parsedFile)
        assertEquals("mac1", parsedFile?.macId)
        assertEquals("Movies/clip.mkv", parsedFile?.vpath)

        assertNull(SafDocumentHelper.parseDocId("no-colon"))
        assertNull(SafDocumentHelper.parseDocId(":Movies/file.mp4"))
        assertNull(SafDocumentHelper.parseDocId("mac1:../secret.txt"))
        assertNull(SafDocumentHelper.parseDocId("mac1:Movies/../../etc/passwd"))
        assertNull(SafDocumentHelper.parseDocId("mac1:Movies\\..\\secret"))
    }

    @Test
    fun joinChildAndParentPathsValidateNames() {
        assertEquals("clip.mp4", SafDocumentHelper.joinChildPath("", "clip.mp4"))
        assertEquals("Movies/clip.mp4", SafDocumentHelper.joinChildPath("Movies", "clip.mp4"))
        assertNull(SafDocumentHelper.joinChildPath("Movies", ".."))
        assertNull(SafDocumentHelper.joinChildPath("Movies", "."))
        assertNull(SafDocumentHelper.joinChildPath("Movies", "a/b.mp4"))
        assertNull(SafDocumentHelper.joinChildPath("Movies", "a\\b.mp4"))
        assertNull(SafDocumentHelper.joinChildPath("Movies", "  "))

        assertEquals("", SafDocumentHelper.parentPathOf(""))
        assertEquals("", SafDocumentHelper.parentPathOf("clip.mp4"))
        assertEquals("Movies", SafDocumentHelper.parentPathOf("Movies/clip.mp4"))
        assertEquals("Movies/2026", SafDocumentHelper.parentPathOf("Movies/2026/clip.mp4"))
    }

    @Test
    fun isChildOrDescendantChecksPathBoundaries() {
        assertTrue(SafDocumentHelper.isChildOrDescendant("", "Movies"))
        assertTrue(SafDocumentHelper.isChildOrDescendant("", "Movies/clip.mkv"))
        assertFalse(SafDocumentHelper.isChildOrDescendant("", ""))
        assertTrue(SafDocumentHelper.isChildOrDescendant("Movies", "Movies/clip.mkv"))
        assertTrue(SafDocumentHelper.isChildOrDescendant("Movies", "Movies/2026/clip.mkv"))
        assertFalse(SafDocumentHelper.isChildOrDescendant("Movies", "Movies2/clip.mkv"))
        assertFalse(SafDocumentHelper.isChildOrDescendant("Movies", "Movies"))
    }

    @Test
    fun resolveMimeTypeHandlesDirsMediaAndFallbacks() {
        assertEquals(
            "vnd.android.document/directory",
            SafDocumentHelper.resolveMimeType("Movies", "application/octet-stream", isDir = true)
        )
        assertEquals(
            "video/mp4",
            SafDocumentHelper.resolveMimeType("clip.mp4", "video/mp4", isDir = false)
        )
        assertEquals(
            "video/x-matroska",
            SafDocumentHelper.resolveMimeType("movie.mkv", "application/octet-stream", isDir = false)
        )
        assertEquals(
            "audio/opus",
            SafDocumentHelper.resolveMimeType("voice.opus", "", isDir = false)
        )
        assertEquals(
            "audio/flac",
            SafDocumentHelper.resolveMimeType("track.FLAC", "null", isDir = false)
        )
        assertEquals(
            "application/octet-stream",
            SafDocumentHelper.resolveMimeType("blob.unknownext", "", isDir = false)
        )
    }

    @Test
    fun validateOpenModeSupportsReadAndWriteTruncateAndRejectsRwWa() {
        assertEquals(SafDocumentHelper.SafOpenMode.READ_ONLY, SafDocumentHelper.validateOpenMode("r"))
        assertEquals(SafDocumentHelper.SafOpenMode.WRITE_TRUNCATE, SafDocumentHelper.validateOpenMode("w"))
        assertEquals(SafDocumentHelper.SafOpenMode.WRITE_TRUNCATE, SafDocumentHelper.validateOpenMode("wt"))

        for (bad in listOf("rw", "rwt", "wa", "a", "")) {
            var threw = false
            try {
                SafDocumentHelper.validateOpenMode(bad)
            } catch (_: UnsupportedOperationException) {
                threw = true
            }
            assertTrue("Expected UnsupportedOperationException for mode '$bad'", threw)
        }
    }
}
