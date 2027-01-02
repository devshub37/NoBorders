# NoBorders Wire & HTTP/WebSocket Protocol (`docs/PROTOCOL.md`)

This document defines the canonical HTTP REST, WebSocket, WebDAV, Relay, and RPC contracts implemented by `noborders/hub/`, `noborders/relay/`, and consumed by the Web UI, Windows desktop app, macOS SwiftUI app, Android app, iOS app, and Termux/headless Python peer agent (`noborders.phone.agent`).

---

## 1. Roles, Auth, Headers & Public Endpoints

### Authentication
- **Bearer Authentication**:
  - `Authorization: Bearer <token>` or `X-NoBorders-Token: <token>` header.
  - `?token=<token>` query param is accepted only on **non-media** endpoints and `/ws/client` (WebSocket upgrade); raw `?token=` on media/download/thumbnail/HLS routes is rejected with `401 {"error": "bearer_query_forbidden"}`.
  - **`mac_admin`**: Local host administrative session bootstrapped via `GET /api/local/bootstrap` (only permitted on direct loopback connections `127.0.0.1` / `::1` without `X-NoBorders-Via-Relay`).
  - **`peer`**: Paired device token issued by `POST /api/pair/complete`. Peers may only query their own entry in `/api/peers`, may only access `/api/peers/{self_id}/*`, and are blocked from write/mutation operations when `access_policy.readonly == true` (HTTP `403`).
- **Scoped Media Tokens** (`?media_token=m1...`):
  - Minted via `POST /api/media/token` and accepted **only** on media routes (download/thumbnail/HLS). Sent on any non-media endpoint → `403`. See Section 8.

### Security Headers
- **Hub** sets on every response (`on_response_prepare`, preserving any more-specific header):
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: SAMEORIGIN`
  - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; frame-src 'self' blob:; frame-ancestors 'self'; connect-src 'self' ws: wss:`
  - Active-MIME downloads override CSP with `Content-Security-Policy: sandbox` (see Section 12).
- **Relay** sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, and a hashed-script CSP **only** on Relay-native routes (`/`, `/api/relay/*`); tunneled `/r/{mac_id}/...` responses preserve Hub headers untouched (see Section 10).

### Rate Limiting
Bounded sliding-window limiters return `HTTP 429` with a `Retry-After` integer header (seconds):

| Component | Endpoint | Per-IP limit | Global limit | Window |
|---|---|---|---|---|
| Hub | `POST /api/pair/complete` | 20 | 100 | 60s |
| Hub | `GET /ws/peer` | 30 | 200 | 60s |
| Relay | `POST /api/relay/pair` | 20 | 100 | 60s |
| Relay | `GET /ws/peer/{mac_id}` | 30 | 200 | 60s |

### Public Endpoints (no auth required)
- `GET /` — Web workspace HTML
- `GET /static/*` — Static assets (`.js` / `.mjs` served as `application/javascript`)
- `GET /manifest.json` — PWA manifest
- `GET /favicon.ico` — Returns **HTTP `204 No Content`**
- `GET /api/health` — Host health, version, `device_id`, `tls_port`, `tls_cert_sha256`, `relay_connected`, `apk_available`
- `GET /api/local/bootstrap` — Loopback-only host admin token bootstrap (`403` over LAN/Relay)
- `POST /api/pair/complete` — Complete PIN or QR `pair_token` pairing (rate limited)
- `GET /download/NoBorders.apk` — Android APK download (when built; `Content-Disposition: attachment`)
- `GET /setup/termux.sh` — Pre-configured Termux bootstrap script (validated `pin`/`host`, shell-quoted)
- `GET /setup/noborders.tar.gz` — Source tarball for `noborders.phone.agent` (strict runtime allowlist; excludes `.env`, certs, keys, logs, desktop UIs, and `.apk` binaries)
- `GET /ws/peer` — Peer WebSocket endpoint (authenticates in-band via `peer_auth` frame; rate limited)

### Authenticated Endpoints (mac_admin or peer unless noted)
- `GET /api/pair/qr.svg` — Pairing QR SVG; restricted to **`mac_admin`** OR direct loopback connections (`403 {"error": "forbidden"}` for authenticated `peer` principals over LAN/Relay; `401` if unauthenticated non-loopback).
- `GET /api/network/status` — Host network & storage status. For non-`mac_admin` (`peer`) principals, `pairing`, `default_access_policy`, `finder_drives_dir`, and `interfaces` are omitted and `webdav_base` is `null`; `roots` is scoped via the peer's `access_policy`.
- `GET /api/diagnostics` — Redacted diagnostic bundle (`mac_admin` full summary/log tail; `peer` own session summary). See Section 9.
- `POST /api/media/token` — Mint short-lived scoped media/HLS token. See Section 8.
- `GET /api/peers`, `/api/access/*`, `/api/finder/*`, `/api/host/settings`, `/api/app/update/*` (`mac_admin`/loopback rules apply).

---

## 2. Canonical `access_policy` Schema

All newly paired devices and default policies start in **View Only** mode (`readonly: true`).

```json
{
  "readonly": true,
  "allowed_roots": null,
  "allowed_paths": null,
  "denied_paths": []
}
```

