import AppKit
import Combine
import SwiftUI

@MainActor
final class NoBordersUIState: ObservableObject {
    @Published var qrMode: Int = 0 // 0 = LAN/Hotspot, 1 = Relay, 2 = Get APK
    @Published var clipDraft: String = ""
    @Published var showingRelaySheet: Bool = false
    @Published var showingFoldersSheet: Bool = false
    @Published var showingSettingsSheet: Bool = false
    @Published var openAccessPopoverPeerId: String? = nil
    @Published var showingDefaultAccessPopover: Bool = false
    @Published var relayDraft: String = ""
    @Published var modeSwitchCount: Int = 0
    let confirmStore = NBConfirmStore()
}

struct NoBordersMainView: View {
    @ObservedObject var client: NoBordersHubClient
    @ObservedObject var ui: NoBordersUIState
    var onOpenMediaPlayer: () -> Void = {}
    @Namespace private var motionNS

    var onlinePeers: [PeerInfo] {
        client.peers.filter { $0.connected }
    }

    var offlinePeers: [PeerInfo] {
        client.peers.filter { !$0.connected }
    }

    var body: some View {
        VStack(spacing: 0) {
            topBar

            if let err = client.hubError {
                HStack(spacing: 12) {
                    Image(systemName: "exclamationmark.triangle.fill")
                        .foregroundStyle(NBTheme.danger)
                    Text(err)
                        .font(.system(size: 12.5, weight: .medium))
                        .foregroundStyle(NBTheme.danger)
                    Spacer()
                    Button("View Log") { client.openHubLog() }
                        .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                    Button("Retry") { Task { await client.ensureHubRunning() } }
                        .buttonStyle(NBActionButtonStyle(variant: .black, compact: true))
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 10)
                .background(NBTheme.dangerBg)
                .overlay(Rectangle().frame(height: 1).foregroundStyle(NBTheme.danger.opacity(0.25)), alignment: .bottom)
            }

            HStack(alignment: .top, spacing: 18) {
                leftPairingPane
                    .frame(width: 332)

                rightWorkspacePane
                    .frame(maxWidth: .infinity)
            }
            .padding(18)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .background(NBTheme.ivory)
        }
        .nbStageFocus(ui.showingRelaySheet || ui.showingFoldersSheet || ui.showingSettingsSheet)
        .overlay(alignment: .bottom) {
            if let toast = client.toastMessage {
                Text(toast)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(NBTheme.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(NBTheme.obsidian)
                    .clipShape(Capsule())
                    .shadow(color: Color.black.opacity(0.22), radius: 8, y: 3)
                    .padding(.bottom, 14)
                    .transition(.asymmetric(
                        insertion: .opacity.combined(with: .scale(scale: 0.92, anchor: .bottom)).combined(with: .move(edge: .bottom)),
                        removal: .opacity
                    ))
            }
        }
        .animation(
            NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
                ? .linear(duration: 0.01)
                : .spring(response: 0.26, dampingFraction: 0.84),
            value: client.toastMessage
        )
        .sheet(isPresented: $ui.showingRelaySheet) {
            relaySettingsSheet
        }
        .sheet(isPresented: $ui.showingFoldersSheet) {
            sharedFoldersSheet
        }
        .sheet(isPresented: $ui.showingSettingsSheet) {
            settingsSheet
        }
        .alert("Update Available · v\(client.latestVersion ?? "")", isPresented: $client.updatePromptPending) {
            Button("Update Now") {
                client.dismissUpdatePrompt(skipVersion: false)
                Task { await client.installAvailableUpdate() }
            }
            if let notesStr = client.latestReleaseNotesUrl, let notesURL = URL(string: notesStr) {
                Button("Release Notes") {
                    client.dismissUpdatePrompt(skipVersion: false)
                    NSWorkspace.shared.open(notesURL)
                }
            }
            if let latest = client.latestVersion {
                Button("Skip v\(latest)") {
                    client.dismissUpdatePrompt(skipVersion: true)
                }
            }
            Button("Not Now", role: .cancel) {
                client.dismissUpdatePrompt(skipVersion: false)
            }
        } message: {
            Text("Installed: v\(client.currentAppVersion)\nNew release: v\(client.latestVersion ?? "")\n\nWould you like to download and install this update now? Updating is optional.")
        }
    }

    private var topBar: some View {
        HStack(spacing: 12) {
            NBMarkView(size: 34)

            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text("NoBorders")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(NBTheme.white)
                    Button {
                        if client.updateAvailable && !client.updateDownloading {
                            client.openUpdatePrompt()
                        } else {
                            Task { await client.checkForUpdates(userInitiated: true) }
                        }
                    } label: {
                        Text("v\(client.currentAppVersion)")
                            .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                            .foregroundStyle(NBTheme.brownLight)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(NBTheme.charcoal)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                    }
                    .buttonStyle(.plain)
                    .help("Installed v\(client.currentAppVersion) — click to check for updates")
                }
                Text(statusSubtitle)
                    .font(.system(size: 11.5, weight: .medium))
                    .foregroundStyle(NBTheme.brownLight)
            }

            Spacer()

            HStack(spacing: 8) {
                if client.updateDownloading {
                    NBBadgePill(
                        client.updateProgress > 0 ? "Updating \(Int(client.updateProgress * 100))%" : "Updating…",
                        fg: NBTheme.white,
                        bg: NBTheme.brown,
                        border: NBTheme.brownLight
                    )
                } else if client.updateAvailable, let latest = client.latestVersion {
                    Button {
                        client.openUpdatePrompt()
                    } label: {
                        Label("Update v\(latest)", systemImage: "arrow.down.circle.fill")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                }

                NBBadgePill(
                    onlinePeers.isEmpty ? "Ready to Link" : "\(onlinePeers.count) Phone\(onlinePeers.count == 1 ? "" : "s") Connected",
                    fg: onlinePeers.isEmpty ? Color(red: 235 / 255, green: 210 / 255, blue: 186 / 255) : NBTheme.white,
                    bg: onlinePeers.isEmpty ? Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255, opacity: 0.16) : NBTheme.brown,
                    border: onlinePeers.isEmpty ? Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255, opacity: 0.34) : NBTheme.brownLight
                )

                Button {
                    onOpenMediaPlayer()
                } label: {
                    Label("Media Player", systemImage: "play.rectangle.fill")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))

