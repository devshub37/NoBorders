package com.noborders.app.crypto

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.GeneralSecurityException
import java.security.interfaces.ECPublicKey
import java.util.Base64
import javax.crypto.AEADBadTagException

class CryptoManagerTest {

    @Test
    fun ephemeralKeygenAndStaticEcdhAgreeAcrossPeers() {
        val alice = CryptoManager.generateEphemeralKeyPair()
        val bob = CryptoManager.generateEphemeralKeyPair()

        val aliceSpki = CryptoManager.spkiBase64(alice)
        val bobSpki = CryptoManager.spkiBase64(bob)

        val sharedAlice = CryptoManager.deriveSharedKey(alice.private, bobSpki)
        val sharedBob = CryptoManager.deriveSharedKey(bob.private, aliceSpki)

        assertEquals(32, sharedAlice.size)
        assertArrayEquals(sharedAlice, sharedBob)

        // Also verify raw 65-byte X9.63 uncompressed point decoding compatibility
        val bobEcPub = bob.public as ECPublicKey
        val x = bobEcPub.w.affineX.toByteArray().let { raw ->
            when {
                raw.size == 32 -> raw
                raw.size > 32 -> raw.copyOfRange(raw.size - 32, raw.size)
                else -> ByteArray(32 - raw.size) + raw
            }
        }
        val y = bobEcPub.w.affineY.toByteArray().let { raw ->
            when {
                raw.size == 32 -> raw
                raw.size > 32 -> raw.copyOfRange(raw.size - 32, raw.size)
                else -> ByteArray(32 - raw.size) + raw
            }
        }
        val x963 = byteArrayOf(0x04) + x + y
        val x963B64 = Base64.getEncoder().encodeToString(x963)
        val sharedViaX963 = CryptoManager.deriveSharedKey(alice.private, x963B64)
        assertArrayEquals(sharedAlice, sharedViaX963)
    }

    @Test
    fun deriveSessionKeyAgreesAndBindsMacAndPeerIds() {
        val staticA = CryptoManager.generateEphemeralKeyPair()
        val staticB = CryptoManager.generateEphemeralKeyPair()
        val staticKey = CryptoManager.deriveSharedKey(staticA.private, CryptoManager.spkiBase64(staticB))

        val ephPhone = CryptoManager.generateEphemeralKeyPair()
        val ephHub = CryptoManager.generateEphemeralKeyPair()

        val phoneSession = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = ephPhone.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(ephHub),
            macId = "mac-abc",
            peerId = "peer-123"
        )
        val hubSession = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = ephHub.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(ephPhone),
            macId = "mac-abc",
            peerId = "peer-123"
        )

        assertEquals(32, phoneSession.size)
        assertArrayEquals(phoneSession, hubSession)

        val diffMac = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = ephPhone.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(ephHub),
            macId = "mac-other",
            peerId = "peer-123"
        )
        assertFalse(phoneSession.contentEquals(diffMac))

        val diffPeer = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = ephPhone.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(ephHub),
            macId = "mac-abc",
            peerId = "peer-other"
        )
        assertFalse(phoneSession.contentEquals(diffPeer))

        val ephOther = CryptoManager.generateEphemeralKeyPair()
        val diffEph = CryptoManager.deriveSessionKey(
            staticSharedKey = staticKey,
            ephPrivateKey = ephPhone.private,
            peerEphPublicB64 = CryptoManager.spkiBase64(ephOther),
            macId = "mac-abc",
            peerId = "peer-123"
        )
        assertFalse(phoneSession.contentEquals(diffEph))
    }

    @Test
    fun aesGcmWithAadRoundTripsAndFailsOnSeqOrDirMismatch() {
        val kpA = CryptoManager.generateEphemeralKeyPair()
        val kpB = CryptoManager.generateEphemeralKeyPair()
        val key = CryptoManager.deriveSharedKey(kpA.private, CryptoManager.spkiBase64(kpB))

        val plaintext = """{"type":"req","id":"1","method":"fs.list","params":{"path":""}}""".toByteArray(Charsets.UTF_8)
        val aad = CryptoManager.buildRpcV2Aad("p2h", 1L)
        assertEquals("noborders-rpc-v2:p2h:1", String(aad, Charsets.UTF_8))

        val (nonce, ct) = CryptoManager.encryptWithAad(key, plaintext, aad)
        assertEquals(12, nonce.size)

        val decrypted = CryptoManager.decryptWithAad(key, nonce, ct, aad)
        assertArrayEquals(plaintext, decrypted)

        // Wrong direction must fail GCM authentication
        var dirFailed = false
        try {
            CryptoManager.decryptWithAad(key, nonce, ct, CryptoManager.buildRpcV2Aad("h2p", 1L))
        } catch (_: AEADBadTagException) {
            dirFailed = true
        } catch (_: GeneralSecurityException) {
            dirFailed = true
        }
        assertTrue("Expected AAD direction mismatch to fail decryption", dirFailed)

        // Wrong sequence number must fail GCM authentication
        var seqFailed = false
        try {
            CryptoManager.decryptWithAad(key, nonce, ct, CryptoManager.buildRpcV2Aad("p2h", 2L))
        } catch (_: AEADBadTagException) {
            seqFailed = true
        } catch (_: GeneralSecurityException) {
            seqFailed = true
        }
        assertTrue("Expected AAD seq mismatch to fail decryption", seqFailed)

        // Empty AAD must fail GCM authentication
        var emptyAadFailed = false
        try {
            CryptoManager.decryptWithAad(key, nonce, ct, ByteArray(0))
        } catch (_: AEADBadTagException) {
            emptyAadFailed = true
        } catch (_: GeneralSecurityException) {
            emptyAadFailed = true
        }
        assertTrue("Expected missing AAD to fail decryption", emptyAadFailed)
    }

    @Test
    fun signPopProducesAsn1DerSignatureAndVerifies() {
        val kp = CryptoManager.generateEphemeralKeyPair()
        val otherKp = CryptoManager.generateEphemeralKeyPair()
        val pubB64 = CryptoManager.spkiBase64(kp)
        val message = "noborders-pair-pop-v1:123456:$pubB64:1735000000"

        val sigB64 = CryptoManager.signPop(kp.private, message)
        val sigBytes = Base64.getDecoder().decode(sigB64)
        // ASN.1 DER SEQUENCE tag
        assertEquals(0x30.toByte(), sigBytes[0])

        assertTrue(CryptoManager.verifyPop(pubB64, message, sigB64))
        assertFalse(CryptoManager.verifyPop(pubB64, "$message-tampered", sigB64))
        assertFalse(CryptoManager.verifyPop(CryptoManager.spkiBase64(otherKp), message, sigB64))
        assertFalse(CryptoManager.verifyPop(pubB64, message, ""))
    }
}
