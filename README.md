<div align="center">

# NoBorders

**Your phone in Finder. Your Mac in your pocket. Zero cables, zero cloud limits.**

[![macOS App](https://img.shields.io/badge/macOS-NoBorders.app-110F0D?style=for-the-badge&logo=apple&logoColor=white)](https://github.com/devshub37/NoBorders/releases/latest)
[![Android](https://img.shields.io/badge/Android-NoBorders.apk-7D4E2D?style=for-the-badge&logo=android&logoColor=white)](https://github.com/devshub37/NoBorders/releases/latest)
[![GitHub Release](https://img.shields.io/github/v/release/devshub37/NoBorders?style=for-the-badge&color=C69A72&labelColor=1E1A16)](https://github.com/devshub37/NoBorders/releases/latest)
[![Encryption](https://img.shields.io/badge/E2EE-ECDH%20P--256%20%2B%20AES--GCM-2D6A4F?style=for-the-badge)](#-under-the-hood-speed-sleep--security)

*Wirelessly browse, stream, preview, edit, and sync files and clipboard between your **Mac**, **Android**, and **iPhone** — over the same Wi-Fi, your phone's hotspot, or completely different networks.*

[Download Latest Release](https://github.com/devshub37/NoBorders/releases/latest) · [Connect in 30s](#-connect-in-30-seconds) · [How It Works](#-how-it-works) · [Speed & Sleep](#-under-the-hood-speed-sleep--security) · [Cross-Network Relay](#-different-wi-fi-or-cellular-relay) · [Build & Dev](#-build--development)

</div>

---

## ✨ What Makes It Fun to Use

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🖥️ Zero Terminal, Zero Browser Needed</h3>
      Double-click <strong>NoBorders.app</strong> in <code>/Applications</code> (or enable <strong>Launch at Login</strong>). A clean Obsidian, White &amp; Saddle Brown Mac window pops up with your live <strong>QR code</strong>, <strong>6-digit PIN</strong>, and menu bar icon (<code>NB</code>).
    </td>
    <td width="50%" valign="top">
      <h3>📂 Instant Finder Auto-Mount</h3>
      The moment your phone links—or reconnects later—its storage mounts automatically at <code>~/NoBorders Drives/&lt;Phone Name&gt;</code> and <strong>opens Finder in the foreground</strong>. Drag, drop, rename, and edit like an external SSD.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🎬 Photo Zoom &amp; Instant Video Streaming</h3>
      Tap any photo on your phone to pinch-zoom in darkroom mode, or tap any Mac video to stream instantly with full seeking. One tap launches your phone's <strong>official Gallery, Photos, Video Player, or VLC</strong>.
    </td>
    <td width="50%" valign="top">
      <h3>🔋 Stays Alive While Locked &amp; Swiped</h3>
      Holds Android <code>PARTIAL_WAKE_LOCK</code> + low-latency Wi-Fi lock, survives swiping the app out of Recents, auto-restarts on boot, and reconnects the instant your Wi-Fi or hotspot comes back.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>⚡ Built for Wire Speed</h3>
      Direct binary HTTP streaming on LAN/Hotspot (no Base64 overhead), <strong>1 MB × 4 pipelined RPC chunks</strong> over WebDAV/Relay, and a 2s Finder stat cache so opening photo folders feels snappy.
    </td>
    <td width="50%" valign="top">
      <h3>📋 Live Two-Way Clipboard &amp; E2EE</h3>
      Copy on Mac, paste on phone (and vice versa). Every RPC frame across LAN and Relay is encrypted end-to-end with <strong>ECDH P-256 + HKDF-SHA256 + AES-256-GCM</strong>.
    </td>
  </tr>
</table>

---

## 🗺️ How It Works

```mermaid
flowchart LR
    Phone["Phone (Android APK / iOS / Browser)"]
    Relay["noborders-relay (:8787)"]
    Mac["NoBorders.app / noborders-mac (:8765)"]
    Finder["macOS Finder (WebDAV :8769)"]
    Clip["Shared Clipboard"]
    Web["Optional Web UI (:8765)"]

    Phone -- "Same Wi-Fi or Hotspot (Direct Binary HTTP + WS + UDP 8767)" --> Mac
    Phone -- "Different Wi-Fi or Cellular (E2EE Tunnel)" --> Relay
    Relay --> Mac
    Mac --> Finder
    Mac --> Clip
    Mac --> Web
```

- **Same Wi-Fi / Phone Hotspot:** Android discovers your Mac automatically via UDP (`8767`) or QR IP, links over WebSocket, and transfers files over raw binary HTTP at full LAN speed.
- **Different Wi-Fi / Cellular:** Traffic transparently fails over through `noborders-relay` (`wss://...`), keeping end-to-end AES-256-GCM encryption between your phone and Mac so the relay only sees encrypted frames.

---

## 🚀 Connect in 30 Seconds

### 🖥 Step 1 — Open `NoBorders.app` on Mac

Download `NoBorders-macOS.zip` from **[GitHub Releases](https://github.com/devshub37/NoBorders/releases/latest)** (with `pip install git+https://github.com/devshub37/NoBorders.git`), or build & install locally in one command:

```bash
chmod +x scripts/build-mac-app.sh
./scripts/build-mac-app.sh
```

After that, **close Terminal and forget about it**:
1. Open **NoBorders** from `/Applications` (or `Cmd + Space` → `NoBorders`).
2. Keep **Open Finder immediately when phone connects** switched on (default **ON**), and toggle **Launch at Login** if you always want it ready in your Menu Bar.

> *Prefer the terminal or optional browser workspace?* Run `./scripts/start-mac.sh` (or `./scripts/start-mac.sh --open` to launch the web dual-pane UI at `http://127.0.0.1:8765`).

---

### 📱 Step 2 — Link Your Phone

#### Android (`NoBorders.apk`)
1. In `NoBorders.app`, switch the QR tab to **Get App** and scan with your phone camera to download **`NoBorders.apk`** (or click **Reveal APK** to AirDrop/USB it).
2. Open **NoBorders** on Android:
   - Tap **Allow** on *Storage access required* (for full internal storage access).
   - Tap **Enable** on *Keep connected in sleep* so Android battery rules don't pause transfers when locked.
3. Tap **Scan Mac QR Code** (or type the **6-digit PIN** shown on Mac).

#### iPhone & Zero-Install Browser
- **Camera / Mobile Safari:** Scan the Mac QR code with your iPhone camera to open the mobile web workspace (**Mac** files, **Phone** sharing, and **Clipboard**).
- **Native iOS App (`mobile/ios`):** Generate the Xcode project from `mobile/ios/project.yml` for persistent folder bookmarks and native **QuickLook** photo/video preview & sharing.

---

### 🎉 Step 3 — Use Everything Naturally

- **On Mac:** **Finder automatically pops open in the foreground** to `~/NoBorders Drives/<Your Phone>` whenever your phone connects. Browse `internal/` (DCIM, Downloads, Documents), copy files, rename, or edit text straight in Finder.
- **On Phone:** Browse all shared Mac folders (add extra folders anytime via **Add Folder…** in `NoBorders.app`). Tap any photo for pinch-zoom preview, tap any video/audio to stream right away, or tap the external icon / **Gallery** / **Official Player** to open in your phone's official viewers.

---

## 🔧 Under the Hood: Speed, Sleep & Security

<details>
<summary><strong>Click to peek at the engineering choices</strong></summary>

| Layer | What Happens Under the Hood |
| :--- | :--- |
| **LAN / Hotspot Speed** | Android switches automatically to raw binary HTTP (`GET /api/mac/fs/download` with `Range` + streaming `POST /api/mac/fs/upload`) with `256 KB` buffers — zero Base64 bloat, zero JSON wrapping. |
| **WebDAV & Relay Speed** | Uses **1 MB chunks (`1,048,576 B`)** with **4× concurrent pipelined RPC reads/writes** (`noborders/core/rpc.py`), `StreamResponse` streaming in `noborders/mac/webdav.py`, and a 2-second folder `PROPFIND` metadata cache. |
| **Sleep & Swipe Survival** | `NoBordersForegroundService` holds `PARTIAL_WAKE_LOCK` + `WIFI_MODE_FULL_LOW_LATENCY`, sets `android:stopWithTask="false"`, schedules `AlarmManager` bounce on `onTaskRemoved`, restarts on boot (`BootReceiver`), and listens to `ConnectivityManager.NetworkCallback` for instant Wi-Fi/Relay handoff. |
| **Media Previewing** | Embedded `127.0.0.1` HTTP `206 Partial Content` proxy streams Mac videos straight to Android `VideoView` or VLC/MX Player; `FileProvider` (`com.noborders.app.fileprovider`) shares cached files safely as `content://` URIs to Google Photos, Gallery, and official document viewers. Mac `.heic`/`.heif` thumbnails convert on the fly via `sips`. |
| **Security & Sandboxing** | ECDH P-256 key exchange → HKDF-SHA256 → AES-256-GCM envelopes, per-device bearer tokens hashed at rest (`~/.noborders/peers.json`, `0600`), strict path canonicalization + symlink escape checks, and loopback-only guards for local Finder/settings endpoints. |

</details>

---

## 🌍 Different Wi-Fi or Cellular? (Relay)

Run `noborders-relay` on any reachable VPS, Fly.io (`deploy/fly.relay.toml`), or Docker (`deploy/Dockerfile.relay`):

```bash
./scripts/start-relay.sh --port 8787
```

Then paste your relay URL (`wss://your-relay.example.com`) into **`NoBorders.app` → Cross-Network Relay → Configure…** and scan the **Other Wi-Fi** QR code. Your phone automatically uses **Direct LAN** whenever you're home/on hotspot, and switches to the **Encrypted Relay** the moment you leave.

---

## 🛠️ Build & Development

<details>
<summary><strong>CLI Flags, Mobile Builds, Tests & Project Map</strong></summary>

### `noborders-mac` CLI Flags

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--host` | `0.0.0.0` | Bind address |
| `--port` | `8765` | HTTP & WebSocket server port |
| `--tls-port` | `8766` | Local HTTPS/WSS port (`--no-tls` to disable) |
| `--webdav-port` | `8769` | Localhost Finder WebDAV port (`--no-webdav` to disable) |
| `--no-auto-mount` | `false` | Disable automatic Finder mounting on connect |
| `--relay` | `None` | Relay URL for cross-network access |
| `--public-relay` | `None` | Public relay URL advertised in QR codes |
| `--share` | `None` | Extra shared folder (`Name=/path` or `/path`), repeatable |
| `--name` | Hostname | Custom Mac display name |
| `--state-dir` | `~/.noborders` | Custom identity & pairing directory |
| `--no-bonjour` | `false` | Disable `_noborders._tcp` Bonjour advertisement |
| `--open` | `false` | Auto-open the browser Web UI on startup |

### Build from Source

- **macOS App (`NoBorders.app`):** `./scripts/build-mac-app.sh`
- **Android APK (`NoBorders.apk`):** Requires JDK 17, Android SDK (`compileSdk 35`), and Gradle 8.10+:
  ```bash
  cd mobile/android && gradle assembleDebug
  cp app/build/outputs/apk/debug/app-debug.apk ../../noborders/web/downloads/NoBorders.apk
  ```
- **iOS App:** Open/generate via XcodeGen using `mobile/ios/project.yml`.

### Tests & Linting

```bash
.venv/bin/pytest -v
python3 -m pyflakes noborders tests
```

### Project Layout

- `noborders/core/` — Config, ECDH/AES-GCM crypto, identity & pairing store, sandboxed storage, pipelined RPC, UDP/Bonjour discovery
- `noborders/mac/` — Mac Hub server, Finder WebDAV bridge, macOS pasteboard sync, relay client, native SwiftUI Mac app (`app/`), menu bar helper (`menubar/`)
- `noborders/relay/` — Cross-network WebSocket & HTTP relay proxy
- `noborders/phone/` — Standalone Python/Termux phone storage agent
- `noborders/web/` — Optional browser dual-pane & mobile web UI
- `mobile/android/` — Native Kotlin + Jetpack Compose Android app
- `mobile/ios/` — Native SwiftUI + QuickLook iOS app
- `deploy/` — Relay Dockerfile and Fly.io config (`fly.relay.toml`)
- `tests/` — Unit and end-to-end integration tests

</details>
