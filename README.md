# NoBorders

Bidirectional wireless storage access, live file editing, automatic **macOS Finder** mounting, and shared clipboard between your **Mac**, **Android**, and **iPhone** — across the **same Wi-Fi / mobile hotspot** or **completely different networks** over an encrypted relay tunnel.

---

## Features

- **Automatic macOS Finder Drive Mounting**: As soon as a phone links, its storage mounts automatically via WebDAV (`~/NoBorders Drives/<Device Name>`) and opens in Finder — browse, copy, rename, create folders, edit text files, and delete files natively.
- **Bidirectional Web Workspace**: Clean dual-pane browser interface (`Mac` ↔ `Phone`) with drag-and-drop uploads, folder uploads, ZIP downloads, image thumbnails, media previews, and an inline code/text editor.
- **Instant QR & 6-Digit PIN Pairing**: Scan the live QR code shown in the Mac UI (or enter the 6-digit PIN) to link phones automatically on LAN, hotspot, or remote relay.
- **Native Android App (`mobile/android`)**: Kotlin + Jetpack Compose companion (`NoBorders.apk`) with QR camera scanning, full internal storage (`MANAGE_EXTERNAL_STORAGE`) sharing, foreground sync service, Mac file browsing/editing, uploads/downloads, and clipboard sync.
- **iOS Companion (`mobile/ios`) & Mobile Browser Bridge**: SwiftUI iOS client (`Folder` bookmark sharing + Mac browser) plus zero-install mobile web sharing (`Phone` tab).
- **Live Shared Clipboard**: Real-time two-way macOS pasteboard (`pbcopy`/`pbpaste`) synchronization across paired devices.
- **End-to-End Encryption & Sandboxing**: ECDH P-256 key exchange with HKDF-SHA256 + AES-256-GCM envelope encryption for RPC frames across LAN and relay, path-traversal protection, symlink containment, and token-authenticated sessions.

---

## Architecture

```text
+-----------------------+          LAN / Hotspot (Direct WebSocket + HTTP/TLS + UDP 8767)
|  Phone (Android APK,  | <------------------------------------------------------------+
|  iOS App, Termux, or  |                                                              |
|  Mobile Browser)      |          Different Wi-Fi / Cellular (Encrypted Relay)         v
+-----------------------+ ---> [ noborders-relay (:8787) ] ---> [ noborders-mac (:8765) ]
                                                                       |
                                                    +------------------+------------------+
                                                    |                  |                  |
                                               Web UI (:8765)   Finder WebDAV (:8769)  Clipboard
                                                                ~/NoBorders Drives/
```

---

## Quick Start

### 1. Start the Mac Hub (Same Wi-Fi or Mobile Hotspot)

```bash
chmod +x scripts/start-mac.sh
./scripts/start-mac.sh
```

This creates `.venv` if needed, installs `noborders` in editable mode, starts the Mac Hub on port `8765`, starts the Finder WebDAV bridge on port `8769`, and opens `http://127.0.0.1:8765` with a live **QR code** and **6-digit PIN**.

### 2. Link Your Android Phone (Recommended: Companion App)

1. Open the Mac dashboard URL on your phone (or scan the QR code with your camera) and download **`NoBorders.apk`** (`http://<MAC_IP>:8765/download/NoBorders.apk`).
2. Install and open **NoBorders**, tap **Allow** to grant storage access, then tap **Scan Mac QR Code** (or enter the 6-digit PIN).
3. Once linked:
   - Your phone's storage automatically mounts at `~/NoBorders Drives/<Phone Name>` and opens in **macOS Finder**.
   - You can browse/edit **Mac** folders from your phone app and **Phone** folders from your Mac.

#### Building `NoBorders.apk` from Source

Requirements: JDK 17, Android SDK (`compileSdk 35`), and Gradle 8.10+:

```bash
cd mobile/android
gradle assembleDebug
cp app/build/outputs/apk/debug/app-debug.apk ../../noborders/web/downloads/NoBorders.apk
```

### 3. Link iPhone or Any Browser

- Scan the QR code with your phone camera (or open the LAN URL printed by `noborders-mac`) -> pairs automatically -> use **Mac** to browse/download/edit Mac files, **Phone** to share photos/folders back to Mac, and **Clipboard** to sync text.
- For native iOS folder-bookmark sharing, generate/build the Xcode project in `mobile/ios/` (`project.yml`).

### 4. Access Across Different Wi-Fi / Cellular Networks (Relay)

Run the relay server on any reachable VPS, Fly.io (`deploy/fly.relay.toml`), or Docker (`deploy/Dockerfile.relay`):

```bash
./scripts/start-relay.sh --port 8787
```

Then start the Mac Hub pointed at your relay URL:

```bash
./scripts/start-mac.sh --relay wss://your-relay.example.com
```

Select **Different Wi-Fi (Relay)** in the Mac Connect/QR modal so your phone pairs and reconnects seamlessly whenever it leaves local Wi-Fi.

---

## CLI Options (`noborders-mac`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--port` | `8765` | HTTP server port |
| `--tls-port` | `8766` | Local HTTPS/WSS port (`--no-tls` to disable) |
| `--webdav-port` | `8769` | Localhost Finder WebDAV port (`--no-webdav` to disable) |
| `--no-auto-mount` | `false` | Disable automatic Finder mounting when phones link |
| `--relay` | `None` | Relay WebSocket/HTTP URL for cross-network access |
| `--share` | `None` | Extra root folder (`Name=/path` or `/path`), repeatable |
| `--name` | Hostname | Custom Mac display name |
| `--open` | `false` | Open `http://127.0.0.1:8765` on startup |

---

## Project Layout

- `noborders/core/` — Config, ECDH/AES-GCM crypto, device identity & pairing store, sandboxed storage provider, multiplexed RPC, UDP/Bonjour discovery
- `noborders/mac/` — Mac Hub server, Finder WebDAV bridge, macOS pasteboard sync, relay tunnel client, Swift menu bar helper (`menubar/`)
- `noborders/relay/` — Cross-network WebSocket & HTTP relay proxy
- `noborders/phone/` — Standalone Python/Termux phone storage agent
- `noborders/web/` — Browser dual-pane & mobile web frontend
- `mobile/android/` — Native Kotlin / Jetpack Compose Android app
- `mobile/ios/` — Native SwiftUI iOS app
- `tests/` — Unit and end-to-end integration tests

---

## Development & Verification

```bash
.venv/bin/pytest -v
python3 -m pyflakes noborders tests
```