                Button {
                    client.openDrivesFolderInFinder()
                } label: {
                    Label("Drives in Finder", systemImage: "folder.fill")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))

                Button {
                    ui.showingSettingsSheet = true
                } label: {
                    Label("Settings", systemImage: "gearshape.fill")
                }
                .buttonStyle(NBActionButtonStyle(variant: .subtleDark, compact: true))
            }
        }
        .padding(.horizontal, 18)
        .padding(.vertical, 12)
        .background(NBTheme.obsidian)
        .overlay(Rectangle().frame(height: 1).foregroundStyle(Color(red: 43 / 255, green: 36 / 255, blue: 29 / 255)), alignment: .bottom)
    }

    private var statusSubtitle: String {
        if client.hubStarting {
            return "Starting Mac app…"
        }
        if !client.hubOnline {
            return "Disconnected"
        }
        let relayText = client.relayConnected ? "Relay Active" : "Same Wi-Fi"
        return "\(client.macName) · \(relayText)"
    }

    private var leftPairingPane: some View {
        NBCard(padding: 16) {
            VStack(alignment: .leading, spacing: 14) {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Pair a Phone")
                            .font(.system(size: 15, weight: .bold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Scan QR or enter PIN on your phone")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                    Spacer()
                    Button {
                        Task { await client.refreshPairing() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                    .help("Generate new QR code and PIN")
                }

                // Segmented Mode Picker
                HStack(spacing: 4) {
                    modeTabButton(title: "Wi-Fi / Hotspot", idx: 0)
                    modeTabButton(title: "Other Wi-Fi", idx: 1)
                    modeTabButton(title: "Get App", idx: 2)
                }
                .padding(3)
                .background(NBTheme.linen)
                .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))

                qrSection

                // 6-Digit PIN Card
                VStack(alignment: .leading, spacing: 8) {
                    HStack {
                        Text("6-DIGIT PAIRING PIN")
                            .font(.system(size: 10.5, weight: .bold))
                            .tracking(0.8)
                            .foregroundStyle(NBTheme.muted)
                        Spacer()
                        Text("Expires automatically")
                            .font(.system(size: 10.5))
                            .foregroundStyle(NBTheme.muted)
                    }

                    HStack(spacing: 10) {
                        Text(formattedPin)
                            .font(.system(size: 24, weight: .bold, design: .monospaced))
                            .foregroundStyle(NBTheme.ink)
                            .tracking(2)
                        Spacer()
                        NBPulseConfirmButton("copy_pin", title: "Copy", confirmedTitle: "Copied", systemImage: "doc.on.doc", variant: .black, store: ui.confirmStore) {
                            if let pin = client.pairing?.pin {
                                client.copyToPasteboard(pin)
                                client.showToast("PIN copied: \(pin)")
                            }
                        }
                    }
                    .padding(.horizontal, 12)
                    .padding(.vertical, 10)
                    .background(NBTheme.ivory)
                    .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(NBTheme.border, lineWidth: 1)
                    )
                }

                if !client.selectedLanBase.isEmpty {
                    HStack(spacing: 8) {
                        Image(systemName: "wifi")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.brown)
                        Text(client.selectedLanBase)
                            .font(.system(size: 11.5, weight: .medium, design: .monospaced))
                            .foregroundStyle(NBTheme.ink)
                            .lineLimit(1)
                            .truncationMode(.middle)
                        Spacer()
                        NBPulseConfirmButton("copy_lan", title: "Copy", confirmedTitle: "Copied", variant: .outline, store: ui.confirmStore) {
                            client.copyToPasteboard(client.selectedLanBase)
                            client.showToast("LAN URL copied")
                        }
                    }
                }
            }
        }
    }

    private func modeTabButton(title: String, idx: Int) -> some View {
        let selected = ui.qrMode == idx
        return Button {
            ui.modeSwitchCount += 1
            let fast = ui.modeSwitchCount > 3 || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            withAnimation(fast ? .linear(duration: 0.01) : .spring(response: 0.28, dampingFraction: 0.82)) {
                ui.qrMode = idx
            }
        } label: {
            Text(title)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(selected ? NBTheme.white : NBTheme.muted)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 6)
                .background {
                    if selected {
                        RoundedRectangle(cornerRadius: 7, style: .continuous)
                            .fill(NBTheme.obsidian)
                            .matchedGeometryEffect(id: "qrModePill", in: motionNS)
                    }
                }
        }
        .buttonStyle(.plain)
    }

    @ViewBuilder
    private var qrSection: some View {
        if ui.qrMode == 1 && (client.relayUrl ?? "").isEmpty {
            VStack(spacing: 10) {
                Image(systemName: "network")
                    .font(.system(size: 28))
                    .foregroundStyle(NBTheme.brown)
                Text("Away from home Wi-Fi?")
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                Text("Only needed if you want to access your Mac from mobile data or another Wi-Fi network.")
                    .font(.system(size: 11.5))
                    .foregroundStyle(NBTheme.muted)
                    .multilineTextAlignment(.center)
                Button("Add Relay Link…") {
                    ui.relayDraft = client.settings.relayUrl
                    ui.showingRelaySheet = true
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }
            .frame(maxWidth: .infinity)
            .frame(height: 224)
            .padding(12)
            .background(NBTheme.ivory)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(NBTheme.border, lineWidth: 1)
            )
        } else if ui.qrMode == 2 && !client.apkAvailable {
            VStack(spacing: 10) {
                Image(systemName: "iphone.and.arrow.forward")
                    .font(.system(size: 28))
                    .foregroundStyle(NBTheme.brown)
                Text("Android APK Not Found")
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                Text("Build mobile/android or place NoBorders.apk in noborders/web/downloads.")
                    .font(.system(size: 11.5))
                    .foregroundStyle(NBTheme.muted)
                    .multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity)
            .frame(height: 224)
            .background(NBTheme.ivory)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        } else {
            VStack(spacing: 8) {
                if let qrText = client.activeQrString(mode: ui.qrMode),
                   let nsImg = client.generateQRImage(for: qrText) {
                    Image(nsImage: nsImg)
                        .interpolation(.none)
                        .resizable()
                        .scaledToFit()
                        .frame(width: 176, height: 176)
                        .padding(10)
                        .background(NBTheme.white)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 12, style: .continuous)
                                .stroke(NBTheme.obsidian, lineWidth: 1.5)
                        )
                } else {
                    ProgressView()
                        .frame(width: 196, height: 196)
                }

                if ui.qrMode == 0 && client.lanUrls.count > 1 {
                    Picker("Interface", selection: $client.selectedLanBase) {
                        ForEach(client.lanUrls, id: \.self) { url in
                            Text(url.replacingOccurrences(of: "http://", with: "")).tag(url)
                        }
                    }
                    .labelsHidden()
                    .pickerStyle(.menu)
                    .frame(maxWidth: 220)
                }

                if ui.qrMode == 2 {
                    HStack(spacing: 8) {
                        Button("Reveal APK") { client.revealApkInFinder() }
                            .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                        if let apkUrl = client.activeQrString(mode: 2) {
                            NBPulseConfirmButton("copy_apk", title: "Copy APK Link", confirmedTitle: "Copied", variant: .brown, store: ui.confirmStore) {
                                client.copyToPasteboard(apkUrl)
                                client.showToast("APK link copied")
                            }
                        }
                    }
                } else {
                    Text(ui.qrMode == 1 ? "Scan in NoBorders App (Remote Relay)" : "Scan in NoBorders Phone App")
                        .font(.system(size: 11.5, weight: .medium))
                        .foregroundStyle(NBTheme.muted)
                }
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 10)
            .background(NBTheme.ivory)
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(NBTheme.border, lineWidth: 1)
            )
        }
    }

    private var formattedPin: String {
        let raw = client.pairing?.pin ?? "------"
        if raw.count == 6 {
            let idx = raw.index(raw.startIndex, offsetBy: 3)
            return "\(raw[..<idx]) \(raw[idx...])"
        }
        return raw
    }

    private var rightWorkspacePane: some View {
        ScrollView {
            VStack(spacing: 14) {
                if client.folderPermissions.contains(where: { $0.status == "denied" }) {
                    HStack(spacing: 10) {
                        Image(systemName: "lock.shield")
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(NBTheme.brown)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Some shareable folders are blocked in macOS Privacy")
                                .font(.system(size: 12.5, weight: .semibold))
                                .foregroundStyle(NBTheme.ink)
                            Text("Open Settings to review or grant all folders at once.")
                                .font(.system(size: 11))
                                .foregroundStyle(NBTheme.muted)
                        }
                        Spacer()
                        Button("Open Settings") {
                            ui.showingSettingsSheet = true
                        }
                        .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                    }
                    .padding(12)
                    .background(NBTheme.brownSoft)
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(NBTheme.brown.opacity(0.28), lineWidth: 1)
                    )
                }
                phonesCard
                clipboardCard
            }
        }
    }

    private var phonesCard: some View {
        NBCard(padding: 16) {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("Connected Phones")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(NBTheme.ink)
                    Spacer()
                    if client.autoMountFinder {
                        NBBadgePill("Auto-opens Finder", fg: NBTheme.brown, bg: NBTheme.brownSoft)
                    }
                }

                if client.peers.isEmpty {
                    HStack(spacing: 14) {
                        ZStack {
                            RoundedRectangle(cornerRadius: 11, style: .continuous)
                                .fill(NBTheme.brownSoft)
                                .frame(width: 44, height: 44)
                            Image(systemName: "iphone.gen3.radiowaves.left.and.right")
                                .font(.system(size: 19, weight: .semibold))
                                .foregroundStyle(NBTheme.brown)
                        }
                        VStack(alignment: .leading, spacing: 3) {
                            Text("Waiting for your phone")
                                .font(.system(size: 13.5, weight: .bold))
                                .foregroundStyle(NBTheme.ink)
                            Text("Scan the QR code or enter the 6-digit PIN in the NoBorders phone app. Finder will pop open automatically as soon as it connects.")
                                .font(.system(size: 12))
                                .foregroundStyle(NBTheme.muted)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    .padding(12)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(NBTheme.ivory)
                    .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 11, style: .continuous)
                            .stroke(NBTheme.border, lineWidth: 1)
                    )
                } else {
                    VStack(spacing: 8) {
                        ForEach(client.peers) { peer in
                            peerRow(peer)
                        }
                    }
                }
            }
        }
    }

    private func peerRow(_ peer: PeerInfo) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 11) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(peer.connected ? NBTheme.obsidian : NBTheme.linen)
                        .frame(width: 38, height: 38)
                    Image(systemName: peer.platform == "ios" ? "iphone" : "smartphone")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(peer.connected ? NBTheme.brownLight : NBTheme.muted)
                }

                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .center, spacing: 6) {
                        Text(peer.name)
                            .font(.system(size: 13.5, weight: .bold))
                            .foregroundStyle(NBTheme.ink)
                            .lineLimit(1)
                            .truncationMode(.tail)
                            .frame(minWidth: 0, maxWidth: .infinity, alignment: .leading)

                        HStack(spacing: 5) {
                            if peer.connected {
                                NBBadgePill(
                                    peer.transport == "relay" ? "Relay" : "Same Wi-Fi",
                                    fg: NBTheme.ok,
                                    bg: Color(red: 45 / 255, green: 106 / 255, blue: 79 / 255, opacity: 0.11)
                                )
                            } else {
                                NBBadgePill("Offline", fg: NBTheme.muted, bg: NBTheme.linen)
                            }
                            if peer.readonly {
                                NBBadgePill("View Only", fg: NBTheme.brown, bg: NBTheme.brownSoft)
                            }
                        }
                        .fixedSize(horizontal: true, vertical: false)
                    }

                    Text(
                        peer.connected
                            ? (peer.finderMounted ? "Mounted in Finder · \(peer.mountedPath ?? client.drivesDir)" : "Connected · \(peer.accessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: peer.readonly))")
                            : "Paired · \(peer.accessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: peer.readonly))"
                    )
                    .font(.system(size: 11.5))
                    .foregroundStyle(NBTheme.muted)
                    .lineLimit(1)
                    .truncationMode(.tail)
                }
            }

            if let err = peer.mountError, !err.isEmpty {
                Text("Finder mount note: \(err)")
                    .font(.system(size: 11))
                    .foregroundStyle(NBTheme.danger)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Rectangle()
                .fill(NBTheme.border.opacity(0.65))
                .frame(height: 1)

            HStack(spacing: 8) {
                Spacer(minLength: 0)

                if peer.connected {
                    Button {
                        Task { await client.openPeerInFinder(peerId: peer.peerId) }
                    } label: {
                        Label("Open in Finder", systemImage: "macwindow.on.rectangle")
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                }

                Button {
                    ui.openAccessPopoverPeerId = (ui.openAccessPopoverPeerId == peer.peerId) ? nil : peer.peerId
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "folder.badge.gearshape")
                        Text("Access")
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .bold))
                    }
                }
                .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                .popover(
                    isPresented: Binding(
                        get: { ui.openAccessPopoverPeerId == peer.peerId },
                        set: { isOpen in
                            if !isOpen && ui.openAccessPopoverPeerId == peer.peerId {
                                ui.openAccessPopoverPeerId = nil
                            }
                        }
                    ),
                    arrowEdge: .bottom
                ) {
                    NBAccessControlPopover(
                        title: "\(peer.name) Access",
                        client: client,
                        policy: peer.accessPolicy,
                        showReadonlyToggle: true,
                        readonly: peer.readonly,
                        showApplyAll: false,
                        onToggleReadonly: { ro in
                            Task {
                                await client.updatePeerAccessPolicy(peerId: peer.peerId, policy: peer.accessPolicy, readonly: ro)
                            }
                        },
                        onPolicyChange: { updated in
                            Task {
                                await client.updatePeerAccessPolicy(peerId: peer.peerId, policy: updated)
                            }
                        },
                        onApplyAll: nil,
                        onClose: { ui.openAccessPopoverPeerId = nil }
                    )
                }

                Button("Unlink") {
                    Task { await client.unlinkPeer(peerId: peer.peerId) }
                }
                .buttonStyle(NBActionButtonStyle(variant: .danger, compact: true))
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(NBTheme.ivory)
        .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 11, style: .continuous)
                .stroke(NBTheme.border, lineWidth: 1)
        )
    }

    private var automationCard: some View {
        NBCard(padding: 16) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Mac Setup & Automation")
                    .font(.system(size: 15, weight: .bold))
                    .foregroundStyle(NBTheme.ink)

                Toggle(isOn: Binding(
                    get: { client.autoMountFinder },
                    set: { val in Task { await client.setAutoMountFinder(val) } }
                )) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Open Finder immediately when phone connects")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Auto-mounts phone files at ~/NoBorders Drives")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                }
                .toggleStyle(.switch)
                .tint(NBTheme.brown)

                Divider()

                Toggle(isOn: Binding(
                    get: { client.launchAtLogin },
                    set: { val in client.setLaunchAtLogin(val) }
                )) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Launch NoBorders in Menu Bar at Login")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Ready in your menu bar whenever your Mac wakes up")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                }
                .toggleStyle(.switch)
                .tint(NBTheme.brown)

                Divider()

                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Access Away From Home")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text((client.relayUrl ?? "").isEmpty ? "Off (using home Wi-Fi or hotspot)" : (client.relayUrl ?? ""))
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer()
                    Button("Configure…") {
                        ui.relayDraft = client.settings.relayUrl
                        ui.showingRelaySheet = true
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                }

                Divider()

                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Shared Mac Folders (\(client.macRoots.count))")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        Text("Accessible from your phone when linked")
                            .font(.system(size: 11.5))
                            .foregroundStyle(NBTheme.muted)
                    }
                    Spacer()
                    Button("Manage…") {
                        ui.showingFoldersSheet = true
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                    Button("Add Folder…") {
                        client.addSharedFolder()
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .black, compact: true))
                }

                Divider()

                updateRow
            }
        }
    }

    private var updateRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text("Installed: v\(client.currentAppVersion)")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(NBTheme.ink)
                        if client.updateAvailable, let latest = client.latestVersion, !client.updateDownloading {
                            let isSkipped = client.skippedUpdateVersion?.caseInsensitiveCompare(latest) == .orderedSame
                            NBBadgePill(
                                isSkipped ? "v\(latest) skipped" : "v\(latest) available",
                                fg: NBTheme.brown,
                                bg: NBTheme.brownSoft
                            )
                        }
                    }
                    Text(updateSubtitleText)
                        .font(.system(size: 11.5))
                        .foregroundStyle(client.updateAvailable && !client.updateDownloading ? NBTheme.brown : NBTheme.muted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
                Spacer()
                if client.updateDownloading {
                    HStack(spacing: 6) {
                        ProgressView()
                            .controlSize(.small)
                        if client.updateProgress > 0 {
                            Text("\(Int(client.updateProgress * 100))%")
                                .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                                .foregroundStyle(NBTheme.brown)
                        }
                    }
                } else {
                    if client.updateAvailable, let latest = client.latestVersion {
                        if let notesStr = client.latestReleaseNotesUrl, let notesURL = URL(string: notesStr) {
                            Button("Notes") {
                                NSWorkspace.shared.open(notesURL)
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                        }
                        Button("Update to v\(latest)") {
                            Task { await client.installAvailableUpdate() }
                        }
                        .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                    }
                    Button(client.updateChecking ? "Checking…" : "Check Updates") {
                        Task { await client.checkForUpdates(userInitiated: true) }
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                    .disabled(client.updateChecking)
                }
            }

            if client.updateDownloading {
                if client.updateProgress > 0 {
                    ProgressView(value: client.updateProgress)
                        .tint(NBTheme.brown)
                } else {
                    ProgressView()
                        .progressViewStyle(.linear)
                        .tint(NBTheme.brown)
                }
            }
        }
    }

    private var updateSubtitleText: String {
        if let status = client.updateStatusText, !status.isEmpty {
            return status
        }
        if client.updateAvailable, let latest = client.latestVersion {
            return "New release v\(latest) ready to install"
        }
        return client.isStandaloneBundle ? "Standalone Mac app · GitHub releases" : "Checks GitHub releases for updates"
    }

    private var clipboardCard: some View {
        NBCard(padding: 16) {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("Shared Clipboard")
                        .font(.system(size: 15, weight: .bold))
                        .foregroundStyle(NBTheme.ink)
                    Spacer()
                    if !client.clipboardSource.isEmpty {
                        NBBadgePill("From \(client.clipboardSource)", fg: NBTheme.muted, bg: NBTheme.linen)
                    }
                }

                if let img = client.latestClipboardImage, client.latestClipboardKind == "image" {
                    HStack(spacing: 10) {
                        Image(nsImage: img)
                            .resizable()
                            .scaledToFit()
                            .frame(maxWidth: 160, maxHeight: 72)
                            .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                        Spacer()
                        NBPulseConfirmButton("copy_clip_img", title: "Copy Image", confirmedTitle: "Copied", variant: .outline, store: ui.confirmStore) {
                            client.copyLatestImageToPasteboard()
                        }
                        NBPulseConfirmButton("save_clip_img", title: "Save…", confirmedTitle: "Saved", variant: .outline, store: ui.confirmStore) {
                            client.saveLatestImage()
                        }
                    }
                    .padding(10)
                    .background(NBTheme.ivory)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .stroke(NBTheme.border, lineWidth: 1)
                    )
                } else if !client.latestClipboard.isEmpty {
                    HStack(spacing: 8) {
                        Text(client.latestClipboard)
                            .font(.system(size: 12.5))
                            .foregroundStyle(NBTheme.ink)
                            .lineLimit(2)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        NBPulseConfirmButton("copy_clip_txt", title: "Copy", confirmedTitle: "Copied", variant: .outline, store: ui.confirmStore) {
                            client.copyToPasteboard(client.latestClipboard)
                            client.showToast("Copied to Mac clipboard")
                        }
                    }
                    .padding(10)
                    .background(NBTheme.ivory)
                    .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 9, style: .continuous)
                            .stroke(NBTheme.border, lineWidth: 1)
                    )
                }

                HStack(spacing: 8) {
                    TextField("Send text or link straight to phone…", text: $ui.clipDraft)
                        .textFieldStyle(.roundedBorder)
                        .onSubmit {
                            let val = ui.clipDraft
                            ui.clipDraft = ""
                            Task { await client.sendClipboard(val) }
                        }
                    NBPulseConfirmButton("send_clip", title: "Send", confirmedTitle: "Sent", variant: .brown, store: ui.confirmStore) {
                        let val = ui.clipDraft
                        ui.clipDraft = ""
                        Task { await client.sendClipboard(val) }
                    }
                }
            }
        }
    }

    private var relaySettingsSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Cross-Network Relay Server")
                .font(.system(size: 16, weight: .bold))
                .foregroundStyle(NBTheme.ink)
            Text("Enter your deployed NoBorders Relay URL (for example wss://your-relay.fly.dev) to reach your Mac and phone across completely different Wi-Fi or cellular networks.")
                .font(.system(size: 12.5))
                .foregroundStyle(NBTheme.muted)
                .fixedSize(horizontal: false, vertical: true)

            TextField("wss://your-relay.example.com", text: $ui.relayDraft)
                .textFieldStyle(.roundedBorder)

            HStack {
                if !client.settings.relayUrl.isEmpty {
                    Button("Clear Relay") {
                        ui.showingRelaySheet = false
                        Task { await client.saveRelay(urlText: "") }
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .danger, compact: true))
                }
                Spacer()
                Button("Cancel") { ui.showingRelaySheet = false }
                    .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                Button("Save & Connect") {
                    ui.showingRelaySheet = false
                    Task { await client.saveRelay(urlText: ui.relayDraft) }
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }
        }
        .padding(20)
        .frame(width: 440)
        .background(NBTheme.ivory)
    }

    private var sharedFoldersSheet: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text("Shared Mac Folders")
                    .font(.system(size: 16, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                Spacer()
                Button("Add Folder…") {
                    client.addSharedFolder()
                }
                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
            }

            List {
                ForEach(client.macRoots) { root in
                    HStack {
                        Image(systemName: "folder.fill")
                            .foregroundStyle(NBTheme.brown)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(root.name)
                                .font(.system(size: 13, weight: .semibold))
                            Text(root.realPath)
                                .font(.system(size: 11))
                                .foregroundStyle(NBTheme.muted)
                        }
                        Spacer()
                        if root.id.hasPrefix("custom_") {
                            Button("Remove") {
                                client.removeCustomRoot(root)
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .danger, compact: true))
                        }
                    }
                    .padding(.vertical, 3)
                }
            }
            .frame(height: 240)

            HStack {
                Spacer()
                Button("Done") { ui.showingFoldersSheet = false }
                    .buttonStyle(NBActionButtonStyle(variant: .black, compact: true))
            }
        }
        .padding(20)
        .frame(width: 480)
        .background(NBTheme.ivory)
    }

    private var effectiveRecentOptionIds: [String] {
        let fallback = ["auto_mount", "permissions", "default_access", "shared_folders", "relay", "launch_login"]
        var combined = client.settings.recentlyUsedOptions
        for id in fallback where !combined.contains(id) && combined.count < 6 {
            combined.append(id)
        }
        return combined
    }

    private func recentOptionMeta(_ id: String) -> (title: String, icon: String, action: () -> Void)? {
        switch id {
        case "auto_mount":
            return (client.autoMountFinder ? "Auto-Finder: On" : "Auto-Finder: Off", "macwindow.on.rectangle", {
                Task { await client.setAutoMountFinder(!client.autoMountFinder) }
            })
        case "launch_login":
            return (client.launchAtLogin ? "At Login: On" : "At Login: Off", "power", {
                client.setLaunchAtLogin(!client.launchAtLogin)
            })
        case "permissions":
            return ("Grant Folder Access", "lock.shield", {
                Task { await client.requestAllFolderPermissionsUpfront(force: true) }
            })
        case "default_access":
            return ("Default Access ▾", "folder.badge.gearshape", {
                ui.showingDefaultAccessPopover = true
            })
        case "access_control":
            return ("Connected Phones", "iphone.and.arrow.forward", {
                ui.showingSettingsSheet = false
            })
        case "shared_folders":
            return ("Shared Folders", "folder.badge.plus", {
                ui.showingSettingsSheet = false
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    ui.showingFoldersSheet = true
                }
            })
        case "relay":
            return ("Relay Setup", "network", {
                ui.relayDraft = client.settings.relayUrl
                ui.showingSettingsSheet = false
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.15) {
                    ui.showingRelaySheet = true
                }
            })
        case "updates":
            return ("Check Updates", "arrow.down.circle", {
                Task { await client.checkForUpdates(userInitiated: true) }
            })
        case "drives_finder":
            return ("Open Drives", "folder.fill", {
                client.openDrivesFolderInFinder()
            })
        default:
            return nil
        }
    }

    private var settingsSheet: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Settings")
                        .font(.system(size: 17, weight: .bold))
                        .foregroundStyle(NBTheme.ink)
                    Text("Recently used options, Mac setup, permissions & default access")
                        .font(.system(size: 11.5))
                        .foregroundStyle(NBTheme.muted)
                }
                Spacer()
                Button("Done") { ui.showingSettingsSheet = false }
                    .buttonStyle(NBActionButtonStyle(variant: .black, compact: true))
            }
            .padding(.horizontal, 20)
            .padding(.vertical, 14)
            .background(NBTheme.white)
            .overlay(Rectangle().frame(height: 1).foregroundStyle(NBTheme.border), alignment: .bottom)

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // Recently Used quick bar
                    NBCard(padding: 14) {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Recently Used")
                                .font(.system(size: 13.5, weight: .bold))
                                .foregroundStyle(NBTheme.ink)
                            LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 8)], spacing: 8) {
                                ForEach(effectiveRecentOptionIds, id: \.self) { optId in
                                    if let meta = recentOptionMeta(optId) {
                                        Button(action: meta.action) {
                                            HStack(spacing: 6) {
                                                Image(systemName: meta.icon)
                                                    .font(.system(size: 11.5, weight: .semibold))
                                                    .foregroundStyle(NBTheme.brown)
                                                Text(meta.title)
                                                    .font(.system(size: 11.5, weight: .semibold))
                                                    .foregroundStyle(NBTheme.ink)
                                                    .lineLimit(1)
                                                Spacer(minLength: 0)
                                            }
                                            .padding(.horizontal, 10)
                                            .padding(.vertical, 7)
                                            .background(NBTheme.ivory)
                                            .clipShape(RoundedRectangle(cornerRadius: 8, style: .continuous))
                                            .overlay(
                                                RoundedRectangle(cornerRadius: 8, style: .continuous)
                                                    .stroke(NBTheme.border, lineWidth: 1)
                                            )
                                        }
                                        .buttonStyle(.plain)
                                    }
                                }
                            }
                        }
                    }

                    // Existing Mac Setup & Automation card
                    automationCard

                    // Default Folder & File Access Control
                    NBCard(padding: 14) {
                        HStack(spacing: 12) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Default Device Access")
                                    .font(.system(size: 13.5, weight: .bold))
                                    .foregroundStyle(NBTheme.ink)
                                Text("Applied to newly paired devices · \(client.defaultAccessPolicy.summaryText(totalRoots: client.macRoots.count, readonly: client.defaultAccessPolicy.readonly))")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(NBTheme.muted)
                            }
                            Spacer()
                            Button {
                                ui.showingDefaultAccessPopover = true
                            } label: {
                                HStack(spacing: 4) {
                                    Image(systemName: "folder.badge.gearshape")
                                    Text("Control Folders & Files")
                                    Image(systemName: "chevron.down")
                                        .font(.system(size: 9, weight: .bold))
                                }
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                            .popover(isPresented: $ui.showingDefaultAccessPopover, arrowEdge: .bottom) {
                                NBAccessControlPopover(
                                    title: "Default Folder & File Access",
                                    client: client,
                                    policy: client.defaultAccessPolicy,
                                    showReadonlyToggle: true,
                                    readonly: client.defaultAccessPolicy.readonly,
                                    showApplyAll: true,
                                    onToggleReadonly: { ro in
                                        var next = client.defaultAccessPolicy
                                        next.readonly = ro
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: false) }
                                    },
                                    onPolicyChange: { updated in
                                        var next = updated
                                        next.readonly = client.defaultAccessPolicy.readonly
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: false) }
                                    },
                                    onApplyAll: { updated in
                                        var next = updated
                                        next.readonly = client.defaultAccessPolicy.readonly
                                        Task { await client.updateDefaultAccessPolicy(next, applyToExisting: true) }
                                    },
                                    onClose: { ui.showingDefaultAccessPopover = false }
                                )
                            }
                        }
                    }

                    // Shareable Folder Permissions status
                    NBCard(padding: 14) {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text("Shareable Folder Permissions")
                                        .font(.system(size: 13.5, weight: .bold))
                                        .foregroundStyle(NBTheme.ink)
                                    Text("Requested upfront so linked phones never trigger surprise prompts")
                                        .font(.system(size: 11.5))
                                        .foregroundStyle(NBTheme.muted)
                                }
                                Spacer()
                                Button(client.requestingPermissions ? "Checking…" : "Grant All") {
                                    Task { await client.requestAllFolderPermissionsUpfront(force: true) }
                                }
                                .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                                .disabled(client.requestingPermissions)
                            }

                            if !client.folderPermissions.isEmpty {
                                LazyVGrid(columns: [GridItem(.adaptive(minimum: 155), spacing: 6)], spacing: 6) {
                                    ForEach(client.folderPermissions) { item in
                                        HStack(spacing: 6) {
                                            Circle()
                                                .fill(item.status == "granted" ? NBTheme.ok : (item.status == "denied" ? NBTheme.danger : NBTheme.borderStrong))
                                                .frame(width: 7, height: 7)
                                            Text(item.name)
                                                .font(.system(size: 11.5, weight: .medium))
                                                .foregroundStyle(NBTheme.ink)
                                                .lineLimit(1)
                                            Spacer(minLength: 0)
                                            Text(item.status == "granted" ? "OK" : (item.status == "denied" ? "Denied" : (item.status == "missing" ? "N/A" : "…")))
                                                .font(.system(size: 10, weight: .semibold))
                                                .foregroundStyle(item.status == "granted" ? NBTheme.ok : (item.status == "denied" ? NBTheme.danger : NBTheme.muted))
                                        }
                                        .padding(.horizontal, 8)
                                        .padding(.vertical, 5)
                                        .background(NBTheme.ivory)
                                        .clipShape(RoundedRectangle(cornerRadius: 7, style: .continuous))
                                    }
                                }
                            }

                            HStack(spacing: 8) {
                                Button("Open Files & Folders Privacy") {
                                    client.openPrivacySettings(fullDisk: false)
                                }
                                .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                                Button("Open Full Disk Access") {
                                    client.openPrivacySettings(fullDisk: true)
                                }
                                .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                            }
                        }
                    }

                    // Remembered Devices & Diagnostics
                    NBCard(padding: 14) {
                        HStack(spacing: 8) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("Remembered Devices & Diagnostics")
                                    .font(.system(size: 13.5, weight: .bold))
                                    .foregroundStyle(NBTheme.ink)
                                Text("\(client.peers.count) remembered device(s) · duplicates auto-merged by hardware ID & key")
                                    .font(.system(size: 11.5))
                                    .foregroundStyle(NBTheme.muted)
                            }
                            Spacer()
                            Button("Clear Offline") {
                                Task { await client.clearOfflinePeers() }
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                            Button("View Log") {
                                client.openHubLog()
                            }
                            .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))
                        }
                    }
                }
                .padding(18)
            }
            .background(NBTheme.ivory)
        }
        .frame(width: 610, height: 600)
        .background(NBTheme.ivory)
    }
}

