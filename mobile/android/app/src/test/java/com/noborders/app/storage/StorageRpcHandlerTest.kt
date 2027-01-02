package com.noborders.app.storage

import com.noborders.app.crypto.InMemorySharedPreferences
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.nio.file.Files

class StorageRpcHandlerTest {

    @get:Rule
    val tempFolder = TemporaryFolder()

    @Test
    fun blocksSymlinkEscapeInListStatReadAndSearch() {
        val rootDir = tempFolder.newFolder("shared_root")
        val outsideDir = tempFolder.newFolder("outside_secret")
        val outsideFile = File(outsideDir, "secret_notes.txt").apply {
            writeText("top-secret-outside-data")
        }
        val insideFile = File(rootDir, "inside_notes.txt").apply {
            writeText("safe-inside-data")
        }

        val linkToOutsideFile = File(rootDir, "escape_notes.txt")
        val linkToOutsideDir = File(rootDir, "escape_dir")
        var symlinksSupported = true
        try {
            Files.createSymbolicLink(linkToOutsideFile.toPath(), outsideFile.toPath())
            Files.createSymbolicLink(linkToOutsideDir.toPath(), outsideDir.toPath())
        } catch (_: Exception) {
            symlinksSupported = false
        }

        val handler = StorageRpcHandler(
            accessPrefs = InMemorySharedPreferences(),
            rootsProvider = { listOf("internal" to rootDir) }
        )
        handler.setDefaultPolicy(AccessPolicy(allowedRoots = null, allowedPaths = null, deniedPaths = emptyList(), readonly = false))

        val listRes = handler.handle("fs.list", JSONObject().put("path", "internal")) as JSONObject
        val listedNames = (0 until listRes.getJSONArray("entries").length()).map {
            listRes.getJSONArray("entries").getJSONObject(it).getString("name")
        }
        assertTrue(insideFile.name in listedNames)

        val searchRes = handler.handle("fs.search", JSONObject().put("query", "notes")) as JSONObject
        val searchedNames = (0 until searchRes.getJSONArray("entries").length()).map {
            searchRes.getJSONArray("entries").getJSONObject(it).getString("name")
        }
        assertTrue("inside_notes.txt" in searchedNames)

        if (symlinksSupported) {
            assertFalse("Escaping file symlink must be skipped from fs.list", "escape_notes.txt" in listedNames)
            assertFalse("Escaping dir symlink must be skipped from fs.list", "escape_dir" in listedNames)
            assertFalse("Escaping file symlink must be skipped from fs.search", "escape_notes.txt" in searchedNames)
            assertFalse("Escaping dir symlink must be skipped from fs.search", "secret_notes.txt" in searchedNames)

            var blockedStat = false
            try {
                handler.handle("fs.stat", JSONObject().put("path", "internal/escape_notes.txt"))
            } catch (e: StorageRpcException) {
                blockedStat = e.status == 403
            }
            assertTrue("Expected 403 on symlink escape stat", blockedStat)

            var blockedRead = false
            try {
                handler.handle("fs.read_text", JSONObject().put("path", "internal/escape_dir/secret_notes.txt"))
            } catch (e: StorageRpcException) {
                blockedRead = e.status == 403
            }
            assertTrue("Expected 403 on symlink escape read_text", blockedRead)
        }
    }

    @Test
    fun accessPolicyEnforcesReadonlyAndPathToggles() {
        val rootDir = tempFolder.newFolder("policy_root")
        File(rootDir, "doc.txt").writeText("hello")
        val handler = StorageRpcHandler(
            accessPrefs = InMemorySharedPreferences(),
            rootsProvider = { listOf("internal" to rootDir) }
        )

        // Default policy is readonly=true
        var deniedWrite = false
        try {
            handler.handle("fs.write_text", JSONObject().put("path", "internal/new.txt").put("text", "abc"))
        } catch (e: StorageRpcException) {
            deniedWrite = e.status == 403
        }
        assertTrue(deniedWrite)

        // Toggle subfolder denial & verify partial summary
        val base = AccessPolicy(readonly = false)
        val toggled = base.toggle("internal/Private", isRoot = false, allRootIds = listOf("internal"))
        assertFalse(toggled.isPathAllowed("internal/Private/secret.txt"))
        assertTrue(toggled.isPathAllowed("internal/Public/readme.txt"))
        assertTrue(toggled.hasDeniedDescendant("internal"))
        assertEquals("Custom", toggled.summaryText())
    }

    @Test
    fun rejectsDanglingSymlinkEscapeAndDirectoryWriteText() {
        val rootDir = tempFolder.newFolder("dangling_root")
        val outsideDir = tempFolder.newFolder("dangling_outside")
        val subDir = File(rootDir, "existing_dir").apply { mkdirs() }
        val danglingAbsTarget = File(outsideDir, "dangling_secret.txt")
        val danglingRelLink = File(rootDir, "dangling_rel")
        val danglingAbsLink = File(rootDir, "dangling_abs")

        var symlinksSupported = true
        try {
            Files.createSymbolicLink(
                danglingRelLink.toPath(),
                java.nio.file.Paths.get("../dangling_outside/dangling_rel_secret.txt")
            )
            Files.createSymbolicLink(danglingAbsLink.toPath(), danglingAbsTarget.toPath())
        } catch (_: Exception) {
            symlinksSupported = false
        }

        val handler = StorageRpcHandler(
            accessPrefs = InMemorySharedPreferences(),
            rootsProvider = { listOf("internal" to rootDir) }
        )
        handler.setDefaultPolicy(AccessPolicy(allowedRoots = null, allowedPaths = null, deniedPaths = emptyList(), readonly = false))

        var dirWriteError: StorageRpcException? = null
        try {
            handler.handle(
                "fs.write_text",
                JSONObject().put("path", "internal/${subDir.name}").put("text", "should-fail")
            )
        } catch (e: StorageRpcException) {
            dirWriteError = e
        }
        assertEquals(400, dirWriteError?.status)
        assertEquals("bad_request", dirWriteError?.code)

        if (symlinksSupported) {
            val listRes = handler.handle("fs.list", JSONObject().put("path", "internal")) as JSONObject
            val listedNames = (0 until listRes.getJSONArray("entries").length()).map {
                listRes.getJSONArray("entries").getJSONObject(it).getString("name")
            }
            assertFalse("Dangling escaping symlink must not appear in fs.list", "dangling_rel" in listedNames)
            assertFalse("Dangling escaping symlink must not appear in fs.list", "dangling_abs" in listedNames)

            for (badPath in listOf("internal/dangling_rel", "internal/dangling_abs", "internal/dangling_rel/child.txt")) {
                var statErr: StorageRpcException? = null
                try {
                    handler.handle("fs.stat", JSONObject().put("path", badPath))
                } catch (e: StorageRpcException) {
                    statErr = e
                }
                assertEquals("Expected 403 on dangling symlink stat for $badPath", 403, statErr?.status)

                var writeErr: StorageRpcException? = null
                try {
                    handler.handle("fs.write_text", JSONObject().put("path", badPath).put("text", "pwned"))
                } catch (e: StorageRpcException) {
                    writeErr = e
                }
                assertEquals("Expected 403 on dangling symlink write_text for $badPath", 403, writeErr?.status)
            }
            assertFalse(File(outsideDir, "dangling_rel_secret.txt").exists())
            assertFalse(danglingAbsTarget.exists())
        }
    }
}