| Field | Type | Default | Semantics |
|---|---|---|---|
| `readonly` | `boolean` | `true` | `true` = View Only (read/download/stream/zip allowed; upload/write/mkdir/rename/move/copy/delete blocked with `403` / `permission_denied`). |
| `allowed_roots` | `string[] \| null` | `null` | `null` = all host storage roots visible; `[]` = no roots allowed unless specific `allowed_paths` match. |
| `allowed_paths` | `string[] \| null` | `null` | `null` = no path allowlist restriction; otherwise normalized virtual paths (`<root_id>` or `<root_id>/subpath`). |
| `denied_paths` | `string[]` | `[]` | Normalized virtual paths explicitly blocked, overriding allowlists. |

### Client & Server Compatibility Rules
- **Server (`noborders/hub/routes/access.py`)**:
  - `POST /api/access/default` and `POST /api/peers/{peer_id}/access` unwrap nested `default_access_policy` / `access_policy` objects first and fall back to top-level keys (`readonly`, `allowed_roots`, `allowed_paths`, `denied_paths`).
  - `GET` and `POST` responses **always** include the canonical nested `"access_policy"` (for peer access) or `"default_access_policy"` (for default access) alongside temporary deprecated top-level compatibility fields (`readonly`, `allowed_roots`, `allowed_paths`, `denied_paths`).
- **Clients (Web, Windows, macOS, Android, iOS)**:
  - **Read** `access_policy` (or `default_access_policy`) first, falling back to top-level fields only if absent.
  - **Write** canonical `access_policy` payloads (optionally including top-level compatibility keys during transition).

### Permanent Delete Opt-In (`allow_permanent_delete`)
- **Default is `false`** (`MacConfig.allow_permanent_delete: bool = False`).
- Persisted in `<state_dir>/hub_settings.json` (`{"allow_permanent_delete": bool, "roots": [{"id": str, "name": str, "path": str}]}`) and exposed in:
  - `GET /api/network/status` (`allow_permanent_delete`)
  - `/ws/client` `init` and `settings.changed` events
  - `GET /api/diagnostics`
- **Host toggle**: `POST /api/finder/settings` and `POST /api/host/settings` accept `{"allow_permanent_delete": bool}` (and `auto_mount_finder`); requires direct loopback + `mac_admin` (`403` otherwise). Broadcasts `settings.changed`.
- **Enforcement**: REST delete routes (`/api/mac/fs/delete`, `/api/peers/{peer_id}/fs/delete`) and RPC `fs.delete` force `to_trash=true` when `allow_permanent_delete == false`, even if the caller requests `to_trash=false`. If `to_trash=true` fails (for example, cross-device move or Trash/Recycle Bin error), `LocalStorageProvider.delete` fails loudly (`500` `trash_failed`) and never falls back to permanent deletion.

---

## 3. Pairing Payload & Endpoints

### `get_pairing_payload()` / `POST /api/pair/create` / `network.status.pairing`
```json
{
  "v": 1,
  "mac_id": "a1b2c3d4e5f60718",
  "mac_name": "Subham's Mac",
  "mac_pub_b64": "<base64 SPKI P-256 public key>",
  "pin": "482910",
  "pair_token": "<urlsafe single-use token>",
  "expires_at": 1735000600.0,
  "lan_urls": ["http://192.168.1.10:8765", "https://192.168.1.10:8766"],
  "tls_cert_sha256": "<64-char lowercase hex SHA-256 or null>",
  "relay_url": "https://relay.example.com",
  "relay_web_url": "https://relay.example.com/r/a1b2c3d4e5f60718/",
  "qr_url": "https://192.168.1.10:8766/?pair_token=<token>&tls_cert_sha256=<hex>",
  "qr_lan_url": "https://192.168.1.10:8766/?pair_token=<token>&tls_cert_sha256=<hex>",
  "qr_relay_url": "https://relay.example.com/r/a1b2c3d4e5f60718/?pair_token=<token>"
}
```
- **Challenge invalidation**: `PairStore.create_pairing_challenge()` invalidates/clears all prior unconsumed challenges before issuing a new PIN/token.
- **QR HTTPS preference / pinning**:
  - When `tls_cert_sha256` is non-empty and an `https://` URL exists in `lan_urls`, `qr_lan_url` (and fallback `qr_url`) prefer that `https://` URL and append `&tls_cert_sha256=<hex>`; otherwise the first `http://` URL is used.
  - `GET /api/pair/qr.svg?base=<url>&mode=lan|relay` only accepts `base` values present in `lan_urls` / `relay_web_url`; when an accepted `base` is `https://` and `tls_cert_sha256` exists, the QR URL appends `&tls_cert_sha256=<hex>`.
  - `noborders.phone.agent --qr-url` parses `tls_cert_sha256` from QR URLs for pinned TLS.

### `POST /api/pair/complete`
- **Rate limit**: 20/60s per-IP, 100/60s global (`429` + `Retry-After`).
- **Request**:
  ```json
  {
    "pin": "482910",
    "pair_token": "<optional if pin provided>",
    "device_id": "<optional client uuid>",
    "device_name": "Pixel 9",
    "platform": "android",
    "ecdh_public_b64": "<optional P-256 public key for E2EE>",
    "hardware_id": "<optional hardware fingerprint>",
    "device_model": "Google Pixel 9",
    "client_type": "native",
    "device_fingerprint": "<optional browser fingerprint>",
    "pop_ts": 1735000000,
    "pop_sig_b64": "<base64 ECDSA P-256 SHA-256 signature (DER or 64-byte P1363)>"
  }
  ```
