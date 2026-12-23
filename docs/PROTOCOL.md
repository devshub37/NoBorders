# NoBorders Wire & HTTP/WebSocket Protocol (`docs/PROTOCOL.md`)

This document defines the canonical HTTP REST, WebSocket, and RPC contracts implemented by `noborders/hub/` and consumed by the Web UI, Windows desktop app, macOS SwiftUI app, Android app, iOS app, and Termux/headless Python peer agent (`noborders.phone.agent`).

---

## 1. Roles, Auth & Public Endpoints

- **Bearer Authentication**:
  - `Authorization: Bearer <token>` (or `X-NoBorders-Token: <token>`, or `?token=<token>` query param for WebSockets/media streams).
  - **`mac_admin`**: Local host administrative session bootstrapped via `GET /api/local/bootstrap` (only permitted on direct loopback connections `127.0.0.1` / `::1` without `X-NoBorders-Via-Relay`).
  - **`peer`**: Paired device token issued by `POST /api/pair/complete`. Peers may only query their own entry in `/api/peers`, may only access `/api/peers/{self_id}/*`, and are blocked from write/mutation operations when `access_policy.readonly == true` (HTTP `403`).
- **Public Endpoints (no auth required)**:
  - `GET /` — Web workspace HTML
  - `GET /static/*` — Static assets (`.js` / `.mjs` served as `application/javascript`)
  - `GET /manifest.json` — PWA manifest
  - `GET /favicon.ico` — Returns **HTTP `204 No Content`**
  - `GET /api/health` — Host health, version, `device_id`, `tls_port`, `tls_cert_sha256`, `relay_connected`, `apk_available`
  - `GET /api/local/bootstrap` — Loopback-only host admin token bootstrap (`403` over LAN/Relay)
  - `POST /api/pair/complete` — Complete PIN or QR `pair_token` pairing
  - `GET /api/pair/qr.svg` — Pairing QR SVG (requires auth or direct loopback)
  - `GET /download/NoBorders.apk` — Android APK download (when built)
  - `GET /setup/termux.sh` — Pre-configured Termux bootstrap script
  - `GET /setup/noborders.tar.gz` — Source tarball for `noborders.phone.agent`
  - `GET /ws/peer` — Peer WebSocket endpoint (authenticates in-band via `peer_auth` frame)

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
  "qr_url": "http://192.168.1.10:8765/?pair_token=<token>",
  "qr_lan_url": "http://192.168.1.10:8765/?pair_token=<token>",
  "qr_relay_url": "https://relay.example.com/r/a1b2c3d4e5f60718/?pair_token=<token>"
}
```

### `POST /api/pair/complete`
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
    "device_fingerprint": "<optional browser fingerprint>"
  }
  ```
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
- **Errors**: `403 {"error": "invalid_pairing", "message": "..."}` (expired, invalid, or >5 failed PIN attempts).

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

## 5. Access Policy Endpoints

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

---

## 6. WebSocket Endpoints & Events

### 6.1 `/ws/peer` (Peer <-> Hub Bidirectional Channel)
1. **Handshake**:
   - Peer sends first text frame:
     ```json
     {
       "type": "peer_auth",
       "token": "<auth_token>",
       "e2ee": true,
       "device_info": {
         "platform": "android",
         "device_name": "Pixel 9",
         "hardware_id": "hw_...",
         "device_model": "Google Pixel 9",
         "client_type": "native",
         "binary_stream": true,
         "roots": [ ... ]
       }
     }
     ```
   - Hub replies with `peer_auth_ok` (or `peer_auth_error` + close `4003`):
     ```json
     {
       "type": "peer_auth_ok",
       "mac_id": "a1b2c3d4e5f60718",
       "mac_name": "Subham's Mac",
       "e2ee": true,
       "readonly": true,
       "tls_cert_sha256": "<hex or null>"
     }
     ```
2. **Subsequent frames**: Multiplexed JSON RPC messages (`type`: `"req"`, `"res"`, `"notify"`), optionally wrapped in an AES-256-GCM E2EE envelope (`{"e2ee": 1, "nonce": "<b64>", "ct": "<b64>"}`) when `e2ee == true`.

### 6.2 `/ws/client` (Dashboard / Desktop UI Event Stream)
Authenticated via Bearer token (`Authorization` header or `?token=` query param). Server pushes JSON frames `{"event": "<name>", "data": {...}}`:

| Event | Payload `data` |
|---|---|
| `init` | `{"peers": [...], "clipboard": {"auto_sync": bool, "latest": ..., "history": [...]}, "relay_connected": bool, "auto_mount_finder": bool, "roots": [...], "default_access_policy": {...}}` |
| `peers.changed` | `{"peers": [...]}` |
| `clipboard.changed` | `{"entry": {...}, "history": [...]}` |
| `settings.changed` | `{"auto_mount_finder": bool}` or `{"default_access_policy": {...}}` |
| `roots.changed` | `{"roots": [...]}` |
| `relay.status` | `{"connected": bool}` |
| `transfer.progress` | `{"transfer_id": str, "src": str, "dst": str, "bytes": int, "total": int, "done": bool}` |

---

## 7. RPC Wire Format & Methods

### Envelope
- **Request**: `{"type": "req", "id": "<12-hex>", "method": "<name>", "params": {...}}`
- **Success Response**: `{"type": "res", "id": "<12-hex>", "result": ...}`
- **Error Response**: `{"type": "res", "id": "<12-hex>", "error": {"code": "<str>", "message": "<str>", "status": <int>}}`
- **Notification (one-way)**: `{"type": "notify", "method": "<name>", "params": {...}}`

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
| `fs.delete` | `{"path": "...", "to_trash": true}` | `{"deleted": ..., "trashed_to": ...}` *(blocked if `readonly`)* |
| `fs.search` | `{"query": "...", "root": "", "limit": 100}` | `{"entries": [...]}` |
| `fs.thumbnail` | `{"path": "...", "max_size": 320}` | `{"data_b64": "...", "mime": "image/jpeg"}` |
| `fs.stream_push` *(optional peer capability)* | `{"stream_id": "...", "path": "...", "start": 0, "end": N}` | `{"ok": true}` (peer pushes slice via `POST /api/stream/{stream_id}`) |
| `device.info` | `{}` | `{"device_id": ..., "device_name": ..., "platform": ..., "readonly"?: bool, "roots": [...]}` |
| `clipboard.get` *(Hub)* | `{}` | `{"latest": ..., "history": [...]}` |
| `clipboard.set` | `{"kind": "text"|"image", "text": "...", "image_b64"?: "..."}` | `{"entry": {...}}` or `{"ok": true}` |

### Standard RPC Notifications
- **`peer.access_changed`** (Hub -> Peer):
  ```json
  {
    "readonly": true,
    "allowed_roots": null,
    "allowed_paths": null,
    "denied_paths": [],
    "access_policy": {
      "readonly": true,
      "allowed_roots": null,
      "allowed_paths": null,
      "denied_paths": []
    }
  }
  ```
- **`peer.unlinked`** (Bidirectional): `{"reason": "..."}` — triggers immediate session termination and token revocation.
- **`clipboard.changed`** (Bidirectional): Hub -> Peer sends `{"entry": {...}}`; Peer -> Hub sends `{"kind": "text"|"image", "text": "...", "image_b64"?: "..."}`.
