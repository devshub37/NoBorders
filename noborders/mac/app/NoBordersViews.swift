import AppKit
import Combine
import SwiftUI

@MainActor
final class NoBordersUIState: ObservableObject {
    enum PendingSettingsFollowUp {
        case folders
        case relay
    }

    @Published var qrMode: Int = 0 // 0 = LAN/Hotspot, 1 = Relay, 2 = Get APK
    @Published var clipDraft: String = ""
    @Published var showingRelaySheet: Bool = false
    @Published var showingFoldersSheet: Bool = false
    @Published var showingSettingsSheet: Bool = false
    @Published var showingGuideSheet: Bool = false
    @Published var pendingSettingsFollowUp: PendingSettingsFollowUp? = nil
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
    @State private var launchState = LaunchOverlayState(policy: LaunchOverlayPolicy.current())
    @State private var panesEntered = false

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
                    CompactActionButton("View Log", variant: .outline, compact: true) {
                        client.openHubLog()
                    }
                    CompactActionButton("Retry", variant: .black, compact: true) {
                        Task { await client.ensureHubRunning() }
                    }
                }
                .padding(.horizontal, 18)
                .padding(.vertical, 10)
                .background(NBTheme.dangerBg)
                .overlay(Rectangle().frame(height: 1).foregroundStyle(NBTheme.danger.opacity(0.25)), alignment: .bottom)
            }

            HStack(alignment: .top, spacing: 18) {
                let reduce = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
                leftPairingPane
                    .frame(width: 332)
                    .opacity(panesEntered ? 1 : 0)
                    .offset(y: panesEntered || reduce ? 0 : 12)
                    .animation(
                        reduce ? .linear(duration: 0.01) : .timingCurve(0.22, 1, 0.36, 1, duration: 0.34).delay(0.06),
                        value: panesEntered
                    )

                rightWorkspacePane
                    .frame(maxWidth: .infinity)
                    .opacity(panesEntered ? 1 : 0)
                    .offset(y: panesEntered || reduce ? 0 : 12)
                    .animation(
                        reduce ? .linear(duration: 0.01) : .timingCurve(0.22, 1, 0.36, 1, duration: 0.34).delay(0.13),
                        value: panesEntered
                    )
            }
            .padding(18)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
            .background(NBTheme.ivory)
        }
        .nbStageFocus(ui.showingRelaySheet || ui.showingFoldersSheet || ui.showingSettingsSheet || ui.showingGuideSheet)
        .overlay {
            if launchState.isPresented {
                LaunchOverlayView(state: $launchState)
            }
        }
        .onAppear {
            if !launchState.isPresented || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
                panesEntered = true
            }
        }
        .onChange(of: launchState.isPresented) { presented in
            if !presented {
                panesEntered = true
            }
        }
        .overlay(alignment: .bottom) {
            if let toast = client.toastMessage {
                Text(toast)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(NBTheme.white)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(NBTheme.obsidian)
                    .clipShape(Capsule())
                    .overlay(Capsule().stroke(NBTheme.brownLight.opacity(0.45), lineWidth: 1))
                    .shadow(color: Color.black.opacity(0.24), radius: 10, y: 4)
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
            RelaySettingsSheet(client: client, ui: ui)
        }
        .sheet(isPresented: $ui.showingFoldersSheet) {
            SharedFoldersSheet(client: client, ui: ui)
        }
        .sheet(isPresented: $ui.showingSettingsSheet, onDismiss: {
            if let followUp = ui.pendingSettingsFollowUp {
                ui.pendingSettingsFollowUp = nil
                switch followUp {
                case .folders:
                    ui.showingFoldersSheet = true
                case .relay:
                    ui.showingRelaySheet = true
                }
            }
        }) {
            SettingsSheetView(client: client, ui: ui)
        }
        .sheet(isPresented: $ui.showingGuideSheet) {
            GuideSheetView(ui: ui)
        }
        .alert("Update Available · v\(client.latestVersion ?? "")", isPresented: $client.updatePromptPending) {
            Button("Update Now") {
                client.dismissUpdatePrompt(skipVersion: false)
                Task { await client.installAvailableUpdate() }
            }
            if let notesStr = client.latestReleaseNotesUrl,
               let notesURL = URL(string: notesStr),
               HubApiClient.isSafeExternalNotesURL(notesURL) {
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
                    .accessibilityLabel("Installed version \(client.currentAppVersion), check for updates")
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
                    CompactActionButton(variant: .brown, compact: true) {
                        client.openUpdatePrompt()
                    } label: {
                        Label("Update v\(latest)", systemImage: "arrow.down.circle.fill")
                    }
                }

                NBBadgePill(
                    onlinePeers.isEmpty ? "Ready to Link" : "\(onlinePeers.count) Phone\(onlinePeers.count == 1 ? "" : "s") Connected",
                    fg: onlinePeers.isEmpty ? Color(red: 235 / 255, green: 210 / 255, blue: 186 / 255) : NBTheme.white,
                    bg: onlinePeers.isEmpty ? Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255, opacity: 0.16) : NBTheme.brown,
                    border: onlinePeers.isEmpty ? Color(red: 198 / 255, green: 154 / 255, blue: 114 / 255, opacity: 0.34) : NBTheme.brownLight
                )

                CompactActionButton(variant: .subtleDark, compact: true) {
                    onOpenMediaPlayer()
                } label: {
                    Label("Media Player", systemImage: "play.rectangle.fill")
                }

                CompactActionButton(variant: .subtleDark, compact: true) {
                    client.openDrivesFolderInFinder()
                } label: {
                    Label("Drives in Finder", systemImage: "folder.fill")
                }

                CompactActionButton(variant: .subtleDark, compact: true) {
                    ui.showingGuideSheet = true
                } label: {
                    Image(systemName: "questionmark.circle")
                }
                .accessibilityLabel("Quick Guide")
                .help("Quick Guide")

                CompactActionButton(variant: .subtleDark, compact: true) {
                    ui.showingSettingsSheet = true
                } label: {
                    Label("Settings", systemImage: "gearshape.fill")
                }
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
                    CompactActionButton(variant: .outline, compact: true) {
                        Task { await client.refreshPairing() }
                    } label: {
                        Image(systemName: "arrow.clockwise")
                            .font(.system(size: 12, weight: .semibold))
                    }
                    .accessibilityLabel("Generate new QR code and PIN")
                    .help("Generate new QR code and PIN")
                }

                HStack(spacing: 4) {
                    modeTabButton(title: "Wi-Fi / Hotspot", idx: 0)
                    modeTabButton(title: "Other Wi-Fi", idx: 1)
                    modeTabButton(title: "Get App", idx: 2)
                }
                .padding(3)
                .background(NBTheme.linen)
                .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))

                qrSection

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
                            .monospacedDigit()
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
                CompactActionButton("Add Relay Link…", variant: .brown, compact: true) {
                    ui.relayDraft = client.settings.relayUrl
                    ui.showingRelaySheet = true
                }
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
                        CompactActionButton("Reveal APK", variant: .outline, compact: true) {
                            client.revealApkInFinder()
                        }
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
            VStack(spacing: NBTheme.settingsSectionSpacing) {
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
                        CompactActionButton("Open Settings", variant: .brown, compact: true) {
                            ui.showingSettingsSheet = true
                        }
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
                            LinkedDeviceCard(peer: peer, client: client, ui: ui)
                        }
                    }
                }
            }
        }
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
}