private struct AccessNodeEntry: Identifiable {
    var id: String { path }
    let name: String
    let path: String
    let isDir: Bool
    let isRoot: Bool
    let depth: Int
}

@MainActor
private final class NBAccessPopoverState: ObservableObject {
    @Published var draft: DeviceAccessPolicy
    @Published var draftReadonly: Bool
    @Published var expandedPaths: Set<String> = []
    @Published var childrenByPath: [String: [AccessNodeEntry]] = [:]
    @Published var loadingPaths: Set<String> = []

    init(policy: DeviceAccessPolicy, readonly: Bool) {
        self.draft = policy
        self.draftReadonly = readonly
    }
}

struct NBAccessControlPopover: View {
    let title: String
    @ObservedObject var client: NoBordersHubClient
    let policy: DeviceAccessPolicy
    let showReadonlyToggle: Bool
    let readonly: Bool
    let showApplyAll: Bool
    let onToggleReadonly: ((Bool) -> Void)?
    let onPolicyChange: (DeviceAccessPolicy) -> Void
    let onApplyAll: ((DeviceAccessPolicy) -> Void)?
    let onClose: () -> Void

    @StateObject private var vm: NBAccessPopoverState

    init(
        title: String,
        client: NoBordersHubClient,
        policy: DeviceAccessPolicy,
        showReadonlyToggle: Bool,
        readonly: Bool,
        showApplyAll: Bool,
        onToggleReadonly: ((Bool) -> Void)?,
        onPolicyChange: @escaping (DeviceAccessPolicy) -> Void,
        onApplyAll: ((DeviceAccessPolicy) -> Void)?,
        onClose: @escaping () -> Void
    ) {
        self.title = title
        self.client = client
        self.policy = policy
        self.showReadonlyToggle = showReadonlyToggle
        self.readonly = readonly
        self.showApplyAll = showApplyAll
        self.onToggleReadonly = onToggleReadonly
        self.onPolicyChange = onPolicyChange
        self.onApplyAll = onApplyAll
        self.onClose = onClose
        _vm = StateObject(wrappedValue: NBAccessPopoverState(policy: policy, readonly: readonly))
    }

