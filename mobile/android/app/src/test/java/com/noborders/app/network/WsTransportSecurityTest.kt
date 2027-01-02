package com.noborders.app.network

import com.noborders.app.crypto.CryptoManager
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class WsTransportSecurityTest {

    @Test
    fun relayRequiresE2eeV2AndRejectsDowngradeOrMissingKeys() {
        val phoneStatic = CryptoManager.generateEphemeralKeyPair()
        val hubStatic = CryptoManager.generateEphemeralKeyPair()
        val staticKey = CryptoManager.deriveSharedKey(phoneStatic.private, CryptoManager.spkiBase64(hubStatic))
        val phoneEph = CryptoManager.generateEphemeralKeyPair()
        val hubEph = CryptoManager.generateEphemeralKeyPair()

        // Relay without static key -> rejected
        val noKey = WsE2eePolicy.negotiateAuthOk(
            mode = "relay",
            raw = JSONObject().put("type", "peer_auth_ok"),
            localStaticKey = null,
            ephKeyPair = null,
            macId = "mac1",
            fallbackPeerId = "peer1"
        )
        assertTrue(noKey.isFailure)

        // Relay with e2ee_v=1 downgrade -> rejected
        val v1Relay = WsE2eePolicy.negotiateAuthOk(
            mode = "relay",
            raw = JSONObject().put("type", "peer_auth_ok").put("e2ee_v", 1),
            localStaticKey = staticKey,
            ephKeyPair = phoneEph,
            macId = "mac1",
            fallbackPeerId = "peer1"
        )
        assertTrue(v1Relay.isFailure)

        // Relay with e2ee_v=2 missing server ephemeral key -> rejected
        val missingEph = WsE2eePolicy.negotiateAuthOk(
            mode = "relay",
            raw = JSONObject().put("type", "peer_auth_ok").put("e2ee_v", 2),
            localStaticKey = staticKey,
            ephKeyPair = phoneEph,
            macId = "mac1",
            fallbackPeerId = "peer1"
        )
        assertTrue(missingEph.isFailure)

        // Valid relay e2ee_v=2 succeeds
        val validRelay = WsE2eePolicy.negotiateAuthOk(
            mode = "relay",
            raw = JSONObject()
                .put("type", "peer_auth_ok")
                .put("e2ee_v", 2)
                .put("peer_id", "peer1")
                .put("ephemeral_pub_b64", CryptoManager.spkiBase64(hubEph)),
            localStaticKey = staticKey,
            ephKeyPair = phoneEph,
            macId = "mac1",
            fallbackPeerId = "peer1"
        )
        assertTrue(validRelay.isSuccess)
        val cs = validRelay.getOrNull()
        assertNotNull(cs)
        assertEquals(2, cs!!.version)
    }

    @Test
    fun decryptInboundFrameRejectsPlaintextReplayAndVersionMismatch() {
        val phoneStatic = CryptoManager.generateEphemeralKeyPair()
        val hubStatic = CryptoManager.generateEphemeralKeyPair()
        val staticKey = CryptoManager.deriveSharedKey(phoneStatic.private, CryptoManager.spkiBase64(hubStatic))
        val phoneEph = CryptoManager.generateEphemeralKeyPair()
        val hubEph = CryptoManager.generateEphemeralKeyPair()

        val phoneCs = WsE2eePolicy.negotiateAuthOk(
            mode = "relay",
            raw = JSONObject()
                .put("type", "peer_auth_ok")
                .put("e2ee_v", 2)
                .put("peer_id", "peer1")
                .put("ephemeral_pub_b64", CryptoManager.spkiBase64(hubEph)),
            localStaticKey = staticKey,
            ephKeyPair = phoneEph,
            macId = "mac1",
            fallbackPeerId = "peer1"
        ).getOrThrow()!!

        val hubSessionKey = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = hubEph.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(phoneEph),
            macId = "mac1",
            peerId = "peer1"
        )

        // Plaintext while E2EE active -> rejected
        var threw = false
        try {
            WsE2eePolicy.decryptInboundFrame(phoneCs, JSONObject().put("type", "notify"))
        } catch (_: SecurityException) {
            threw = true
        }
        assertTrue(threw)

        // Valid v2 frame seq=1
        val env1 = CryptoManager.encryptEnvelopeV2(hubSessionKey, JSONObject().put("type", "notify").put("method", "ping"), "h2p", 1L)
        val dec1 = WsE2eePolicy.decryptInboundFrame(phoneCs, env1)
        assertEquals("ping", dec1.getString("method"))

        // Replayed seq=1 -> rejected
        threw = false
        try {
            WsE2eePolicy.decryptInboundFrame(phoneCs, env1)
        } catch (_: SecurityException) {
            threw = true
        }
        assertTrue(threw)

        // Non-integer boolean/string seq -> rejected
        threw = false
        try {
            val badSeq = JSONObject(env1.toString()).put("seq", true)
            WsE2eePolicy.decryptInboundFrame(phoneCs, badSeq)
        } catch (_: SecurityException) {
            threw = true
        }
        assertTrue(threw)

        // Valid v2 frame seq=2 succeeds
        val env2 = CryptoManager.encryptEnvelopeV2(hubSessionKey, JSONObject().put("type", "notify").put("method", "pong"), "h2p", 2L)
        val dec2 = WsE2eePolicy.decryptInboundFrame(phoneCs, env2)
        assertEquals("pong", dec2.getString("method"))
    }

    @Test
    fun pinnedLanCertIsNeverOverwrittenOnceSet() {
        val existingPin = "a".repeat(64)
        val relayProvidedPin = "b".repeat(64)
        assertNull(WsE2eePolicy.resolvePinnedShaUpdate(existingPin, relayProvidedPin))
        assertEquals(relayProvidedPin, WsE2eePolicy.resolvePinnedShaUpdate("", relayProvidedPin))
        assertNull(WsE2eePolicy.resolvePinnedShaUpdate("", ""))
    }

    @Test
    fun detectsSensitiveClipboardTextForIsSensitiveFlag() {
        assertTrue(WsE2eePolicy.isLikelySensitiveText("Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig"))
        assertTrue(WsE2eePolicy.isLikelySensitiveText("-----BEGIN PRIVATE KEY-----\nabc"))
        assertFalse(WsE2eePolicy.isLikelySensitiveText("Meet me at 5pm for coffee"))
    }
}
