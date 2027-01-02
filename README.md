<div align="center">

<a href="https://noborders-beta.vercel.app">
  <img src="docs/readme-hero.svg" alt="NoBorders — Your phone inside Finder and Explorer. Your computer in your pocket." width="100%" />
</a>

<br />

[![Live Site](https://img.shields.io/badge/WEBSITE-noborders--beta.vercel.app-FDADCA?style=for-the-badge&labelColor=221409&logo=vercel&logoColor=A6FF80)](https://noborders-beta.vercel.app)
[![Firebase Hosting](https://img.shields.io/badge/FIREBASE-noboders.web.app-F2BD78?style=for-the-badge&labelColor=221409&logo=firebase&logoColor=FFCA28)](https://noboders.web.app)
[![macOS](https://img.shields.io/badge/macOS-.zip%20(25.6%20MB)-FFE1D9?style=for-the-badge&labelColor=221409&logo=apple&logoColor=FFFFFF)](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-macOS.zip)
[![Windows](https://img.shields.io/badge/Windows-.zip%20(32.4%20MB)-EC5D4F?style=for-the-badge&labelColor=221409&logo=windows&logoColor=FFFFFF)](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-Windows.zip)
[![Android](https://img.shields.io/badge/Android-.apk%20(94.2%20MB)-A6FF80?style=for-the-badge&labelColor=221409&logo=android&logoColor=A6FF80)](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders.apk)
[![iOS](https://img.shields.io/badge/iPhone%20%26%20iPad-Safari%20%7C%20.ipa%20(974%20KB)-C2AD9F?style=for-the-badge&labelColor=221409&logo=apple&logoColor=FFFFFF)](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-iOS-Unsigned.ipa)

**Wirelessly browse, stream, and sync files and clipboard between Mac, Windows, Android, and iPhone — over Wi-Fi or hotspot.**

[Live Website & Video Guide](https://noborders-beta.vercel.app/#tutorial) · [Downloads](https://github.com/devshub37/NoBorders/releases/latest) · [How It Works](#-how-it-works) · [First-Launch Help](#-first-launch-guide) · [Build & Dev](#-build--development)

</div>

<br />

<div align="center">
  <img src="docs/readme-flow.svg" alt="Step 1 Download apps, Step 2 Allow once safely, Step 3 Scan QR or enter PIN, Step 4 Browse in Finder and Explorer" width="100%" />
</div>

---

## Downloads

| Platform | Package | Download | First Launch |
| :--- | :--- | :--- | :--- |
| **macOS 13+** | `NoBorders-macOS.zip` | **[Download .zip](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-macOS.zip)** | Move to **Applications** → click **Open Anyway** once |
| **Windows 10 / 11** | `NoBorders-Windows.zip` | **[Download .zip](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-Windows.zip)** | Extract & run `NoBorders.exe` → **More info → Run anyway** |
| **Android 8+** | `NoBorders.apk` | **[Download .apk](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders.apk)** | Tap file → toggle **Allow from this source** once |
| **iPhone & iPad** | Safari / `.ipa` | **[Download .ipa](https://github.com/devshub37/NoBorders/releases/latest/download/NoBorders-iOS-Unsigned.ipa)** | Scan desktop QR with **Camera** (or sideload `.ipa`) |

> **Why system prompts appear:** NoBorders is free, open source, and skips paid app-store certificates. Every release binary is compiled publicly via GitHub Actions.

**Automatic Updates:** macOS, Windows, and Android check for new releases in-app and update in place while preserving pairings and settings.  
**iOS Updates:** The iOS app notifies in-app when a new release is out and supports **SideStore / AltStore** updates via `https://github.com/devshub37/NoBorders/releases/latest/download/noborders-altstore.json`.

---

## Features

| | |
| :--- | :--- |
| **Phone as a Drive** | Mounts your phone at `~/NoBorders Drives` in **Finder** on Mac, as a mapped drive in **File Explorer** on Windows, or in the phone **Files** app. Drag, drop, and delete safely to Trash / Recycle Bin. |
| **View Only Default & Access Control** | Every newly paired device starts **View Only** (`readonly: true`). Switch to Full Access or allow/block individual folders and files anytime via the expandable **`Access ▾`** dropdown. |
| **Media Player & Streaming** | Built-in Media Player across macOS, Windows, Web, Android, and iOS with direct streaming and live **MKV → HLS** playback. |
| **Shared Clipboard** | Two-way text and image copy-paste between Mac, Windows, Android, and iPhone with instant history. |
| **Upfront Permissions, Settings & Guide** | Requests expected folder permissions once up front, consolidates options with **Recently Used** shortcuts in **Settings**, and adds a compact **`?` Quick Guide** button next to Settings in every app. |
| **Stronger Device Recognition** | Hardware/identity fingerprinting prevents duplicate copies of the same device in **Linked Devices**, with one-tap **Clear Offline** cleanup. |
| **Stay Connected & Private** | Android keeps background transfers alive with the screen locked, resumes dropped uploads, and encrypts every LAN/Hotspot or Private Relay link with zero cloud storage. |

---

## What's New in `v0.6.8`

- **Peer & View-Only Isolation**: Non-admin peers on `/api/network/status`, `/api/pair/qr.svg`, and `/ws/client` only see their own session and scoped storage roots (`docs/PROTOCOL.md`).
- **Stronger Secrets, Encryption & Trash Safety**: Fail-closed E2EE v2 + pinned TLS enforcement across mobile/agent/relay, Android Keystore & iOS Keychain-only secret storage, clipboard sensitive-item & pause controls, and loud errors if **Move to Trash** fails instead of silent permanent deletion.
- **Hardened Relay, Updaters & Local Bridges**: Per-peer Relay frame isolation, SHA-256 + `codesign` verification in the macOS updater, loopback WebDAV & Android MediaProxy hardening, and bounded WebSocket RPC clipboard/archive/decompression limits.
- **Cross-Platform Polish & Accessibility**: Launch animation refinements, improved keyboard/screen-reader accessibility across Web, Desktop, Android, and iOS, and cleaner Windows/macOS packaging & CI verification.

---

## How It Works

1. **Open on Desktop:** Launch **NoBorders** on Mac or Windows — a live **QR code** and **6-digit PIN** appear immediately.
2. **Pair on Phone:** Open **NoBorders** on Android or iPhone (or scan with **iPhone Camera** for Safari) to pair in seconds over the same Wi-Fi or mobile hotspot.
3. **Use Naturally:** Browse phone storage in Finder or Explorer, view desktop folders from your phone, or paste screenshots across devices.

---

## First-Launch Guide

<details>
<summary><strong>macOS, Windows, Android, iPhone &amp; Away-from-Home Relay</strong></summary>

- **macOS:** If Gatekeeper says *"cannot check for malicious software"*, open **System Settings → Privacy & Security → Open Anyway**. You can also run `./scripts/build-mac-app.sh`.
- **Windows:** On SmartScreen, click **More info → Run anyway**. For automatic File Explorer drive mounting, make sure the Windows **WebClient** service is started in `services.msc`.
- **Android:** Grant storage access (and optional battery exemption so transfers keep running when locked), then scan the desktop QR code.
- **iPhone:** Point the stock **Camera** app at the QR code to open directly in Safari with zero install, or build `mobile/ios` via `xcodegen generate` / sideload with AltStore or Sideloadly.
- **Different Wi-Fi / Mobile Data:** Run `./scripts/start-relay.sh --port 8787` on a reachable server or Fly.io (`deploy/fly.relay.toml`) and paste your `wss://` URL in NoBorders settings.

</details>

---

## Build & Development

<details>
<summary><strong>Commands, Architecture &amp; Project Map</strong></summary>

### Architecture

```
Phone (Android / iOS / Safari)
   ├── Same Wi-Fi or Hotspot  ──▶ Direct HTTPS / WebSocket + UDP (:8767) ──▶ Mac or Windows Hub
   └── Different Network      ──▶ Encrypted Relay (noborders-relay :8787) ─┘
                                                                              ├── Finder / Explorer (WebDAV :8769)
                                                                              ├── System Clipboard Sync
                                                                              └── Local Web UI (:8765)
```

### Build & Run from Source

```bash
# Desktop entry points
./scripts/build-mac-app.sh --standalone  # Build standalone native macOS .app (dev build writes build/NoBorders-dev.app)
scripts\start-windows.bat                # Launch Windows desktop hub from Python (--cli uses noborders.hub.cli)
./scripts/start-relay.sh                 # Optional cross-network relay server

# Mobile builds
cd mobile/android && gradle assembleDebug
cd mobile/ios && xcodegen generate

# Tests
NOBORDERS_REQUIRE_BROWSER_TEST=1 .venv/bin/pytest -v
```

### Repository Structure

- `noborders/core/` — Config, ECDH P-256 / AES-256-GCM crypto, pairing store, sandboxed file ops & Trash/Recycle Bin, pipelined RPC, discovery
- `noborders/hub/` — Cross-platform Hub server (`server.py`, `routes/`), CLI (`cli.py`), WebDAV Finder/Explorer bridge (`webdav.py`), clipboard sync (`clipboard.py`), and relay tunnel client (`relay_client.py`)
- `noborders/mac/` — Native SwiftUI macOS menu-bar app (`app/`) plus backward-compatible re-export shims (`noborders.mac.*` -> `noborders.hub.*`)
- `noborders/phone/` — Active Termux / headless Python peer agent (`noborders-phone` / `python3 -m noborders.phone.agent`) & E2E test harness
- `noborders/windows/` — Modular Tkinter Windows desktop app (`app.py`, `controller.py`, `theme.py`, `dialogs/`, `views/`)
- `noborders/web/` — Zero-bundler ES module dual-pane & mobile web workspace (`app.js`, `js/`, `player.*`)
- `noborders/relay/` & `deploy/` — Cross-network relay server, Dockerfile & Fly.io config
- `docs/` — Wire & HTTP/WS protocol specification (`PROTOCOL.md`)
- `mobile/android/` & `mobile/ios/` — Native Jetpack Compose Android app & SwiftUI iOS app (mirrored `network/` + `ui/tabs/` + `ui/components/` structure)
- `scripts/` — Build launchers, `bump_version.py`, `resolve_version.py`, and release manifest generator
- `website/` — Promotional website with split CSS (`website/css/`) & dynamic version hydration ([noborders-beta.vercel.app](https://noborders-beta.vercel.app) · [noboders.web.app](https://noboders.web.app))
- `firebase.json` & `.firebaserc` — Firebase Hosting deployment config (`noboders`)
- `tests/` — Cryptography, API contract, LAN/relay E2E, WebDAV, TLS, Windows & headless Chromium website tests

</details>