    private var allRootIds: [String] {
        client.macRoots.map { $0.id }
    }

    private var visibleRows: [AccessNodeEntry] {
        var rows: [AccessNodeEntry] = []
        func appendChildren(of path: String, depth: Int) {
            guard let kids = vm.childrenByPath[path] else { return }
            for kid in kids {
                rows.append(AccessNodeEntry(name: kid.name, path: kid.path, isDir: kid.isDir, isRoot: false, depth: depth))
                if kid.isDir && vm.expandedPaths.contains(kid.path) {
                    appendChildren(of: kid.path, depth: depth + 1)
                }
            }
        }
        for root in client.macRoots {
            rows.append(AccessNodeEntry(name: root.name, path: root.id, isDir: true, isRoot: true, depth: 0))
            if vm.expandedPaths.contains(root.id) {
                appendChildren(of: root.id, depth: 1)
            }
        }
        return rows
    }

    private func isChecked(_ node: AccessNodeEntry) -> Bool {
        vm.draft.isPathAllowed(node.path)
    }

    private func isPartial(_ node: AccessNodeEntry) -> Bool {
        guard node.isDir else { return false }
        let allowed = vm.draft.isPathAllowed(node.path)
        return (allowed && vm.draft.hasDeniedDescendant(under: node.path))
            || (!allowed && vm.draft.hasAllowedDescendant(under: node.path))
    }