- **Proof-of-Possession (PoP) for existing peer re-pairing**:
  - If an existing peer already has `ecdh_public_b64` set, clients **must** supply `pop_ts` (integer Unix seconds, within `±300s` of server time) and `pop_sig_b64` (ECDSA P-256 SHA-256 over UTF-8 bytes):
    ```
    noborders-pair-pop-v1:{pin_or_pair_token}:{peer_ecdh_public_b64 or ''}:{pop_ts}
    ```
    where `pin_or_pair_token = (pair_token or "").strip() or (pin or "").strip()`.
  - Signature encoding MUST be accepted in both ASN.1 DER (Android/iOS `Signature`) and IEEE P1363 64-byte `(r || s)` (WebCrypto `ECDSA`, Python helper) formats.
  - **Valid PoP**: updates the existing peer in place, preserving `peer_id`, `created_at`, and `access_policy` (`readonly`, `allowed_roots`, `allowed_paths`, `denied_paths`); refreshes key/token/metadata and appends mismatched requested `device_id` as an alias.
  - **Missing/invalid PoP** (or expired timestamp): the existing peer is left untouched; server assigns a fresh `uuid4().hex[:16]` peer ID, omits copy of matching `hardware_id`/`device_fingerprint` onto the unverified peer, and applies `default_access_policy` with `readonly: true`.
  - `PairStore.deduplicate_peers()` MUST NOT merge entries whose `ecdh_public_b64` differ.
- **Response (`200 OK`)**:
  ```json
  {
    "role": "peer",
    "peer": { "...": "PairedPeer.public_dict()" },
    "readonly": true,
    "auth_token": "<bearer token>",
    "mac_id": "a1b2c3d4e5f60718",
    "mac_name": "Subham's Mac",
    "mac_pub_b64": "<base64 P-256 public key>",
    "lan_urls": ["http://192.168.1.10:8765"],
    "tls_cert_sha256": "<64-char hex or null>",
    "relay_url": "https://relay.example.com"
  }
  ```
- **Errors**: `403 {"error": "invalid_pairing", "message": "..."}` (expired, invalid, or >5 failed PIN attempts); `429 {"error": "rate_limited", ...}` with `Retry-After`.

---

## 4. Peer Payload (`PairedPeer.public_dict()` & `/api/peers`)

### `PairedPeer.public_dict()`
```json
{
  "peer_id": "p_1234",
  "name": "Pixel 9",
  "platform": "android",
  "has_e2ee": true,
  "created_at": 1735000000.0,
  "last_seen": 1735000100.0,
  "last_transport": "lan",
  "revoked": false,
  "hardware_id": "hw_...",
  "device_model": "Google Pixel 9",
  "client_type": "native",
  "last_ip": "192.168.1.55",
  "aliases": [],
  "access_policy": {
    "readonly": true,
    "allowed_roots": null,
    "allowed_paths": null,
    "denied_paths": []
  },
  "readonly": true,
  "allowed_roots": null,
  "allowed_paths": null,
  "denied_paths": []
}
```
> **Note**: Top-level `readonly`, `allowed_roots`, `allowed_paths`, and `denied_paths` are **deprecated** compatibility aliases; clients should read `access_policy`.

### `GET /api/peers`
Returns `{"peers": [...]}` where each item augments `PairedPeer.public_dict()` with live session fields:
- `connected`: `boolean`
- `transport`: `"lan" | "relay" | "unknown"`
- `device_info`: `object` (sent by peer in `peer_auth`)
- `finder_mounted`: `boolean`
- `mounted_path`: `string | null`
- `mount_error`: `string | null`

### `DELETE /api/peers/{peer_id}` & `DELETE /api/peers/offline`
- `DELETE /api/peers/{peer_id}` (`mac_admin` only): revokes token, notifies connected peer (`peer.unlinked`), closes WebSocket, unmounts WebDAV drive, returns `{"revoked": bool, "peer_id": peer_id}`.
- `DELETE /api/peers/offline` (`mac_admin` only): deletes disconnected remembered peers, returns `{"removed": int, "peers": [...]}`.

---

## 5. Access Policy & Host Settings Endpoints

### `GET /api/access/default` (`mac_admin`)
```json
{
  "readonly": true,
  "allowed_roots": null,
  "allowed_paths": null,
  "denied_paths": [],
  "default_access_policy": {
    "readonly": true,
    "allowed_roots": null,
    "allowed_paths": null,
    "denied_paths": []
  },
  "roots": [ ... ]
}
```

### `POST /api/access/default` (`mac_admin`)
- **Request**: Accepts canonical `{"default_access_policy": {...}, "apply_to_existing": false}` or `{"access_policy": {...}}` or flat top-level keys (`readonly`, `allowed_roots`, `allowed_paths`, `denied_paths`).
- **Response**: `{"ok": true, "readonly": ..., "allowed_roots": ..., "allowed_paths": ..., "denied_paths": ..., "default_access_policy": {...}}`.
- If `apply_to_existing` is truthy, updates all non-revoked peers, sends canonical `peer.access_changed` to connected peers, and broadcasts `peers.changed`. Always broadcasts `settings.changed` (`{"default_access_policy": ...}`).

