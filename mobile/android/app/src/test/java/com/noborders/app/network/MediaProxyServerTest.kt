package com.noborders.app.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class MediaProxyServerTest {

    @Test
    fun rejectsMissingOrInvalidTokenAndDisallowsNonGetHeadMethods() {
        val token = MediaProxyRequestParser.generateSessionToken()
        assertEquals(32, token.length)

        val noToken = MediaProxyRequestParser.parseAndValidate(
            "GET",
            "/media/video.mp4?path=Movies%2Fvideo.mp4",
            token
        )
        assertTrue(noToken is MediaProxyParseResult.Error)
        assertEquals(403, (noToken as MediaProxyParseResult.Error).statusCode)

        val wrongToken = MediaProxyRequestParser.parseAndValidate(
            "GET",
            "/media/video.mp4?path=Movies%2Fvideo.mp4&token=deadbeef",
            token
        )
        assertTrue(wrongToken is MediaProxyParseResult.Error)
        assertEquals(403, (wrongToken as MediaProxyParseResult.Error).statusCode)

        val postMethod = MediaProxyRequestParser.parseAndValidate(
            "POST",
            "/media/video.mp4?path=Movies%2Fvideo.mp4&token=$token",
            token
        )
        assertTrue(postMethod is MediaProxyParseResult.Error)
        assertEquals(405, (postMethod as MediaProxyParseResult.Error).statusCode)

        val deleteMethod = MediaProxyRequestParser.parseAndValidate(
            "DELETE",
            "/media/video.mp4?path=Movies%2Fvideo.mp4&token=$token",
            token
        )
        assertTrue(deleteMethod is MediaProxyParseResult.Error)
        assertEquals(405, (deleteMethod as MediaProxyParseResult.Error).statusCode)
    }

    @Test
    fun sanitizesVpathAndAcceptsValidGetAndHeadWithToken() {
        val token = "0123456789abcdef0123456789abcdef"

        assertNull(MediaProxyRequestParser.sanitizeVpath("../etc/passwd"))
        assertNull(MediaProxyRequestParser.sanitizeVpath("Movies/../../secret.txt"))
        assertNull(MediaProxyRequestParser.sanitizeVpath("Movies/foo\u0000.mp4"))
        assertNull(MediaProxyRequestParser.sanitizeVpath("   "))
        assertEquals("Movies/demo.mp4", MediaProxyRequestParser.sanitizeVpath("/Movies//demo.mp4/"))

        val traversal = MediaProxyRequestParser.parseAndValidate(
            "GET",
            "/media/bad.mp4?path=..%2F..%2Fetc%2Fpasswd&token=$token",
            token
        )
        assertTrue(traversal is MediaProxyParseResult.Error)
        assertEquals(400, (traversal as MediaProxyParseResult.Error).statusCode)

        val validGet = MediaProxyRequestParser.parseAndValidate(
            "GET",
            "/media/demo.mkv?path=Movies%2Fdemo.mkv&size=12345&mtime=99.5&mime=video%2Fx-matroska&token=$token",
            token
        )
        assertTrue(validGet is MediaProxyParseResult.Valid)
        val req = (validGet as MediaProxyParseResult.Valid).request
        assertEquals("GET", req.method)
        assertEquals("Movies/demo.mkv", req.vpath)
        assertEquals("demo.mkv", req.fileName)
        assertEquals(12345L, req.requestedSize)
        assertEquals("video/x-matroska", req.mime)

        val validHead = MediaProxyRequestParser.parseAndValidate(
            "HEAD",
            "/media/demo.mkv?path=Movies%2Fdemo.mkv&token=$token",
            token
        )
        assertTrue(validHead is MediaProxyParseResult.Valid)
        assertEquals("HEAD", (validHead as MediaProxyParseResult.Valid).request.method)
    }
}
