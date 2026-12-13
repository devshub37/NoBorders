<div align="center">

# NoBorders

**Your phone in Finder or Explorer. Your Mac or Windows PC in your pocket. Zero cables, zero cloud limits.**

[![Website](https://img.shields.io/badge/Website-noborders--beta.vercel.app-FDADCA?style=for-the-badge&logo=vercel&logoColor=110F0D)](https://noborders-beta.vercel.app)
[![macOS App](https://img.shields.io/badge/macOS-NoBorders.app-110F0D?style=for-the-badge&logo=apple&logoColor=white)](https://github.com/devshub37/NoBorders/releases/latest)
[![Windows App](https://img.shields.io/badge/Windows-NoBorders.zip-1E1A16?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/devshub37/NoBorders/releases/latest)
[![Android](https://img.shields.io/badge/Android-NoBorders.apk-7D4E2D?style=for-the-badge&logo=android&logoColor=white)](https://github.com/devshub37/NoBorders/releases/latest)
[![iOS](https://img.shields.io/badge/iOS-SwiftUI%20App-6F6256?style=for-the-badge&logo=apple&logoColor=white)](#-iphone--zero-install-browser)
[![GitHub Release](https://img.shields.io/github/v/release/devshub37/NoBorders?style=for-the-badge&color=C69A72&labelColor=1E1A16)](https://github.com/devshub37/NoBorders/releases/latest)
[![Encryption](https://img.shields.io/badge/E2EE-ECDH%20P--256%20%2B%20AES--GCM-2D6A4F?style=for-the-badge)](#-under-the-hood-speed-sleep--security)

*Wirelessly browse, stream, preview, edit, and sync files and clipboard between **macOS**, **Windows**, **Android**, and **iOS** — over the same Wi-Fi, mobile hotspot, or completely different networks.*

[Live Website](https://noborders-beta.vercel.app) · [Download Latest Release](https://github.com/devshub37/NoBorders/releases/latest) · [Connect in 30s](#-connect-in-30-seconds) · [How It Works](#-how-it-works) · [Speed & Sleep](#-under-the-hood-speed-sleep--security) · [Cross-Network Relay](#-different-wi-fi-or-cellular-relay) · [Build & Dev](#-build--development)

</div>

---

## ✨ What Makes It Fun to Use

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🖥️ Zero Terminal, Zero Browser Needed</h3>
      Launch <strong>NoBorders.app</strong> on Mac or <strong>NoBorders.exe</strong> (from <code>NoBorders-Windows.zip</code>) on Windows 10/11. A clean Obsidian, White &amp; Saddle Brown desktop window opens with your live <strong>QR code</strong>, <strong>6-digit PIN</strong>, shared folders/drives, and linked devices.
    </td>
    <td width="50%" valign="top">
      <h3>📂 Instant Finder &amp; Explorer Auto-Mount</h3>
      When your phone connects, its storage mounts automatically at <code>~/NoBorders Drives/&lt;Phone Name&gt;</code> on Mac (<strong>opens Finder</strong>) or as a mapped network drive on Windows (<strong>opens File Explorer</strong>). Drag, drop, rename, and edit like an external SSD.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🎬 Photo Zoom &amp; Instant Video Streaming</h3>
      On Android and iPhone: pinch-zoom photos, search host files, edit code/text inline, upload from Photos/Files, stream videos immediately via HTTP <code>Range</code> requests, or hand off to <strong>QuickLook</strong>, <strong>Gallery</strong>, and your phone's official players.
    </td>
    <td width="50%" valign="top">
      <h3>🔋 Stays Alive While Locked &amp; Swiped</h3>
      Android holds <code>PARTIAL_WAKE_LOCK</code> + low-latency Wi-Fi lock, survives Recents swipe, restarts on boot, and reconnects automatically. iOS sends WebSocket keepalive pings and auto-syncs clipboard on foreground.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>⚡ Built for Wire Speed</h3>
      Direct pinned-TLS / binary HTTP streaming on LAN/Hotspot (no Base64 overhead), <strong>1 MB × 6 sliding-window pipelined RPC chunks</strong>, resumable interrupted uploads (<code>.noborders.part</code>), streaming ZIP downloads, and video thumbnails across Mac, Windows, Android &amp; iOS.
    </td>
    <td width="50%" valign="top">
      <h3>📋 Rich Clipboard, View-Only Mode &amp; E2EE</h3>
      Native two-way <strong>text + image clipboard</strong> sync across macOS, Windows, Android &amp; iOS, per-device <strong>Full Access / View Only</strong> toggles, multi-computer switching, Android Share Sheet uploads, Windows system tray &amp; startup support — all end-to-end encrypted with <strong>ECDH P-256 + HKDF-SHA256 + AES-256-GCM</strong> and pinned LAN TLS (<code>tls_cert_sha256</code>).
    </td>
  </tr>
</table>

---

## 🗺️ How It Works

```mermaid
flowchart LR
    Phone["Phone (Android APK / iOS App / Browser)"]
    Relay["noborders-relay (:8787)"]
    Host["Mac (NoBorders.app) or Windows PC (NoBorders.exe)"]
    FM["macOS Finder / Windows Explorer (WebDAV :8769)"]
    Clip["Shared Clipboard (macOS / Win32 / Mobile)"]
    Web["Optional Web UI (:8765)"]

    Phone -- "Same Wi-Fi or Hotspot (Direct Binary HTTP + WS + UDP 8767)" --> Host
    Phone -- "Different Wi-Fi or Cellular (E2EE Tunnel)" --> Relay
    Relay --> Host
    Host --> FM
    Host --> Clip
    Host --> Web
```

- **Same Wi-Fi / Phone Hotspot:** Android & iOS discover your Mac or Windows PC automatically via UDP (`8767`) or QR IP, connect over WebSocket, and transfer files via direct binary HTTP at full LAN speed.
- **Different Wi-Fi / Cellular:** Traffic transparently fails over through `noborders-relay` (`wss://...`), keeping end-to-end AES-256-GCM encryption between phone and host.

---

## 🚀 Connect in 30 Seconds

### 🖥️ Step 1 — Start NoBorders on Your Computer

#### macOS (`NoBorders.app`)
Download `NoBorders-macOS.zip` from **[GitHub Releases](https://github.com/devshub37/NoBorders/releases/latest)**, or build & install locally:

```bash
chmod +x scripts/build-mac-app.sh
./scripts/build-mac-app.sh
```

Open **NoBorders** from `/Applications` (or `Cmd + Space` → `NoBorders`). Terminal fallback: `./scripts/start-mac.sh --open`.

#### Windows 10 / 11 (`NoBorders-Windows.zip`)
Download **`NoBorders-Windows.zip`** from **[GitHub Releases](https://github.com/devshub37/NoBorders/releases/latest)**, right-click → **Extract All…**, open the extracted `NoBorders` folder, and double-click **`NoBorders.exe`** (zero console window). Or run directly from source Python with zero binary downloads:

```bat
scripts\start-windows.bat
```

> **Windows SmartScreen Note:** Because NoBorders is an open-source release without a commercial Authenticode code-signing certificate, Windows SmartScreen may show *"Windows protected your PC"* on first launch—click **More info** → **Run anyway**, or run `scripts\start-windows.bat` directly from source.

> **Windows Explorer Auto-Mount Tip:** To map your phone as a Windows drive letter automatically (`net use`), ensure Windows' built-in **WebClient** service is enabled (`services.msc` → **WebClient** → Start / Automatic). You can also browse, drag-and-drop, and transfer files anytime via the **Open Web UI** button at `http://127.0.0.1:8765`.

---

### 📱 Step 2 — Link Your Phone

#### Android (`NoBorders.apk`)
1. Download **`NoBorders.apk`** from **[GitHub Releases](https://github.com/devshub37/NoBorders/releases/latest)** or switch the desktop QR tab to **Get App / Mobile UI** and scan.
2. Open **NoBorders** on Android, grant storage access & optional battery-optimization exemption so sleep mode never interrupts transfers.
3. Tap **Scan QR Code** (vertical scanner) or type the **6-digit PIN** shown on your Mac or Windows PC.

#### iPhone & iPad (`mobile/ios`)
1. **Native iOS App:**
   - Open `mobile/ios` on macOS and generate the Xcode project (`xcodegen generate`), then open `NoBorders.xcodeproj` in Xcode and click **Run** to install on your iPhone/iPad (or sideload `NoBorders-iOS-Unsigned.ipa` from **[GitHub Releases](https://github.com/devshub37/NoBorders/releases/latest)** using AltStore / Sideloadly).
   - Tap **Scan Mac / Windows QR Code** or enter the **6-digit PIN** (auto-discovers your Mac or Windows PC on Wi-Fi / Hotspot via UDP `8767`).
   - Browse host files, search, edit text inline, upload photos/videos (`PhotosPicker`) or Files, stream videos smoothly (`AVPlayerViewController`), and preview/save/share via **QuickLook** & native Share Sheet.
2. **Zero-Install Mobile Safari:** Scan any QR code with the stock iOS Camera app to open the mobile web workspace immediately.

---

### 🎉 Step 3 — Use Everything Naturally

- **On Mac or Windows PC:** **Finder** (`~/NoBorders Drives/<Phone>`) or **File Explorer** (mapped drive letter `Z:\` when WebClient is active) pops open automatically when your phone links. Desktop **Trash** (macOS) and **Recycle Bin** (`SHFileOperationW` on Windows) preserve deleted files safely.
- **On Android or iPhone:** Browse all shared Desktop folders & drives (`Home`, `Desktop`, `Downloads`, `Documents`, `/Volumes/*` on Mac, `D:\`/`E:\` drives on Windows, or custom added folders). Tap photos/PDFs to preview, videos to stream, or share directly to system viewers.

---

## 🔧 Under the Hood: Speed, Sleep & Security

<details>
<summary><strong>Click to peek at the engineering choices</strong></summary>

| Layer | What Happens Under the Hood |
| :--- | :--- |
| **Windows Support** | Enumerates IPv4 interfaces via `ipconfig` (detecting Wi-Fi, Ethernet, Windows Mobile Hotspot `192.168.137.*`, and VPN/Tailscale), exposes Windows user folders + drive letters (`GetLogicalDriveStringsW`), moves trashed items to the Windows Recycle Bin (`SHFileOperationW`), syncs text + `CF_DIB` images via Win32 clipboard (`user32`/`kernel32`), maps WebDAV drives via `net use` + `explorer.exe`, supports System Tray (`pystray`), Run-at-Startup (`HKCU\...\Run`), `Link PC / Mac` (`PhonePeerAgent`), per-device `View Only` toggle, and direct `Send Files…` uploads in `noborders/windows/app.py`. |
| **LAN / Hotspot Speed** | Android and iOS automatically use pinned TLS (`https://:8766` verified against `tls_cert_sha256` with `http://:8765` fallback), binary HTTP `Range` streaming (`GET /api/mac/fs/download` + resumable `POST /api/mac/fs/upload?start_offset=...`), disk-backed streaming ZIPs, and hardware/OS video thumbnails (`ffmpeg` / `qlmanage` / `MediaMetadataRetriever` / `AVAssetImageGenerator`). |
| **WebDAV & Relay Speed** | Uses **1 MB chunks (`1,048,576 B`)** with **6× sliding-window pipelined RPC reads/writes** (`noborders/core/rpc.py`), resumable `.noborders.part` partial uploads, `StreamResponse` streaming in `noborders/mac/webdav.py`, and a 2-second WebDAV `PROPFIND` cache. |
| **Android App** | Holds `PARTIAL_WAKE_LOCK` + low-latency Wi-Fi lock, survives Recents swipe, restarts on boot (`BootReceiver`), pinned OkHttp TLS (`tls_cert_sha256`), multi-host switching (`SavedHost`), `View Only` access enforcement, 6-way sliding-window RPC & `.noborders.part` resume, `OpenDocumentTree` folder uploads, `ACTION_SEND`/`ACTION_SEND_MULTIPLE` Share target, video thumbnails, and image clipboard sync. |
| **Native iOS App** | `AVFoundation` portrait QR scanner, POSIX UDP (`8767`) host discovery, pinned TLS `URLSessionDelegate` + `PinnedTLSAssetLoader` (`AVPlayerViewController`), multi-host switching (`SavedHost`), `View Only` enforcement, 1 MB × 6 sliding-window pipelined RPC + `.noborders.part` resume, `AVAssetImageGenerator` video thumbnails, `PhotosPicker` & `.fileImporter` uploads, image clipboard sync, `QLPreviewController`, and `UIActivityViewController` sharing. |
| **Security & Sandboxing** | ECDH P-256 key exchange → HKDF-SHA256 → AES-256-GCM envelopes, per-device bearer tokens hashed at rest (`~/.noborders/peers.json`, `0600`), LAN leaf cert SHA-256 pinning, per-peer `readonly` access enforcement (`Full Access` vs `View Only`), strict path canonicalization + symlink escape checks, and loopback/admin guards. |

</details>

---

## 🌍 Different Wi-Fi or Cellular? (Relay)

Run `noborders-relay` on any reachable VPS, Fly.io (`deploy/fly.relay.toml`), or Docker (`deploy/Dockerfile.relay`):

```bash
./scripts/start-relay.sh --port 8787
```

Then paste your relay URL (`wss://your-relay.example.com`) into **NoBorders** (`Relay` settings) and scan the **Relay** QR code. Phones use **Direct LAN** at home/on hotspot and transparently fall back to the **Encrypted Relay** anywhere else.

---

## 🛠️ Build & Development

<details>
<summary><strong>CLI Commands, Desktop/Mobile Builds, Tests & Project Map</strong></summary>

### Entry Points & Flags (`noborders-mac` / `noborders-hub` / `noborders-windows`)

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--host` | `0.0.0.0` | Bind address |
| `--port` | `8765` | HTTP & WebSocket server port |
| `--tls-port` | `8766` | Local HTTPS/WSS port (`--no-tls` to disable) |
| `--webdav-port` | `8769` | Localhost Finder / Explorer WebDAV port (`--no-webdav` to disable) |
| `--no-auto-mount` | `false` | Disable automatic Finder / Explorer mounting on connect |
| `--relay` | `None` | Relay URL for cross-network access |
| `--public-relay` | `None` | Public relay URL advertised in QR codes |
| `--share` | `None` | Extra shared folder (`Name=/path` or `/path`), repeatable |
| `--name` | Hostname | Custom host display name |
| `--state-dir` | `~/.noborders` | Custom identity & pairing directory |
| `--no-bonjour` | `false` | Disable `_noborders._tcp` Bonjour advertisement |
| `--open` | `false` | Auto-open the browser Web UI on startup |

### Build from Source

- **macOS App (`NoBorders.app`):** `./scripts/build-mac-app.sh`
- **Windows Bundle (`NoBorders-Windows.zip`):**
  ```bat
  pip install . pyinstaller
  python noborders\mac\app\make_icon.py dist\NoBorders.ico
  python scripts\make_win_version_info.py dist\version_info.txt
  pyinstaller --noconfirm --clean --onedir --windowed --paths . --name NoBorders --icon dist\NoBorders.ico --version-file dist\version_info.txt --collect-all noborders --collect-all aiohttp --collect-all cryptography --collect-all PIL --collect-all qrcode --hidden-import tkinter --hidden-import tkinter.filedialog --hidden-import tkinter.messagebox --hidden-import PIL._tkinter_finder --add-data "noborders/web;noborders/web" scripts\windows_entry.py
  ```
- **Android APK (`NoBorders.apk`):**
  ```bash
  cd mobile/android && gradle assembleDebug
  ```
- **iOS App (`NoBorders.xcodeproj`):**
  ```bash
  brew install xcodegen
  cd mobile/ios && xcodegen generate
  ```

### Tests & Linting

```bash
.venv/bin/pytest -v
python3 -m pyflakes noborders tests
```

### Project Layout

- `noborders/core/` — Config (`Volumes` + Windows drives), ECDH/AES-GCM crypto, identity & pairing store, sandboxed storage (macOS Trash + Windows Recycle Bin), pipelined RPC, UDP/`ifconfig`/`ipconfig` discovery
- `noborders/mac/` — Cross-platform Hub server (macOS + Windows), Finder/Explorer WebDAV bridge, macOS/Win32 clipboard sync, relay client, native SwiftUI macOS app (`app/`), menu bar helper (`menubar/`)
- `noborders/windows/` — Native Tkinter Windows Desktop Hub UI (`app.py`)
- `noborders/relay/` — Cross-network WebSocket & HTTP relay proxy
- `noborders/phone/` — Standalone Python/Termux storage agent
- `noborders/web/` — Browser dual-pane & mobile web UI
- `mobile/android/` — Native Kotlin + Jetpack Compose Android app
- `mobile/ios/` — Native SwiftUI + AVFoundation + PhotosUI + QuickLook iOS app
- `deploy/` — Relay Dockerfile and Fly.io config (`fly.relay.toml`)
- `tests/` — Unit and end-to-end integration tests

</details>