### `GET /api/peers/{peer_id}/access` (`mac_admin`)
```json
{
  "peer_id": "p_1234",
  "name": "Pixel 9",
  "readonly": true,
  "allowed_roots": null,
  "allowed_paths": null,
  "denied_paths": [],
  "access_policy": {
    "readonly": true,
    "allowed_roots": null,
    "allowed_paths": null,
    "denied_paths": []
  },
  "roots": [ ... ]
}
```

### `POST /api/peers/{peer_id}/access` (`mac_admin`)
- **Request**: Accepts canonical `{"access_policy": {...}}` (or flat top-level keys).
- **Response**: `{"ok": true, "peer_id": "p_1234", "readonly": ..., "allowed_roots": ..., "allowed_paths": ..., "denied_paths": ..., "access_policy": {...}}`.
- Sends canonical `peer.access_changed` RPC notification to the peer if connected and broadcasts `peers.changed` to `/ws/client` listeners.

### `POST /api/finder/settings` & `POST /api/host/settings` (`mac_admin` + direct loopback)
- **Request**: `{"auto_mount_finder"?: bool, "allow_permanent_delete"?: bool}`
- **Response**: `{"auto_mount_finder": bool, "allow_permanent_delete": bool}`
- Updates host config, persists `allow_permanent_delete` to `hub_settings.json`, broadcasts `settings.changed`.

---

## 6. WebSocket Endpoints & Events

### 6.1 `/ws/peer` (Peer <-> Hub Bidirectional Channel)
- **Rate limit**: 30/60s per-IP, 200/60s global (`429` + `Retry-After`).

#### Handshake
1. **Peer sends first text frame**:
   ```json
   {
     "type": "peer_auth",
     "token": "<auth_token>",
     "e2ee": true,
     "ephemeral_pub_b64": "<optional P-256 SPKI base64 for forward secrecy>",
     "device_info": {
       "platform": "android",
       "device_name": "Pixel 9",
       "hardware_id": "hw_...",
       "device_model": "Google Pixel 9",
       "client_type": "native",
       "browser_bridge": false,
       "binary_stream": true,
       "roots": [ ... ]
     }
   }
   ```
2. **E2EE enforcement (fail-closed)**:
   - **LAN (`/ws/peer`)**:
     - If `peer.shared_key() is not None` (peer paired with ECDH key): `e2ee` must be `true` (`e2ee` defaults to `true` if omitted; `e2ee: false` is rejected). Otherwise reply `{"type": "peer_auth_error", "error": "e2ee_required"}` and close `4003`.
     - If `peer.shared_key() is None`: plaintext is allowed **only** on non-TLS (`not request.secure`) web / browser-bridge sessions (`client_type == "web"` or `device_info.browser_bridge is True`, and never for `"native"` or `"agent"` clients). All other sessions get `peer_auth_error` `e2ee_required` + close `4003`.
   - **Relay**: always requires `shared_key() is not None` and `e2ee` strictly `true`; missing `shared_key` or `e2ee: false` fails closed (`4003` / disconnect).
   - **Clients (Android / iOS / `noborders.phone.agent`)**: when `sharedKey` exists (and always on Relay), clients fail closed on `e2ee: false`, refuse plaintext or E2EE v1 downgrade when E2EE v2 was negotiated, and never allow a Relay `peer_auth_ok` response to overwrite an already-pinned non-empty LAN `tls_cert_sha256` on saved hosts.
3. **E2EE v2 key negotiation (when `ephemeral_pub_b64` present and `e2ee` active)**:
   - Hub generates a fresh ephemeral P-256 keypair `(eph_priv_h, eph_pub_h_b64)`.
   - `eph_secret = ECDH(eph_priv_h, peer_ephemeral_pub)` (32-byte raw X9.63 shared secret).
   - `ikm = static_shared_key || eph_secret` (64 bytes).
   - `salt = b"noborders-session-v2"`.
   - `info = f"noborders-e2ee-v2:{mac_id}:{peer_id}".encode("utf-8")`.
   - `session_key = HKDF-SHA256(ikm, salt=salt, info=info, length=32)`.
   - If `ephemeral_pub_b64` is omitted by a legacy peer, Hub falls back to E2EE v1 static `shared_key` (still rejecting plaintext).
   - Invalid/undecodable `ephemeral_pub_b64` → `{"type": "peer_auth_error", "error": "invalid_ephemeral_key"}` + close `4003`.
4. **Hub replies with `peer_auth_ok` (or `peer_auth_error` + close `4003`)**:
   ```json
   {
     "type": "peer_auth_ok",
     "mac_id": "a1b2c3d4e5f60718",
     "mac_name": "Subham's Mac",
     "peer_id": "p_1234",
     "e2ee": true,
     "e2ee_v": 2,
     "ephemeral_pub_b64": "<Hub ephemeral P-256 SPKI base64>",
     "readonly": true,
     "tls_cert_sha256": "<hex or null>"
   }
   ```
   - `e2ee_v: 2` and `ephemeral_pub_b64` are emitted only for v2 sessions; v1/plaintext omit them.
   - `peer_id` is always included in `peer_auth_ok` so clients know their canonical ID.