    private func toggleExpand(_ node: AccessNodeEntry) {
        if vm.expandedPaths.contains(node.path) {
            vm.expandedPaths.remove(node.path)
            return
        }
        vm.expandedPaths.insert(node.path)
        if vm.childrenByPath[node.path] == nil {
            vm.loadingPaths.insert(node.path)
            Task { @MainActor in
                let raw = await client.listRemoteEntries(side: "mac", peerId: nil, path: node.path)
                let parsed = raw.compactMap { e -> AccessNodeEntry? in
                    guard let name = e["name"] as? String,
                          let p = e["path"] as? String else { return nil }
                    let isDir = (e["is_dir"] as? Bool) ?? false
                    return AccessNodeEntry(name: name, path: p, isDir: isDir, isRoot: false, depth: node.depth + 1)
                }
                vm.childrenByPath[node.path] = parsed
                vm.loadingPaths.remove(node.path)
            }
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(title)
                    .font(.system(size: 13.5, weight: .bold))
                    .foregroundStyle(NBTheme.ink)
                    .lineLimit(1)
                Spacer()
                Button("Done") { onClose() }
                    .buttonStyle(NBActionButtonStyle(variant: .black, compact: true))
            }

            if showReadonlyToggle {
                HStack(spacing: 6) {
                    Button {
                        vm.draftReadonly = false
                        onToggleReadonly?(false)
                    } label: {
                        Text("Full Access (Edit)")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: !vm.draftReadonly ? .brown : .outline, compact: true))

                    Button {
                        vm.draftReadonly = true
                        onToggleReadonly?(true)
                    } label: {
                        Text("View Only")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: vm.draftReadonly ? .brown : .outline, compact: true))
                }
            }

            HStack(spacing: 6) {
                Button("Allow All") {
                    let next = DeviceAccessPolicy(readonly: vm.draftReadonly, allowedRoots: nil, allowedPaths: nil, deniedPaths: [])
                    vm.draft = next
                    onPolicyChange(next)
                }
                .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))

                Button("Block All") {
                    let next = DeviceAccessPolicy(readonly: vm.draftReadonly, allowedRoots: [], allowedPaths: nil, deniedPaths: [])
                    vm.draft = next
                    onPolicyChange(next)
                }
                .buttonStyle(NBActionButtonStyle(variant: .outline, compact: true))

                Spacer()
                Text(vm.draft.summaryText(totalRoots: client.macRoots.count, readonly: vm.draftReadonly))
                    .font(.system(size: 10.5, weight: .semibold))
                    .foregroundStyle(NBTheme.muted)
            }

            ScrollView {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(visibleRows) { node in
                        let checked = isChecked(node)
                        let partial = isPartial(node)
                        HStack(spacing: 6) {
                            Spacer().frame(width: CGFloat(node.depth) * 14)

                            if node.isDir {
                                Button {
                                    toggleExpand(node)
                                } label: {
                                    if vm.loadingPaths.contains(node.path) {
                                        ProgressView().controlSize(.mini).frame(width: 14, height: 14)
                                    } else {
                                        Image(systemName: vm.expandedPaths.contains(node.path) ? "chevron.down" : "chevron.right")
                                            .font(.system(size: 9.5, weight: .bold))
                                            .foregroundStyle(NBTheme.muted)
                                            .frame(width: 14, height: 14)
                                    }
                                }
                                .buttonStyle(.plain)
                            } else {
                                Spacer().frame(width: 14)
                            }

                            Button {
                                let next = vm.draft.toggle(
                                    vpath: node.path,
                                    isRoot: node.isRoot,
                                    allRootIds: allRootIds,
                                    currentlyAllowed: checked
                                )
                                vm.draft = next
                                onPolicyChange(next)
                            } label: {
                                Image(systemName: partial ? "minus.square.fill" : (checked ? "checkmark.square.fill" : "square"))
                                    .font(.system(size: 13.5))
                                    .foregroundStyle(partial || checked ? NBTheme.brown : NBTheme.borderStrong)
                            }
                            .buttonStyle(.plain)

                            Image(systemName: node.isRoot ? "externaldrive.fill" : (node.isDir ? "folder.fill" : "doc"))
                                .font(.system(size: 11.5))
                                .foregroundStyle(checked ? (node.isDir ? NBTheme.brown : NBTheme.ink) : NBTheme.muted.opacity(0.6))

                            Text(node.name)
                                .font(.system(size: 12, weight: node.isRoot ? .semibold : .regular))
                                .foregroundStyle(checked ? NBTheme.ink : NBTheme.muted)
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Spacer(minLength: 0)
                        }
                        .padding(.horizontal, 6)
                        .padding(.vertical, 4)
                        .background(checked ? Color.clear : NBTheme.dangerBg.opacity(0.45))
                        .clipShape(RoundedRectangle(cornerRadius: 6, style: .continuous))
                    }
                }
            }
            .frame(maxHeight: 280)
            .padding(6)
            .background(NBTheme.white)
            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(NBTheme.border, lineWidth: 1)
            )

            if showApplyAll, let onApplyAll {
                HStack {
                    Text("Tip: expand folders to allow or block individual files.")
                        .font(.system(size: 10.5))
                        .foregroundStyle(NBTheme.muted)
                    Spacer()
                    Button("Apply to Existing Devices") {
                        onApplyAll(vm.draft)
                    }
                    .buttonStyle(NBActionButtonStyle(variant: .brown, compact: true))
                }
            } else {
                Text("Expand any folder with ▸ to control individual subfolders and files.")
                    .font(.system(size: 10.5))
                    .foregroundStyle(NBTheme.muted)
            }
        }
        .padding(14)
        .frame(width: 390)
        .background(NBTheme.ivory)
    }
}