#### Subsequent Frames & E2EE Envelopes
Multiplexed JSON RPC messages (`type`: `"req"`, `"res"`, `"notify"`) are sent inside an E2EE envelope when a key is active:
- **Envelope v2 (`e2ee: 2`)**:
  ```json
  {
    "e2ee": 2,
    "seq": 1,
    "nonce": "<base64 12-byte random nonce>",
    "ct": "<base64 ciphertext || 16-byte GCM tag>"
  }
  ```
  - **AAD (UTF-8 bytes)**: `f"noborders-rpc-v2:{direction}:{seq}"` where `direction` is `"h2p"` (Hub → Peer) or `"p2h"` (Peer → Hub).
  - `seq` is a 1-based strictly increasing integer per direction per WebSocket session (`1, 2, 3, ...`).
  - Peer encrypts with `send_dir="p2h"`, `recv_dir="h2p"`; Hub uses `send_dir="h2p"`, `recv_dir="p2h"`.
- **Envelope v1 (`e2ee: 1`, legacy fallback)**:
  ```json
  {"e2ee": 1, "nonce": "<b64>", "ct": "<b64>"}
  ```
  - AES-256-GCM with static shared key and empty AAD.
- **Replay / downgrade / plaintext rejection**:
  - Once `e2ee_key` is active, any frame missing `e2ee` or with wrong `e2ee` version raises `ValueError` and drops/closes the message (plaintext JSON is rejected).
  - v2 requires `seq` to be an `int` (not `bool`) strictly greater than last accepted `recv_seq`; `recv_seq` advances only after successful AEAD decryption. Replayed/out-of-order or tampered frames are rejected.

#### RPC Notifications (E2EE-encrypted when active)
- **`peer.access_changed`** (Hub -> Peer): canonical access policy payload (`readonly`, `allowed_roots`, `allowed_paths`, `denied_paths`, `access_policy`).
- **`peer.unlinked`** (Bidirectional): `{"reason": "..."}` — triggers immediate session termination and token revocation.
- **`clipboard.changed`** (Bidirectional): Hub -> Peer sends `{"entry": {...}}`; Peer -> Hub sends `{"kind": "text"|"image", "text": "...", "image_b64"?: "..."}`.

### 6.2 `/ws/client` (Dashboard / Desktop UI Event Stream)
Authenticated via Bearer token (`Authorization` header or `?token=` query param). Each connected socket tracks its authenticated `principal` (`role` and `id`). Server pushes JSON frames `{"event": "<name>", "data": {...}}`:

| Event | Audience / Scoping | Payload `data` |
|---|---|---|
| `init` | All (`peer` receives self-only `peers`, scoped `roots`, and omits `default_access_policy` & `auto_mount_finder`) | `{"peers": [...], "clipboard": {"auto_sync": bool, "latest": ..., "history": [...]}, "relay_connected": bool, "auto_mount_finder"?: bool, "allow_permanent_delete": bool, "roots": [...], "default_access_policy"?: {...}}` |
| `peers.changed` | `mac_admin` gets all peers; `peer` receives only `[p for p in peers if p["peer_id"] == self_id]` | `{"peers": [...]}` |
| `clipboard.changed` | All authenticated clients | `{"entry": {...}, "history": [...]}` |
| `settings.changed` | `mac_admin` only | `{"auto_mount_finder": bool, "allow_permanent_delete": bool}` or `{"default_access_policy": {...}}` |
| `roots.changed` | `mac_admin` only | `{"roots": [...]}` |
| `web_ota.updated` | `mac_admin` only | Web OTA update metadata |
| `peer.files_changed` | `mac_admin` only | `{"peer_id": str, ...}` |
| `relay.status` | All authenticated clients | `{"connected": bool}` |
| `transfer.progress` | `mac_admin` or matching `peer_id == self_id` only | `{"transfer_id": str, "peer_id"?: str, "src": str, "dst": str, "bytes": int, "total": int, "done": bool}` |

---

## 7. RPC Wire Format & Methods

### Envelope
- **Request**: `{"type": "req", "id": "<12-hex>", "method": "<name>", "params": {...}}`
- **Success Response**: `{"type": "res", "id": "<12-hex>", "result": ...}`
- **Error Response**: `{"type": "res", "id": "<12-hex>", "error": {"code": "<str>", "message": "<str>", "status": <int>}}`
- **Notification (one-way)**: `{"type": "notify", "method": "<name>", "params": {...}}`
- When E2EE is negotiated, these JSON dictionaries are serialized and wrapped in the `e2ee: 2` (or legacy `e2ee: 1`) envelope described in Section 6.1; plaintext RPC frames are rejected on keyed sessions.

### Standard RPC Request Methods
Registered on both Hub (scoped by peer's `access_policy` and `readonly`) and Peer agents:

| Method | Params | Result |
|---|---|---|
| `fs.roots` | `{}` | `{"roots": [...]}` |
| `fs.list` | `{"path": "", "include_hidden": false}` | `{"path": ..., "entries": [...]}` |
| `fs.stat` | `{"path": "..."}` | Entry metadata dict |
| `fs.read_chunk` | `{"path": "...", "offset": 0, "length": 262144}` | `{"data_b64": "...", "eof": bool, "total_size": int}` |
| `fs.write_chunk` | `{"path": "...", "offset": 0, "truncate": false, "eof": bool, "data_b64": "..."}` | Updated entry stat dict *(blocked if `readonly`)* |
| `fs.read_text` | `{"path": "..."}` | `{"path": "...", "text": "..."}` |
| `fs.write_text` | `{"path": "...", "text": "..."}` | Updated entry stat dict *(blocked if `readonly`)* |
| `fs.mkdir` | `{"path": "...", "exist_ok": false}` | Created dir stat dict *(blocked if `readonly`)* |
| `fs.rename` | `{"path": "...", "new_name": "...", "overwrite": false}` | Updated stat dict *(blocked if `readonly`)* |
| `fs.move` | `{"src": "...", "dst": "...", "overwrite": false}` | Updated stat dict *(blocked if `readonly`)* |
| `fs.copy` | `{"src": "...", "dst": "...", "overwrite": false}` | Copied stat dict *(blocked if `readonly`)* |
| `fs.delete` | `{"path": "...", "to_trash": true}` | `{"deleted": ..., "trashed_to": ...}` *(blocked if `readonly`; `to_trash` forced to `true` when `allow_permanent_delete == false`)* |
| `fs.search` | `{"query": "...", "root": "", "limit": 100}` | `{"entries": [...]}` |
| `fs.thumbnail` | `{"path": "...", "max_size": 320}` | `{"data_b64": "...", "mime": "image/jpeg"}` |
| `fs.stream_push` *(optional peer capability)* | `{"stream_id": "...", "path": "...", "start": 0, "end": N}` | `{"ok": true}` (peer pushes slice via `POST /api/stream/{stream_id}`) |
| `device.info` | `{}` | `{"device_id": ..., "device_name": ..., "platform": ..., "readonly"?: bool, "roots": [...]}` |
| `clipboard.get` *(Hub)* | `{}` | `{"latest": ..., "history": [...]}` |
| `clipboard.set` | `{"kind": "text"|"image", "text": "...", "image_b64"?: "..."}` | `{"entry": {...}}` or `{"ok": true}` |

---

## 8. Short-Lived Scoped Media/HLS Tokens

Full-privilege bearer tokens are no longer accepted in media URL query strings (`?token=` → `401 bearer_query_forbidden`). Clients either send `Authorization: Bearer` headers (fetch to Blob) or mint short-lived tokens bound to one path/side.

### `POST /api/media/token`
- **Auth**: `mac_admin` or `peer` Bearer header (`Authorization` / `X-NoBorders-Token`).
- **Request**:
  ```json
  {
    "side": "mac",
    "peer_id": "<required when side == peer>",
    "path": "home/video.mkv",
    "ttl_seconds": 300
  }
  ```
  - `ttl_seconds` is clamped to `30..3600` (default `300`).
  - `peer` principals may mint:
    - `side == "mac"` only if `ScopedStorageProvider.resolve(path)` permits the path;
    - `side == "peer"` only when `peer_id == principal["id"]`.
- **Response (`200`)**:
  ```json
  {"media_token": "m1.<base64url payload>.<base64url HMAC-SHA256>", "expires_at": 1735000300.0}
  ```
  - Payload fields: `role`, `id`, `name`, `side`, `peer_id`, `path` (normalized), `exp`.
  - HMAC-SHA256 covers the encoded payload using a per-process random secret.

### Middleware & Route Enforcement
- Media routes:
  - `/api/mac/fs/download`, `/api/mac/fs/thumbnail`, `/api/mac/fs/hls/{asset}`
  - `/api/peers/{peer_id}/fs/download`, `/api/peers/{peer_id}/fs/thumbnail`, `/api/peers/{peer_id}/fs/hls/{asset}`
- `?media_token=m1...` on a media route: verified for HMAC, `exp >= now`, matching `side`, matching `peer_id`, and exact normalized `path` match; for `role == "peer"` (`side == "mac"` tokens) `pair_store.get_peer(rid)` must still exist; principal is reconstructed so `ScopedStorageProvider` still applies.
- `?media_token=` on **any non-media/public route** → `403`.
- `?token=` on media routes → `401 bearer_query_forbidden`.
- Media routes without `media_token` still accept `Authorization: Bearer` / `X-NoBorders-Token` headers (query token disabled).
- HLS playlists (`playlist.m3u8`) propagate the supplied `media_token` query parameter into `init.mp4` and `seg_*.m4s` URLs (never raw bearer `token` when `media_token` is present).
- Clients (Web/macOS/iOS) mint media tokens lazily on-demand per played/opened item and refresh on `401`/expiry.

---

## 9. Diagnostics Endpoint (`GET /api/diagnostics`)

Authenticated via `mac_admin` or `peer` bearer token.

- **`peer` principal**: returns own session summary only:
  ```json
  {
    "role": "peer",
    "service": "noborders-mac",
    "version": "0.x.y",
    "platform": "darwin",
    "peer_id": "p_1234",
    "connected": true,
    "transport": "lan"
  }
  ```
- **`mac_admin` principal**: returns redacted Hub summary + last 150 lines of `<state_dir>/logs/hub.log` scrubbed of tokens/PINs/secrets:
  ```json
  {
    "role": "mac_admin",
    "service": "noborders-mac",
    "version": "0.x.y",
    "device_id": "a1b2c3d4e5f60718",
    "device_name": "Subham's Mac",
    "platform": "darwin",
    "port": 8765,
    "tls_port": 8766,
    "tls_enabled": true,
    "webdav_port": 8769,
    "relay_configured": true,
    "relay_connected": true,
    "auto_mount_finder": false,
    "allow_permanent_delete": false,
    "roots": [{"root_id": "home", "name": "Home", "readonly": false}],
    "peers": [{
      "peer_id": "p_1234",
      "name": "Pixel 9",
      "platform": "android",
      "connected": true,
      "transport": "lan",
      "has_e2ee": true,
      "readonly": true,
      "finder_mounted": false
    }],
    "log_tail": "..."
  }
  ```
- Redaction (`noborders.core.logging_setup.scrub_secrets`) removes PEM private keys, `Bearer ...` values, `m1.*.*` media tokens, query secrets (`token`, `media_token`, `pair_token`, `auth_token`, `relay_auth_token`, `admin_token`, `pin`, `secret`, `password`, `shared_key`), and JSON secret key/value pairs. No peer auth tokens, PINs, ECDH private keys, or shared keys are included.

---

## 10. Relay Protocol & Binary WebSocket Frames

### Relay Endpoints
- `GET /` — Relay landing page (native CSP with hashed inline script).
- `GET /api/relay/health` — `{"ok": true, "service": "noborders-relay", "connected_macs": int}`.
- `GET /api/relay/mac/{mac_id}/online` — `{"online": bool, "mac_id": ...}` (`mac_name` is omitted / `null` so unauthenticated callers cannot enumerate host display names).
- `POST /api/relay/pair` — Forwards pairing request (`pin`/`pair_token`, `ecdh_public_b64`, `pop_sig_b64`, `pop_ts`, etc.) to connected Mac via `pair_lookup`; rate limited 20/60s per-IP + 100/60s global (`429` + `Retry-After`). Errors: `404 mac_offline`, `403 invalid_pairing`, `504 timeout`.
- `GET /ws/relay` — Mac tunnel WebSocket (E2EE peer frames + HTTP tunnel). Peer JSON/frame errors are isolated per peer without tearing down the Hub↔Relay tunnel; `_open_browser_ws` restricts target paths to `/ws/client`; `_proxy_http_request` validates relative `/` paths and strips spoofed `X-Forwarded-*` headers; `pinned_hosts.json` is written atomically (`0o600`) with bounded capacity/TTL.
- `GET /ws/peer/{mac_id}` — Peer WebSocket bridged to Mac; rate limited 30/60s per-IP + 200/60s global (`429` + `Retry-After`).
- `/r/{mac_id}` → `302` redirect to `/r/{mac_id}/`; `/r/{mac_id}/...` tunnels HTTP to the Mac unchanged (rate limited; preserves Hub security headers).

### `relay_auth_token` (Optional Shared Secret)
- Configured via `RelayConfig.auth_token` (`--auth-token` / `NOBORDERS_RELAY_AUTH_TOKEN`) and `MacConfig.relay_auth_token` (`--relay-auth-token` / `NOBORDERS_RELAY_AUTH_TOKEN`).
- When Relay has `auth_token` set:
  - `RelayTunnelClient` sends `Authorization: Bearer <token>` on `/ws/relay` upgrade and includes `"auth_token": "<token>"` in `mac_register`.
  - Relay verifies the bearer header and/or `mac_register.auth_token` with `hmac.compare_digest`; mismatch or missing token closes the WebSocket with code `4001` (`Relay auth failed`).
- `/ws/relay` JSON control frames: relay sends `{"type": "relay_challenge", "nonce": "..."}`; Mac replies `{"type": "mac_register", "device_id", "device_name", "ecdh_public_b64", "ts", "sig_b64", "auth_token"?}`. Other text frames: `peer_open`, `peer_frame`, `peer_close`, `http_req`, `http_req_start`, `http_req_end`, `http_res_start`, `http_res_end`, `browser_ws_*`, `pair_lookup*`.

### Binary WebSocket Frames (`/ws/relay`)
Bulk HTTP body chunks use WebSocket BINARY frames on `/ws/relay` (legacy JSON TEXT chunk frames are still accepted for compatibility):

```
Byte 0: kind (0x01 = http_req_chunk, 0x02 = http_res_chunk)
Byte 1: req_id_len (1..64)
Bytes 2 .. 2+req_id_len: req_id (UTF-8)
Bytes 2+req_id_len ..: raw payload bytes
```
- `encode_http_chunk_frame(kind, req_id, payload)` / `decode_http_chunk_frame(data)` implement this layout.
- Both `RelayTunnelClient` (`0x01` outbound request chunks, `0x02` inbound response chunks) and `RelayServer` emit BINARY frames for `http_req_chunk` / `http_res_chunk`.
- Relay HTTP streaming uses bounded per-stream queues (`maxsize=64`) and caps concurrent streams; backpressure returns `http_res_error` with `stream_backpressure`.

### Relay Security Headers
- Applied only to Relay-native routes (`/`, `/api/relay/*`):
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Content-Security-Policy: default-src 'self'; script-src 'self' 'sha256-<hash>'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'`
- **Never** overwrite `Content-Security-Policy` or other headers on tunneled `/r/{mac_id}/...` responses.

---

## 11. Local WebDAV Bridge (`127.0.0.1:<webdav_port>`)

- Exposes connected phone peers (and Mac roots under device ID `mac`) at `/webdav/{device_id}/{path}` with Class-2 WebDAV (`OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, PROPPATCH, MKCOL, COPY, MOVE, LOCK, UNLOCK`).
- **DNS-rebinding / cross-origin protection**:
  - Binds loopback only; rejects any request carrying `Origin`, `Sec-Fetch-Site: cross-site`, non-loopback `Referer`, or `X-Forwarded-*` headers (`403`).
  - Requires a loopback `Host` header (hostname parsed via `urlsplit(f"//{host}")` must be `127.0.0.1`, `localhost`, or `::1`; `127.0.0.1:<port>` and `[::1]:<port>` allowed); missing/non-loopback `Host` → `403`.
- **Auth & Limits**: `WebDAVBridge.auth_token` is `None` by default (so Finder/Explorer mounts work without Bearer tokens); if configured, requires `Authorization: Bearer <token>` (`401` otherwise). AppleDouble metadata `PUT` bodies are bounded to `16 MiB` (`413` if exceeded).
- Storage calls run via `asyncio.to_thread`; locks and AppleDouble metadata files are bounded/evicted (`_locks` TTL 3600s max 1024; `_meta_files` max 512).

---

## 12. Security Hardening Contracts

### Active-MIME Downloads
- `GET /api/mac/fs/download` and `GET /api/peers/{peer_id}/fs/download` normalize the MIME type; for:
  `text/html`, `image/svg+xml`, `application/xhtml+xml`, `application/javascript`, `text/javascript`, `application/xml`, `text/xml`
  the response **forces**:
  - `Content-Disposition: attachment; filename*=UTF-8''...` (ignores `download=0`)
  - `Content-Security-Policy: sandbox`
- Other files respect `download=1` (attachment) or default `inline`.

### `/setup/termux.sh`
- `pin` query param, if non-empty, must match `^\d{6}$` else `400`.
- `request.host` must match `^(?:\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?$` else `400`.
- All interpolated values (`base_url`, `relay_url`, `device_id`, `pin`) are safely shell-quoted (`shlex.quote`).

### Clipboard API & RPC Caps
- `POST /api/clipboard/settings`: `mac_admin` only (`403` for peers).
- `POST /api/clipboard`: ignores caller-supplied `source_id` / `source_name` (always uses authenticated principal); rejects bodies over `2_500_000` bytes (`413`), text over `2_000_000` chars (`413`), decoded image over `1_500_000` bytes (`413`).
- WebSocket RPC `clipboard.set` and `clipboard.changed` enforce the same size caps (`MAX_CLIPBOARD_TEXT_CHARS = 2_000_000`, `MAX_CLIPBOARD_IMAGE_BYTES = 1_500_000`) and strict base64 validation.

### Peer Thumbnails & Resumable Uploads
- `GET /api/peers/{peer_id}/fs/thumbnail`: validates base64 `data_b64` and restricts response `Content-Type` to `{"image/jpeg", "image/png", "image/webp"}` (defaulting to `"image/jpeg"`).
- `POST /api/mac/fs/upload?resumable=1`: incomplete uploads (`written_end < expected_total`) return `HTTP 409` JSON (`{"error": "incomplete_upload", "saved_offset": <written_end>, "expected_total": <expected_total>, ...}`) rather than `500`.

### Updater & Update Download
- `POST /api/app/update/download` (`mac_admin` + direct loopback):
  - Requires a non-empty 64-hex lowercase `sha256` (`400` if missing/invalid).
  - `url` must target `https://github.com/devshub37/NoBorders/releases/...` (strict host/port/path); loopback `http(s)` origin is allowed only when `NOBORDERS_UPDATE_MANIFEST_URL` itself targets that loopback origin (tests). Otherwise `403`.
- `download_verified_asset(..., require_sha256=True)` is fail-closed: missing/blank/non-64-hex expected SHA-256 raises `ValueError`; downloaded bytes are verified against the SHA-256 before atomic replacement.
- `stage_windows_update` extracts into a unique temp staging dir, atomically swaps into `updates/staged`, and writes a detached PowerShell script using sibling `"$AppDir.new.$PID"` and `"$AppDir.bak.$PID"` dirs that copies into `.new`, moves existing `$AppDir` to `.bak`, moves `.new` into `$AppDir`, and rolls back `.bak` → `$AppDir` on failure before cleanup/relaunch.

### Logging
- `configure_logging(name, state_dir)` configures rotating file logs at `<state_dir>/logs/<name>.log` (5 MB × 5 backups, default `~/.noborders/logs/`).
- All log records pass through `ScrubbingFormatter`; `read_log_tail()` returns at most 150 lines scrubbed by `scrub_secrets()`.
